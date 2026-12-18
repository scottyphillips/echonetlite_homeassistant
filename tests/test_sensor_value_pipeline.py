"""Processor-level tests for the sensor value pipeline (proposal 008, 005 D4).

Tests-only: pins the current behaviour of the ValueProcessor chain in
custom_components/echonetlite/sensor.py; no production file is modified. Per
the 005 rev 2 review guidance this batch tests the processors directly —
plain dataclasses, no Wire. S5 (rev 2, PR #294 review) drives the real
get_attr_native_value unbound on a minimal stub — the P4 pattern — no
entity construction. Suspected defects found
while pinning (F1 optional-multiplier invalidation, F3 length-guard scope)
are flagged in docstrings and recorded report-only in the proposal.
Baseline: master bf0d3bc. Run from the repo root:

    .venv/bin/python -m pytest tests/test_sensor_value_pipeline.py -v
"""

from types import SimpleNamespace

import pytest
from homeassistant.components.sensor.const import SensorDeviceClass

from custom_components.echonetlite.const import (
    CONF_ICON,
    CONF_ICON_NEGATIVE,
    CONF_ICON_POSITIVE,
    CONF_ICON_ZERO,
    CONF_MULTIPLIER,
    CONF_MULTIPLIER_OPCODE,
    CONF_MULTIPLIER_OPTIONAL_OPCODE,
    CONF_TYPE,
)
from custom_components.echonetlite.sensor import (
    EchonetSensor,
    ExtractionProcessor,
    IconProcessor,
    MultiplierProcessor,
    NormalizationProcessor,
    ProcessingContext,
)


def _context(
    raw_value,
    current_value,
    attributes=None,
    coordinator_data=None,
    get_map=None,
    op_code=0xE0,
):
    """A ProcessingContext shaped like get_attr_native_value builds it
    (sensor.py:537-543): raw and current both start from the coordinator
    payload. The coordinator is a plain stand-in — only MultiplierProcessor
    touches it (``.data`` and ``._getPropertyMap``; the get map defaults to
    empty, i.e. nothing implemented)."""
    return ProcessingContext(
        raw_value=raw_value,
        current_value=current_value,
        attributes={} if attributes is None else attributes,
        coordinator=SimpleNamespace(
            data={} if coordinator_data is None else coordinator_data,
            _getPropertyMap=[] if get_map is None else get_map,
        ),
        op_code=op_code,
    )


# ---------------------------------------------------------------------------
# S1 — ExtractionProcessor (sensor.py:104-124)
# Reads context.raw_value; "dict_key"/"accessor_lambda"/"accessor_index" are
# literal attribute names here (not const.py entries).
# ---------------------------------------------------------------------------


def test_extraction_dict_key_pulls_member():
    payload = {"electric_energy_kwh": 12.5, "current_r_phase_a": 3}
    ctx = _context(payload, payload, {"dict_key": "electric_energy_kwh"})
    assert ExtractionProcessor().process(ctx).current_value == 12.5


def test_extraction_dict_key_missing_member_is_none():
    ctx = _context({"a": 1}, None, {"dict_key": "b"})
    assert ExtractionProcessor().process(ctx).current_value is None


@pytest.mark.parametrize("payload", [5, "text", [1, 2], 12.5])
def test_extraction_dict_key_on_non_mapping_is_none(payload):
    # hasattr(val, "get") gate (sensor.py:112): anything without .get -> None.
    ctx = _context(payload, None, {"dict_key": "a"})
    assert ExtractionProcessor().process(ctx).current_value is None


def test_extraction_accessor_lambda_called_with_payload_and_index():
    calls = []

    def array_lambda(value, index):
        calls.append((value, index))
        return value["values"][index] if index < value["range"] else None

    payload = {"values": [10, 20, 30], "range": 3}
    ctx = _context(
        payload, payload, {"accessor_lambda": array_lambda, "accessor_index": 1}
    )
    assert ExtractionProcessor().process(ctx).current_value == 20
    assert calls == [(payload, 1)]


def test_extraction_accessor_with_none_raw_is_none_and_lambda_not_called():
    # Guard at sensor.py:117-123: EPC data may be absent after a skipped
    # batch, and the lambda must never see None.
    calls = []

    def spy(value, index):
        calls.append(index)
        return "should-not-happen"

    ctx = _context(None, None, {"accessor_lambda": spy, "accessor_index": 0})
    assert ExtractionProcessor().process(ctx).current_value is None
    assert calls == []


def test_extraction_dict_key_wins_over_accessor_lambda():
    # elif precedence (sensor.py:111-123): dict_key is checked first.
    ctx = _context(
        {"a": 1},
        None,
        {
            "dict_key": "a",
            "accessor_lambda": lambda v, i: "lambda",
            "accessor_index": 0,
        },
    )
    assert ExtractionProcessor().process(ctx).current_value == 1


def test_extraction_without_keys_passes_current_through():
    # Neither branch matches: raw_value is never consulted.
    ctx = _context("ignored-raw", 42, {})
    assert ExtractionProcessor().process(ctx).current_value == 42


# ---------------------------------------------------------------------------
# S2 — MultiplierProcessor (sensor.py:137-176)
# Reads context.current_value, context.coordinator.data and — since 009
# review round 3 — context.coordinator._getPropertyMap.
# ---------------------------------------------------------------------------


def test_multiplier_direct_uses_shipped_kwh_scale():
    # 0.001 is the shipping cumulative-power multiplier (const.py:132).
    ctx = _context(1234, 1234, {CONF_MULTIPLIER: 0.001})
    assert MultiplierProcessor().process(ctx).current_value == pytest.approx(1.234)


def test_multiplier_direct_int_is_exact():
    ctx = _context(7, 7, {CONF_MULTIPLIER: 10})
    assert MultiplierProcessor().process(ctx).current_value == 70


@pytest.mark.parametrize("value", ["5", None, [1, 2], {"a": 1}])
def test_multiplier_non_numeric_passes_through(value):
    # isinstance(val, (int, float)) gate (sensor.py:142-143): non-numerics
    # are returned untouched even with multipliers configured.
    ctx = _context(
        value,
        value,
        {CONF_MULTIPLIER: 2, CONF_MULTIPLIER_OPCODE: 0xE1},
        coordinator_data={0xE1: 10},
    )
    assert MultiplierProcessor().process(ctx).current_value is value


def test_multiplier_opcode_present_scales():
    ctx = _context(5, 5, {CONF_MULTIPLIER_OPCODE: 0xE1}, coordinator_data={0xE1: 1000})
    assert MultiplierProcessor().process(ctx).current_value == 5000


@pytest.mark.parametrize("data", [{}, {0xE1: None}])
def test_multiplier_required_opcode_missing_or_none_invalidates(data):
    # sensor.py:159-169: a required multiplier that is absent — or present
    # but None — nulls the reading.
    ctx = _context(5, 5, {CONF_MULTIPLIER_OPCODE: 0xE1}, coordinator_data=data)
    assert MultiplierProcessor().process(ctx).current_value is None


@pytest.mark.parametrize("data", [{}, {0xD3: None}])
def test_multiplier_optional_opcode_missing_is_treated_as_one(data):
    """Proposal 009 (fixes 008 finding F1): an absent 'optional' multiplier
    is treated as a coefficient of 1, not an invalidation — APPENDIX Release
    R rev.4, Coefficient (EPC=0xD3): "If this property is not implemented,
    the coefficient shall be treated as 1". The shipping 0x88 low-voltage
    meter pairs 0xE1 (required) with 0xD3 (optional) — const.py:1070-1071,
    1080-1081 — so meters without 0xD3 must still report their E0/E3 energy
    readings. 008 §5.2 anticipated this pin being consciously updated by
    the fix. The stub's default empty get map keeps this the "not
    implemented" case — the companion pin below covers "implemented but
    not received"."""
    ctx = _context(5, 5, {CONF_MULTIPLIER_OPTIONAL_OPCODE: 0xD3}, coordinator_data=data)
    assert MultiplierProcessor().process(ctx).current_value == 5


@pytest.mark.parametrize("data", [{}, {0xD3: None}])
def test_multiplier_optional_opcode_in_get_map_missing_invalidates(data):
    """009 review round 3 (PR #295): "not implemented" and "not received"
    are not the same. The spec's coefficient-1 fallback covers a property
    the meter does not implement; when 0xD3 is in the coordinator's get
    map the meter implements it, so an absent value means the read failed
    or was incomplete. Falling back to ×1 there would report energy 10×
    low (say, for a coefficient of 10) and jump when 0xD3 finally
    arrives — a spike in Home Assistant's long-term statistics. Invalidate
    instead."""
    ctx = _context(
        5,
        5,
        {CONF_MULTIPLIER_OPTIONAL_OPCODE: 0xD3},
        coordinator_data=data,
        get_map=[0xD3],
    )
    assert MultiplierProcessor().process(ctx).current_value is None


def test_multiplier_optional_opcode_present_scales():
    ctx = _context(
        5, 5, {CONF_MULTIPLIER_OPTIONAL_OPCODE: 0xD3}, coordinator_data={0xD3: 3}
    )
    assert MultiplierProcessor().process(ctx).current_value == 15


def test_multiplier_direct_and_opcode_compose():
    ctx = _context(
        5,
        5,
        {CONF_MULTIPLIER: 2, CONF_MULTIPLIER_OPCODE: 0xE1},
        coordinator_data={0xE1: 10},
    )
    assert MultiplierProcessor().process(ctx).current_value == 100


def test_multiplier_required_missing_short_circuits_before_optional():
    # The loop returns on the first missing key (sensor.py:159-169), so the
    # optional opcode is never consulted when the required one is missing.
    ctx = _context(
        5,
        5,
        {CONF_MULTIPLIER_OPCODE: 0xE1, CONF_MULTIPLIER_OPTIONAL_OPCODE: 0xD3},
        coordinator_data={0xD3: 3},
    )
    assert MultiplierProcessor().process(ctx).current_value is None


@pytest.mark.parametrize("data", [{}, {0xD3: 3}, {0xD3: None}, {0xE1: None, 0xD3: 3}])
def test_multiplier_shipping_pair_required_missing_stays_none(data):
    """009 guard (PR #295 review): the optional-coefficient fallback must
    never leak into the required path. With the shipping 0x88 E0/E3 pair
    (const.py:1070-1071: required 0xE1 + optional 0xD3), a missing/None
    0xE1 keeps returning None however 0xD3 looks — otherwise energy
    readings could be reported at the wrong scale. Passes pre- and
    post-fix by design: it guards the fix's required-side semantics."""
    ctx = _context(
        5,
        5,
        {CONF_MULTIPLIER_OPCODE: 0xE1, CONF_MULTIPLIER_OPTIONAL_OPCODE: 0xD3},
        coordinator_data=data,
    )
    assert MultiplierProcessor().process(ctx).current_value is None


# ---------------------------------------------------------------------------
# S3 — NormalizationProcessor (sensor.py:158-189)
# Reads context.current_value; CONF_TYPE ("type") selects the branch.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "device_class", [SensorDeviceClass.TEMPERATURE, SensorDeviceClass.HUMIDITY]
)
@pytest.mark.parametrize("sentinel", [126, 253])
def test_normalization_temp_humidity_sentinels_are_none(device_class, sentinel):
    ctx = _context(sentinel, sentinel, {CONF_TYPE: device_class})
    assert NormalizationProcessor().process(ctx).current_value is None


def test_normalization_float_sentinel_matches_int():
    # `val in [126, 253]` compares by ==, so 126.0 hits the sentinel branch.
    ctx = _context(126.0, 126.0, {CONF_TYPE: SensorDeviceClass.TEMPERATURE})
    assert NormalizationProcessor().process(ctx).current_value is None


@pytest.mark.parametrize(
    "device_class", [SensorDeviceClass.TEMPERATURE, SensorDeviceClass.HUMIDITY]
)
def test_normalization_ordinary_temp_humidity_unchanged(device_class):
    ctx = _context(25.5, 25.5, {CONF_TYPE: device_class})
    assert NormalizationProcessor().process(ctx).current_value == 25.5


def test_normalization_power_underflow_maps_to_one():
    ctx = _context(65534, 65534, {CONF_TYPE: SensorDeviceClass.POWER})
    assert NormalizationProcessor().process(ctx).current_value == 1


def test_normalization_power_other_values_unchanged():
    ctx = _context(500, 500, {CONF_TYPE: SensorDeviceClass.POWER})
    assert NormalizationProcessor().process(ctx).current_value == 500


def test_normalization_none_early_return():
    ctx = _context(None, None, {CONF_TYPE: SensorDeviceClass.TEMPERATURE})
    assert NormalizationProcessor().process(ctx).current_value is None


def test_normalization_generic_numeric_unchanged():
    ctx = _context(12.5, 12.5, {CONF_TYPE: SensorDeviceClass.ENERGY})
    assert NormalizationProcessor().process(ctx).current_value == 12.5


@pytest.mark.parametrize(
    "text,expected",
    [("x" * 254, "x" * 254), ("x" * 255, None)],
    ids=["254-chars-kept", "255-chars-none"],
)
def test_normalization_generic_length_guard(text, expected):
    # len(str(val)) < 255 (sensor.py:184-187), no device class -> generic.
    ctx = _context(text, text, {})
    assert NormalizationProcessor().process(ctx).current_value == expected


@pytest.mark.parametrize(
    "device_class",
    [
        SensorDeviceClass.TEMPERATURE,
        SensorDeviceClass.HUMIDITY,
        SensorDeviceClass.POWER,
    ],
)
def test_normalization_length_guard_unreachable_for_classed_branches(device_class):
    """OBSERVATION F3 (report-only, proposal 008): the 255-char guard sits
    in the generic elif chain (sensor.py:181-187) *after* the
    temperature/humidity/power branches, so those classes never get the
    guard — a 300-char string is returned unchanged. Pins the current
    scoping of the guard."""
    text = "x" * 300
    ctx = _context(text, text, {CONF_TYPE: device_class})
    assert NormalizationProcessor().process(ctx).current_value == text


# ---------------------------------------------------------------------------
# S4 — IconProcessor (sensor.py:192-211)
# Reads context.current_value; mutates context.attributes in place.
# ---------------------------------------------------------------------------

_ICON_ATTRS = {
    CONF_ICON_POSITIVE: "mdi:arrow-up",
    CONF_ICON_NEGATIVE: "mdi:arrow-down",
    CONF_ICON_ZERO: "mdi:minus",
}


@pytest.mark.parametrize(
    "value,expected",
    [
        (5, "mdi:arrow-up"),
        (-5, "mdi:arrow-down"),
        (0, "mdi:minus"),
        (2.5, "mdi:arrow-up"),
        (-2.5, "mdi:arrow-down"),
        (0.0, "mdi:minus"),
        (-0.0, "mdi:minus"),  # neither > 0 nor < 0 -> zero branch
    ],
)
def test_icon_sign_branches(value, expected):
    attrs = dict(_ICON_ATTRS)
    ctx = _context(value, value, attrs)
    out = IconProcessor().process(ctx)
    assert out.attributes[CONF_ICON] == expected


def test_icon_mutates_attributes_in_place():
    """The processor returns the same context and mutates the same attrs
    dict. The processor-level contract is unchanged by 018: IconProcessor
    still mutates the dict it is given. What changed is the entity side —
    pre-018 the mutation never surfaced (EchonetSensor snapshotted
    _attr_icon once at init and nothing re-read it, so the dynamic icon
    was dead code as wired); 018 copies the attrs dict per entity and
    adds an icon property that re-reads it, so the mutation now reaches
    the entity (pinned by tests/test_sensor_icon_entity.py G1/G2)."""
    attrs = dict(_ICON_ATTRS)
    ctx = _context(-5, -5, attrs)
    out = IconProcessor().process(ctx)
    assert out is ctx
    assert out.attributes is attrs
    assert attrs[CONF_ICON] == "mdi:arrow-down"


@pytest.mark.parametrize("value", [None, "5", [1]])
def test_icon_non_numeric_or_none_untouched(value):
    attrs = dict(_ICON_ATTRS)
    ctx = _context(value, value, attrs)
    IconProcessor().process(ctx)
    assert CONF_ICON not in attrs


def test_icon_without_positive_key_untouched():
    # The gate (sensor.py:199-203) requires CONF_ICON_POSITIVE in attrs.
    attrs = {CONF_ICON_NEGATIVE: "mdi:arrow-down", CONF_ICON_ZERO: "mdi:minus"}
    ctx = _context(5, 5, attrs)
    IconProcessor().process(ctx)
    assert CONF_ICON not in attrs


# ---------------------------------------------------------------------------
# S5 — Pipeline composition: the real get_attr_native_value (sensor.py:527-557)
# driven unbound on a minimal stub, as P4 did for the unique-id builders
# (test_pure_functions.py:41-56). No entity is constructed; the stub carries
# exactly what the method touches: _op_code, _sensor_attributes and
# coordinator.data.
# ---------------------------------------------------------------------------


def _sensor_stub(data, attributes, op_code=0xE0):
    """Minimal offline stand-in: get_attr_native_value only touches
    self._op_code, self._sensor_attributes and self.coordinator.data /
    ._getPropertyMap (the latter is never reached by these tests — no
    opcode multiplier configured — but the stub mirrors the real
    coordinator's shape)."""
    return SimpleNamespace(
        _op_code=op_code,
        _sensor_attributes=attributes,
        coordinator=SimpleNamespace(data=data, _getPropertyMap=[]),
    )


def test_pipeline_dict_key_multiplier_then_icon():
    attrs = {
        "dict_key": "p",
        CONF_MULTIPLIER: 2,
        **_ICON_ATTRS,
    }
    stub = _sensor_stub({0xE0: {"p": -3}}, attrs)
    assert EchonetSensor.get_attr_native_value(stub) == -6
    assert attrs[CONF_ICON] == "mdi:arrow-down"


def test_pipeline_sentinel_is_normalised_after_extraction():
    # Normalisation must see the *extracted* 126 (sentinel -> None), not
    # the raw dict — pinning that extraction runs first. The icon triplet
    # is present so the "icon stage skipped" assertion can actually fail:
    # with the stages reordered, the icon stage would see 126 and set it.
    attrs = {"dict_key": "t", CONF_TYPE: SensorDeviceClass.TEMPERATURE, **_ICON_ATTRS}
    stub = _sensor_stub({0xE0: {"t": 126}}, attrs)
    assert EchonetSensor.get_attr_native_value(stub) is None
    assert CONF_ICON not in attrs


def test_pipeline_missing_op_code_returns_none():
    # The real guard at sensor.py:533-534 — never reachable through a
    # local copy of the stage list (PR #294 review).
    stub = _sensor_stub({}, {CONF_TYPE: SensorDeviceClass.TEMPERATURE})
    assert EchonetSensor.get_attr_native_value(stub) is None
