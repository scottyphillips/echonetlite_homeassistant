"""Device-agnostic loopback Wire for the offline test suite (proposal 001).

Extracted from test_sharp_fps42y.py: packets are looped through pychonet's
real encoder/decoder (decodeEchonetMsg) and the Wire synthesises device
responses without opening a socket. Device-specific behaviour (which EPCs
exist, what a GET returns, which write masks a SET uses) lives in a
DeviceProfile; SHARP_AIR_CLEANER reproduces the original hard-coded
behaviour byte-for-byte, so a second device family can be looped back
without touching the Wire itself.
"""

import asyncio

from pychonet.lib.const import GETRES, GET_SNA, SETC, SETRES, SETC_SND
from pychonet.lib.functions import decodeEchonetMsg


class DeviceProfile:
    """One device family's wire personality.

    Subclasses define the mutable per-device state (``init_device``), the
    GET responses per EPC (``get_values``) and how a SET payload updates
    that state (``apply_set``). The Wire itself stays device-agnostic.
    """

    default_model = "FPS42Y"

    def init_device(self, wire):
        """Initialise the mutable state attributes on a fresh Wire."""
        raise NotImplementedError

    def get_values(self, wire):
        """Map of EPC -> response payload bytes for a GET."""
        raise NotImplementedError

    def apply_set(self, wire, payload):
        """Apply one SET command's EDT payload to the Wire state."""
        raise NotImplementedError


class SharpAirCleaner(DeviceProfile):
    """FPS42Y / FX-S120V / KI-LS50 air cleaner — the original Wire behaviour
    plus the KI-LS50 humidifier bytes (F2[19], F2[24], F3[15])."""

    def init_device(self, wire):
        wire.mode = 0x20
        wire.led = 0xF0
        wire.lock = 0
        wire.humidify = 0xFF

    def get_values(self, wire):
        f1, f2, f3 = bytearray(40), bytearray(40), bytearray(27)
        f1[3], f1[4], f1[28] = 30, 43, 18
        f2[19], f2[24], f2[25] = 0xFF, 0x81 if wire.humidify else 0x00, 0xFF
        f3[4], f3[15], f3[18], f3[26] = wire.mode, wire.humidify, wire.lock, wire.led
        return {
            0x8C: wire.model,
            0x80: b"\x30",
            0xA0: bytes([{0x14: 0x31, 0x15: 0x35, 0x16: 0x37}.get(wire.mode, 0x41)]),
            0xF1: bytes(f1),
            0xF2: bytes(f2),
            0xF3: bytes(f3),
        }

    def apply_set(self, wire, payload):
        assert len(payload) == 27
        if payload[:4] == bytes.fromhex("01010000"):
            wire.mode = payload[4]
        elif payload[:4] == bytes.fromhex("00004000"):
            wire.led = payload[26]
        elif payload[:4] == bytes.fromhex("00400000"):
            wire.lock = payload[18]
        elif payload[:4] == bytes.fromhex("00080000"):
            wire.humidify = payload[15]
        else:
            raise AssertionError("Unexpected write mask")


SHARP_AIR_CLEANER = SharpAirCleaner()


class RinnaiGasMeter(DeviceProfile):
    """Rinnai gas meter (0x02/0x82) — cumulative consumption on EPC 0xE0.

    Only 0xE0 is exercised (the gas tests' getmap); the meter has no
    writable EPCs in those tests, so apply_set raises to keep that
    contract honest.
    """

    default_model = "Rinnai gas meter"

    def init_device(self, wire):
        wire.liters = 0

    def get_values(self, wire):
        return {0xE0: wire.liters.to_bytes(4, "big")}

    def apply_set(self, wire, payload):
        raise AssertionError("gas meter has no writable EPCs in these tests")


RINNAI_GAS_METER = RinnaiGasMeter()


class HomeAirConditioner(DeviceProfile):
    """Synthetic Mitsubishi-style home air conditioner (0x01/0x30).

    Proposal 015 (005 D5). Mutable per-EPC state so tests can drive GET
    values and verify SET frames; value bytes follow the spec tables in
    pychonet's HomeAirConditioner.py header (Release R appendix refs):
    0x80 ON=0x30/OFF=0x31; 0xB0 Auto/Cool/Heat/Dry/Fan=0x41-0x45,
    Other=0x40; 0xA0 Auto=0x41/Level=0x31-0x38; 0xB2 Normal/High-speed/
    Silent=0x41-0x43; 0xA1/0xA3/0xA4/0xA5 per their EPC_FUNCTIONS tables.
    0xBB (room temperature) is signed; the initialisation state mirrors
    the live test's reference capture (unit on, Cool, 21 °C set, 23 °C
    room) so the derived expectations read naturally.
    """

    default_model = "MR-COIL"

    # SET target EPC -> the wire attribute it writes.
    _SET_ATTRS = {
        0x80: "status",
        0xA0: "fan",
        0xA1: "auto_direction",
        0xA3: "swing_mode",
        0xA4: "air_vert",
        0xA5: "air_horz",
        0xB0: "mode",
        0xB2: "silent",
        0xB3: "set_temp",
        0xB4: "set_humidity",
    }

    def init_device(self, wire):
        wire.status = 0x30  # 0x80 ON
        wire.mode = 0x42  # 0xB0 cool
        wire.fan = 0x41  # 0xA0 auto
        wire.auto_direction = 0x41  # 0xA1 auto
        wire.swing_mode = 0x41  # 0xA3 vert
        wire.air_vert = 0x41  # 0xA4 upper
        wire.air_horz = 0x41  # 0xA5 rc-right
        wire.silent = 0x41  # 0xB2 normal
        wire.set_temp = 0x15  # 0xB3 21 °C
        wire.set_humidity = 50  # 0xB4
        wire.room_temp = 0x17  # 0xBB 23 °C

    def get_values(self, wire):
        return {
            0x80: bytes([wire.status]),
            0x8C: wire.model,
            0xA0: bytes([wire.fan]),
            0xA1: bytes([wire.auto_direction]),
            0xA3: bytes([wire.swing_mode]),
            0xA4: bytes([wire.air_vert]),
            0xA5: bytes([wire.air_horz]),
            0xB0: bytes([wire.mode]),
            0xB2: bytes([wire.silent]),
            0xB3: bytes([wire.set_temp]),
            0xB4: bytes([wire.set_humidity]),
            0xBB: bytes([wire.room_temp]),
        }

    def apply_set(self, wire, payload):
        # Dispatch on every OPC of the frame, not just the first: pychonet's
        # setMode/on/off write 0x80 (+0xB0) in a single frame, so the
        # single-EDT argument alone cannot tell them apart (proposal 015).
        for opc in wire.last_request["OPC"]:
            attr = self._SET_ATTRS.get(opc["EPC"])
            if attr is None:
                raise AssertionError(f"Unexpected SET to EPC {opc['EPC']:#04x}")
            setattr(wire, attr, opc["EDT"][0])


HOME_AIR_CONDITIONER = HomeAirConditioner()


class Wire:
    """Device responses through the actual pychonet encoder and receiver."""

    def __init__(self, profile=SHARP_AIR_CLEANER, model=None):
        self.frames = []
        self.profile = profile
        self.model_name = model if model is not None else profile.default_model
        self.model = self.model_name.encode().ljust(12, b"\0")
        profile.init_device(self)
        self.nack = False
        self.mismatch = False
        self.get_nack = False
        self.last_request = None  # most recent decoded frame (proposal 015)
        # Proposal 001 §3.1 hooks — both default empty, so default behaviour
        # is identical to the pre-extraction Wire:
        self.nak_batches = []  # per-request whole-frame NAKs
        self.drop_batches = []  # requests that get no reply at all

    def subscribe(self, callback):
        self.callback = callback

    def register_multicast_from_host(self, host):
        """No-op mirror of UDPServer.register_multicast_from_host
        (udpserver.py:46) — enumerate_instances calls it on the server's
        ``_server`` (config_flow.py:109); the Wire has no multicast to keep."""

    @staticmethod
    def _intersects(batches, epcs):
        return any(set(batch) & set(epcs) for batch in batches)

    def send(self, frame, addr):
        self.frames.append(bytes(frame))
        request = decodeEchonetMsg(frame)
        # Proposal 015: profiles whose SETs span multiple EPCs in one frame
        # (pychonet's setMode/on/off write 0x80+0xB0 together) need the full
        # request — apply_set's single-EDT argument is only OPC[0]'s payload.
        # Existing profiles keep their signature and behaviour untouched.
        self.last_request = request
        epcs = [opc["EPC"] for opc in request["OPC"]]
        if self._intersects(self.drop_batches, epcs):
            # A silent device: pychonet's reply-wait loop times out. Tests
            # using this hook must lower message_timeout — the default
            # (MESSAGE_TIMEOUT = 200 ticks of 0.1 s) burns ~20 s per drop.
            return
        setter = request["ESV"] == SETC
        # nak_batches rejects the whole frame of any request it intersects
        # (a simplification: mixed GET_SNA replies are protocol-legal, but
        # whole-frame NAKs map 1:1 to polling batches — proposal 001 §3.1).
        # Caveat found while testing (2026-12-16): pychonet's receiver never
        # counts failures for the map EPCs (ENL_SETMAP/GETMAP/STATMAP =
        # 0x9E/0x9F/0x9D) or the identity EPCs (ENL_UID/MANUFACTURER/
        # PRODUCT_CODE = 0x83/0x8A/0x8C), so a NAK on a batch mixing those
        # with data EPCs can land under the OPC count and be treated as
        # success with cached values. A NAK is only a true batch failure
        # when every EPC in the batch is a data EPC.
        nak = (
            self.nack
            or (not setter and self.get_nack)
            or self._intersects(self.nak_batches, epcs)
        )
        if setter and not nak and not self.mismatch:
            self.profile.apply_set(self, request["OPC"][0]["EDT"])
        values = self.profile.get_values(self)
        body = bytearray()
        for opc in request["OPC"]:
            epc = opc["EPC"]
            value = (
                opc["EDT"] if setter and nak else b"" if setter or nak else values[epc]
            )
            body.extend(bytes((epc, len(value))) + value)
        esv = (
            (SETC_SND if setter else GET_SNA) if nak else (SETRES if setter else GETRES)
        )
        response = (
            frame[:4]
            + frame[7:10]
            + frame[4:7]
            + bytes((esv, len(request["OPC"])))
            + body
        )
        asyncio.create_task(self.callback(bytes(response), addr))
