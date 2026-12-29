"""Offline Sharp contracts using real HA entities and pychonet's protocol stack.

Run with pytest, pytest-asyncio, Home Assistant and the manifest's pychonet
version installed. All device IDs and addresses below are synthetic; the wire
only loops packets into pychonet's receiver and never opens a socket.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from homeassistant.exceptions import HomeAssistantError
from pychonet import ECHONETAPIClient
from pychonet.lib.const import SETC

from custom_components.echonetlite import binary_sensor, select, sensor, switch
from homeassistant.components.fan import FanEntityFeature
from custom_components.echonetlite import connectors
from custom_components.echonetlite.connectors import ECHONETConnector
from custom_components.echonetlite.fan import EchonetFan
from custom_components.echonetlite.select import EchonetSelect
from custom_components.echonetlite.sharp import (
    _COMMON_FIELDS,
    SHARP_AIR_CLEANER_MODELS,
    SHARP_FIELDS,
    SHARP_MODES,
    sharp_field,
    sharp_fields,
    sharp_is_state,
    sharp_modes,
    sharp_value,
)
from helpers import Wire

HOST = "sharp-test.invalid"

# Verbatim readback from a physical FX-S120V (ASEAN SHARP AIR app), captured
# with the unit's internet access blocked. Kept raw so a decoder regression
# fails against real bytes rather than against a hand-written fixture.
FXS120V_READBACK = {
    0xF1: bytes.fromhex(
        "6200981c47030000f300000001ca1707aa00000000000479ee00000001011a011a00000000000000"
    ),
    0xF2: bytes.fromhex(
        "4000000000000000000000000000000000000000ff00000000ff0020010000000000000000000000"
    ),
    0xF3: bytes.fromhex("0000000020000000c000000000ff000000000000000000000000f0"),
}

# Verbatim readback from a physical KI-LS50 over the LAN with no cloud
# registration: おまかせ mode, humidify on, tank full. Each field was
# correlated with the unit's own display and panel lamps.
KILS50_READBACK = {
    0xF1: bytes.fromhex(
        "62000514280b7d0000000000101065446200000000001118a20000000000af00af000000e8e80184"
    ),
    0xF2: bytes.fromhex(
        "40000000000000000000000000000000000000ff0000010081ff0020010000000000000000000000"
    ),
    0xF3: bytes.fromhex("00000000200000000000000000ff00ff0000000000000000000000"),
}
# The same unit with the tray float held down until its panel showed the red
# "add water" drops, in fan mode 自動 (0x10).
KILS50_TANK_EMPTY = {
    0xF2: bytes.fromhex(
        "2000000000000000000000000000000000000000ff00010082ff0010010000000000000000000000"
    ),
    0xF3: bytes.fromhex("00000000100000000000000000ff00ff0000000000000000000000"),
}

# Verbatim readback from a physical KI-SX75: 21 C, 58 %, PM2.5 0,
# Plasmacluster on, child lock off, おまかせ (0x20) mode.
KISX75_READBACK = {
    0xF1: bytes.fromhex(
        "6400a0153a030000026540000e3e3a3d013d0102d00015b3c80000000000e200e200000000000000"
    ),
    0xF2: bytes.fromhex(
        "0900000000000000000000000000000000000200ff00000000ff001001000000000000ff00ff0000"
    ),
    0xF3: bytes.fromhex("00000000200000000000000000ff00000000000000000000000000"),
}

# One F3 capture per panel mode on the KI-SX75. 0x10 (自動) and 0x30
# (飛沫粒子) are the two modes this model adds to the shared seven.
KISX75_F3_BY_MODE = {
    "auto": bytes.fromhex("00000000200000000000000000ff00000000000000000000000000"),
    "fan_auto": bytes.fromhex("00000000100000000000000000ff00000000000000000000000000"),
    "low": bytes.fromhex("00000000140000000000000000ff00000000000000000000000000"),
    "medium": bytes.fromhex("00000000150000000000000000ff00000000000000000000000000"),
    "high": bytes.fromhex("00000000160000000000000000ff00000000000000000000000000"),
    "sleep": bytes.fromhex("00000000110000000000000000ff00000000000000000000000000"),
    "pollen": bytes.fromhex("00000000130000000000000000ff00000000000000000000000000"),
    "droplet": bytes.fromhex("00000000300000000000000000ff00000000000000000000000000"),
    "anti_dust": bytes.fromhex(
        "00000000400000000000000000ff00000000000000000000000000"
    ),
}

# Captured INF with a nonzero F3 change mask (same masked F3 class as the
# KI-SX75); pychonet caches SET acknowledgements in this shape too, so it
# must never be decoded as reported state.
KISX75_CHANGE_MASK = bytes.fromhex(
    "01000000140000000000000000ff000000000000000000000000f0"
)


@pytest_asyncio.fixture(params=sorted(SHARP_AIR_CLEANER_MODELS))
async def device(fake_hass, request):
    # Every test in this module runs once per verified model, so a change that
    # only suits one of them fails here instead of in someone's living room.
    wire = Wire(model=request.param)
    api = ECHONETAPIClient(wire)
    api._logger = lambda *args: None
    hass = fake_hass
    hass.data["echonetlite"] = {"api": api}
    config = SimpleNamespace(title="Synthetic air cleaner", options={}, entry_id="test")
    api._state[HOST] = {
        "available": True,
        "product_code": "HW-A04",
        "instances": {1: {0x35: {}}},
    }

    def make(number=1, **overrides):
        props = {0x80: b"\x30", 0xA0: b"\x41"}
        api._state[HOST]["instances"][1][0x35][number] = props
        data = dict(
            host=HOST,
            uid=f"synthetic-node-{number}",
            uidi=f"synthetic-object-{number}",
            eojgc=1,
            eojcc=0x35,
            eojci=number,
            manufacturer="Sharp",
            host_product_code="HW-A04",
            ntfmap=[0x80, 0xF3],
            getmap=[0x80, 0xA0, 0x8C, 0xF1, 0xF2, 0xF3],
            setmap=[0x80, 0xA0, 0xF3],
        )
        data.update(overrides)
        props[0x9F], props[0x9E] = data["getmap"], data["setmap"]
        return ECHONETConnector(data, hass, config)

    yield make, wire, api, hass, config
    # Teardown of the HA instance belongs to the shared fake_hass fixture.


@pytest.mark.asyncio
async def test_object_model_discovery_and_instance_isolation(device):
    make, wire, api, _, _ = device
    one, two = make(), make(2)
    original_functions = dict(two._instance.EPC_FUNCTIONS)
    await one.startup()
    assert one.is_sharp_air_cleaner and not two.is_sharp_air_cleaner
    assert two._instance.EPC_FUNCTIONS == original_functions
    assert api._state[HOST]["instances"][1][0x35][1][0x8C] == wire.model_name
    assert one._host_product_code == api._state[HOST]["product_code"] == "HW-A04"
    assert wire.frames[0][7:10] == b"\x01\x35\x01"
    await two.startup()
    assert two.is_sharp_air_cleaner
    assert wire.frames[1][7:10] == b"\x01\x35\x02"
    for coordinator in (one, two):
        assert {0xF1, 0xF2, 0xF3} <= set(coordinator._update_flags_full_list)
        assert 0xF3 in sum(coordinator._update_flag_batches, [])
        assert 0xF3 not in sum(coordinator._statmap_flag_batches, [])
        data = await coordinator._instance.update([0xF1, 0xF2, 0xF3])
        assert sharp_value(data, "temperature") == 30
        assert sharp_value(data, "humidity") == 43
        assert sharp_value(data, "pm25") == 18
        assert sharp_value(data, "plasmacluster") is True
        assert all(isinstance(raw, bytes) for raw in data.values())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model",
    [
        None,
        False,
        b"FPS42Y",
        "",
        "HW-A04",
        "FPS42Y-other",
        "FPS42Y\0x",
        "fps42y",
        b"FXS120V",
        "FXS120V-other",
        "fxs120v",
    ],
)
async def test_invalid_object_model_never_enables_node_model(device, model):
    make, wire, _, _, _ = device
    c = make(host_product_code=wire.model_name)
    c._instance.getMessage = AsyncMock(return_value=model)
    await c.startup()
    assert not c.is_sharp_air_cleaner and c._quirk_product_code is None
    assert 0xF3 not in c._instance.EPC_FUNCTIONS
    with pytest.raises(HomeAssistantError):
        await c.async_set_sharp_fan_mode("low")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["manufacturer", "class", "missing_model", "timeout", "nak"]
)
async def test_unsupported_or_unreachable_model(device, change):
    make, wire, _, _, _ = device
    c = make()
    if change == "manufacturer":
        c._manufacturer = "Other"
    elif change == "class":
        c._eojcc = 0x30
    elif change == "missing_model":
        c._getPropertyMap.remove(0x8C)
    elif change == "timeout":
        c._instance.getMessage = AsyncMock(side_effect=TimeoutError)
    else:
        wire.nack = True
    await c._discover_sharp_model()
    assert not c.is_sharp_air_cleaner
    with pytest.raises(HomeAssistantError):
        await c.async_set_sharp_fan_mode("low")
    assert not any(frame[10] == SETC for frame in wire.frames)


@pytest.mark.asyncio
async def test_unrelated_sharp_model_keeps_existing_quirk_lookup(device):
    make, _, _, _, _ = device
    c = make(host_product_code="OTHER-MODEL")
    c._instance.getMessage = AsyncMock(return_value=None)
    await c._discover_sharp_model()
    assert c._quirk_product_code == "OTHER-MODEL"
    assert not c.is_sharp_air_cleaner


@pytest.mark.asyncio
@pytest.mark.parametrize("option,code", SHARP_MODES.items())
async def test_all_modes_send_exact_command_and_publish_get(device, option, code):
    make, wire, _, _, _ = device
    c = make()
    await c.startup()
    wire.frames.clear()
    await c.async_set_sharp_fan_mode(option)
    assert wire.frames[0][10:14] == bytes.fromhex("6101f31b")
    assert wire.frames[0][14:] == bytes.fromhex("01010000") + bytes([code]) + bytes(22)
    assert [frame[12] for frame in wire.frames[1:]] == [0xF3, 0x80, 0xA0]
    assert all(frame[10] == 0x62 for frame in wire.frames[1:])
    assert sharp_value(c.data, "mode") == option
    assert c.data[0x80] == "on"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key,mask,offset,on",
    [
        ("led", "00004000", 26, 0xF0),
        ("child-lock", "00400000", 18, 0xFF),
        ("humidify", "00080000", 15, 0xFF),
    ],
)
@pytest.mark.parametrize("requested", [True, False])
async def test_switch_commands_preserve_mode(device, key, mask, offset, on, requested):
    make, wire, _, _, _ = device
    c = make()
    await c.startup()
    wire.mode = 0x16
    wire.frames.clear()
    if key not in c.sharp_fields:
        # A field this model never confirmed must not reach its wire.
        with pytest.raises(HomeAssistantError, match="Unsupported Sharp setting"):
            await c.async_set_sharp_setting(key, requested)
        assert wire.frames == []
        return
    await c.async_set_sharp_setting(key, requested)
    payload = bytearray(27)
    payload[:4], payload[offset] = bytes.fromhex(mask), on if requested else 0
    assert wire.frames[0][14:] == bytes(payload)
    assert sharp_value(c.data, key) is requested
    assert sharp_value(c.data, "mode") == "high"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "option,code",
    [("fan_auto", 0x10), ("droplet", 0x30), ("powerful_shot", 0x50)],
)
async def test_model_specific_modes_only_reach_models_that_have_them(
    device, option, code
):
    make, wire, _, _, _ = device
    c = make()
    await c.startup()
    wire.frames.clear()
    if option not in c.sharp_modes:
        with pytest.raises(HomeAssistantError, match="Unsupported Sharp setting"):
            await c.async_set_sharp_fan_mode(option)
        assert wire.frames == []
        return
    await c.async_set_sharp_fan_mode(option)
    assert wire.frames[0][14:] == bytes.fromhex("01010000") + bytes([code]) + bytes(22)
    assert sharp_value(c.data, "mode") == option


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["nak", "get_nak", "busy", "timeout", "mismatch", "missing_setmap"]
)
async def test_failed_set_or_verification_never_publishes_command(device, failure):
    make, wire, api, _, _ = device
    c = make()
    await c.startup()
    c.data = {0xA0: "auto"}
    if failure == "nak":
        wire.nack = True
    elif failure == "get_nak":
        wire.get_nack = True
    elif failure == "busy":
        api._waiting[HOST] = 1
    elif failure == "timeout":
        c._instance.setMessage = AsyncMock(side_effect=TimeoutError)
    elif failure == "missing_setmap":
        c._setPropertyMap.remove(0xF3)
    else:
        wire.mismatch = True
    with pytest.raises(HomeAssistantError):
        await c.async_set_sharp_fan_mode("low")
    assert sharp_value(c.data, "mode") != "low"
    assert c.data[0xA0] == "auto"
    api._waiting[HOST] = 0


@pytest.mark.asyncio
async def test_overall_timeout_frees_host_and_names_verification(device, monkeypatch):
    """A mute device must not hold the per-host semaphore past the deadline."""
    make, wire, _, _, _ = device
    c = make()
    await c.startup()
    responsive = c._instance.getMessage
    monkeypatch.setattr(connectors, "SHARP_SET_OVERALL_TIMEOUT", 1)

    async def never_answers(*args, **kwargs):
        await asyncio.sleep(3600)

    c._instance.getMessage = never_answers
    c.data = {0xA0: "auto"}
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(
        HomeAssistantError, match="Sharp setting verification timed out"
    ):
        await c.async_set_sharp_fan_mode("low")
    assert loop.time() - started < 10
    # No optimistic state, and the host is usable again straight away.
    assert sharp_value(c.data, "mode") != "low"
    assert c.data[0xA0] == "auto"
    assert not connectors._host_semaphores[HOST].locked()
    c._instance.getMessage = responsive
    await c.async_set_sharp_fan_mode("low")
    assert sharp_value(c.data, "mode") == "low"
    assert not connectors._host_semaphores[HOST].locked()


@pytest.mark.asyncio
async def test_command_send_timeout_is_not_reported_as_verification(device):
    make, wire, _, _, _ = device
    c = make()
    await c.startup()
    c.data = {0xA0: "auto"}
    c._instance.setMessage = AsyncMock(side_effect=TimeoutError)
    with pytest.raises(HomeAssistantError, match="Sharp command send timed out"):
        await c.async_set_sharp_fan_mode("low")
    assert sharp_value(c.data, "mode") != "low"
    assert not connectors._host_semaphores[HOST].locked()


@pytest.mark.asyncio
async def test_capability_gate_is_shared_by_every_platform(device):
    make, _, _, _, _ = device
    c = make()
    await c.startup()
    assert c.sharp_controls_available
    for missing in ("_getPropertyMap", "_setPropertyMap"):
        saved = list(getattr(c, missing))
        getattr(c, missing).remove(0xF3)
        assert not c.sharp_controls_available
        with pytest.raises(HomeAssistantError, match="Unsupported Sharp appliance"):
            await c.async_set_sharp_fan_mode("low")
        setattr(c, missing, saved)
    c._object_product_code = None
    assert not c.sharp_controls_available


@pytest.mark.parametrize("key", ["", "mode", "unknown", None, 0])
def test_unknown_sharp_field_is_an_explicit_error(key):
    with pytest.raises(ValueError, match="Unknown Sharp field"):
        sharp_field(key)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key,value",
    [("plasmacluster", True), ("led", "dim"), ("mode", "unknown"), ("child-lock", 1)],
)
async def test_unverified_commands_do_not_reach_wire(device, key, value):
    make, wire, _, _, _ = device
    c = make()
    await c.startup()
    wire.frames.clear()
    with pytest.raises(HomeAssistantError):
        await c.async_set_sharp_setting(key, value)
    assert wire.frames == []


@pytest.mark.asyncio
async def test_real_entities_share_coordinator_and_reject_invalid_data(device):
    make, _, _, _, config = device
    c = make()
    await c.startup()
    c.data = await c._instance.update([0xF1, 0xF2, 0xF3])
    c.last_update_success = True
    for key, cls, expected in [
        ("temperature", sensor.SharpSensor, 30),
        ("humidity", sensor.SharpSensor, 43),
        ("pm25", sensor.SharpSensor, 18),
        ("plasmacluster", binary_sensor.SharpPlasmacluster, True),
        ("water-tank-empty", binary_sensor.SharpWaterTankEmpty, False),
        ("led", switch.SharpSwitch, True),
        ("child-lock", switch.SharpSwitch, False),
        ("humidify", switch.SharpSwitch, True),
    ]:
        if key not in c.sharp_fields:
            continue
        entity = cls(c, config, key)
        assert entity.unique_id == f"synthetic-object-1-sharp-{key}"
        assert entity.available and entity.sharp_state == expected
        if cls is sensor.SharpSensor:
            assert entity.native_value == expected
            assert entity.state_class == "measurement"
        else:
            assert entity.is_on is expected
        epc = SHARP_FIELDS[key][0]
        saved, c.data[epc] = c.data[epc], b"short"
        assert not entity.available and entity.sharp_state is None
        c.data[epc] = saved
        c.last_update_success = False
        assert not entity.available
        c.last_update_success = True
    assert not hasattr(binary_sensor.SharpPlasmacluster, "async_turn_on")
    assert not hasattr(binary_sensor.SharpWaterTankEmpty, "async_turn_on")
    fan = EchonetFan(c, config)
    select = EchonetSelect(c, config, {}, 0xA0)
    assert fan.preset_modes == select.options == list(c.sharp_modes)
    assert list(SHARP_MODES) == fan.preset_modes[: len(SHARP_MODES)]
    for option in c.sharp_modes:
        await select.async_select_option(option)
        assert fan.preset_mode == select.current_option == option
    await fan.async_set_preset_mode("low")
    assert fan.preset_mode == select.current_option == "low"
    c._object_product_code = None
    assert fan.preset_mode == select.current_option == c.data[0xA0]


@pytest.mark.parametrize("key", [*SHARP_FIELDS, "mode"])
@pytest.mark.parametrize("raw", [None, b"", bytes(26), bytes(41), "00", 0, []])
def test_malformed_fields_are_unknown(key, raw):
    epc = 0xF3 if key == "mode" else SHARP_FIELDS[key][0]
    assert sharp_value({epc: raw}, key) is None


@pytest.mark.parametrize(
    "key,offset,size,readings",
    [
        (
            "temperature",
            3,
            1,
            [
                (0, 0),
                (30, 30),
                (50, 50),
                (51, None),
                (127, None),
                (128, None),
                (255, None),
            ],
        ),
        (
            "humidity",
            4,
            1,
            [(0, None), (6, None), (7, 7), (43, 43), (98, 98), (99, None), (255, None)],
        ),
        (
            "pm25",
            27,
            2,
            [
                # Zero is the app's floor reading, not an unknown value.
                (0, 0),
                (1, 1),
                (256, 256),
                (499, 499),
                (500, None),
                (1023, None),
                (0x8001, None),
                (0x0401, 1),
                (0xFFFF, None),
            ],
        ),
    ],
)
def test_sensor_ranges_and_sentinels(key, offset, size, readings):
    raw = bytearray(40)
    for encoded, expected in readings:
        raw[offset : offset + size] = encoded.to_bytes(size, "big")
        assert sharp_value({0xF1: bytes(raw)}, key) == expected


@pytest.mark.parametrize(
    "key,epc,size,offset,on,mid",
    [
        # 0x10 is not an unexpected value for the LED: it is the FX-S120V's dim
        # level, confirmed by readback and by a verified write. The LED is
        # therefore lit rather than unknown. Child lock and Plasmacluster have
        # no such middle state, so an unrecognised byte stays unknown there.
        ("led", 0xF3, 27, 26, 0xF0, True),
        ("child-lock", 0xF3, 27, 18, 0xFF, None),
        ("humidify", 0xF3, 27, 15, 0xFF, None),
        ("plasmacluster", 0xF2, 40, 25, 0xFF, None),
    ],
)
def test_binary_values_and_set_payload_are_not_inferred(
    key, epc, size, offset, on, mid
):
    raw = bytearray(size)
    for encoded, expected in [(0, False), (on, True), (0x10, mid)]:
        raw[offset] = encoded
        assert sharp_value({epc: bytes(raw)}, key) is expected
    if epc == 0xF3:
        raw[0] = 1
        assert sharp_value({epc: bytes(raw)}, key) is None


@pytest.mark.asyncio
async def test_platform_registration_and_property_map_gates(device, monkeypatch):
    from unittest.mock import MagicMock

    make, _, _, hass, config = device
    c = make()
    await c.startup()
    c.data = await c._instance.update([0xF1, 0xF2, 0xF3])
    hass.data["echonetlite"][config.entry_id] = [
        {"echonetlite": c, "instance": c._instance_data}
    ]
    monkeypatch.setattr(
        sensor.entity_platform, "async_get_current_platform", MagicMock()
    )
    fields = c.sharp_fields
    for platform, cls, count in [
        (sensor, sensor.SharpSensor, 3),
        (binary_sensor, binary_sensor.SharpPlasmacluster, 1),
        (
            binary_sensor,
            binary_sensor.SharpWaterTankEmpty,
            int("water-tank-empty" in fields),
        ),
        (switch, switch.SharpSwitch, len({"led", "child-lock", "humidify"} & fields)),
    ]:
        added = []
        await platform.async_setup_entry(
            hass, config, lambda entities, *_: added.extend(entities)
        )
        assert len([entity for entity in added if isinstance(entity, cls)]) == count
        assert not any(
            isinstance(entity, sensor.EchonetSensor)
            and entity._code in (0xF1, 0xF2, 0xF3)
            for entity in added
        )
    c._getPropertyMap = [0x80, 0xA0]
    c._setPropertyMap = [0x80, 0xA0]
    for platform, cls in [
        (sensor, sensor.SharpSensor),
        (binary_sensor, binary_sensor.SharpPlasmacluster),
        (switch, switch.SharpSwitch),
    ]:
        added = []
        await platform.async_setup_entry(
            hass, config, lambda entities, *_: added.extend(entities)
        )
        assert not any(isinstance(entity, cls) for entity in added)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["get", "set"])
async def test_missing_f3_capability_hides_preset_controls(device, missing):
    make, _, _, hass, config = device
    c = make()
    await c.startup()
    getattr(c, f"_{missing}PropertyMap").remove(0xF3)
    fan = EchonetFan(c, config)
    assert not fan.supported_features & FanEntityFeature.PRESET_MODE
    hass.data["echonetlite"][config.entry_id] = [
        {"echonetlite": c, "instance": c._instance_data}
    ]
    added = []
    await select.async_setup_entry(
        hass, config, lambda entities, *_: added.extend(entities)
    )
    assert not any(entity._code == 0xA0 for entity in added)


@pytest.mark.parametrize(
    "led_byte,lit",
    [(0x00, False), (0x10, True), (0xF0, True), (0x01, True), (0x80, True)],
)
def test_led_dim_level_reads_as_lit_not_unknown(led_byte, lit):
    """FX-S120V drives its LED to 0x10 for dim; FP-S42Y only ever 0x00/0xF0.

    Decoding dim to None would have made the LED entity unavailable the moment
    an FX-S120V owner selected the middle brightness in the app.
    """
    f3 = bytearray(27)
    f3[26] = led_byte
    assert sharp_value({0xF3: bytes(f3)}, "led") is lit


def test_real_fxs120v_readback_decodes_every_field():
    """Regression against verbatim bytes from a physical FX-S120V."""
    assert sharp_value(FXS120V_READBACK, "temperature") == 28
    assert sharp_value(FXS120V_READBACK, "humidity") == 71
    assert sharp_value(FXS120V_READBACK, "pm25") == 1
    assert sharp_value(FXS120V_READBACK, "mode") == "auto"
    assert sharp_value(FXS120V_READBACK, "led") is True
    assert sharp_value(FXS120V_READBACK, "child-lock") is False
    assert sharp_value(FXS120V_READBACK, "plasmacluster") is True


@pytest.mark.parametrize("model", sorted(SHARP_AIR_CLEANER_MODELS))
def test_every_supported_model_ships_a_quirk_file(model):
    """A model in the set without a quirk file would silently lose its
    F1/F2/F3 decoders at runtime."""
    from pathlib import Path

    quirk = (
        Path(__file__).parent.parent
        / "custom_components"
        / "echonetlite"
        / "quirks"
        / "Sharp"
        / model
        / "0135.py"
    )
    assert quirk.is_file(), f"missing quirk file for {model}: {quirk}"


def test_real_kils50_readback_decodes_every_field():
    """Regression against verbatim bytes from a physical KI-LS50."""
    assert sharp_value(KILS50_READBACK, "temperature") == 20
    assert sharp_value(KILS50_READBACK, "humidity") == 40
    assert sharp_value(KILS50_READBACK, "pm25") == 0
    assert sharp_value(KILS50_READBACK, "mode") == "auto"
    assert sharp_value(KILS50_READBACK, "child-lock") is False
    assert sharp_value(KILS50_READBACK, "plasmacluster") is True
    assert sharp_value(KILS50_READBACK, "humidify") is True
    assert sharp_value(KILS50_READBACK, "water-tank-empty") is False
    assert sharp_value(KILS50_TANK_EMPTY, "water-tank-empty") is True
    assert sharp_value(KILS50_TANK_EMPTY, "mode") == "fan_auto"


def test_real_kisx75_readback_decodes_every_field():
    """Regression against verbatim bytes from a physical KI-SX75."""
    assert sharp_value(KISX75_READBACK, "temperature") == 21
    assert sharp_value(KISX75_READBACK, "humidity") == 58
    assert sharp_value(KISX75_READBACK, "pm25") == 0
    assert sharp_value(KISX75_READBACK, "mode") == "auto"
    assert sharp_value(KISX75_READBACK, "child-lock") is False
    assert sharp_value(KISX75_READBACK, "plasmacluster") is True
    assert set(KISX75_F3_BY_MODE) == {
        "auto",
        "fan_auto",
        "low",
        "medium",
        "high",
        "sleep",
        "pollen",
        "droplet",
        "anti_dust",
    }
    for mode, raw in KISX75_F3_BY_MODE.items():
        assert sharp_value({0xF3: raw}, "mode") == mode


def test_kisx75_capabilities_and_mode_order():
    """KI-SX75 has the common fields only and appends its two modes after
    the shared seven so the base preset order stays stable."""
    assert "KISX75" in SHARP_AIR_CLEANER_MODELS
    assert (
        sharp_fields("KISX75")
        == _COMMON_FIELDS
        == {
            "temperature",
            "humidity",
            "pm25",
            "plasmacluster",
            "child-lock",
        }
    )
    assert list(sharp_modes("KISX75")) == list(SHARP_MODES) + ["fan_auto", "droplet"]
    assert list(sharp_modes("KISX75").items())[-2:] == [
        ("fan_auto", 0x10),
        ("droplet", 0x30),
    ]


def test_kisx75_nonzero_change_mask_is_not_reported_state():
    """A nonzero F3 change mask is a command/notification, not state."""
    assert KISX75_CHANGE_MASK[0] != 0
    assert not sharp_is_state(KISX75_CHANGE_MASK)
    for key in ("mode", "child-lock"):
        assert sharp_value({0xF3: KISX75_CHANGE_MASK}, key) is None


@pytest.mark.parametrize(
    "state,empty",
    [
        # Observed on the KI-LS50: off, おまかせ idle, paused by 効果実感,
        # humidifying, and the panel's red "add water" drops.
        (0x00, False),
        (0x01, False),
        (0x80, False),
        (0x81, False),
        (0x82, True),
        (0x02, None),
        (0xFF, None),
    ],
)
def test_water_tank_reads_only_observed_states(state, empty):
    f2 = bytearray(40)
    f2[24] = state
    assert sharp_value({0xF2: bytes(f2)}, "water-tank-empty") is empty


def test_model_capabilities():
    """KI-LS50 has humidify and two extra modes but ignores the LED command;
    the earlier models keep exactly what they had."""
    base = {"temperature", "humidity", "pm25", "plasmacluster", "child-lock"}
    for model in ("FPS42Y", "FXS120V"):
        assert sharp_fields(model) == base | {"led"}
        assert sharp_modes(model) == SHARP_MODES
    assert sharp_fields("KILS50") == base | {"humidify", "water-tank-empty"}
    assert sharp_modes("KILS50") == {
        **SHARP_MODES,
        "fan_auto": 0x10,
        "powerful_shot": 0x50,
    }


@pytest.mark.asyncio
async def test_sharp_presets_have_display_names_in_every_language(device):
    """Raw keys such as fan_auto must never reach the UI as the label."""
    import json
    from pathlib import Path

    make, _, _, _, config = device
    c = make()
    await c.startup()
    fan = EchonetFan(c, config)
    select = EchonetSelect(c, config, {}, 0xA0)
    assert fan.translation_key == select.translation_key == "sharp_air_cleaner"
    root = Path(__file__).parent.parent / "custom_components" / "echonetlite"
    for path in [
        root / "strings.json",
        *sorted((root / "translations").glob("*.json")),
    ]:
        entity = json.loads(path.read_text())["entity"]
        fan_states = entity["fan"]["sharp_air_cleaner"]["state_attributes"][
            "preset_mode"
        ]["state"]
        select_states = entity["select"]["sharp_air_cleaner"]["state"]
        for mode in c.sharp_modes:
            assert fan_states[mode] and select_states[mode], (path.name, mode)


@pytest.mark.parametrize(
    "filename,label",
    [
        ("strings.json", "Droplet"),
        ("translations/en.json", "Droplet"),
        ("translations/ja.json", "飛沫粒子"),
        ("translations/pt.json", "Gotículas"),
    ],
)
def test_kisx75_droplet_translation_labels(filename, label):
    """Droplet must have the verified display label in both state maps."""
    import json
    from pathlib import Path

    root = Path(__file__).parent.parent / "custom_components" / "echonetlite"
    entity = json.loads((root / filename).read_text())["entity"]
    fan_states = entity["fan"]["sharp_air_cleaner"]["state_attributes"]["preset_mode"][
        "state"
    ]
    select_states = entity["select"]["sharp_air_cleaner"]["state"]
    assert fan_states["droplet"] == select_states["droplet"] == label


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["child-lock", "mode"])
async def test_set_acknowledgement_never_publishes_the_command_as_state(device, key):
    """pychonet caches the sent SET payload when the device acknowledges it and
    fires the push callback; that payload's mask must not reach the entities
    as an unknown mode, not even for one update."""
    make, wire, _, _, _ = device
    c = make()
    await c.startup()
    c.data = await c._instance.update([0x80, 0xA0, 0xF1, 0xF2, 0xF3])
    seen = []
    c.async_add_listener(lambda: seen.append(sharp_value(c.data, "mode")))
    if key == "mode":
        await c.async_set_sharp_fan_mode("high")
    else:
        await c.async_set_sharp_setting(key, True)
    assert seen and None not in seen
