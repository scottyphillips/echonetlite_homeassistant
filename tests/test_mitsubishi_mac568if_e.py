"""Offline regression against verbatim bytes from a real Mitsubishi Electric
MAC-568IF-E home air conditioner (ECHONET Lite class 0x01/0x30).

Captured 2026-12-16 from the unit on its owner's LAN. Anonymization: only
datagram payloads were recorded (no IP/UDP headers, so the host never
appears), and EPC 0x83 — the unit's unique identifier — was dropped
entirely. Frames for EPCs the tests below do not assert on (0x81, 0x82,
0x86, 0x88, 0x89, the property maps, and 0x8A, whose wire EDT is an opaque
vendor code rather than property data) are likewise not included.

Kept raw so a decoder regression fails against real bytes rather than
against a hand-written fixture: the same pattern as FXS120V_READBACK in
test_sharp_fps42y.py. Each frame's TID bytes echo the capture session's
transaction counter — verbatim, but not semantically meaningful.

Unit state at capture: OFF, Cool mode, 21 °C setpoint, 23 °C room, 37 °C
outdoor, fan level 2, power-saving Normal. Value ranges follow the spec
table in pychonet's HomeAirConditioner.py header; the local decoders below
mirror tests/test_live_hvac.py so the offline fixture and the opt-in live
test agree on semantics.
"""

import pytest
from pychonet.lib.const import GETRES
from pychonet.lib.functions import decodeEchonetMsg

# Verbatim GETRES datagrams from the physical unit, keyed by EPC.
MAC568IF_E_READBACK = {
    0x80: bytes.fromhex("1081000401300105ff017201800131"),  # operation status
    0x8F: bytes.fromhex("1081001301300105ff0172018f0142"),  # power-saving op.
    0xA0: bytes.fromhex("1081000501300105ff017201a00132"),  # air flow rate
    0xB0: bytes.fromhex("1081000601300105ff017201b00142"),  # operation mode
    0xB3: bytes.fromhex("1081000a01300105ff017201b30115"),  # set temperature
    0xBB: bytes.fromhex("1081000f01300105ff017201bb0117"),  # room temperature
    0xBE: bytes.fromhex("1081001201300105ff017201be0125"),  # outdoor temperature
}

_MODES = {0x41: "auto", 0x42: "cool", 0x43: "heat", 0x44: "dry"}


def _edt(epc: int) -> bytes:
    """EDT of a stored frame, extracted through pychonet's frame decoder."""
    msg = decodeEchonetMsg(MAC568IF_E_READBACK[epc])
    assert msg["ESV"] == GETRES
    assert msg["OPC"][0]["EPC"] == epc
    return msg["OPC"][0]["EDT"]


def _signed(byte: int) -> int:
    return byte - 256 if byte > 127 else byte


@pytest.mark.parametrize("epc", sorted(MAC568IF_E_READBACK), ids=lambda e: hex(e))
def test_every_frame_parses_as_getres_for_its_epc(epc):
    """The stored datagram is a well-formed GET response for its EPC."""
    msg = decodeEchonetMsg(MAC568IF_E_READBACK[epc])
    assert msg["ESV"] == GETRES
    assert msg["OPC"][0]["EPC"] == epc


def test_real_mac568if_e_readback_decodes_every_field():
    """Regression against verbatim bytes from the physical MAC-568IF-E."""
    assert _edt(0x80)[0] == 0x31  # OFF (ON=0x30, OFF=0x31)
    assert _edt(0x8F)[0] == 0x42  # Normal (Saving=0x41, Normal=0x42)
    assert _edt(0xA0)[0] == 0x32  # fan level 2 (Auto=0x41, Level=0x31-0x38)
    assert _MODES[_edt(0xB0)[0]] == "cool"  # Auto/Cool/Heat/Dry=0x41-0x44
    assert _edt(0xB3)[0] == 0x15  # 21 °C setpoint (0x00-0x32)
    assert _signed(_edt(0xBB)[0]) == 23  # 23 °C room
    assert _signed(_edt(0xBE)[0]) == 37  # 37 °C outdoor
