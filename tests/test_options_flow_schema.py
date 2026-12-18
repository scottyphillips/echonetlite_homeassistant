"""Proposal 013 (005 D3): OptionsFlowHandler schema-construction pins.

Harness notes (honest seams, per the 004/008 precedent):

- A real ``ConfigEntry`` is used (the ``test_unload_closure.py`` pattern);
  ``OptionsFlowHandler`` only reads ``.data`` and ``.options``.
- ``async_show_form`` / ``async_create_entry`` are captured with
  instance-level stubs: HA's form plumbing (``flow_id``, manager
  initialisation) is not under test, and bypassing it keeps the suite
  independent of ``FlowHandler`` internals.
- **Import order matters:** HA 2026.12 shadows ``voluptuous`` with
  probatio (``install_as_voluptuous()`` in ``homeassistant/__init__.py``).
  ``voluptuous`` must be imported *after* the homeassistant/integration
  imports so ``vol.Invalid`` resolves to the patched class — a stale
  binding will not catch the raised ``probatio.error.MultipleInvalid``
  (verified while drafting 013 rev 2).
- F6 (multi-instance ``ha_ui_swing`` default/options mix, 013 §4) was
  deliberately NOT pinned in 013 (a UI-blocking defect is not a contract
  to enshrine); it is now spec'd and fixed by proposal 017 — the R1-R6
  tests below pin the **fixed** contract.
"""

from types import SimpleNamespace

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.selector import SelectSelector
from pychonet.HomeAirConditioner import (
    ENL_AIR_HORZ,
    ENL_AIR_VERT,
    ENL_AUTO_DIRECTION,
    ENL_FANSPEED,
    ENL_HVAC_MODE,
    ENL_SWING_MODE,
)

from custom_components.echonetlite.config_flow import OptionsFlowHandler
from custom_components.echonetlite.const import (
    DOMAIN,
    FAN_SPEED_OPTIONS,
    TEMP_OPTIONS,
    USER_OPTIONS,
)

# Imported last on purpose — see the module docstring (probatio shadowing).
import voluptuous as vol

HVAC = 0x30
AIR_CLEANER = 0x35

# The setmap a real HVAC carries when the operation mode is settable:
# 0xB0 (ENL_HVAC_MODE) is the normal path, not an edge case (013 F4).
HVAC_SETMAP_FULL = [
    ENL_FANSPEED,
    ENL_AUTO_DIRECTION,
    ENL_SWING_MODE,
    ENL_AIR_VERT,
    ENL_AIR_HORZ,
    ENL_HVAC_MODE,
]

TEMP_FIELD_NAMES = [
    "min_temp_heat",
    "max_temp_heat",
    "min_temp_cool",
    "max_temp_cool",
    "min_temp_auto",
    "max_temp_auto",
]

MISC_FIELD_NAMES = {"force_polling", "super_energy", "batch_size_max"}


def _instance(eojcc, setmap, number=1):
    """A minimal discovered-instance dict — the handler reads only
    ``eojgc``/``eojcc``/``setmap`` (plus ``eojgc``/``eojcc`` for the
    MISC_OPTIONS list-default lookup)."""
    return {
        "host": "test-device.invalid",
        "eojgc": 1,
        "eojcc": eojcc,
        "eojci": number,
        "setmap": list(setmap),
    }


def _make_entry(instances, options=None):
    return ConfigEntry(
        data={"host": "test-device.invalid", "instances": instances},
        discovery_keys={},
        domain=DOMAIN,
        entry_id="d3-test",
        minor_version=1,
        options=options if options is not None else {},
        pref_disable_new_entities=False,
        source="user",
        subentries_data=(),
        title="D3 probe",
        unique_id=None,
        version=1,
    )


async def _run_step(handler, user_input=None):
    """Drive ``async_step_init``, capturing the HA-boundary calls."""
    captured = {}

    def _show_form(**kwargs):
        captured.update(kind="form", **kwargs)
        return {"type": "form"}

    def _create_entry(**kwargs):
        captured.update(kind="create", **kwargs)
        return {"type": "create-entry"}

    handler.async_show_form = _show_form
    handler.async_create_entry = _create_entry
    result = await handler.async_step_init(user_input)
    return captured, result


def _fields(schema):
    """``{name: SimpleNamespace(default, validator, required)}`` from the
    schema the flow built.

    voluptuous markers are not stable dict keys, so ``schema.schema`` is
    walked directly: the marker's ``.schema`` is the field name, the dict
    value is the field validator, and ``marker.default`` may be a factory
    lambda (voluptuous wraps plain defaults), hence the callable check.
    """
    out = {}
    for marker, validator in schema.schema.items():
        default = marker.default
        if callable(default):
            default = default()
        out[str(marker.schema)] = SimpleNamespace(
            default=default,
            validator=validator,
            required=isinstance(marker, vol.Required),
        )
    return out


def _selector_options(validator):
    """Option values of a select/multi-select selector, dicts unwrapped."""
    options = validator.config.get("options", [])
    return [o["value"] if isinstance(o, dict) else o for o in options]


@pytest.mark.asyncio
async def test_t1_hvac_full_setmap_fields_and_defaults():
    """013 T1: HVAC (0x01/0x30) with the full swing setmap incl. 0xB0.

    Pins: the 16-field set; the all-keys ``fan_settings`` default (dict
    branch, ``config_flow.py:529-533`` — surprising, 013 F5 side); the
    ``ha_ui_swing`` aggregation after the pop-list; the six Required temp
    fields with ``DEFAULT_CLIMATE_TEMPERATURES`` defaults; and the single
    ``other_mode`` dropdown (0xB0-in-setmap is the normal HVAC path, F4:
    the loop inserts the key, the dropdown block replaces only the
    validator). F6 (multi-instance mix) is deliberately not exercised.
    """
    entry = _make_entry([_instance(HVAC, HVAC_SETMAP_FULL)])
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    assert captured["kind"] == "form"
    schema = captured["data_schema"]
    fields = _fields(schema)

    assert set(fields) == {
        "fan_settings",
        "swing_mode",
        "auto_direction",
        "swing_vert",
        "swing_horiz",
        "ha_ui_swing",
        *TEMP_FIELD_NAMES,
        "other_mode",
        *MISC_FIELD_NAMES,
    }

    # fan_settings defaults to ALL option keys (dict branch), not [].
    assert fields["fan_settings"].default == list(FAN_SPEED_OPTIONS)

    # ha_ui_swing: merged swing keys minus the pop-list (ENL_AIR_VERT is
    # in the setmap, so the _ha_ui_swing_choices helper pops; a single
    # instance's list IS the common list).
    popped = {
        "auto",
        "non-auto",
        "auto-horiz",
        "not-used",
        "horiz",
        "vert-horiz",
    }
    expected = {
        "vert",
        "auto-vert",
        "upper",
        "upper-central",
        "central",
        "lower-central",
        "lower",
    }
    assert set(fields["ha_ui_swing"].default) == expected
    # Selector behaviour (cv.multi_select returns the validator callable,
    # not a selector instance — probe membership behaviourally): expected
    # keys validate, popped keys are rejected.
    swing_validator = fields["ha_ui_swing"].validator
    for value in expected:
        swing_validator([value])
    for value in popped:
        with pytest.raises(vol.Invalid):
            swing_validator([value])

    # Temperature fields: vol.Required with DEFAULT_CLIMATE_TEMPERATURES
    # defaults; the table itself must agree (drift guard).
    temp_defaults = {
        "min_temp_heat": 16,
        "max_temp_heat": 30,
        "min_temp_cool": 18,
        "max_temp_cool": 27,
        "min_temp_auto": 16,
        "max_temp_auto": 30,
    }
    for name, default in temp_defaults.items():
        assert fields[name].required, f"{name} should be vol.Required"
        assert fields[name].default == default
        assert TEMP_OPTIONS[name]["default"] == default

    # other_mode: exactly ONE field (the dict.update keeps the original
    # key — F4), a dropdown, default "as_off".
    other_mode_markers = [
        marker
        for marker, _ in schema.schema.items()
        if str(marker.schema) == "other_mode"
    ]
    assert len(other_mode_markers) == 1
    assert isinstance(fields["other_mode"].validator, SelectSelector)
    assert fields["other_mode"].default == "as_off"
    assert _selector_options(fields["other_mode"].validator) == [
        o["value"] for o in USER_OPTIONS[ENL_HVAC_MODE]["option_list"]
    ]

    # Behavioural defaults: the schema validates its own defaults.
    defaults = schema({})
    assert defaults["other_mode"] == "as_off"
    assert defaults["force_polling"] is False
    assert defaults["super_energy"] is True
    assert defaults["batch_size_max"] == 10


@pytest.mark.asyncio
async def test_t2_hvac_minimal_setmap_has_no_swing_fields():
    """013 T2: only ENL_FANSPEED in the setmap — ha_swing_list stays
    empty (:509-513), so no swing fields and no ha_ui_swing; the rest of the
    HVAC branch (temps, other_mode, misc) is unconditional."""
    entry = _make_entry([_instance(HVAC, [ENL_FANSPEED])])
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    fields = _fields(captured["data_schema"])

    for absent in (
        "swing_mode",
        "auto_direction",
        "swing_vert",
        "swing_horiz",
        "ha_ui_swing",
    ):
        assert absent not in fields, f"{absent} should not be built"

    assert "fan_settings" in fields
    for name in TEMP_FIELD_NAMES:
        assert name in fields
    assert "other_mode" in fields
    assert MISC_FIELD_NAMES <= set(fields)


@pytest.mark.asyncio
async def test_t2b_swing_without_air_vert_keeps_every_key():
    """013 T2b (rev 2): swing opcodes present but ENL_AIR_VERT absent —
    the pop-list in the _ha_ui_swing_choices helper is skipped, so ALL 8
    merged keys survive, including the ones T1's pop removes."""
    entry = _make_entry([_instance(HVAC, [ENL_SWING_MODE, ENL_AUTO_DIRECTION])])
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    fields = _fields(captured["data_schema"])

    expected = {
        "vert",
        "horiz",
        "vert-horiz",
        "not-used",
        "auto",
        "non-auto",
        "auto-vert",
        "auto-horiz",
    }
    assert set(fields["ha_ui_swing"].default) == expected
    # Behavioural: all 8 keys validate; a key outside the merged set (the
    # vertical-airflow "upper") is rejected.
    swing_validator = fields["ha_ui_swing"].validator
    for value in expected:
        swing_validator([value])
    with pytest.raises(vol.Invalid):
        swing_validator(["upper"])


@pytest.mark.asyncio
async def test_t3_air_cleaner_minimal_fields_and_empty_default():
    """013 T3: AirCleaner (0x01/0x35) — only the setmap-hit USER_OPTIONS
    fields plus misc; fan_settings defaults to [] (:570), the asymmetry
    against T1's all-keys default is pinned as current behaviour (F5)."""
    entry = _make_entry([_instance(AIR_CLEANER, [ENL_FANSPEED])])
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    schema = captured["data_schema"]
    fields = _fields(schema)

    assert set(fields) == {"fan_settings", *MISC_FIELD_NAMES}
    assert fields["fan_settings"].default == []
    assert schema({})["fan_settings"] == []


@pytest.mark.asyncio
async def test_t4_stored_options_override_table_defaults():
    """013 T4: every default reads the entry's stored options first
    (:514-522, :550, :571-572, :589-590, :657)."""
    options = {
        "fan_settings": ["high"],
        "min_temp_heat": 20,
        "other_mode": "as_idle",
        "ha_ui_swing": ["vert"],
        "force_polling": True,
    }
    entry = _make_entry([_instance(HVAC, HVAC_SETMAP_FULL)], options=options)
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    schema = captured["data_schema"]
    fields = _fields(schema)

    assert fields["fan_settings"].default == ["high"]
    assert fields["min_temp_heat"].default == 20
    assert fields["other_mode"].default == "as_idle"
    assert fields["ha_ui_swing"].default == ["vert"]
    assert fields["force_polling"].default is True

    # Behavioural: the overrides validate against the same schema.
    defaults = schema({})
    assert defaults["min_temp_heat"] == 20
    assert defaults["other_mode"] == "as_idle"


@pytest.mark.asyncio
async def test_t5_misc_option_resolution():
    """013 T5: MISC_OPTIONS (:631-660). super_energy's list default goes
    through the per-instance ENABLE_SUPER_ENERGY_DEFAULT lookup — the
    table is currently empty (const.py:1339-1344), so the fallback True
    (:649-650) is the shipped outcome. batch_size_max coerces and range-checks;
    force_polling is a plain bool."""
    entry = _make_entry([_instance(HVAC, HVAC_SETMAP_FULL)])
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    fields = _fields(captured["data_schema"])

    assert fields["super_energy"].default is True
    assert fields["force_polling"].default is False
    assert fields["batch_size_max"].default == 10

    bsm = fields["batch_size_max"].validator
    assert bsm("12") == 12
    for bad in (0, 31):
        with pytest.raises(vol.Invalid):
            bsm(bad)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", TEMP_FIELD_NAMES)
async def test_t5b_temperature_fields_enforce_ranges(name):
    """013 T5 (rev 2): one value below min and one above max per
    TEMP_OPTIONS bound raises Invalid; the bounds themselves validate."""
    entry = _make_entry([_instance(HVAC, HVAC_SETMAP_FULL)])
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    validator = _fields(captured["data_schema"])[name].validator
    lo, hi = TEMP_OPTIONS[name]["min"], TEMP_OPTIONS[name]["max"]

    assert validator(lo) == lo
    assert validator(hi) == hi
    for bad in (lo - 1, hi + 1):
        with pytest.raises(vol.Invalid):
            validator(bad)


@pytest.mark.asyncio
async def test_t6_submit_path_creates_entry():
    """013 T6: user_input present → async_create_entry with title="" and
    the submitted data (:662-665); no form is shown."""
    entry = _make_entry([_instance(HVAC, HVAC_SETMAP_FULL)])
    handler = OptionsFlowHandler(entry)
    user_input = {"force_polling": True, "batch_size_max": 5}

    captured, _ = await _run_step(handler, user_input)

    assert captured["kind"] == "create"
    assert captured["title"] == ""
    assert captured["data"] == user_input
    assert handler._data == user_input


@pytest.mark.asyncio
async def test_t6_no_instances_still_shows_misc_form():
    """013 T6 (rev 2 / F3): instances=[] — no device branch runs, but the
    not-any(data_schema_structure) short-circuit (:662) never fires
    because MISC_OPTIONS always contributes three fields."""
    entry = _make_entry([])
    captured, _ = await _run_step(OptionsFlowHandler(entry))

    assert captured["kind"] == "form"
    fields = _fields(captured["data_schema"])
    assert set(fields) == MISC_FIELD_NAMES


# --- Proposal 017: multi-instance ha_ui_swing (013 F6) ---------------------
#
# The option is per entry but applied to every HVAC entity, so the allowed
# choices are the INTERSECTION of the per-instance lists (017 §2) and the
# default is clamped to those choices. cv.multi_select returns the
# validator callable (013 rev 3), so the allowed set is probed
# behaviourally.


# Choices of one [A3, A4] instance after the pop-list (T1's set minus the
# horizontal keys), and of one [A3]-only instance (T2b's swing keys minus
# auto-*): the two lists intersect in 'vert' only.
_A3A4_ORDER = [
    "vert",
    "upper",
    "upper-central",
    "central",
    "lower-central",
    "lower",
]
_A3A4_KEYS = set(_A3A4_ORDER)
_A3_KEYS = {"not-used", "vert", "horiz", "vert-horiz"}
_OUTSIDE_INTERSECTION = (_A3A4_KEYS | _A3_KEYS) - {"vert"}


def _assert_swing_field(fields, allowed):
    """Shared probes: default ⊆ allowed; every allowed key validates and
    every other known key is rejected (behavioural membership check)."""
    validator = fields["ha_ui_swing"].validator
    assert set(fields["ha_ui_swing"].default) <= allowed
    for value in allowed:
        validator([value])
    for value in _OUTSIDE_INTERSECTION - allowed:
        with pytest.raises(vol.Invalid):
            validator([value])


@pytest.mark.asyncio
async def test_r1_multi_instance_swing_intersection():
    """017 R1: instances [A3, A4] then [A3], options={} — the form's own
    default must validate (pre-fix: dict.update kept instance 1's default
    and instance 2's validator, so schema({}) raised and the user could
    not save). Allowed choices are the intersection: {'vert'} only."""
    instances = [
        _instance(HVAC, [ENL_SWING_MODE, ENL_AIR_VERT]),
        _instance(HVAC, [ENL_SWING_MODE], number=2),
    ]
    entry = _make_entry(instances)
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    schema = captured["data_schema"]
    fields = _fields(schema)

    defaults = schema({})  # must not raise
    assert defaults["ha_ui_swing"] == ["vert"]
    _assert_swing_field(fields, {"vert"})


@pytest.mark.asyncio
async def test_r2_multi_instance_swing_order_swapped():
    """017 R2: same instances in the opposite order — the failure is
    order-independent (017 §1), so the fixed contract must be too."""
    instances = [
        _instance(HVAC, [ENL_SWING_MODE]),
        _instance(HVAC, [ENL_SWING_MODE, ENL_AIR_VERT], number=2),
    ]
    entry = _make_entry(instances)
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    schema = captured["data_schema"]
    fields = _fields(schema)

    defaults = schema({})  # must not raise
    assert defaults["ha_ui_swing"] == ["vert"]
    _assert_swing_field(fields, {"vert"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        (["vert", "bogus"], ["vert"]),  # stale key clamped away (017 D2)
        (["bogus"], []),  # clamps to empty, stays empty (017 D2)
        # A hand-edited scalar is NOT a list — treated as unset, so the
        # full default (017 §2.3 / 016 F3 hardening). Without the
        # isinstance guard the string would iterate char-by-char and
        # silently clamp to [].
        ("vert", _A3A4_ORDER),
    ],
)
async def test_r3_stale_saved_keys_clamped(saved, expected):
    """017 R3: single instance, a saved ha_ui_swing containing a key no
    longer offered — pre-fix the default dead-ended the form even with
    one instance; post-fix the default is clamped to the allowed keys.
    The third case pins the isinstance(saved, list) guard: a scalar is
    treated as unset, not clamped (review round: removing the guard
    would otherwise pass R1-R6)."""
    entry = _make_entry(
        [_instance(HVAC, [ENL_SWING_MODE, ENL_AIR_VERT])],
        options={"ha_ui_swing": saved},
    )
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    schema = captured["data_schema"]
    fields = _fields(schema)

    defaults = schema({})  # must not raise
    assert fields["ha_ui_swing"].default == expected
    assert defaults["ha_ui_swing"] == expected


@pytest.mark.asyncio
async def test_r4_disjoint_instances_omit_field():
    """017 R4: an 0xA1-only and an 0xA4-only instance share no choices —
    the intersection is empty, so ha_ui_swing is not offered at all
    (climate derives each device's own list when the option is unset)."""
    instances = [
        _instance(HVAC, [ENL_AUTO_DIRECTION]),
        _instance(HVAC, [ENL_AIR_VERT], number=2),
    ]
    entry = _make_entry(instances)
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    fields = _fields(captured["data_schema"])

    assert "ha_ui_swing" not in fields


@pytest.mark.asyncio
async def test_r5_explicit_empty_saved_stays_empty():
    """017 R5 (guard): an explicitly saved [] is a list — it stays [],
    it does not fall back to all allowed keys."""
    entry = _make_entry(
        [_instance(HVAC, HVAC_SETMAP_FULL)],
        options={"ha_ui_swing": []},
    )
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    schema = captured["data_schema"]
    fields = _fields(schema)

    assert fields["ha_ui_swing"].default == []
    assert schema({})["ha_ui_swing"] == []


@pytest.mark.asyncio
async def test_r6_instance_without_swing_does_not_constrain():
    """017 R6 (guard): one instance carries no swing opcodes at all —
    it must not constrain the intersection; the field equals the other
    instance's single-instance field. Verified safe at the consumer
    (017 §2, review round): EchonetClimate only enables the SWING_MODE
    feature when 0xA4 or 0xA3 is settable (climate.py:141-144), so that
    instance's swing control is never offered in the UI even though
    update_option_listener applies the saved list verbatim to its
    _attr_swing_modes (climate.py:524-532)."""
    instances = [
        _instance(HVAC, [ENL_FANSPEED]),
        _instance(HVAC, [ENL_SWING_MODE, ENL_AIR_VERT], number=2),
    ]
    entry = _make_entry(instances)
    captured, _ = await _run_step(OptionsFlowHandler(entry))
    fields = _fields(captured["data_schema"])

    assert set(fields["ha_ui_swing"].default) == _A3A4_KEYS
    _assert_swing_field(fields, _A3A4_KEYS)


@pytest.mark.asyncio
async def test_r7_disjoint_submit_drops_stale_option():
    """017 review round (nit): with an empty intersection the field is
    omitted, and the submit path replaces the entry's options wholesale
    — a previously saved ha_ui_swing is dropped, not carried over. The
    value cannot be valid for the entry, so clearing it is the intended
    outcome (017 §3); no migration."""
    instances = [
        _instance(HVAC, [ENL_AUTO_DIRECTION]),
        _instance(HVAC, [ENL_AIR_VERT], number=2),
    ]
    entry = _make_entry(instances, options={"ha_ui_swing": ["vert"]})
    handler = OptionsFlowHandler(entry)
    user_input = {"force_polling": True}

    captured, _ = await _run_step(handler, user_input)

    assert captured["kind"] == "create"
    assert captured["data"] == user_input  # no ha_ui_swing key survives
