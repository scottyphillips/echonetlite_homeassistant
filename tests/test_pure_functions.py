"""Pure-function tests for the echonetlite integration (proposal 002).

Tests-only: pins the current behaviour of pure helpers; per the proposal no
production file is modified. Baseline: master 25242f6 (002 rev 2 via PR #292).
Run from the repo root:

    .venv/bin/python -m pytest tests/test_pure_functions.py -v

Items land in the review-prescribed order: P4 (unique-id builders), P3
(_chunk_batches), P1 (get_name_by_epc_code), P2 (get_unit_by_device_class).
P5 extends tests/test_epc_function_guards.py.
"""

import logging
from types import SimpleNamespace

import pytest
from homeassistant.components.number.const import NumberDeviceClass
from homeassistant.components.sensor.const import SensorDeviceClass
from homeassistant.const import (
    PERCENTAGE,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfVolume,
)
from pychonet.lib.epc import EPC_CODE, EPC_SUPER

from custom_components.echonetlite import get_name_by_epc_code, get_unit_by_device_class
from custom_components.echonetlite.base_entity import EchonetEntity
from custom_components.echonetlite.connectors import ECHONETConnector

# ---------------------------------------------------------------------------
# P4 — EchonetEntity._build_unique_id / _build_final_unique_id
#      (base_entity.py:44-90)
# ---------------------------------------------------------------------------


def _uid_stub(uidi=None, uid="test-uid"):
    """Minimal offline stand-in: these methods only touch self.coordinator."""
    return SimpleNamespace(
        coordinator=SimpleNamespace(
            _uidi=uidi,
            _uid=uid,
            _eojgc=1,
            _eojcc=0x30,
            _eojci=1,
        )
    )


def test_build_unique_id_uidi_verbatim():
    stub = _uid_stub(uidi="modern-uidi")
    assert EchonetEntity._build_unique_id(stub) == "modern-uidi"


def test_build_unique_id_uidi_with_suffix():
    stub = _uid_stub(uidi="modern-uidi")
    assert EchonetEntity._build_unique_id(stub, "0xE0") == "modern-uidi-0xE0"


@pytest.mark.parametrize("falsy_uidi", [None, ""])
def test_build_unique_id_legacy_uid_verbatim(falsy_uidi):
    # `if self.coordinator._uidi:` — None and "" both fall back to _uid.
    stub = _uid_stub(uidi=falsy_uidi)
    assert EchonetEntity._build_unique_id(stub) == stub.coordinator._uid


@pytest.mark.parametrize("falsy_uidi", [None, ""])
def test_build_unique_id_legacy_uid_with_suffix(falsy_uidi):
    stub = _uid_stub(uidi=falsy_uidi)
    c = stub.coordinator
    expected = f"{c._uid}-{c._eojgc}-{c._eojcc}-{c._eojci}-0xE0"
    assert EchonetEntity._build_unique_id(stub, "0xE0") == expected


def test_build_unique_id_integer_suffix_renders_decimal():
    """The real call sites pass an int EPC code (binary_sensor.py:248,
    sensor.py:451, switch.py:197, number.py:68, select.py:124, time.py:71
    call _build_unique_id(self._op_code/_code)). Expected strings
    are literals on purpose: building them the same way the code does would
    hide a format change (PR #293 review — a hex-rendering mutation of the
    int suffix went unnoticed until this pin; it would orphan entities)."""
    assert (
        EchonetEntity._build_unique_id(_uid_stub(uidi="modern-uidi"), 0xE0)
        == "modern-uidi-224"
    )
    assert (
        EchonetEntity._build_unique_id(_uid_stub(uidi=None), 0xE0)
        == "test-uid-1-48-1-224"
    )


def test_build_final_unique_id_no_extra_suffixes():
    stub = _uid_stub()
    assert EchonetEntity._build_final_unique_id(stub, "base") == "base"
    assert EchonetEntity._build_final_unique_id(stub, "base", None) == "base"
    assert EchonetEntity._build_final_unique_id(stub, "base", []) == "base"


def test_build_final_unique_id_joins_and_stringifies():
    stub = _uid_stub()
    assert EchonetEntity._build_final_unique_id(stub, "base", ["a", 2]) == "base-a-2"


# ---------------------------------------------------------------------------
# P3 — ECHONETConnector._chunk_batches (connectors.py:1062-1080, staticmethod)
# ---------------------------------------------------------------------------


def test_chunk_batches_empty_list_yields_no_batches():
    """The docstring invariant (connectors.py:1066-1069): [] must yield [],
    never [[]] — a zero-EPC batch is a request the device can never answer,
    producing a permanent, pointless timeout loop."""
    assert ECHONETConnector._chunk_batches([], 3) == []
    assert ECHONETConnector._chunk_batches([], 1) == []


def test_chunk_batches_exact_multiple_has_no_empty_trailing_batch():
    assert ECHONETConnector._chunk_batches([1, 2, 3, 4, 5, 6], 3) == [
        [1, 2, 3],
        [4, 5, 6],
    ]
    assert ECHONETConnector._chunk_batches([1, 2, 3], 3) == [[1, 2, 3]]


def test_chunk_batches_trailing_remainder():
    assert ECHONETConnector._chunk_batches([1, 2, 3, 4, 5, 6, 7], 3) == [
        [1, 2, 3],
        [4, 5, 6],
        [7],
    ]
    assert ECHONETConnector._chunk_batches([1, 2, 3, 4, 5], 2) == [
        [1, 2],
        [3, 4],
        [5],
    ]


def test_chunk_batches_size_one_is_one_batch_per_element():
    assert ECHONETConnector._chunk_batches([1, 2, 3], 1) == [[1], [2], [3]]


def test_chunk_batches_size_larger_than_list_is_single_batch():
    assert ECHONETConnector._chunk_batches([1, 2], 10) == [[1, 2]]
    assert ECHONETConnector._chunk_batches([1], 3) == [[1]]


# ---------------------------------------------------------------------------
# P1 — get_name_by_epc_code (__init__.py:92-117)
#
# Table entries are referenced through pychonet's own EPC_CODE/EPC_SUPER so
# these tests pin the function's behaviour, not (version-bumpable) table
# contents. Known traps honoured: EPC_SUPER is checked before EPC_CODE, and
# the dead `if unknown == None:` body (lines 113-114) is never reached
# because lines 104-105 rewrite None first.
# ---------------------------------------------------------------------------

KNOWN_JGC, KNOWN_JCC, KNOWN_CODE = 0x00, 0x11, 0xE0  # EPC_CODE row exists
SUPER_CODE = 0x80  # in EPC_SUPER *and* in every EPC_CODE table -> SUPER wins
UNKNOWN_CODE = 0xFF  # in neither table for (0x00, 0x11)
LOGGER_NAME = "custom_components.echonetlite"


def test_get_name_known_epc_returns_table_name():
    expected = EPC_CODE[KNOWN_JGC][KNOWN_JCC][KNOWN_CODE]
    assert get_name_by_epc_code(KNOWN_JGC, KNOWN_JCC, KNOWN_CODE) == expected


def test_get_name_known_epc_ignores_unknown():
    """Rev-2 pin: a known code never consults `unknown`."""
    expected = EPC_CODE[KNOWN_JGC][KNOWN_JCC][KNOWN_CODE]
    assert get_name_by_epc_code(KNOWN_JGC, KNOWN_JCC, KNOWN_CODE, "Custom") == expected


def test_get_name_super_class_wins_over_epc_code():
    """0x80 is a row in EPC_CODE too, but EPC_SUPER is checked first."""
    assert (
        get_name_by_epc_code(KNOWN_JGC, KNOWN_JCC, SUPER_CODE) == EPC_SUPER[SUPER_CODE]
    )
    assert (
        get_name_by_epc_code(KNOWN_JGC, KNOWN_JCC, SUPER_CODE, "Custom")
        == EPC_SUPER[SUPER_CODE]
    )


def test_get_name_unknown_none_falls_back_to_code_with_warning(caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
        name = get_name_by_epc_code(KNOWN_JGC, KNOWN_JCC, UNKNOWN_CODE)
    assert name == f"({UNKNOWN_CODE})"
    report_me = (
        f"[{hex(KNOWN_JGC)}({KNOWN_JGC})-{hex(KNOWN_JCC)}({KNOWN_JCC})"
        f"-{hex(UNKNOWN_CODE)}({UNKNOWN_CODE})]"
    )
    assert "Unable to resolve the item name" in caplog.text
    assert report_me in caplog.text
    assert "issue tracker on GitHub" in caplog.text


def test_get_name_unknown_custom_returned_verbatim(caplog):
    """The report-me warning fires for every unresolved code regardless of
    `unknown` (lines 108-112 run before the unknown check)."""
    with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
        name = get_name_by_epc_code(KNOWN_JGC, KNOWN_JCC, UNKNOWN_CODE, "Custom")
    assert name == "Custom"
    assert "Unable to resolve the item name" in caplog.text


def test_get_name_device_class_as_unknown_still_warns(caplog):
    """Rev-2 pin: sensor.py:464 / binary_sensor.py:258 pass the entity's
    device class as `unknown`, so an unnamed EPC is called something like
    "temperature" — and the warning is still logged."""
    with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
        name = get_name_by_epc_code(KNOWN_JGC, KNOWN_JCC, UNKNOWN_CODE, "temperature")
    assert name == "temperature"
    assert "Unable to resolve the item name" in caplog.text


def test_get_name_given_name_wins_over_everything():
    assert (
        get_name_by_epc_code(KNOWN_JGC, KNOWN_JCC, KNOWN_CODE, "Custom", "Given")
        == "Given"
    )
    assert get_name_by_epc_code(KNOWN_JGC, KNOWN_JCC, UNKNOWN_CODE, None, "Given") == (
        "Given"
    )


def test_get_name_given_name_empty_string_returned_verbatim():
    """`given_name != None` — "" is a name and short-circuits (pinned
    decision from the proposal)."""
    assert get_name_by_epc_code(KNOWN_JGC, KNOWN_JCC, UNKNOWN_CODE, None, "") == ""


# ---------------------------------------------------------------------------
# P2 — get_unit_by_device_class (__init__.py:133-176)
#
# Rev-2 note: as of HA 2026.12.2 all nine shared NumberDeviceClass values
# compare equal to their SensorDeviceClass counterparts (both are plain
# strings), so the NumberDeviceClass variants do not cover separate
# branches — this pins the mapping, not NumberDeviceClass branch coverage.
# ---------------------------------------------------------------------------

_UNIT_CASES = [
    (
        SensorDeviceClass.TEMPERATURE,
        NumberDeviceClass.TEMPERATURE,
        UnitOfTemperature.CELSIUS,
    ),
    (SensorDeviceClass.ENERGY, NumberDeviceClass.ENERGY, UnitOfEnergy.WATT_HOUR),
    (SensorDeviceClass.POWER, NumberDeviceClass.POWER, UnitOfPower.WATT),
    (
        SensorDeviceClass.CURRENT,
        NumberDeviceClass.CURRENT,
        UnitOfElectricCurrent.AMPERE,
    ),
    (
        SensorDeviceClass.VOLTAGE,
        NumberDeviceClass.VOLTAGE,
        UnitOfElectricPotential.VOLT,
    ),
    (SensorDeviceClass.HUMIDITY, NumberDeviceClass.HUMIDITY, PERCENTAGE),
    (SensorDeviceClass.BATTERY, NumberDeviceClass.BATTERY, PERCENTAGE),
    (SensorDeviceClass.GAS, NumberDeviceClass.GAS, UnitOfVolume.CUBIC_METERS),
    (SensorDeviceClass.WATER, NumberDeviceClass.WATER, UnitOfVolume.CUBIC_METERS),
]


@pytest.mark.parametrize(
    "device_class,expected",
    [
        pytest.param(sensor, unit, id=f"sensor-{sensor}")
        for sensor, _number, unit in _UNIT_CASES
    ]
    + [
        pytest.param(number, unit, id=f"number-{number}")
        for _sensor, number, unit in _UNIT_CASES
    ]
    + [pytest.param("not_a_device_class", None, id="unrecognised")],
)
def test_get_unit_by_device_class(device_class, expected):
    assert get_unit_by_device_class(device_class) == expected
