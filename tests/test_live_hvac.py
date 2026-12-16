"""Opt-in live test against the origin-story device: a real Mitsubishi
Electric home air conditioner (ECHONET Lite class 0x01/0x30).

Unlike every other test in this repo, this one talks to physical hardware
over the LAN, so it is opt-in and skipped by default:

    ECHONETLIVE_HOST=<your-device-ip> pytest tests/test_live_hvac.py -v

The host address is deliberately NOT in the repo — supply it via the
ECHONETLIVE_HOST environment variable ("only for me" by construction).

Safety: GETs only. The test polls read-only properties and never sends a
SET/EJC command, so it cannot change the device's state.

Gotcha this test works around: pychonet filters requested EPCs against
the *locally cached* GETMAP before sending (echonetapiclient.py:324-348).
With an empty registered map, any non-map EPC is silently dropped from
the frame (the device then sees an empty GET and stays silent). So the
test polls 0x9F (getmap) first — always whitelisted — which repopulates
the cache and lets the data-EPC polls through.

The value ranges below are taken straight from the spec table in
pychonet/HomeAirConditioner.py's header and decoded here independently of
pychonet's decoder layer, so the test pins the wire contract itself:
0x80 ON=0x30/OFF=0x31; 0xB0 Auto/Cool/Heat/Dry=0x41-0x44; 0xA0
Auto=0x41 or Level=0x31-0x38; 0x8F Saving/Normal=0x41/0x42; 0xB3
set-temperature 0x00-0x32; 0xBB/0xBE signed room/outdoor temps.

Reference capture (2026-12-16, unit off): 0x80=0x31, 0xB0=0x42 (Cool),
0xB3=0x15 (21 °C setpoint), 0xBB=0x17 (23 °C room), 0xBE=0x24 (36 °C
outdoor), 0xA0=0x32 (fan level 2), 0x8F=0x42, 0x8A='Mitsubishi Electric'.
Point-in-time values are NOT asserted — only spec-permitted ranges — so
the test passes whatever state the unit is in when it runs. The capture's
0x83 (unique 16-hex-char device identifier) is deliberately excluded.
"""

import asyncio
import os

import pytest

from pychonet import ECHONETAPIClient, Factory
from pychonet.lib.udpserver import UDPServer

HOST = os.environ.get("ECHONETLIVE_HOST", "")
EOJGC, EOJCC, EOJCI = 0x01, 0x30, 1

pytestmark = [pytest.mark.asyncio, pytest.mark.live]


def _num(val):
    """Normalize a getMessage payload to an int (single-byte or multi-byte)."""
    if isinstance(val, (bytes, bytearray)):
        return val[0] if len(val) == 1 else int.from_bytes(val, "big")
    return int(val)


def _signed(val):
    return val - 256 if val > 127 else val


async def test_live_ac_reports_sane_state():
    """Poll the real AC's read-only EPCs and pin the spec value ranges."""
    if not HOST:
        pytest.skip("ECHONETLIVE_HOST not set — live HVAC test is opt-in")

    udp = UDPServer()
    try:
        udp.run("0.0.0.0", 3610, loop=asyncio.get_running_loop())
    except OSError:
        pytest.skip("UDP port 3610 already in use — another ECHONET client running?")
    try:
        server = ECHONETAPIClient(udp)
        server.configure(message_timeout=50, logger=lambda msg: None, debug=False)
        # EchonetInstance.__init__ requires the host pre-seeded in _state
        # (same order as the HA component: register_instance, then Factory).
        server.register_instance(
            HOST, EOJGC, EOJCC, EOJCI, [], [], [], uid="live-hvac-test"
        )
        ac = Factory(HOST, server, EOJGC, EOJCC, EOJCI)

        async def get(epc: int):
            val = await ac.getMessage(epc)
            assert val is not None, f"EPC {hex(epc)} returned no data"
            return val

        # getmap first: warms the client-side cache the OPC filter checks
        # against (see module docstring), and verifies class conformance —
        # every EPC this test polls must be in the device's own getmap.
        getmap = {int(e) for e in await get(0x9F)}
        expected = {0x80, 0x8A, 0x8F, 0xA0, 0xB0, 0xB3, 0xBB, 0xBE}
        missing = expected - getmap
        assert not missing, f"getmap lacks {sorted(hex(m) for m in missing)}"

        # 0x80 operation status: ON=0x30, OFF=0x31
        status = _num(await get(0x80))
        assert status in (0x30, 0x31), f"0x80 out of spec: {status:#x}"

        # 0xB0 operation mode: Auto=0x41, Cool=0x42, Heat=0x43, Dry=0x44
        mode = _num(await get(0xB0))
        assert mode in (0x41, 0x42, 0x43, 0x44), f"0xB0 out of spec: {mode:#x}"

        # 0xA0 fan rate: Auto=0x41 or Level 0x31-0x38
        fan = _num(await get(0xA0))
        assert fan == 0x41 or 0x31 <= fan <= 0x38, f"0xA0 out of spec: {fan:#x}"

        # 0x8F power-saving: Saving=0x41, Normal=0x42
        saving = _num(await get(0x8F))
        assert saving in (0x41, 0x42), f"0x8F out of spec: {saving:#x}"

        # 0xB3 set temperature: 0x00-0x32 (0-50 °C)
        setpoint = _num(await get(0xB3))
        assert setpoint <= 0x32, f"0xB3 out of spec: {setpoint}"

        # 0xBB room temp / 0xBE outdoor temp: signed, -127..125 °C
        room = _signed(_num(await get(0xBB)))
        outdoor = _signed(_num(await get(0xBE)))
        assert -127 <= room <= 125, f"0xBB implausible: {room} °C"
        assert -127 <= outdoor <= 125, f"0xBE implausible: {outdoor} °C"

        # 0x8A manufacturer: printable ASCII text
        # (capture returned 'Mitsubishi Electric'; kept loose so the test
        # documents the shape rather than pinning one vendor)
        mfr = await get(0x8A)
        mfr_bytes = mfr if isinstance(mfr, bytes) else str(mfr).encode()
        assert mfr_bytes and all(
            32 <= b < 127 for b in mfr_bytes
        ), f"0x8A not printable ASCII: {mfr!r}"
    finally:
        udp.close()
