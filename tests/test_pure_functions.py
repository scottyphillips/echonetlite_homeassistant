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