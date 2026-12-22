"""Sharp KI-LS50 air cleaner properties, verified against device readback.

Same F1/F2/F3 layout as the FP-S42Y: 40, 40 and 27 bytes, and the seven
shared mode codes match. Confirmed by readback with no cloud registration."""

from pychonet.lib.epc_functions import _int

from ....sharp import sharp_raw

QUIRKS = {
    0xF1: {"EPC_FUNCTION": sharp_raw},
    0xF2: {"EPC_FUNCTION": sharp_raw},
    0xF3: {"EPC_FUNCTION": sharp_raw},
    0xA0: {
        "EPC_FUNCTION": [
            _int,
            {0x41: "auto", 0x31: "low", 0x35: "medium", 0x37: "high"},
        ],
    },
}
