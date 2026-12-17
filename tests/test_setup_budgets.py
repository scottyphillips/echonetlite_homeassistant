"""Proposal 014 D1: setup budget and two-pass setup test suite.

Covers ``async_setup_entry``'s budget wiring (``custom_components/echonetlite/
__init__.py``, baseline master ``0d0f718``): the helper pins (T0), the
discovery budget/error paths (T1-T3), the per-instance budget/retry paths
(T4-T6), Pass 2's no-network-I/O contract (T7) and the first-entry shared
API server construction (T8).

Harness (proposal 014 §3, D1):

- The real ``async_setup_entry`` is driven exactly as ``test_unload_closure.py``
  (004 F1) does: a Wire-backed ``ECHONETAPIClient`` published as
  ``hass.data[DOMAIN]["api"]`` (the reuse branch at ``__init__.py:205-208`` —
  no UDP socket is ever bound), a stub config-entries manager for the two
  manager calls, a real ``ConfigEntry``, and ``enumerate_instances``
  monkeypatched on the integration namespace. T8 replaces the first-entry
  branch's ``UDPServer`` with a Wire-backed fake instead.
- Budget exhaustion is forced through module constants
  (``DISCOVERY_MIN_BUDGET`` etc.), never a fake clock — 003's header
  (``test_connector_polling.py:27-34``) records the deliberate rejection of
  ``time.monotonic`` patching; every comparison reads the module globals at
  call time. T3 shrinks ``DISCOVERY_MAX_BUDGET`` and lets the real
  ``asyncio.timeout`` inside ``_run_with_timeout`` fire.
- ``connectors._host_semaphores`` is module-global and keyed by host (the
  real ``startup()`` runs ``_discover_sharp_model`` against the Wire);
  snapshot/restore per test — 003 precedent.
"""

import asyncio
import time
from types import MappingProxyType

import pytest
import pytest_asyncio
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryNotReady
from pychonet import ECHONETAPIClient

import custom_components.echonetlite as einit
from custom_components.echonetlite import connectors
from custom_components.echonetlite.config_flow import ErrorConnect
from custom_components.echonetlite.connectors import (
    ECHONETConnector,
    DeviceTimeoutError,
)
from custom_components.echonetlite.const import DOMAIN

HOST = "10.44.0.11"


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
    """Real ConfigEntry — async_on_unload/add_update_listener/pref flags are
    the real thing (004 F1 pattern)."""
    return ConfigEntry(
        data=data,
        discovery_keys={},
        domain=DOMAIN,
        entry_id="d1-budgets",
        minor_version=1,
        options={},
        pref_disable_new_entities=pref_disable_new_entities,
        source="user",
        subentries_data=(),
        title="D1 budgets probe",
        unique_id=None,
        version=1,
    )


class _StubConfigEntries:
    """The only two manager calls async_setup_entry makes: the data
    write-back and platform forwarding (004 F1 pattern)."""

    def __init__(self):
        self.forwarded = []

    def async_update_entry(self, entry, **kwargs):
        if "data" in kwargs:
            object.__setattr__(entry, "data", MappingProxyType(kwargs["data"]))
        return True

    async def async_forward_entry_setups(self, entry, platforms):
        self.forwarded.append(platforms)


@pytest.fixture(autouse=True)
def _isolate_host_semaphores():
    """003 precedent: ``connectors._host_semaphores`` survives across tests;
    snapshot and restore so a real ``startup()`` run cannot leak one."""
    saved = connectors._host_semaphores.copy()
    yield
    connectors._host_semaphores.clear()
    connectors._host_semaphores.update(saved)


@pytest_asyncio.fixture
async def setup_env(fake_hass, wire):
    """Wire-backed api published as the DOMAIN api (so setup reuses it and
    never binds a real UDP socket) plus the stub entry manager."""
    api = ECHONETAPIClient(wire)
    api._logger = lambda *args: None
    api._message_timeout = 3
    fake_hass.data.setdefault(DOMAIN, {})["api"] = api
    fake_hass.config_entries = _StubConfigEntries()
    return api


def _stub_enumerate(monkeypatch, result=None, error=None, delay=0.0):
    """Replace ``einit.enumerate_instances``; returns the host call list."""
    calls = []

    async def _stub(hass, host, newhost=False, init_server=None):
        calls.append(host)
        if delay:
            await asyncio.sleep(delay)
        if error is not None:
            raise error
        return result if result is not None else []

    monkeypatch.setattr(einit, "enumerate_instances", _stub)
    return calls


def _stub_fetch(monkeypatch, error=None):
    """Class-level ``async_setup_data_fetch`` stub; returns the call list."""
    calls = []

    async def _stub(self):
        calls.append(self)
        if error is not None:
            raise error
        return {}

    monkeypatch.setattr(ECHONETConnector, "async_setup_data_fetch", _stub)
    return calls


@pytest.mark.asyncio
async def test_t0a_remaining_setup_budget(fake_hass, monkeypatch):
    """014 T0: the helper computes SETUP_BUDGET minus elapsed time. The
    module global is read at call time, so the monkeypatch is faithful."""
    monkeypatch.setattr(einit, "SETUP_BUDGET", 10.0)
    now = time.monotonic()
    assert einit._remaining_setup_budget(now) == pytest.approx(10.0, abs=1.0)
    assert einit._remaining_setup_budget(now - 25.0) == pytest.approx(-15.0, abs=1.0)


@pytest.mark.asyncio
async def test_t0b_run_with_timeout(fake_hass):
    """014 T0: the wrapper passes a fast coroutine through and bounds a slow
    one with the real asyncio.timeout."""

    async def _quick():
        return 42

    assert await einit._run_with_timeout(_quick(), 5.0) == 42

    async def _slow():
        await asyncio.sleep(5.0)

    with pytest.raises(TimeoutError):
        await einit._run_with_timeout(_slow(), 0.05)


@pytest.mark.asyncio
async def test_t1_discovery_budget_exhaustion(fake_hass, wire, setup_env, monkeypatch):
    """014 T1: remaining (~90 s) < DISCOVERY_MIN_BUDGET raises
    ConfigEntryNotReady naming the host (:242-246) *before* discovery runs —
    the stubbed enumerate_instances must never be called."""
    monkeypatch.setattr(einit, "DISCOVERY_MIN_BUDGET", 10_000.0)
    calls = _stub_enumerate(monkeypatch)
    entry = _make_entry({"host": HOST, "instances": [_instance(HOST)]})

    with pytest.raises(ConfigEntryNotReady) as excinfo:
        await einit.async_setup_entry(fake_hass, entry)

    message = str(excinfo.value)
    assert "Not enough setup time left for ECHONET Lite discovery" in message
    assert HOST in message
    assert calls == []


@pytest.mark.asyncio
async def test_t2_errorconnect_from_discovery_is_not_ready(
    fake_hass, wire, setup_env, monkeypatch
):
    """014 T2: ErrorConnect from enumerate_instances becomes
    ConfigEntryNotReady 'Connection error while connecting to {host}: {ex}'
    (:255-258), chained to the original."""
    _stub_enumerate(monkeypatch, error=ErrorConnect("cannot_connect"))
    entry = _make_entry({"host": HOST, "instances": [_instance(HOST)]})

    with pytest.raises(ConfigEntryNotReady) as excinfo:
        await einit.async_setup_entry(fake_hass, entry)

    assert f"Connection error while connecting to {HOST}: cannot_connect" in str(
        excinfo.value
    )
    assert isinstance(excinfo.value.__cause__, ErrorConnect)


@pytest.mark.asyncio
async def test_t3_discovery_timeout_through_real_wrapper(
    fake_hass, wire, setup_env, monkeypatch
):
    """014 T3: a discovery slower than DISCOVERY_MAX_BUDGET is cut off by
    the real asyncio.timeout inside _run_with_timeout (:78-81) and surfaces
    as ConfigEntryNotReady 'ECHONET Lite discovery timed out' (:259-262)."""
    monkeypatch.setattr(einit, "DISCOVERY_MAX_BUDGET", 0.2)
    _stub_enumerate(monkeypatch, delay=2.0)
    entry = _make_entry({"host": HOST, "instances": [_instance(HOST)]})

    with pytest.raises(ConfigEntryNotReady) as excinfo:
        await einit.async_setup_entry(fake_hass, entry)

    assert f"ECHONET Lite discovery timed out for {HOST}" in str(excinfo.value)
    assert isinstance(excinfo.value.__cause__, TimeoutError)


@pytest.mark.asyncio
async def test_t4_instance_budget_exhaustion(fake_hass, wire, setup_env, monkeypatch):
    """014 T4: pref_disable_new_entities skips discovery (:227); Pass 1's
    first retry check (:335-339) then raises 'Not enough setup time left to
    initialize ... instances' — and no fetch is attempted."""
    monkeypatch.setattr(einit, "INSTANCE_MIN_BUDGET", 10_000.0)
    fetch_calls = _stub_fetch(monkeypatch)
    entry = _make_entry(
        {"host": HOST, "instances": [_instance(HOST)]},
        pref_disable_new_entities=True,
    )

    with pytest.raises(ConfigEntryNotReady) as excinfo:
        await einit.async_setup_entry(fake_hass, entry)

    message = str(excinfo.value)
    assert "Not enough setup time left to initialize ECHONET Lite instances" in message
    assert HOST in message
    assert fetch_calls == []


@pytest.mark.asyncio
async def test_t5_fetch_retries_exhaust_at_three(
    fake_hass, wire, setup_env, monkeypatch
):
    """014 T5: a persistently timing-out instance is retried 3 times
    (:334, :384) then raises ConfigEntryNotReady 'Initial update timed out
    for {host}' (:385-387). INSTANCE_RETRY_DELAY is zeroed for speed."""
    monkeypatch.setattr(einit, "INSTANCE_RETRY_DELAY", 0.0)
    fetch_calls = _stub_fetch(monkeypatch, error=DeviceTimeoutError("silent device"))
    entry = _make_entry(
        {"host": HOST, "instances": [_instance(HOST)]},
        pref_disable_new_entities=True,
    )

    with pytest.raises(ConfigEntryNotReady) as excinfo:
        await einit.async_setup_entry(fake_hass, entry)

    assert f"Initial update timed out for {HOST}" in str(excinfo.value)
    assert len(fetch_calls) == 3


@pytest.mark.asyncio
async def test_t6_keyerror_is_the_ip_change_message(
    fake_hass, wire, setup_env, monkeypatch
):
    """014 T6: a KeyError during Pass 1 is the IP-change path
    (:393-396): ConfigEntryNotReady 'IP address change was detected during
    setup of {host}'."""
    _stub_fetch(monkeypatch, error=KeyError("host vanished"))
    entry = _make_entry(
        {"host": HOST, "instances": [_instance(HOST)]},
        pref_disable_new_entities=True,
    )

    with pytest.raises(ConfigEntryNotReady) as excinfo:
        await einit.async_setup_entry(fake_hass, entry)

    assert f"IP address change was detected during setup of {HOST}" in str(
        excinfo.value
    )


@pytest.mark.asyncio
async def test_t7_pass2_makes_no_network_io(fake_hass, wire, setup_env, monkeypatch):
    """014 T7 (PR #304 review round): Pass 2 (:414-439) registers
    schedulers via async_set_updated_data() without touching the network.
    Two instances, and the discovered copies differ from the stored ones
    (``host_product_code="HW-NEW"``) so both structural mutations are
    caught — the reviewer's round showed a single-instance, unchanged-echo
    setup can't see them:

    - dropping ``data=`` from the ``async_update_entry`` write-back
      (:278-280) goes red on the entry-data assertion;
    - folding ``async_set_updated_data`` into Pass 1 goes red on the
      frame-count assertion (a Pass-1 call sees a partial count);
    - Pass 2 sends no frames — every spy-time frame count equals the
      count after setup completes."""
    stored = [_instance(HOST, 1), _instance(HOST, 2)]
    found = [dict(i, host_product_code="HW-NEW") for i in stored]
    _stub_enumerate(monkeypatch, result=found)
    entry = _make_entry({"host": HOST, "instances": stored})

    original = ECHONETConnector.async_set_updated_data
    spy = []

    def _spy(self, data):
        # async_set_updated_data is HA's synchronous @callback
        # (update_coordinator.py:685-686) — Pass 2 calls it un-awaited
        # (__init__.py:429), so the spy must be sync as well.
        spy.append((self, data, len(wire.frames)))
        return original(self, data)

    monkeypatch.setattr(ECHONETConnector, "async_set_updated_data", _spy)

    assert await einit.async_setup_entry(fake_hass, entry) is True

    assert list(entry.data["instances"]) == found  # discovery written back
    assert len(spy) == 2
    # every Pass 1 frame precedes the first Pass 2 call
    assert {frames for _, _, frames in spy} == {len(wire.frames)}
    assert len(wire.frames) > 0
    assert all(data is connector.data for connector, data, _ in spy)
    entries = fake_hass.data[DOMAIN][entry.entry_id]
    assert [e["instance"] for e in entries] == found
    assert [e["echonetlite"] for e in entries] == [c for c, _, _ in spy]
    assert fake_hass.config_entries.forwarded == [einit.PLATFORMS]


@pytest.mark.asyncio
async def test_t8_first_entry_builds_shared_api_server(fake_hass, wire, monkeypatch):
    """014 T8: with no api in hass.data, the first entry builds the shared
    UDP server + API client and registers it (:209-225) — the
    never-close-the-shared-server contract documented at config_flow.py:83-96.
    Honest seam: einit.UDPServer is replaced by a fake whose instances
    delegate subscribe/send to the fixture Wire, so the real
    ECHONETAPIClient wrapping it serves Pass 1 without a port-3610 bind."""
    created = []

    class _FakeUDPServer:
        def __init__(self):
            self.run_args = None
            created.append(self)

        def run(self, host, port, loop):
            self.run_args = (host, port, loop)

        def subscribe(self, callback):
            wire.subscribe(callback)

        def send(self, frame, addr):
            wire.send(frame, addr)

        def register_multicast_from_host(self, host):
            pass  # mirror of the Wire's no-op (helpers.py:121-124)

    monkeypatch.setattr(einit, "UDPServer", _FakeUDPServer)
    fake_hass.config_entries = _StubConfigEntries()

    inst = _instance(HOST)
    entry = _make_entry(
        {"host": HOST, "instances": [inst]},
        pref_disable_new_entities=True,
    )
    assert await einit.async_setup_entry(fake_hass, entry) is True

    assert len(created) == 1
    assert created[0].run_args == ("0.0.0.0", 3610, fake_hass.loop)
    api = fake_hass.data[DOMAIN]["api"]
    assert isinstance(api, ECHONETAPIClient)
    assert api._server is created[0]
    assert HOST in api._state  # register_instance ran in Pass 1
