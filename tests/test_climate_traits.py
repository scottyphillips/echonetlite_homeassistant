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
import logging

import pytest
from homeassistant.components.climate import (
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate.const import ATTR_HVAC_MODE
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_WHOLE, UnitOfTemperature
from pychonet.HomeAirConditioner import ENL_HVAC_MODE
from pychonet.lib.const import SETC
from pychonet.lib.functions import decodeEchonetMsg

from custom_components.echonetlite import update_listener
from custom_components.echonetlite.climate import (
    DEFAULT_FAN_MODES,
    DEFAULT_HVAC_MODES,
    DEFAULT_PRESET_MODES,
    DEFAULT_SWING_HORIZ_MODES,
    EchonetClimate,
)
from custom_components.echonetlite.const import DOMAIN
from helpers import HOME_AIR_CONDITIONER

# Every test in this module talks to the HVAC family, not the Sharp default
# (indirect parametrisation — the conftest-sanctioned device selection), and
# all are asyncio (pytest.ini runs strict mode).
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.parametrize("wire", [HOME_AIR_CONDITIONER], indirect=True),
]

# Logger name for the 016 F1 caplog pins (warn-once policy), mirroring
# test_connector_polling.py's module constant.
LOGGER = "custom_components.echonetlite.climate"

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


def _climate_warnings(caplog):
    """WARNING-and-above records from the climate logger only (016 F1
    warn-once pins count these; other loggers' noise must not count)."""
    return [
        r for r in caplog.records if r.name == LOGGER and r.levelno >= logging.WARNING
    ]


def _make_entry(entry_id, options):
    """Real ConfigEntry for the 016 F3 update_listener probe — the 004 F1
    harness pattern (tests/test_setup_budgets.py:71,
    tests/test_unload_closure.py:57). The listener reads only
    entry.options and entry.entry_id."""
    return ConfigEntry(
        data={},
        discovery_keys={},
        domain=DOMAIN,
        entry_id=entry_id,
        minor_version=1,
        options=options,
        pref_disable_new_entities=False,
        source="user",
        subentries_data=(),
        title="016 F3 listener probe",
        unique_id=None,
        version=1,
    )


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
    """With ENL_HVAC_MODE='as_idle', 'other' reports the last concrete
    mode and IDLE action. _last_mode is recorded by _set_attrs
    (construction runs it once; the test calls it again after each wire
    change, exactly as _handle_coordinator_update would on a real
    platform).

    016 F3 flipped this test off the direct _user_options set (015 §4
    recorded the direct-set as a workaround for finding F3): the option
    now arrives through the config entry like every real setup —
    make_climate seeds entry options BEFORE startup, exercising the
    USER_OPTIONS application for real. The property mapping under test
    is climate.py:193-195/227-228, which this exercises in full."""
    connector, entity = await make_climate(
        make_connector, options={"other_mode": "as_idle"}
    )
    assert connector._user_options[ENL_HVAC_MODE] == "as_idle"
    wire.mode = 0x43
    await refresh(connector)
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT
    wire.mode = 0x40
    await refresh(connector)
    # 'other' is excluded from _last_mode recording — the 015 review
    # round's mutation (d): without the exclusion this would store
    # 'other' and the as_idle read below would return it.
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT
    assert entity.hvac_mode == HVACMode.HEAT
    assert entity.hvac_action == HVACAction.IDLE


async def test_finding_unknown_mode_byte(wire, make_connector, caplog):
    """Finding F1 (015 §6, FIXED by 016): a 0xB0 byte outside
    DICT_41_MODES decodes to pychonet's _int fallback string
    'Invalid setting' (epc_functions.py:108). hvac_mode now guards its
    return against the HVACMode enum values: an unknown value warns
    once per DECODED STRING and reports OFF (the safe mapping — the
    user can re-assert a known mode). hvac_action shares the warn-once
    seen-set, so one unknown string yields at most ONE warning across
    both properties — a second read of the same string logs at debug.
    The OFF-mode/IDLE-action pairing is deliberate (review round 1
    follow-up 3): hvac_mode must return an HVACMode and IDLE is not
    one, while hvac_action's OFF stays reserved for status-OFF and the
    'off' decode. _last_mode keeps the last valid mode: the _set_attrs
    membership guard skips the raw string."""
    connector, entity = await make_climate(make_connector)
    wire.mode = 0x43  # heat — the last valid mode before the unknown byte
    await refresh(connector)
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    wire.mode = 0x50  # not in DICT_41_MODES
    await refresh(connector)
    assert connector.data[0xB0] == "Invalid setting"
    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action == HVACAction.IDLE
    # Shared seen-set: ONE warning TOTAL across the two properties, not
    # one per property (016 §4 review-round requirement).
    assert len(_climate_warnings(caplog)) == 1
    # A second read of the same value: debug, never a second warning.
    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action == HVACAction.IDLE
    assert len(_climate_warnings(caplog)) == 1
    # Warn-once is keyed on the DECODED STRING, not the byte: pychonet's
    # fallback returns 'Invalid setting' for every unknown byte
    # (epc_functions.py:108) and the raw byte is not reachable from the
    # entity, so a second distinct unknown byte is the same string —
    # already seen — and logs at debug (review round 1 follow-up 2).
    wire.mode = 0x51  # another unknown byte, same decode
    await refresh(connector)
    assert connector.data[0xB0] == "Invalid setting"
    assert entity.hvac_mode == HVACMode.OFF
    assert len(_climate_warnings(caplog)) == 1  # demoted to debug
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT  # guard skipped the raw string


async def test_f1_review_absent_mode_decode_is_silent(wire, make_connector, caplog):
    """016 review round 1 follow-up 1: status ON but no 0xB0 decode —
    0xB0 not in getmap, or read before the first poll — data.get returns
    None. Absence of data is not an unknown mode: hvac_mode returns OFF
    and hvac_action IDLE, both silently (no 'Unknown HVAC mode None'
    warning, not even a debug line). The pop mirrors T4's 0xBB trick —
    the Wire profile always answers 0xB0, so dropping the key is the
    only honest way to reach the absent-data shape offline."""
    connector, entity = await make_climate(make_connector)
    caplog.set_level(logging.DEBUG, logger=LOGGER)

    connector.data.pop(ENL_HVAC_MODE)

    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action == HVACAction.IDLE
    assert _climate_warnings(caplog) == []
    assert not [
        r
        for r in caplog.records
        if r.name == LOGGER and "Unknown HVAC mode" in r.getMessage()
    ]


# ---------------------------------------------------------------------------
# 016 F1 — the _set_attrs guard and the 'off' decode
# ---------------------------------------------------------------------------


async def test_f1_invalid_setting_not_recorded_as_idle(wire, make_connector):
    """016 F1 _set_attrs guard, in three steps (016 §4): an unknown byte
    alone cannot reach the as_idle path — it takes hvac_mode's else
    branch — so the guard is exercised through the pinned sequence:
    heat -> unknown -> 'other'. as_idle is set on _user_options
    directly: the F1 fix lands before F3 (§6 landing order), so the
    config-entry path is not live yet. Pre-fix, _set_attrs stored
    'Invalid setting' in _last_mode and the final as_idle read returned
    it verbatim."""
    connector, entity = await make_climate(make_connector)
    connector._user_options[ENL_HVAC_MODE] = "as_idle"
    wire.mode = 0x43  # heat
    await refresh(connector)
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT
    wire.mode = 0x50  # unknown byte -> 'Invalid setting'
    await refresh(connector)
    entity._set_attrs()
    # The membership guard skips the raw string: _last_mode survives.
    assert entity._last_mode == HVACMode.HEAT
    wire.mode = 0x40  # 'other'
    await refresh(connector)
    entity._set_attrs()
    assert entity.hvac_mode == HVACMode.HEAT  # as_idle returns the last valid mode
    assert entity.hvac_mode != "Invalid setting"


async def test_f1_off_decode_is_silent_and_unrecorded(wire, make_connector, caplog):
    """016 F1 'off' (0xB0 = 0xFF -> pychonet DICT_41_MODES 'off',
    HomeAirConditioner.py:39-48), status ON: hvac_mode accepts the
    legitimate decode silently (membership guard), hvac_action maps it
    to HVACAction.OFF (the new elif branch) — neither warns — and
    _set_attrs does NOT record 'off' in _last_mode (the exclusion
    list), so as_idle keeps returning the last running mode. Pre-fix
    hvac_action took the unknown branch (warning + IDLE) and 'off' was
    recorded, so both halves are red pre-fix."""
    connector, entity = await make_climate(make_connector)
    wire.mode = 0x43  # heat — the running mode 'off' replaces
    await refresh(connector)
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    wire.mode = 0xFF  # 'off' in pychonet's DICT_41_MODES
    await refresh(connector)
    assert connector.data[0xB0] == "off"
    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action == HVACAction.OFF
    assert _climate_warnings(caplog) == []  # silent acceptance
    entity._set_attrs()
    # 'off' is not recorded: _last_mode still holds the last running mode.
    assert entity._last_mode == HVACMode.HEAT


# ---------------------------------------------------------------------------
# 016 F3 — scalar option plumbing (entry path + update_listener)
# ---------------------------------------------------------------------------


async def test_f3_other_as_off_end_to_end(wire, make_connector):
    """016 F3 end-to-end: 'as_off' — the initial entry value every
    discovered entry carries — survives the config entry (the scalar
    marker's validation accepts it) — 'other' reports OFF/OFF, the
    default behaviour. Red pre-fix on the plumbing assertion: startup
    coerced the scalar to False."""
    connector, entity = await make_climate(
        make_connector, options={"other_mode": "as_off"}
    )
    assert connector._user_options[ENL_HVAC_MODE] == "as_off"
    wire.mode = 0x40  # 'other'
    await refresh(connector)
    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action == HVACAction.OFF


async def test_f3_update_listener_other_mode(wire, make_connector, fake_hass):
    """016 F3 second site: __init__.update_listener stored scalar entry
    values AS-IS (__init__.py:495-498) — 'bogus' landed in _user_options
    unvalidated. The shared resolve_user_option helper makes the
    listener agree with startup: 'bogus' -> False (the red pin; pre-fix
    it stores 'bogus'), while a valid 'as_idle' survives (the
    preserved-behaviour pin) and the as_idle read returns the last
    concrete mode with IDLE action.

    Harness: the real update_listener over the connector make_climate
    built, registered under real ConfigEntry ids (004 F1 pattern). The
    listener only touches connector._user_options and
    _update_option_func: the flag-list change detection returns False
    (the list resets each call, connectors.py:1019-1022) and
    _make_batch_request_flags returns None, so no reload fires."""
    connector, entity = await make_climate(make_connector)
    instance = {"instance": {"eojgc": 1, "eojcc": 0x30}, "echonetlite": connector}
    entry = _make_entry("f3-bogus", {"other_mode": "bogus"})
    fake_hass.data[DOMAIN][entry.entry_id] = [instance]
    assert await update_listener(fake_hass, entry) is None
    assert connector._user_options[ENL_HVAC_MODE] is False
    entry = _make_entry("f3-asidle", {"other_mode": "as_idle"})
    fake_hass.data[DOMAIN][entry.entry_id] = [instance]
    assert await update_listener(fake_hass, entry) is None
    assert connector._user_options[ENL_HVAC_MODE] == "as_idle"
    wire.mode = 0x43
    await refresh(connector)
    entity._set_attrs()
    assert entity._last_mode == HVACMode.HEAT
    wire.mode = 0x40
    await refresh(connector)
    entity._set_attrs()
    assert entity.hvac_mode == HVACMode.HEAT
    assert entity.hvac_action == HVACAction.IDLE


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
# 016 F4 — the horizontal list must not fall back to the vertical option
# ---------------------------------------------------------------------------


async def test_f4_horizontal_list_excludes_vertical_positions(
    make_connector, monkeypatch
):
    """016 F4: the ha_ui_swing fallback in the horizontal-swing derivation
    leaked vertical positions (AIRFLOW_VERT keys) into
    _attr_swing_horizontal_modes; async_set_swing_horizontal_mode routes
    unknown names to setAirflowHoriz, whose AIRFLOW_HORIZ lookup raises
    KeyError (HomeAirConditioner.py:538) — so the UI list offered a mode
    that could not be selected. Pre-fix the list below contains
    'upper'/'central' and selecting one raises KeyError: 'upper' (016
    §4's red). Post-fix: ha_ui_swing stays vertical-only (the T10 pin),
    the horizontal list falls through to the 0xA5 defaults, and every
    advertised horizontal mode routes and sets without raising."""
    connector, entity = await make_climate(
        make_connector, options={"ha_ui_swing": ["upper", "central"]}
    )
    # The vertical list takes ha_ui_swing (015 T10 pin — unchanged).
    assert entity._attr_swing_modes == ["upper", "central"]
    # The horizontal list contains no vertical positions: unset
    # swing_horiz falls through to the 0xA5 defaults + prepends.
    assert entity._attr_swing_horizontal_modes == [
        "vert-horiz",
        "horiz",
        "auto-horiz",
        *DEFAULT_SWING_HORIZ_MODES,
    ]
    # The KeyError path: selecting every advertised horizontal mode
    # (0xA1/0xA3/0xA5 routing) does not raise.
    tasks = _track_verify_tasks(connector, monkeypatch)
    for mode in entity._attr_swing_horizontal_modes:
        await entity.async_set_swing_horizontal_mode(mode)
    await asyncio.gather(*tasks)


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
