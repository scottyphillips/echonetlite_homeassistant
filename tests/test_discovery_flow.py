"""Proposal 014 D2: discovery / enumerate_instances / config-flow test suite.

Covers ``custom_components/echonetlite/config_flow.py`` at baseline master
``0d0f718``: the ``enumerate_instances`` happy path and normalisation
(E1-E2), the discovery busy-wait (E3), the ``getAllPropertyMaps`` retry loop
(E4), the already-configured guard (E5), the IP-change path (E6/E6b),
``async_discover_newhost`` dedup/swallowing (E7) and the ``ConfigFlow``
steps (E8).

Harness (proposal 014 §3, D2) — extends ``test_discovery_guard.py``'s 004 F2
pattern: the real ``ECHONETAPIClient`` over the Wire with only the
``discover()`` UDP round-trip stubbed, so everything after discovery (the
encoder, the Wire map responses, the receiver's _009X map decoding) runs
through real pychonet code. The stub mirrors the host-state side effect
``echonetMessage`` performs (``echonetapiclient.py:357-358``) — the
busy-wait at ``config_flow.py:120`` reads ``server._state[host]`` on a
plain dict and would ``KeyError`` without it.

``_detected_hosts`` is a module global mutated by production code
(``pop(0)`` at ``:383``, ``.pop(...)`` at ``:425``); the autouse
snapshot/restore contains it (003's ``_host_semaphores`` precedent).

Findings (014 §6): F1 — the WTY2001 branch (``:234-251``) is unreachable
behind the 004 F2 guard (``0x91 ∉ EOJX_CLASS[1]``, pychonet 2.8.3), so it is
recorded, not tested; F2 — the IP-change rewrite semantics are pinned by E6
as shipped behaviour; F3 — the empty ``finally`` is cosmetic, not tested.
"""

import asyncio

import pytest
import pytest_asyncio
from homeassistant.config_entries import ConfigEntry
from pychonet import ECHONETAPIClient

from custom_components.echonetlite import config_flow
from custom_components.echonetlite.config_flow import (
    ConfigFlow,
    ErrorConnect,
    ErrorIpChanged,
    WORD_OF_AUTO_DISCOVERY,
    async_discover_newhost,
    enumerate_instances,
)
from custom_components.echonetlite.const import DOMAIN
from helpers import DeviceProfile

HOST = "10.99.0.77"
OLD_HOST = "10.44.0.11"
NEW_HOST = "10.44.0.12"


class DiscoveryProfile(DeviceProfile):
    """Answers the property-map GETs enumerate_instances sends (0x9D/0x9E/0x9F)
    plus the data EPCs the receiver may touch. Same map encoding as
    test_discovery_guard.py's MapProfile: _009X (pychonet/lib/epc_functions.py)
    skips the EDT's leading count byte, so payloads are
    ``bytes([count, *epc_codes])``."""

    default_model = "TESTNODE"

    def init_device(self, wire):
        pass

    def get_values(self, wire):
        return {
            0x9D: bytes([0x01, 0x80]),  # STATMAP -> [0x80]
            0x9E: bytes([0x01, 0x80]),  # SETMAP  -> [0x80]
            0x9F: bytes([0x02, 0x80, 0xA0]),  # GETMAP  -> [0x80, 0xA0]
            0x80: b"\x30",
            0xA0: b"\x41",
        }

    def apply_set(self, wire, payload):
        raise AssertionError("discovery must not issue SETs")


@pytest.fixture(autouse=True)
def _isolate_detected_hosts():
    """``config_flow._detected_hosts`` is module-global and mutated by
    production code (``pop(0)`` at :383, ``.pop(...)`` at :425); snapshot and
    restore around each test (003's _host_semaphores precedent)."""
    saved = dict(config_flow._detected_hosts)
    yield
    config_flow._detected_hosts.clear()
    config_flow._detected_hosts.update(saved)


@pytest_asyncio.fixture
async def discovery_env(fake_hass, wire, monkeypatch):
    """The real client over the Wire, published as the DOMAIN api, with the
    discover() round-trip stubbed. The stub mirrors echonetMessage's host
    state side effect (echonetapiclient.py:357-358) so the busy-wait's
    server._state[host] read cannot KeyError."""
    api = ECHONETAPIClient(wire)
    api._logger = lambda *args: None
    api._message_timeout = 3  # never stall on a dropped frame

    async def _stub_discover(host):
        api._state.setdefault(host, {"instances": {}, "available": True})
        return None

    monkeypatch.setattr(api, "discover", _stub_discover)
    fake_hass.data.setdefault(DOMAIN, {})["api"] = api
    return api


def _seed_state(
    api,
    host,
    instances=None,
    uid="synthetic-uid",
    manufacturer="TestManufacturer",
    product_code=None,
    discovered=True,
):
    """Seed the state server.discover() would have populated:
    enumerate_instances reads uid/manufacturer/product_code off state[host]
    and iterates state[host]['instances'] (:127, :179-194)."""
    state = {
        "available": True,
        "instances": instances if instances is not None else {},
    }
    if uid is not None:
        state["uid"] = uid
    if manufacturer is not None:
        state["manufacturer"] = manufacturer
    if product_code is not None:
        state["product_code"] = product_code
    if discovered:
        state["discovered"] = True
    api._state[host] = state


async def _stub_enum(monkeypatch, result=None, error=None):
    """Replace ``config_flow.enumerate_instances`` (the module-level name
    both enumerate callers resolve); returns the host call list."""
    calls = []

    async def _stub(hass, host, newhost=False, init_server=None):
        calls.append(host)
        if error is not None:
            raise error
        return result if result is not None else []

    monkeypatch.setattr(config_flow, "enumerate_instances", _stub)
    return calls


@pytest.mark.parametrize(
    "wire", [DiscoveryProfile()], indirect=True, ids=["discovery-profile"]
)
@pytest.mark.asyncio
async def test_e1_happy_path_pins_instance_dict(fake_hass, wire, discovery_env):
    """014 E1: one supported object pins the full entry-data contract
    (:253-268) — including ntfmap decoded from the Wire STATMAP reply via
    the receiver (echonetapiclient.py:165-167) and the uidi format
    f"{uid}-{eojgc}-{eojcc}-{eojci}" (:232, eojcc 0x35 renders decimal)."""
    _seed_state(discovery_env, HOST, instances={1: {0x35: {1: {}}}})

    result = await enumerate_instances(fake_hass, HOST)

    assert result == [
        {
            "host": HOST,
            "name": None,
            "eojgc": 1,
            "eojcc": 0x35,
            "eojci": 1,
            "ntfmap": [0x80],
            "getmap": [0x80, 0xA0],
            "setmap": [0x80],
            "uid": "synthetic-uid",
            "uidi": "synthetic-uid-1-53-1",
            "manufacturer": "TestManufacturer",
            "host_product_code": None,
        }
    ]


@pytest.mark.parametrize(
    "wire", [DiscoveryProfile()], indirect=True, ids=["discovery-profile"]
)
@pytest.mark.asyncio
async def test_e2_manufacturer_and_product_code_normalisation(
    fake_hass, wire, discovery_env, caplog
):
    """014 E2: an unresolvable (int) manufacturer becomes 'Unknown({id})'
    with a warning (:183-190); a padded product_code is stripped (:181-182 —
    the str.strip(x) style finding stays deferred per 005 rev 2, but the
    behaviour is pinned)."""
    _seed_state(
        discovery_env,
        HOST,
        instances={1: {0x35: {1: {}}}},
        manufacturer=123456,
        product_code="  HW-A04  ",
    )
    caplog.set_level("WARNING", logger="custom_components.echonetlite.config_flow")

    result = await enumerate_instances(fake_hass, HOST)

    assert result[0]["manufacturer"] == "Unknown(123456)"
    assert result[0]["host_product_code"] == "HW-A04"
    assert "Unable to resolve the manufacturer name" in caplog.text


@pytest.mark.parametrize(
    "wire", [DiscoveryProfile()], indirect=True, ids=["discovery-profile"]
)
@pytest.mark.asyncio
async def test_e3_discovery_busywait_exhausts(
    fake_hass, wire, discovery_env, monkeypatch
):
    """014 E3: state never marked 'discovered' → the fixed 1000 × 0.01 s
    wait (:118-122) exhausts and :123-125 raises ErrorConnect
    'cannot_connect'. asyncio.sleep is patched to an instant no-op for the
    test's duration (harness contract — no other awaits in the body)."""
    _seed_state(discovery_env, HOST, instances={1: {0x35: {1: {}}}}, discovered=False)

    async def _instant_sleep(_delay):
        return None

    monkeypatch.setattr(asyncio, "sleep", _instant_sleep)

    with pytest.raises(ErrorConnect) as excinfo:
        await enumerate_instances(fake_hass, HOST)

    assert str(excinfo.value) == "cannot_connect"


@pytest.mark.parametrize(
    "wire", [DiscoveryProfile()], indirect=True, ids=["discovery-profile"]
)
@pytest.mark.asyncio
async def test_e4_property_map_retries_strike_out(fake_hass, wire, discovery_env):
    """014 E4: getAllPropertyMaps returning False (Wire drops — genuine
    timeouts, not trap #1's NAK-on-map-EPCs) retries at most 3 times
    (:214-221) then raises ErrorConnect 'cannot_get_property_maps'. Exactly
    3 frames hit the Wire: the map GETs and nothing else (discover stubbed)."""
    _seed_state(discovery_env, HOST, instances={1: {0x35: {1: {}}}})
    wire.drop_batches = [[0x9D, 0x9E, 0x9F]]

    with pytest.raises(ErrorConnect) as excinfo:
        await enumerate_instances(fake_hass, HOST)

    assert str(excinfo.value) == "cannot_get_property_maps"
    assert len(wire.frames) == 3


@pytest.mark.parametrize(
    "wire", [DiscoveryProfile()], indirect=True, ids=["discovery-profile"]
)
@pytest.mark.asyncio
async def test_e5_already_configured_host_raises(fake_hass, wire, discovery_env):
    """014 E5: a host already configured under another entry raises
    ErrorConnect 'already_configured' from the reuse check (:71-78) before
    any I/O — no frames on the Wire."""
    fake_hass.data[DOMAIN]["existing-entry"] = [{"instance": {"host": HOST}}]

    with pytest.raises(ErrorConnect) as excinfo:
        await enumerate_instances(fake_hass, HOST)

    assert str(excinfo.value) == "already_configured"
    assert wire.frames == []


class _StubFlowEntries:
    """The manager calls the IP-change path makes: async_entries (:133),
    async_update_entry (:165-168) and async_reload (:171)."""

    def __init__(self, entries):
        self.entries = entries
        self.updated = []
        self.reloaded = []
        self.reload_error = None

    def async_entries(self, domain):
        return self.entries

    def async_update_entry(self, entry, **kwargs):
        self.updated.append((entry, kwargs))
        return True

    async def async_reload(self, entry_id):
        if self.reload_error is not None:
            raise self.reload_error
        self.reloaded.append(entry_id)


def _ip_entry():
    """A real ConfigEntry on OLD_HOST with three instances: A (uid mismatch,
    before the match), B (the uid match), C (uid mismatch, after it)."""
    return ConfigEntry(
        data={
            "host": OLD_HOST,
            "instances": [
                {
                    "host": OLD_HOST,
                    "uid": "uid-a",
                    "eojgc": 1,
                    "eojcc": 0x35,
                    "eojci": 1,
                },
                {
                    "host": OLD_HOST,
                    "uid": "synthetic-uid",
                    "eojgc": 1,
                    "eojcc": 0x35,
                    "eojci": 2,
                },
                {
                    "host": OLD_HOST,
                    "uid": "uid-c",
                    "eojgc": 1,
                    "eojcc": 0x35,
                    "eojci": 3,
                },
            ],
        },
        discovery_keys={},
        domain=DOMAIN,
        entry_id="d2-ipchange",
        minor_version=1,
        options={},
        pref_disable_new_entities=False,
        source="user",
        subentries_data=(),
        title="D2 IP change",
        unique_id=None,
        version=1,
    )


@pytest.mark.parametrize(
    "wire", [DiscoveryProfile()], indirect=True, ids=["discovery-profile"]
)
@pytest.mark.asyncio
async def test_e6_ip_change_rewrites_entry_and_reloads(fake_hass, wire, discovery_env):
    """014 E6: discovering NEW_HOST whose uid matches an existing entry's
    instance updates the entry's hosts, reloads it and raises
    ErrorIpChanged (:130-177).

    F2 (014 §6) pinned as shipped behaviour: the ``old_host or ...``
    short-circuit (:143-145) rewrites every instance *after* the first uid
    match — A keeps the old host, B (the match) and C (after it) get the
    new one — while the old host's state is popped and the fresh NEW_HOST
    state kept (:157-159)."""
    entry = _ip_entry()
    stub = _StubFlowEntries([entry])
    fake_hass.config_entries = stub
    discovery_env._state[OLD_HOST] = {"instances": {}, "available": True}
    _seed_state(discovery_env, NEW_HOST, instances={}, uid="synthetic-uid")

    with pytest.raises(ErrorIpChanged) as excinfo:
        await enumerate_instances(fake_hass, NEW_HOST, newhost=True)

    assert str(excinfo.value) == NEW_HOST
    assert len(stub.updated) == 1
    data = stub.updated[0][1]["data"]
    assert data["host"] == NEW_HOST
    hosts = [i["host"] for i in data["instances"]]
    assert hosts == [OLD_HOST, NEW_HOST, NEW_HOST]
    assert stub.reloaded == [entry.entry_id]
    assert OLD_HOST not in discovery_env._state  # popped (:159)
    assert NEW_HOST in discovery_env._state  # fresh state kept (:157-158)


@pytest.mark.parametrize(
    "wire", [DiscoveryProfile()], indirect=True, ids=["discovery-profile"]
)
@pytest.mark.asyncio
async def test_e6b_reload_failure_still_raises_ip_changed(
    fake_hass, wire, discovery_env, caplog
):
    """014 E6b: a failing reload is logged (:172-175) and the flow still
    ends in ErrorIpChanged — the entry data was already written back."""
    entry = _ip_entry()
    stub = _StubFlowEntries([entry])
    stub.reload_error = RuntimeError("reload boom")
    fake_hass.config_entries = stub
    discovery_env._state[OLD_HOST] = {"instances": {}, "available": True}
    _seed_state(discovery_env, NEW_HOST, instances={}, uid="synthetic-uid")
    caplog.set_level("ERROR", logger="custom_components.echonetlite.config_flow")

    with pytest.raises(ErrorIpChanged):
        await enumerate_instances(fake_hass, NEW_HOST, newhost=True)

    assert "Failed to reload ECHONETLite config entry after IP change" in caplog.text
    assert stub.reloaded == []
    assert len(stub.updated) == 1  # write-back happened before the reload


@pytest.mark.asyncio
async def test_e7a_newhost_records_detected_hosts(fake_hass, monkeypatch):
    """014 E7a: a successful enumerate records the host in
    _detected_hosts (:313-315)."""
    inst = {"host": HOST, "eojgc": 1, "eojcc": 0x35, "eojci": 1}
    calls = await _stub_enum(monkeypatch, result=[inst])

    await async_discover_newhost(fake_hass, HOST)

    assert calls == [HOST]
    assert config_flow._detected_hosts == {HOST: [inst]}


@pytest.mark.asyncio
async def test_e7b_second_call_for_same_host_is_deduped(fake_hass, monkeypatch):
    """014 E7b: a host already in _detected_hosts skips enumeration
    entirely (:288, :318-319)."""
    inst = {"host": HOST, "eojgc": 1, "eojcc": 0x35, "eojci": 1}
    calls = await _stub_enum(monkeypatch, result=[inst])

    await async_discover_newhost(fake_hass, HOST)
    await async_discover_newhost(fake_hass, HOST)

    assert calls == [HOST]  # the second call never reached the stub


@pytest.mark.parametrize(
    "error",
    [ErrorConnect("cannot_connect"), RuntimeError("boom")],
    ids=["errorconnect", "generic"],
)
@pytest.mark.asyncio
async def test_e7c_errors_are_swallowed(fake_hass, monkeypatch, error, caplog):
    """014 E7c/d: ErrorConnect (:297-302) and any other exception
    (:308-312) are logged and swallowed — IP-change discovery must never
    propagate into the pychonet callback — and nothing is recorded."""
    calls = await _stub_enum(monkeypatch, error=error)
    caplog.set_level("ERROR", logger="custom_components.echonetlite.config_flow")

    await async_discover_newhost(fake_hass, HOST)

    assert calls == [HOST]
    assert config_flow._detected_hosts == {}
    if isinstance(error, RuntimeError):
        assert "[IP-CHANGE] unexpected error" in caplog.text


@pytest.mark.asyncio
async def test_e7e_empty_list_is_not_recorded(fake_hass, monkeypatch):
    """014 E7e: an empty instance list leaves _detected_hosts untouched
    (:316-317)."""
    await _stub_enum(monkeypatch, result=[])

    await async_discover_newhost(fake_hass, HOST)

    assert config_flow._detected_hosts == {}


def _make_flow(fake_hass):
    """A bare ConfigFlow (hass/flow_id are manager-set class attributes —
    013's bare-instantiation precedent) with the HA-boundary calls captured
    at instance level (013's capture-stub pattern)."""
    flow = ConfigFlow()
    flow.hass = fake_hass
    captured = {}

    def _show_form(**kwargs):
        captured.update(kind="form", **kwargs)
        return {"type": "form"}

    def _create_entry(**kwargs):
        captured.update(kind="create", **kwargs)
        return {"type": "create-entry"}

    flow.async_show_form = _show_form
    flow.async_create_entry = _create_entry
    return flow, captured


def _schema_defaults(schema):
    """``{name: default}`` from a form schema — vol wraps plain defaults in
    default_factory lambdas (verified against probatio, 013's _fields note),
    so callable defaults are invoked. ``Schema.extend`` replaces duplicate
    names (dict semantics), so the extended host/title markers win."""
    out = {}
    for marker, _validator in schema.schema.items():
        default = marker.default
        if callable(default):
            default = default()
        out[str(marker.schema)] = default
    return out


@pytest.mark.asyncio
async def test_e8a_step_user_none_shows_auto_discovery_form(fake_hass):
    """014 E8a: first visit (user_input None) with nothing detected —
    step 'user' (:388-390), host/title default to WORD_OF_AUTO_DISCOVERY,
    no errors."""
    flow, captured = _make_flow(fake_hass)

    result = await flow.async_step_user(None)

    assert result == {"type": "form"}
    assert captured["kind"] == "form"
    assert captured["step_id"] == "user"
    assert captured["errors"] == {}
    assert _schema_defaults(captured["data_schema"]) == {
        "host": WORD_OF_AUTO_DISCOVERY,
        "title": WORD_OF_AUTO_DISCOVERY,
    }


@pytest.mark.asyncio
async def test_e8b_auto_word_with_no_hosts_triggers_discover_then_not_found(
    fake_hass,
):
    """014 E8b: the auto-discovery word with an empty _detected_hosts runs
    init_discover (:376-381), finds nothing and re-shows step 'user_man'
    with errors['base'] = 'not_found' and empty defaults (:392-394).
    init_discover is stubbed — the real one binds UDP port 3610."""
    flow, captured = _make_flow(fake_hass)
    discover_calls = []

    async def _stub_init_discover():
        discover_calls.append(True)

    flow.init_discover = _stub_init_discover

    await flow.async_step_user({"host": WORD_OF_AUTO_DISCOVERY})

    assert discover_calls == [True]
    assert captured["step_id"] == "user_man"
    assert captured["errors"] == {"base": "not_found"}
    assert _schema_defaults(captured["data_schema"]) == {"host": "", "title": ""}


@pytest.mark.asyncio
async def test_e8c_detected_host_prefills_form_and_skips_discover(fake_hass):
    """014 E8c: with a host already detected, init_discover is skipped
    (:379) and the form prefills host + a title built from the first
    instance's manufacturer and product code (:382-386)."""
    config_flow._detected_hosts[HOST] = [
        {
            "host": HOST,
            "manufacturer": "TestManufacturer",
            "host_product_code": "HW-A04",
        }
    ]
    flow, captured = _make_flow(fake_hass)
    discover_calls = []

    async def _stub_init_discover():
        discover_calls.append(True)

    flow.init_discover = _stub_init_discover

    await flow.async_step_user({"host": WORD_OF_AUTO_DISCOVERY})

    assert discover_calls == []
    assert captured["step_id"] == "user_man"
    assert captured["errors"] == {}
    assert _schema_defaults(captured["data_schema"]) == {
        "host": HOST,
        "title": "TestManufacturer HW-A04",
    }


@pytest.mark.asyncio
async def test_e8d_submit_creates_entry_and_pops_detected_host(fake_hass, monkeypatch):
    """014 E8d: a successful enumeration stores host/title on the flow
    (:410-411) and async_step_finish creates the entry with
    options {'other_mode': 'as_off'} (:423-430) — popping the host from
    _detected_hosts first (:424-425)."""
    inst = {
        "host": HOST,
        "eojgc": 1,
        "eojcc": 0x35,
        "eojci": 1,
        "manufacturer": "TestManufacturer",
        "host_product_code": None,
    }
    config_flow._detected_hosts[HOST] = [dict(inst)]
    await _stub_enum(monkeypatch, result=[inst])
    flow, captured = _make_flow(fake_hass)

    await flow.async_step_user({"host": HOST, "title": "Living room"})

    assert captured["kind"] == "create"
    assert captured["title"] == "Living room"
    assert captured["data"] == {"host": HOST, "instances": [inst]}
    assert captured["options"] == {"other_mode": "as_off"}
    assert config_flow._detected_hosts == {}  # popped by async_step_finish


@pytest.mark.asyncio
async def test_e8e_errorconnect_rerenders_user_step(fake_hass, monkeypatch):
    """014 E8e: ErrorConnect from enumeration becomes errors['base']
    (:407-408) and re-renders step 'user' with the *base* schema —
    defaults back to WORD_OF_AUTO_DISCOVERY (:414-416)."""
    await _stub_enum(monkeypatch, error=ErrorConnect("cannot_connect"))
    flow, captured = _make_flow(fake_hass)

    await flow.async_step_user({"host": HOST, "title": "x"})

    assert captured["step_id"] == "user"
    assert captured["errors"] == {"base": "cannot_connect"}
    assert _schema_defaults(captured["data_schema"]) == {
        "host": WORD_OF_AUTO_DISCOVERY,
        "title": WORD_OF_AUTO_DISCOVERY,
    }
