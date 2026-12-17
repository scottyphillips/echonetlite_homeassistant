"""Proposal 004 F1: unload must unregister *every* host the entry touched.

async_setup_entry registers the teardown closure at __init__.py:191-196, but
the closure reads the free variable ``host`` of the enclosing scope. Pass 1
reassigns that same outer name per instance (:289) without restoring it, so
before the fix the closure unregisters exactly one host — the last one — and
any earlier host keeps its pychonet _state and callback keys forever
(ECHONETAPIClient.unregister_host, echonetapiclient.py:708, is the only
cleanup path).

Harness notes (honest seams):
- A real ConfigEntry (homeassistant.config_entries) is used — async_on_unload,
  add_update_listener and pref_disable_new_entities are the real thing.
- hass.config_entries is replaced by a stub: the real ConfigEntries requires a
  full HA bootstrap (EntityRegistryDisabledHandler etc.), and async_setup_entry
  only uses the manager for the data write-back and platform forwarding —
  neither is what F1 is about.
- enumerate_instances is stubbed (per the proposal) so the test controls which
  hosts an entry ends up with; everything after discovery — Pass 1, the
  connector startup, the Wire-served polls and the unload closure — is real.
"""

from types import MappingProxyType

import pytest
import pytest_asyncio
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryNotReady
from pychonet import ECHONETAPIClient

import custom_components.echonetlite as einit
from custom_components.echonetlite.config_flow import ErrorConnect
from custom_components.echonetlite.const import DOMAIN

HOST_A = "10.44.0.11"
HOST_B = "10.44.0.12"


def _instance(host, number=1):
    return {
        "host": host,
        "name": None,
        "eojgc": 1,
        "eojcc": 0x35,
        "eojci": number,
        "ntfmap": [0x80, 0xF3],
        "getmap": [0x80, 0xA0, 0x8C, 0xF1, 0xF2, 0xF3],
        "setmap": [0x80, 0xA0, 0xF3],
        "uid": f"synthetic-node-{host[-2:]}",
        "uidi": f"synthetic-object-{number}",
        "manufacturer": "Sharp",
        "host_product_code": "HW-A04",
    }


def _make_entry(data, pref_disable_new_entities=False):
    return ConfigEntry(
        data=data,
        discovery_keys={},
        domain=DOMAIN,
        entry_id="f1-test",
        minor_version=1,
        options={},
        pref_disable_new_entities=pref_disable_new_entities,
        source="user",
        subentries_data=(),
        title="F1 probe",
        unique_id=None,
        version=1,
    )


class _StubConfigEntries:
    """The only two manager calls async_setup_entry makes: the data
    write-back (:268) and platform forwarding (:444)."""

    def __init__(self):
        self.forwarded = []

    def async_update_entry(self, entry, **kwargs):
        if "data" in kwargs:
            object.__setattr__(entry, "data", MappingProxyType(kwargs["data"]))
        return True

    async def async_forward_entry_setups(self, entry, platforms):
        self.forwarded.append(platforms)


@pytest_asyncio.fixture
async def setup_env(fake_hass, wire):
    """Wire-backed api published as the DOMAIN api (so setup reuses it and
    never binds a real UDP socket) plus the stub entry manager."""
    api = ECHONETAPIClient(wire)
    api._logger = lambda *args: None
    api._message_timeout = 3
    fake_hass.data.setdefault(DOMAIN, {})["api"] = api
    stub = _StubConfigEntries()
    fake_hass.config_entries = stub
    return api


def _host_keys(callbacks, host):
    return [key for key in callbacks if key.startswith(host)]


@pytest.mark.asyncio
async def test_unload_unregisters_every_host(fake_hass, wire, setup_env, monkeypatch):
    """Two hosts, default prefs: discovery returns instances on two hosts;
    after the entry's async_on_unload callbacks run, BOTH hosts must be gone
    from the api. Before the fix only the last host is unregistered."""
    inst_a = _instance(HOST_A)
    inst_b = _instance(HOST_B, number=2)

    async def _stub_enumerate(hass, host):
        return [inst_a, inst_b]

    monkeypatch.setattr(einit, "enumerate_instances", _stub_enumerate)

    entry = _make_entry({"host": HOST_A, "instances": [inst_a]})
    assert await einit.async_setup_entry(fake_hass, entry) is True

    # During setup both hosts are live on the api.
    assert HOST_A in setup_env._state
    assert HOST_B in setup_env._state
    assert _host_keys(setup_env._update_callbacks, HOST_A)
    assert _host_keys(setup_env._update_callbacks, HOST_B)

    # HA runs the async_on_unload callbacks registered at __init__.py:196.
    for callback in entry._on_unload:
        callback()

    assert HOST_A not in setup_env._state  # red before the fix: only B goes
    assert HOST_B not in setup_env._state
    assert not _host_keys(setup_env._update_callbacks, HOST_A)
    assert not _host_keys(setup_env._update_callbacks, HOST_B)


@pytest.mark.asyncio
async def test_pref_disable_new_entities_still_unregisters_every_host(
    fake_hass, wire, setup_env, monkeypatch
):
    """pref_disable_new_entities=True: the pref guard (:220) skips discovery
    and the host write-back, but Pass 1 (:284-289) runs outside that guard and
    still reassigns the outer host. Unload must still clean up every host."""
    calls = []

    async def _stub_enumerate(hass, host):
        calls.append(host)
        return []

    monkeypatch.setattr(einit, "enumerate_instances", _stub_enumerate)

    entry = _make_entry(
        {"host": HOST_A, "instances": [_instance(HOST_A), _instance(HOST_B, 2)]},
        pref_disable_new_entities=True,
    )
    assert await einit.async_setup_entry(fake_hass, entry) is True

    assert calls == []  # discovery was skipped by the pref guard
    assert HOST_A in setup_env._state  # Pass 1 ran anyway, from stored data
    assert HOST_B in setup_env._state

    for callback in entry._on_unload:
        callback()

    assert HOST_A not in setup_env._state  # red before the fix
    assert HOST_B not in setup_env._state


@pytest.mark.asyncio
async def test_failed_discovery_still_unregisters_host(
    fake_hass, wire, setup_env, monkeypatch
):
    """A discovery failure must not leak the host. master's closure read the
    assigned `host`, so even a setup that failed in discovery unregistered it;
    hosts_touched must see the host BEFORE enumerate_instances can raise
    (PR #288 review finding, Claude 2026-12-16)."""

    async def _stub_enumerate(hass, host):
        raise ErrorConnect("cannot_connect")

    monkeypatch.setattr(einit, "enumerate_instances", _stub_enumerate)
    # Partial state, as a failed enumerate would leave behind.
    setup_env._state[HOST_A] = {"available": True, "instances": {}}

    entry = _make_entry({"host": HOST_A, "instances": [_instance(HOST_A)]})
    with pytest.raises(ConfigEntryNotReady):
        await einit.async_setup_entry(fake_hass, entry)

    for callback in entry._on_unload:
        callback()

    assert HOST_A not in setup_env._state  # red without the one-line fix
