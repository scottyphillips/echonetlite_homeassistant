"""Guard + behaviour pins for the climate entity's deprecated-member removal
(proposal 010, issue #284).

HA 2026.12 deprecates `current_temperature`, `target_temperature` and
`temperature_unit` (plus their `_attr_` storage forms) in favour of the
`native_*` members; removal lands in HA 2027.11 (core #184835/#185984).
Declaring a deprecated member in a ClimateEntity subclass is exactly what
triggers the reporter's warnings, so G1 pins the *absence* of the deprecated
declarations and B1-B3 pin that the implementations survive the move into
the `native_*` properties.

Offline by construction: class-level introspection plus unbound-stub calls
(the 008 S5 / P4 pattern) — no Wire, no hass, no entity construction.
Pre-fix every test in the G1/B3 group is red on master `9375cee`: the
deprecated overrides are still declared, and `_normalize_settemp` still
reads the deprecated `_attr_target_temperature`. B1/B2 are red pre-fix too
because the `native_*` properties merely delegate to `self.current_temperature`
/ `self.target_temperature`, which the minimal stub does not carry.

Baseline: master `9375cee`. Run from the repo root:

    .venv/bin/python -m pytest tests/test_climate_deprecated_members.py -v
"""

import inspect
import re
from types import SimpleNamespace

from pychonet.HomeAirConditioner import ENL_HVAC_ROOM_TEMP, ENL_HVAC_SET_TEMP

from custom_components.echonetlite.climate import EchonetClimate

# ---------------------------------------------------------------------------
# G1 — the deprecated members are not declared anywhere in the class
# ---------------------------------------------------------------------------


def test_g1_no_deprecated_property_overrides():
    """The property overrides that produce the reporter's warnings are gone.

    A subclass *declaring* `current_temperature`/`target_temperature` is what
    ClimateEntity.__init_subclass__ -> migrate_deprecated_entity_members
    detects on HA >= 2026.11; the declarations must not exist at all.
    """
    assert "current_temperature" not in EchonetClimate.__dict__
    assert "target_temperature" not in EchonetClimate.__dict__


def test_g1_no_deprecated_attr_storage_usage():
    """No `_attr_current_temperature`/`_attr_target_temperature`/
    `_attr_temperature_unit` reads or writes remain in the class source.

    The word boundary keeps `_attr_target_temperature_step` (not deprecated,
    climate.py:108) out of the match; the `_attr_native_*` forms likewise
    never match the deprecated literal.
    """
    src = inspect.getsource(EchonetClimate)
    pattern = re.compile(
        r"_attr_(current_temperature|target_temperature|temperature_unit)\b"
    )
    assert not pattern.search(
        src
    ), f"deprecated _attr_ member still used: {pattern.search(src).group(0)}"


# ---------------------------------------------------------------------------
# G2 — the boundary: native_* are ours, the non-deprecated members stay
# ---------------------------------------------------------------------------


def test_g2_native_properties_are_defined_here():
    assert isinstance(
        EchonetClimate.__dict__.get("native_current_temperature"), property
    )
    assert isinstance(
        EchonetClimate.__dict__.get("native_target_temperature"), property
    )


def test_g2_non_deprecated_members_still_overridden():
    """target_humidity/min_temp/max_temp keep their names in HA 2026.12
    (CACHED_PROPERTIES_WITH_ATTR_ lists them without a native_ prefix) —
    pinning this stops a future 'rename everything' sweep from over-reaching.
    """
    for name in ("target_humidity", "min_temp", "max_temp"):
        assert name in EchonetClimate.__dict__, f"{name} should still be overridden"


# ---------------------------------------------------------------------------
# B1/B2 — sentinel filtering survives the move into the native_* properties
# ---------------------------------------------------------------------------


def _climate_stub(data):
    """Minimal offline stand-in: the temperature properties only touch
    self.coordinator.data (the 008 S5 / P4 pattern — no entity built)."""
    return SimpleNamespace(coordinator=SimpleNamespace(data=data))


def test_b1_native_current_temperature_sentinels():
    fget = EchonetClimate.native_current_temperature.fget
    # 0x7F overflow, 0x80 underflow, 0x7E value-cannot-be-returned
    for sentinel in (0x7F, 0x80, 0x7E):
        assert fget(_climate_stub({ENL_HVAC_ROOM_TEMP: sentinel})) is None
    assert fget(_climate_stub({ENL_HVAC_ROOM_TEMP: 23})) == 23
    # absent key: dict.get default None passes the sentinel check and returns
    assert fget(_climate_stub({})) is None


def test_b2_native_target_temperature_sentinels():
    fget = EchonetClimate.native_target_temperature.fget
    # -3 rule-of-thumb, 0xFD temperature-indeterminable
    for sentinel in (-3, 0xFD):
        assert fget(_climate_stub({ENL_HVAC_SET_TEMP: sentinel})) is None
    assert fget(_climate_stub({ENL_HVAC_SET_TEMP: 21})) == 21
    assert fget(_climate_stub({})) is None


# ---------------------------------------------------------------------------
# B3 — _normalize_settemp never reads the deprecated _attr_ storage
# ---------------------------------------------------------------------------


class _NormalizeStub:
    """Carries exactly what _normalize_settemp touches. Reading the
    deprecated `_attr_target_temperature` alias (the pre-fix code path)
    raises instead of silently returning None — pinning that the fixed code
    reads the `native_target_temperature` property instead."""

    def __init__(self, target):
        self._target = target

    @property
    def native_target_temperature(self):
        return self._target

    @property
    def _attr_target_temperature(self):
        raise AssertionError(
            "deprecated _attr_target_temperature must not be read "
            "(proposal 010 §3.3)"
        )


def test_b3_normalize_integers_and_none():
    stub = _NormalizeStub(22)
    assert EchonetClimate._normalize_settemp(stub, None) is None
    assert EchonetClimate._normalize_settemp(stub, 22) == 22
    assert EchonetClimate._normalize_settemp(stub, 25) == 25


def test_b3_normalize_half_is_directional():
    # Increasing: 22 -> 22.5 rounds up to 23; decreasing: 23 -> 22.5 down to 22
    assert EchonetClimate._normalize_settemp(_NormalizeStub(22), 22.5) == 23
    assert EchonetClimate._normalize_settemp(_NormalizeStub(23), 22.5) == 22


def test_b3_normalize_other_fractions_round_nearest():
    assert EchonetClimate._normalize_settemp(_NormalizeStub(22), 22.7) == 23
    assert EchonetClimate._normalize_settemp(_NormalizeStub(22), 22.2) == 22
