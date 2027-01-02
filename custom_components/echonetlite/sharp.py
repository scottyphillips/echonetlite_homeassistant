"""Sharp proprietary fields and commands, verified against device readback."""

# Air-cleaner models whose F1/F2/F3 payloads have been verified byte for byte
# against the physical device. Adding a model here is only correct once its
# readback has been confirmed; the layout is not assumed from the model name.
SHARP_AIR_CLEANER_MODELS = frozenset({"FPS42Y", "FXS120V", "KILS50", "KISX75"})

SHARP_MODES = {
    "auto": 0x20,
    "low": 0x14,
    "medium": 0x15,
    "high": 0x16,
    "sleep": 0x11,
    "pollen": 0x13,
    "anti_dust": 0x40,
}
# Modes a model adds to the shared seven, each confirmed by SET and readback
# on that model's panel. KI-LS50: 0x10 is fan "自動" (おまかせ is 0x20),
# 0x50 is パワフルショット. KI-SX75: 0x10 is fan "自動" (おまかせ is 0x20),
# 0x30 is 飛沫粒子.
SHARP_MODEL_MODES = {
    "KILS50": {"fan_auto": 0x10, "powerful_shot": 0x50},
    "KISX75": {"fan_auto": 0x10, "droplet": 0x30},
}
SHARP_MODE_CODES = SHARP_MODES | {
    name: code for modes in SHARP_MODEL_MODES.values() for name, code in modes.items()
}
SHARP_FIELDS = {
    "temperature": (0xF1, "Temperature", "mdi:thermometer"),
    "humidity": (0xF1, "Humidity", "mdi:water-percent"),
    "pm25": (0xF1, "PM2.5", "mdi:air-filter"),
    "plasmacluster": (0xF2, "Plasmacluster", "mdi:creation"),
    "led": (0xF3, "LED", "mdi:led-on"),
    "child-lock": (0xF3, "Child lock", "mdi:lock"),
    "humidify": (0xF3, "Humidify", "mdi:air-humidifier"),
    "water-tank-empty": (0xF2, "Water tank empty", "mdi:water-off"),
}
_COMMON_FIELDS = frozenset(
    {"temperature", "humidity", "pm25", "plasmacluster", "child-lock"}
)
# The KI-LS50 acknowledges the LED write but never applies it, so it gets no
# LED switch; it adds the humidifier fields the other models do not have.
SHARP_MODEL_FIELDS = {
    "FPS42Y": _COMMON_FIELDS | {"led"},
    "FXS120V": _COMMON_FIELDS | {"led"},
    "KILS50": _COMMON_FIELDS | {"humidify", "water-tank-empty"},
    "KISX75": _COMMON_FIELDS,
}
# F2[24] humidifier states observed on the KI-LS50; anything else is unknown.
_WATER_TANK_EMPTY = {0x00: False, 0x01: False, 0x80: False, 0x81: False, 0x82: True}


def sharp_modes(model):
    """Preset modes verified on this model, in display order."""
    return SHARP_MODES | SHARP_MODEL_MODES.get(model, {})


def sharp_fields(model):
    """Fields verified on this model; an unknown model gets none."""
    return SHARP_MODEL_FIELDS.get(model, frozenset())


def sharp_field(key):
    """Resolve a proven field definition; an unknown key is never guessed."""
    field = SHARP_FIELDS.get(key)
    if field is None:
        raise ValueError(f"Unknown Sharp field: {key}")
    return field


def sharp_raw(value):
    """Keep proprietary bytes for shared polling; reject unexpected types."""
    return value if isinstance(value, bytes) else None


def sharp_is_state(raw):
    """Whether an F3 value is device state rather than an echoed SET command."""
    return raw is None or not isinstance(raw, bytes) or raw[:4] == bytes(4)


def sharp_value(data, key):
    """Decode a proven field; malformed, unsupported and sentinel data are None."""
    epc = 0xF3 if key == "mode" else sharp_field(key)[0]
    raw = data.get(epc)
    # This model has 40-byte F1/F2 and 27-byte F3. Never accept a short
    # response or a SET command (nonzero F3 mask) as reported state.
    if not isinstance(raw, bytes) or len(raw) != (27 if epc == 0xF3 else 40):
        return None
    if epc == 0xF3 and raw[:4] != bytes(4):
        return None
    if key == "mode":
        return next(
            (name for name, code in SHARP_MODE_CODES.items() if code == raw[4]), None
        )
    if key == "temperature":
        value = int.from_bytes(raw[3:4], "big", signed=True)
        # Official app clips <=-1 and >=51 rather than showing exact data.
        return value if 0 <= value <= 50 else None
    if key == "humidity":
        # App floor/ceiling readings are not precise measured humidity.
        return raw[4] if 6 < raw[4] < 99 else None
    if key == "pm25":
        word = int.from_bytes(raw[27:29], "big")
        value = word & 0x03FF
        # Zero is the app's floor reading (below detection), not a sentinel;
        # only the invalid flag and out-of-range values mean "unknown".
        return value if not word & 0x8000 and value < 500 else None
    if key == "water-tank-empty":
        return _WATER_TANK_EMPTY.get(raw[24])
    offset, on = {
        "plasmacluster": (25, 0xFF),
        "led": (26, 0xF0),
        "child-lock": (18, 0xFF),
        "humidify": (15, 0xFF),
    }[key]
    value = raw[offset]
    if key == "led":
        # FX-S120V has three LED states: 0x00 off, 0x10 dim, 0xF0 bright.
        # FP-S42Y only ever emits 0x00 or 0xF0, so "lit" is unchanged for it,
        # while a dim FX-S120V no longer decodes to unknown.
        return value != 0
    return {0: False, on: True}.get(value)


def sharp_command(key, value):
    """Build a fresh narrow command, never replay a GET or unknown field."""
    payload = bytearray(27)
    if key == "mode" and value in SHARP_MODE_CODES:
        payload[:4] = bytes.fromhex("01010000")
        payload[4] = SHARP_MODE_CODES[value]
    elif key in ("led", "child-lock", "humidify") and type(value) is bool:
        mask, offset, on = {
            "led": ("00004000", 26, 0xF0),
            "child-lock": ("00400000", 18, 0xFF),
            "humidify": ("00080000", 15, 0xFF),
        }[key]
        payload[:4] = bytes.fromhex(mask)
        payload[offset] = on if value else 0
    else:
        raise ValueError("Unverified Sharp command")
    return bytes(payload)
