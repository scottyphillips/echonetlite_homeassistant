"""Proposal 004 F2: enumeration must skip objects whose EOC pychonet cannot
encode — and explain a host where nothing is supported.

pychonet's encoder (buildEchonetMsg, pychonet/lib/functions.py:113-125)
raises ValueError for an unknown group or class *before any frame is sent*,
inside getAllPropertyMaps within enumerate_instances' retry loop. Before the
fix, one unknown object aborted enumeration for the whole host.

These tests drive the real enumerate_instances through the real
ECHONETAPIClient + Wire. Only the UDP discover() round-trip is stubbed: the
state discover would have populated ("discovered", uid, manufacturer,
instance tree) is seeded directly, mirroring test_sharp_fps42y.py's
_state bootstrap. Everything after discovery — the encoder rejection for
unknown EOCs, the Wire map responses, the receiver's _009X map decoding —
runs through real pychonet code.
"""

import pytest
import pytest_asyncio

from custom_components.echonetlite.config_flow import ErrorConnect, enumerate_instances
from custom_components.echonetlite.const import DOMAIN
from helpers import DeviceProfile
from pychonet import ECHONETAPIClient

HOST = "10.99.0.77"


class MapProfile(DeviceProfile):
    """Answers the property-map GETs enumerate_instances sends (0x9D/0x9E/0x9F).

    _009X (pychonet/lib/epc_functions.py:177-183) skips the EDT's leading
    byte, so map payloads are bytes([count, *epc_codes]). Map EPCs per
    pychonet/lib/const.py:348-350 — STATMAP 0x9D, SETMAP 0x9E, GETMAP 0x9F.
    """

    default_model = "TESTNODE"

    def init_device(self, wire):
        pass

    def get_values(self, wire):
        return {
            0x9D: bytes([0x01, 0x80]),  # STATMAP -> [0x80]
            0x9E: bytes([0x01, 0x80]),  # SETMAP  -> [0x80]
            0x9F: bytes([0x02, 0x80, 0xA0]),  # GETMAP  -> [0x80, 0xA0]
            0x80: b"\x30",
        }

    def apply_set(self, wire, payload):
        raise AssertionError("discovery must not issue SETs")


@pytest_asyncio.fixture
async def discovery_env(fake_hass, wire, monkeypatch):
    """The real client over the Wire, published as the DOMAIN api, with the
    discover() round-trip stubbed and its result pre-seeded per test."""
    api = ECHONETAPIClient(wire)
    api._logger = lambda *args: None
    api._message_timeout = 3  # never stall on a dropped frame

    async def _no_discover(host):
        return None

    monkeypatch.setattr(api, "discover", _no_discover)
    fake_hass.data.setdefault(DOMAIN, {})["api"] = api
    return api


def _seed_state(api, instances):
    """Seed the state server.discover() would have populated: enumerate_instances
    reads uid/manufacturer/product_code off state[host] and iterates
    state[host]['instances'] (config_flow.py:118-125, 177-192)."""
    api._state[HOST] = {
        "available": True,
        "discovered": True,
        "uid": "synthetic-uid",
        "manufacturer": "TestManufacturer",
        "product_code": None,
        "instances": instances,
    }


@pytest.mark.parametrize(
    "wire", [MapProfile()], indirect=True, ids=["map-profile"]
)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unknown_eoc",
    [(1, 0xFF), (0xFF, 0x35)],
    ids=["unknown-class", "unknown-group"],
)
async def test_mixed_host_returns_supported_and_warns(
    fake_hass, wire, discovery_env, monkeypatch, caplog, unknown_eoc
):
    """One supported + one unknown object at the same host: the supported one
    survives (with its Wire-served maps) and a warning names the skipped EOC.
    Before the fix the encoder ValueError escapes and nothing is returned."""
    gc, cc = unknown_eoc
    # Merge at class level: for unknown_eoc=(1, 0xFF) the unknown class
    # joins the *same* group as the supported instance (nesting gc/cc
    # literally would collide dict keys and silently drop the supported one).
    instances = {1: {0x35: {1: {}}}}
    instances.setdefault(gc, {})[cc] = {1: {}}
    _seed_state(discovery_env, instances)
    caplog.set_level("WARNING", logger="custom_components.echonetlite.config_flow")

    result = await enumerate_instances(fake_hass, HOST)

    assert [(i["eojgc"], i["eojcc"], i["eojci"]) for i in result] == [(1, 0x35, 1)]
    assert result[0]["getmap"] == [0x80, 0xA0]
    assert result[0]["setmap"] == [0x80]
    assert f"Skipping instance {gc}-{cc}-1" in caplog.text


@pytest.mark.parametrize(
    "wire", [MapProfile()], indirect=True, ids=["map-profile"]
)
@pytest.mark.asyncio
async def test_all_unsupported_host_raises_errorconnect(
    fake_hass, wire, discovery_env, caplog
):
    """A host whose instances are all unknown must not yield a silent empty
    list (which would create an entry with no devices and no explanation):
    ErrorConnect naming the skipped EOCs instead. Before the fix the
    ValueError escapes instead, so this fails."""
    # Every discovered object is unknown: group 0xFF is absent from
    # EOJX_GROUP, so its class 0x35 never gets a turn either.
    _seed_state(discovery_env, {0xFF: {0x35: {1: {}}}})

    caplog.set_level("WARNING", logger="custom_components.echonetlite.config_flow")
    with pytest.raises(ErrorConnect) as excinfo:
        await enumerate_instances(fake_hass, HOST)

    message = str(excinfo.value)
    assert "no supported" in message.lower()
    assert "255-53-1" in message  # the skipped EOC, decimal, as logged


@pytest.mark.parametrize(
    "wire", [MapProfile()], indirect=True, ids=["map-profile"]
)
@pytest.mark.asyncio
async def test_empty_host_still_returns_empty_list(fake_hass, wire, discovery_env):
    """Preservation guard for the new raise: a host that discovers nothing
    (no instances at all, nothing skipped) keeps returning an empty list —
    ErrorConnect is reserved for 'everything was skipped'."""
    _seed_state(discovery_env, {})

    assert await enumerate_instances(fake_hass, HOST) == []