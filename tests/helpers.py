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
    """FPS42Y / FX-S120V air cleaner — the original hard-coded Wire behaviour."""

    def init_device(self, wire):
        wire.mode = 0x20
        wire.led = 0xF0
        wire.lock = 0

    def get_values(self, wire):
        f1, f2, f3 = bytearray(40), bytearray(40), bytearray(27)
        f1[3], f1[4], f1[28] = 30, 43, 18
        f2[25] = 0xFF
        f3[4], f3[18], f3[26] = wire.mode, wire.lock, wire.led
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
