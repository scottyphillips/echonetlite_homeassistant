"""Proposal 015 (005 D5): climate trait-mapping test suite.

Covers ``EchonetClimate`` end to end over the HVAC Wire profile: feature
gating in ``__init__``, the property getters (mode/action mapping, temp
bounds, swing priority, fan/preset), the setter EPC routing through
``async_set_and_verify``, the ``update_option_listener`` derivation and
``_set_attrs``/``_last_mode``. The ``native_*`` temperature sentinels and
``_normalize_settemp`` are already pinned by 010
(test_climate_deprecated_members.py) and are deliberately NOT duplicated
here — except where the setters consume them (T9's directional .5
rounding exercises the 010 path through a real SET).

Harness: a real ECHONETConnector (conftest ``make_connector``) over the
HomeAirConditioner Wire profile (indirect parametrisation — the
conftest-sanctioned device selection), one real ``_async_update_data``
round, then a real ``EchonetClimate`` constructed directly (no platform
machinery — the 008 S5 / 010 precedent; the entity's ``hass`` is None, so
``update_option_listener``'s state-write guard is naturally skipped).
Setter tests assert the actual SET frames the Wire received plus the
coordinator data the scheduled verification poll refreshed — the 0.8 s
verify delay is shrunk by the module's sleep fixture, never awaited in
real time.

Baseline: master ``66b4bfe``. Run from the repo root:

    .venv/bin/python -m pytest tests/test_climate_traits.py -v
"""

import asyncio

import pytest
from homeassistant.components.climate import (
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate.const import ATTR_HVAC_MODE
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_WHOLE, UnitOfTemperature
from pychonet.HomeAirConditioner import ENL_HVAC_MODE
from pychonet.lib.const import SETC
from pychonet.lib.functions import decodeEchonetMsg

from custom_components.echonetlite.climate import (
    DEFAULT_FAN_MODES,
    DEFAULT_HVAC_MODES,
    DEFAULT_PRESET_MODES,
    DEFAULT_SWING_HORIZ_MODES,
    EchonetClimate,
)
from helpers import HOME_AIR_CONDITIONER

# Every test in this module talks to the HVAC family, not the Sharp default
# (indirect parametrisation — the conftest-sanctioned device selection), and
# all are asyncio (pytest.ini runs strict mode).
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.parametrize("wire", [HOME_AIR_CONDITIONER], indirect=True),
]

# Full-featured synthetic AC: every EPC the platform gates features on is
# settable. T1b and the derivation tests override setmap to strip features.
HVAC_GETMAP = [
    0x80,
    0x8C,
    0xA0,
    0xA1,
    0xA3,
    0xA4,
    0xA5,
    0xB0,
    0xB2,
    0xB3,
    0xB4,
    0xBB,
]
HVAC_SETMAP = [0x80, 0xA0, 0xA1, 0xA3, 0xA4, 0xA5, 0xB0, 0xB2, 0xB3, 0xB4]


@pytest.fixture(autouse=True)
def _fast_verify_sleep(monkeypatch):
    """``async_set_and_verify``'s verification step waits 0.8 s before the
    targeted poll (connectors.py:1002). Shrink only delays >= 0.5 s;
    pychonet's 0.1 s reply-wait ticks stay real (the 003 clock-policy
    precedent — no fake clock, just a shorter real one)."""
    real_sleep = asyncio.sleep

    async def _fast(seconds, *args, **kwargs):
        if seconds >= 0.5:
            seconds = 0
        return await real_sleep(seconds)

    monkeypatch.setattr(asyncio, "sleep", _fast)


async def make_climate(make_connector, *, setmap=None, options=None):
    """Real connector over the HVAC Wire + a real EchonetClimate.

    ``options`` seeds the config entry BEFORE ``startup()`` so the option
    plumbing (USER_OPTIONS/TEMP_OPTIONS application) is exercised for real
    rather than by poking ``_user_options`` afterwards.
    """
    connector = make_connector(
        eojgc=0x01,
        eojcc=0x30,
        manufacturer="Mitsubishi Electric",
        host_product_code="MR-COIL",
        ntfmap=[],
        getmap=list(HVAC_GETMAP),
        setmap=list(HVAC_SETMAP if setmap is None else setmap),
    )
    if options:
        connector._entry.options = dict(options)
    await connector.startup()
    await refresh(connector)
    return connector, EchonetClimate(connector, connector._entry)


async def refresh(connector):
    """Drive one real poll round AND publish it.

    ``_async_update_data`` only *returns* the merged dict — the
    DataUpdateCoordinator assigns ``data`` on ``async_refresh``, so a bare
    call would leave the entity reading startup's None-initialised values
    (the 003 suite asserts on the return value for the same reason).
    Publishing through ``async_set_updated_data`` mirrors the coordinator
    assignment exactly — the sanctioned setter the Sharp verification path
    uses (connectors.py:476) and the Rinnai fixture uses for injection.
    """
    connector.async_set_updated_data(await connector._async_update_data())


def _set_frames(wire):
    """Every SET frame the Wire received, as {EPC: EDT bytes}, in order."""
    out = []
    for frame in wire.frames:
        request = decodeEchonetMsg(frame)
        if request["ESV"] == SETC:
            out.append({opc["EPC"]: opc["EDT"] for opc in request["OPC"]})
    return out


def _track_verify_tasks(connector, monkeypatch):
    """Capture the background verify() tasks ``async_set_and_verify``
    schedules via ``hass.async_create_task`` so tests can await them
    instead of sleeping."""
    tasks = []
    real = connector.hass.async_create_task

    def _track(coro, **kwargs):
        task = real(coro, **kwargs)
        tasks.append(task)
        return task

    monkeypatch.setattr(connector.hass, "async_create_task", _track)
    return tasks


# ---------------------------------------------------------------------------
# T1 — feature gating and static attributes in __init__
# ---------------------------------------------------------------------------


async def test_t1_full_profile_feature_flags(make_connector):
    _connector, entity = await make_climate(make_connector)
    features = entity._attr_supported_features
    for feature in (
        ClimateEntityFeature.TURN_ON,
        ClimateEntityFeature.TURN_OFF,
        ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityFeature.FAN_MODE,
        ClimateEntityFeature.SWING_MODE,
        ClimateEntityFeature.SWING_HORIZONTAL_MODE,
        ClimateEntityFeature.PRESET_MODE,
    ):
        assert features & feature, f"missing feature {feature!r}"
    assert entity._attr_hvac_modes == DEFAULT_HVAC_MODES
    assert entity._attr_preset_modes == DEFAULT_PRESET_MODES
    assert entity._attr_fan_modes == DEFAULT_FAN_MODES
    assert entity._attr_native_temperature_unit == UnitOfTemperature.CELSIUS
    assert entity._attr_precision == PRECISION_WHOLE
    assert entity._attr_target_temperature_step == 1
    assert entity._enable_turn_on_off_backwards_compatibility is False


async def test_t1b_minimal_profile_feature_gating(make_connector):
    """Only 0x80/0xB0 settable: the four conditional features are off,
    TARGET_TEMPERATURE and TURN_ON/OFF stay (they are unconditional)."""
    _connector, entity = await make_climate(make_connector, setmap=[0x80, 0xB0])
    features = entity._attr_supported_features
    assert features & ClimateEntityFeature.TARGET_TEMPERATURE
    assert features & ClimateEntityFeature.TURN_ON
    assert features & ClimateEntityFeature.TURN_OFF
    for feature in (
        ClimateEntityFeature.FAN_MODE,
        ClimateEntityFeature.SWING_MODE,
        ClimateEntityFeature.SWING_HORIZONTAL_MODE,
        ClimateEntityFeature.PRESET_MODE,
    ):
        assert not features & feature, f"unexpected feature {feature!r}"


# ---------------------------------------------------------------------------
# T2 — power gating of mode/action/is_on
# ---------------------------------------------------------------------------


async def test_t2_power_gating(wire, make_connector):
    connector, entity = await make_climate(make_connector)
    wire.status = 0x31  # OFF — 0xB0 still says cool
    await refresh(connector)
    assert entity.is_on is False
    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action == HVACAction.OFF
    wire.status = 0x30
    await refresh(connector)
    assert entity.is_on is True
    assert entity.hvac_mode == HVACMode.COOL


# ---------------------------------------------------------------------------
# T3 — 0xB0 mode mapping (hvac_mode / hvac_action)
# ---------------------------------------------------------------------------

# (0xB0 byte, hvac_mode, hvac_action) — action follows the mode except in
# HEAT_COOL, which T4 covers separately.
_MODE_CASES = [
    (0x42, HVACMode.COOL, HVACAction.COOLING),
    (0x43, HVACMode.HEAT, HVACAction.HEATING),
    (0x44, HVACMode.DRY, HVACAction.DRYING),
    (0x45, HVACMode.FAN_ONLY, HVACAction.FAN),
]


@pytest.mark.parametrize("byte,hvac_mode,action", _MODE_CASES)
async def test_t3_mode_mapping(wire, make_connector, byte, hvac_mode, action):
    connector, entity = await make_climate(make_connector)
    wire.mode = byte
    await refresh(connector)
    assert entity.hvac_mode == hvac_mode
    assert entity.hvac_action == action


async def test_t3_auto_maps_to_heat_cool(wire, make_connector):
    connector, entity = await make_climate(make_connector)
    wire.mode = 0x41
    await refresh(connector)
    assert entity.hvac_mode == HVACMode.HEAT_COOL


async def test_t3_other_without_option_is_off(wire, make_connector):
    connector, entity = await make_climate(make_connector)
    wire.mode = 0x40  # 'other'
    await refresh(connector)
    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action == HVACAction.OFF


async def test_t3_other_as_idle_keeps_last_mode(wire, make_connector):
    """With ENL_HVAC_MODE='as_idle' in _user_options, 'other' reports the
    last concrete mode and IDLE action. _last_mode is recorded by
    _set_attrs (construction runs it once; the test calls it again after
    each wire change, exactly as _handle_coordinator_update would on a
    real platform).

    The option is set on _user_options directly, NOT via the config
    entry: startup's USER_OPTIONS application coerces every non-list
    option to False (connectors.py:312-315), so a scalar 'other_mode'
    never arrives — finding F3 (015 §6), recorded for a follow-up fix
    proposal rather than pinned here. The property mapping under test is
    climate.py:193-195/227-228, which this exercises in full.
    """
    connector, entity = await make_climate(make_connector)
    connector._user_options[ENL_HVAC_MODE] = "as_idle"
    wire.mode = 0x43
    await refresh(connector)
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT
    wire.mode = 0x40
    await refresh(connector)
    # 'other' is excluded from _last_mode recording (climate.py:323) —
    # the review round's mutation (d): without the exclusion this would
    # store 'other' and the as_idle read below would return it.
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT
    assert entity.hvac_mode == HVACMode.HEAT
    assert entity.hvac_action == HVACAction.IDLE


async def test_finding_unknown_mode_byte(wire, make_connector):
    """Finding F1 (report-only, 015 §6): a 0xB0 byte outside
    DICT_41_MODES decodes to pychonet's _int fallback string
    'Invalid setting' (epc_functions.py:108), so hvac_action takes the
    unknown-mode branch (warning + IDLE) but hvac_mode returns that raw
    string — a HVACMode-typed property yielding a non-enum value that
    HA's UI cannot map. Pinned as current behaviour; the type violation
    is for a future fix proposal, not this tests-only batch."""
    connector, entity = await make_climate(make_connector)
    wire.mode = 0x50  # not in DICT_41_MODES
    await refresh(connector)
    assert connector.data[0xB0] == "Invalid setting"
    assert entity.hvac_action == HVACAction.IDLE
    assert entity.hvac_mode == "Invalid setting"
    # F1 extends (review round): _set_attrs excludes only 'auto'/'other'
    # (climate.py:323), so it would also store the raw string in
    # _last_mode — which matters once F3 is fixed and as_idle can
    # return it.
    entity._set_attrs()
    assert entity._last_mode == "Invalid setting"


# ---------------------------------------------------------------------------
# T4 — HEAT_COOL action compares set vs room temperature
# ---------------------------------------------------------------------------


async def test_t4_heat_cool_action_compares_temps(wire, make_connector):
    connector, entity = await make_climate(make_connector)
    wire.mode = 0x41  # auto -> HEAT_COOL
    wire.room_temp = 0x19  # 25 °C
    wire.set_temp = 0x15  # 21 °C — below room: cooling
    await refresh(connector)
    assert entity.hvac_action == HVACAction.COOLING
    wire.room_temp = 0x15  # 21 °C
    wire.set_temp = 0x19  # 25 °C — above room: heating
    await refresh(connector)
    assert entity.hvac_action == HVACAction.HEATING
    wire.room_temp = 0x17  # 23 °C
    wire.set_temp = 0x17  # equal: idle
    await refresh(connector)
    assert entity.hvac_action == HVACAction.IDLE


async def test_t4_heat_cool_action_idle_without_room_temp(wire, make_connector):
    """Either temperature missing -> IDLE (the None guard at
    climate.py:220). Simulated by dropping 0xBB from the coordinator
    data — the profile always answers, so this is the only honest way to
    reach the guard offline."""
    wire.mode = 0x41
    connector, entity = await make_climate(make_connector)
    connector.data.pop(0xBB)
    assert entity.hvac_mode == HVACMode.HEAT_COOL
    assert entity.hvac_action == HVACAction.IDLE


# ---------------------------------------------------------------------------
# T5 — min/max temperature bounds per mode (defaults + option overrides)
# ---------------------------------------------------------------------------


async def test_t5_temp_bounds_defaults_per_mode(wire, make_connector):
    connector, entity = await make_climate(make_connector)
    # constructed cool: TEMP_OPTIONS defaults (cool 18/27)
    assert (entity.min_temp, entity.max_temp) == (18, 27)
    wire.mode = 0x43  # heat: 16/30
    await refresh(connector)
    assert (entity.min_temp, entity.max_temp) == (16, 30)
    wire.mode = 0x44  # dry: the auto range
    await refresh(connector)
    assert (entity.min_temp, entity.max_temp) == (16, 30)


async def test_t5_temp_bounds_option_overrides(wire, make_connector):
    connector, entity = await make_climate(
        make_connector,
        options={"min_temp_heat": 20, "max_temp_cool": 25},
    )
    assert (entity.min_temp, entity.max_temp) == (18, 25)  # cool
    wire.mode = 0x43
    await refresh(connector)
    assert (entity.min_temp, entity.max_temp) == (20, 30)  # heat min override


# ---------------------------------------------------------------------------
# T6 — swing getter priority (0xA1 -> 0xA3 -> 0xA4 / 0xA5)
# ---------------------------------------------------------------------------


async def test_t6_swing_mode_priority(wire, make_connector):
    connector, entity = await make_climate(make_connector)
    # Derived vertical list (no options, full setmap): the 0xA3 values
    # minus the 0xA4 exclusion set first, then auto-vert (0xA1), then the
    # 0xA4 positions — update_option_listener's derivation order.
    assert entity._attr_swing_modes == [
        "vert",
        "auto-vert",
        "upper",
        "upper-central",
        "central",
        "lower-central",
        "lower",
    ]
    # Priority 1: an 0xA1 value present in the list wins ...
    wire.auto_direction = 0x43  # auto-vert
    await refresh(connector)
    assert entity.swing_mode == "auto-vert"
    # ... priority 2: else an 0xA3 value in the list ...
    wire.auto_direction = 0x41  # auto — not in the derived list
    wire.swing_mode = 0x41  # vert
    await refresh(connector)
    assert entity.swing_mode == "vert"
    # ... priority 3: else the raw 0xA4 position.
    wire.swing_mode = 0x42  # horiz — excluded from the derived list
    await refresh(connector)
    assert entity.swing_mode == "upper"


async def test_t6_swing_horizontal_priority(wire, make_connector):
    connector, entity = await make_climate(make_connector)
    # auto-horiz (0xA1) and horiz/vert-horiz (0xA3) are prepended to the
    # 0xA5 defaults, in that insertion order.
    assert entity._attr_swing_horizontal_modes == [
        "vert-horiz",
        "horiz",
        "auto-horiz",
        *DEFAULT_SWING_HORIZ_MODES,
    ]
    wire.auto_direction = 0x44  # auto-horiz — in the horizontal list
    await refresh(connector)
    assert entity.swing_horizontal_mode == "auto-horiz"
    wire.auto_direction = 0x41  # auto — not in the list
    wire.swing_mode = 0x42  # horiz — in the list
    await refresh(connector)
    assert entity.swing_horizontal_mode == "horiz"
    wire.swing_mode = 0x41  # vert — not in the horizontal list
    await refresh(connector)
    assert entity.swing_horizontal_mode == "rc-right"  # 0xA5 fallback


# ---------------------------------------------------------------------------
# T7 — mode/power setters: frame shapes and verification refresh
# ---------------------------------------------------------------------------


async def test_t7_set_hvac_mode_frames(wire, make_connector, monkeypatch):
    connector, entity = await make_climate(make_connector)
    # pre-set a mode that differs from the post-SET value so the wire
    # asserts below prove the write, not the initialisation (review round)
    wire.mode = 0x43
    tasks = _track_verify_tasks(connector, monkeypatch)

    # cool: setMode writes 0x80=ON + 0xB0 in ONE frame; the verification
    # poll then refreshes coordinator data from the wire state.
    await entity.async_set_hvac_mode(HVACMode.COOL)
    await asyncio.gather(*tasks)
    assert _set_frames(wire) == [{0x80: b"\x30", 0xB0: b"\x42"}]
    assert (wire.status, wire.mode) == (0x30, 0x42)
    assert entity.hvac_mode == HVACMode.COOL

    # heat_cool maps to the device's 'auto' mode.
    tasks.clear()
    await entity.async_set_hvac_mode(HVACMode.HEAT_COOL)
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0x80: b"\x30", 0xB0: b"\x41"}
    assert wire.mode == 0x41

    # off: pychonet's setMode("off") writes only 0x80=0x31 (single EPC).
    tasks.clear()
    await entity.async_set_hvac_mode(HVACMode.OFF)
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0x80: b"\x31"}
    assert entity.hvac_mode == HVACMode.OFF


async def test_t7_turn_on_off_frames(wire, make_connector, monkeypatch):
    wire.status = 0x31
    connector, entity = await make_climate(make_connector)
    tasks = _track_verify_tasks(connector, monkeypatch)

    await entity.async_turn_on()
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0x80: b"\x30"}
    assert entity.is_on is True  # verification poll refreshed the data

    tasks.clear()
    await entity.async_turn_off()
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0x80: b"\x31"}
    assert entity.is_on is False


# ---------------------------------------------------------------------------
# T8 — swing setter three-way EPC routing
# ---------------------------------------------------------------------------


async def test_t8_swing_mode_routing(wire, make_connector, monkeypatch):
    connector, entity = await make_climate(make_connector)
    tasks = _track_verify_tasks(connector, monkeypatch)

    # 'auto-vert' is in _opc_data[0xA1] -> setAutoDirection.
    await entity.async_set_swing_mode("auto-vert")
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0xA1: b"\x43"}
    assert wire.auto_direction == 0x43

    # 'vert' is in _opc_data[0xA3] -> setSwingMode. Pre-set 0x42 (horiz)
    # so the post-SET assert proves the write, not the initialisation.
    tasks.clear()
    wire.swing_mode = 0x42
    await entity.async_set_swing_mode("vert")
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0xA3: b"\x41"}
    assert wire.swing_mode == 0x41

    # anything else -> the raw 0xA4 position. Pre-set 0x42 likewise.
    tasks.clear()
    wire.air_vert = 0x42
    await entity.async_set_swing_mode("upper")
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0xA4: b"\x41"}
    assert wire.air_vert == 0x41


async def test_t8_swing_horizontal_routing(wire, make_connector, monkeypatch):
    connector, entity = await make_climate(make_connector)
    tasks = _track_verify_tasks(connector, monkeypatch)

    await entity.async_set_swing_horizontal_mode("auto-horiz")
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0xA1: b"\x44"}

    tasks.clear()
    await entity.async_set_swing_horizontal_mode("horiz")
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0xA3: b"\x42"}

    tasks.clear()
    wire.air_horz = 0x51  # differ from the post-SET value (review round)
    await entity.async_set_swing_horizontal_mode("rc-right")
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0xA5: b"\x41"}
    assert wire.air_horz == 0x41


# ---------------------------------------------------------------------------
# T9 — temperature/fan/preset/humidity setters
# ---------------------------------------------------------------------------


async def test_t9_set_temperature_with_mode(wire, make_connector, monkeypatch):
    connector, entity = await make_climate(make_connector)
    tasks = _track_verify_tasks(connector, monkeypatch)

    # mode change first (its own set+verify), then the setpoint.
    await entity.async_set_temperature(
        **{ATTR_HVAC_MODE: HVACMode.HEAT, ATTR_TEMPERATURE: 24}
    )
    await asyncio.gather(*tasks)
    frames = _set_frames(wire)
    assert frames[0] == {0x80: b"\x30", 0xB0: b"\x43"}
    assert frames[-1] == {0xB3: b"\x18"}  # 24 °C
    assert wire.mode == 0x43


async def test_t9_set_temperature_half_rounds_directionally(
    wire, make_connector, monkeypatch
):
    """010's directional .5 rounding through a real SET, both directions:
    current target 21 °C, request 22.5 -> 23 (up, because 22.5 >= 21);
    then current 25 °C, request 22.5 -> 22 (down). The downward case is
    the one plain half-up rounding cannot produce (floor(22.5+0.5) = 23),
    so disabling the directional branch turns this test red — the review
    round's mutation (c)."""
    wire.set_temp = 0x15
    connector, entity = await make_climate(make_connector)
    tasks = _track_verify_tasks(connector, monkeypatch)

    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.5})
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0xB3: b"\x17"}  # 23 °C
    assert wire.set_temp == 0x17

    # downward: 22.5 < current 25 -> floor to 22
    wire.set_temp = 0x19  # 25 °C
    await refresh(connector)
    tasks.clear()
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 22.5})
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0xB3: b"\x16"}  # 22 °C
    assert wire.set_temp == 0x16


async def test_t9_fan_preset_humidity_setters(wire, make_connector, monkeypatch):
    connector, entity = await make_climate(make_connector)
    tasks = _track_verify_tasks(connector, monkeypatch)

    await entity.async_set_fan_mode("high")
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0xA0: b"\x36"}  # DICT_41_AUTO_8_SPEEDS
    assert wire.fan == 0x36

    tasks.clear()
    await entity.async_set_preset_mode("silent")
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0xB2: b"\x43"}
    assert wire.silent == 0x43

    tasks.clear()
    await entity.async_set_humidity(60)
    await asyncio.gather(*tasks)
    assert _set_frames(wire)[-1] == {0xB4: b"\x3c"}
    assert wire.set_humidity == 60


# ---------------------------------------------------------------------------
# T10 — update_option_listener: vertical swing / fan derivation
# ---------------------------------------------------------------------------


async def test_t10_ha_ui_swing_option_wins(make_connector):
    connector, entity = await make_climate(
        make_connector, options={"ha_ui_swing": ["upper", "central"]}
    )
    assert entity._attr_swing_modes == ["upper", "central"]


async def test_t10_swing_vert_option_before_derivation(make_connector):
    connector, entity = await make_climate(
        make_connector, options={"swing_vert": ["upper", "lower"]}
    )
    assert entity._attr_swing_modes == ["upper", "lower"]


async def test_t10_derivation_without_air_vert(make_connector):
    """No 0xA4: the exclusion set does not apply, so ALL 0xA3 values are
    advertised (the climate-entity-docs rule quoted at climate.py:485-490
    — 'not-used'/'horiz' must stay reachable via set_swing_mode)."""
    connector, entity = await make_climate(
        make_connector, setmap=[0x80, 0xB0, 0xA1, 0xA3]
    )
    assert entity._attr_swing_modes == [
        "vert-horiz",
        "horiz",
        "vert",
        "not-used",
        "auto-vert",
    ]


async def test_t10_fan_mode_option(make_connector):
    connector, entity = await make_climate(
        make_connector, options={"fan_settings": ["low", "high"]}
    )
    assert entity._attr_fan_modes == ["low", "high"]


# ---------------------------------------------------------------------------
# T11 — update_option_listener: horizontal swing derivation
# ---------------------------------------------------------------------------


async def test_t11_horizontal_without_air_horz(make_connector):
    """Finding F2 (report-only, 015 §6): the auto-horiz / horiz /
    vert-horiz insertions are NOT gated on 0xA5 — the horizontal list is
    populated even though the SWING_HORIZONTAL_MODE feature (init) is
    off, so HA never shows it. Harmless today; pinned as-is."""
    connector, entity = await make_climate(
        make_connector, setmap=[0x80, 0xB0, 0xA1, 0xA3]
    )
    assert entity._attr_swing_horizontal_modes == [
        "vert-horiz",
        "horiz",
        "auto-horiz",
    ]


async def test_t11_horizontal_option_override(make_connector):
    connector, entity = await make_climate(
        make_connector, options={"swing_horiz": ["center", "left"]}
    )
    # option list, then the auto-horiz/horiz/vert-horiz prepends
    assert entity._attr_swing_horizontal_modes == [
        "vert-horiz",
        "horiz",
        "auto-horiz",
        "center",
        "left",
    ]


# ---------------------------------------------------------------------------
# T12 — _set_attrs / _last_mode recording
# ---------------------------------------------------------------------------


async def test_t12_set_attrs_records_last_mode(wire, make_connector):
    connector, entity = await make_climate(make_connector)
    # construction ran _set_attrs on the cool/ON state
    assert entity._last_mode == HVACMode.COOL
    wire.mode = 0x43
    await refresh(connector)
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT
    # 'auto' is not recorded
    wire.mode = 0x41
    await refresh(connector)
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT
    # OFF is not recorded either
    wire.status = 0x31
    wire.mode = 0x44
    await refresh(connector)
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT
