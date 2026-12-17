"""Offline regression tests for single-element EPC_FUNCTIONS list guards
(proposal 006 F1, rev 2 — external-review scope extension).

The sensor and binary_sensor platforms run regist_as_inputs() /
regist_as_binary_sensor() (connectors.py) over every readable EPC in
_update_flags_full_list, and switch.py indexes [1] in its setup loop and in
EchonetSwitch.__init__. pychonet 2.8.2 defined single-element lists on
ElectricVehicleCharger (0xC5 [_unsigned_long], ...) and MicromotionSensor
(0xB2 [_int], ...), so a device merely *reporting* one of these EPCs used to
raise IndexError and take down platform setup — not merely an odd setmap.
At the 2.8.3 uplift (proposal 012) pychonet fixed its own call_epc_function
dispatch for one-element lists, and MicromotionSensor 0xB2 became a bare
_int; ElectricVehicleCharger 0xC5 [_unsigned_long] remains, and these
integration-side guards stay necessary because connectors.py/switch.py
index [1] themselves.

Pre-fix these tests fail with IndexError (verified by stashing the
connectors.py/switch.py guards); post-fix they pass.
"""

from types import SimpleNamespace

import pytest
from homeassistant.const import CONF_SERVICE_DATA

from custom_components.echonetlite import const
from custom_components.echonetlite.connectors import (
    regist_as_binary_sensor,
    regist_as_inputs,
)
from custom_components.echonetlite.switch import EchonetSwitch
from custom_components.echonetlite.switch import async_setup_entry as switch_setup
from pychonet.lib.epc_functions import (
    DICT_30_ON_OFF,
    DICT_30_OPEN_CLOSED,
    DICT_30_TRUE_FALSE,
    DICT_41_ON_OFF,
    _hh_mm,
)

# EPC of an ElectricVehicleCharger (0x02/0xA1) with a single-element list.
EVC_SINGLE_ELEM_EPC = 0xC5


def _identity(value):
    """Stand-in for a pychonet decode function such as ``_int``."""
    return value


def make_switch_connector(epc_functions=None):
    """Minimal offline stand-in for ECHONETConnector (switch platform)."""
    return SimpleNamespace(
        _name=None,
        _eojgc=0x02,
        _eojcc=0xA1,
        _eojci=1,
        _uid="test-uid",
        _uidi=None,
        sharp_controls_available=False,
        _enl_op_codes={},
        _instance=SimpleNamespace(
            EPC_FUNCTIONS=(
                {EVC_SINGLE_ELEM_EPC: [_identity]}
                if epc_functions is None
                else epc_functions
            ),
            _host="127.0.0.1",
            _eojci=1,
        ),
        data={},
    )


def make_config():
    return SimpleNamespace(title="Test EVC", entry_id="test-entry")


# ---------------------------------------------------------------------------
# connectors.py — pure predicate functions
# ---------------------------------------------------------------------------


def test_regist_as_binary_sensor_single_element_list():
    """Pre-fix this raised IndexError on [1] of a single-element list."""
    assert regist_as_binary_sensor([_identity]) is False
    assert regist_as_binary_sensor(None) is False
    assert regist_as_binary_sensor(_identity) is False


def test_regist_as_binary_sensor_positive_cases():
    assert regist_as_binary_sensor([_identity, DICT_41_ON_OFF]) is True
    # A >2-entry label dict is not an on/off dict.
    assert (
        regist_as_binary_sensor([_identity, {0x31: "a", 0x32: "b", 0x33: "c"}]) is False
    )


def test_regist_as_inputs_single_element_list():
    """Pre-fix this raised IndexError on [1]; the [0] _hh_mm check must still
    run for single-element lists (no early return)."""
    assert regist_as_inputs([_identity]) is False
    assert regist_as_inputs([_hh_mm]) is True  # [0] check reached
    assert regist_as_inputs(_hh_mm) is True  # bare function form
    assert regist_as_inputs(None) is False


def test_regist_as_inputs_positive_cases():
    assert regist_as_inputs([_identity, {0x41: "On", 0x42: "Off"}]) is True


def test_real_device_definitions_do_not_raise():
    """Regression against pychonet's real single-element-list devices.

    Mirrors what sensor.py/binary_sensor.py do per readable EPC: run both
    regist_* functions over every EPC_FUNCTIONS entry of the class.
    """
    from pychonet.ElectricVehicleCharger import ElectricVehicleCharger
    from pychonet.MicromotionSensor import MicromotionSensor

    for cls in (ElectricVehicleCharger, MicromotionSensor):
        for epc_function_data in cls.EPC_FUNCTIONS.values():
            assert regist_as_binary_sensor(epc_function_data) in (True, False)
            assert regist_as_inputs(epc_function_data) in (True, False)


# ---------------------------------------------------------------------------
# proposal 002 P5 — remaining DICT_* / falsy-shape coverage
# (the 006 tests above cover single-element lists, None, _hh_mm forms,
# DICT_41_ON_OFF and >2-entry dicts; these are the gaps named in 002 rev 2)
# ---------------------------------------------------------------------------


def test_regist_as_binary_sensor_dict_30_tables():
    """The three DICT_30_* tables are matched alongside DICT_41_ON_OFF
    (connectors.py:126-131); each table is distinct, so each entry of the
    tuple is pinned by its own case."""
    for table in (DICT_30_ON_OFF, DICT_30_OPEN_CLOSED, DICT_30_TRUE_FALSE):
        assert regist_as_binary_sensor([_identity, table]) is True


def test_regist_as_inputs_single_entry_dict():
    """[func, {one entry}] must be rejected by the len(dict) > 1 guard
    (connectors.py:97) — a single-entry label dict is not a switch/select."""
    assert regist_as_inputs([_identity, {0x41: "On"}]) is False


def test_regist_functions_empty_shapes():
    """{} and [] are falsy and must return False for both dispatchers
    (only None was covered before)."""
    assert regist_as_inputs({}) is False
    assert regist_as_inputs([]) is False
    assert regist_as_binary_sensor({}) is False
    assert regist_as_binary_sensor([]) is False


# ---------------------------------------------------------------------------
# switch.py — setup loop and entity __init__
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_switch_setup_tolerates_single_element_epc_function_list():
    """Pre-fix the setup loop raised IndexError on [1]; post-fix it completes
    and creates no entity (no TYPE_SWITCH conf, no label dict)."""
    connector = make_switch_connector()
    hass = SimpleNamespace(
        data={
            const.DOMAIN: {
                "test-entry": [
                    {
                        "instance": {
                            "eojgc": 0x02,
                            "eojcc": 0xA1,
                            "setmap": {EVC_SINGLE_ELEM_EPC},
                        },
                        "echonetlite": connector,
                    }
                ]
            }
        }
    )
    created = []

    # HA's platform async_add_entities is a sync @callback — mirror that.
    def collector(ents, update=True):
        created.extend(ents)

    await switch_setup(hass, make_config(), collector)
    assert created == []


def test_switch_init_tolerates_single_element_epc_function_list():
    """Pre-fix EchonetSwitch.__init__ raised IndexError on [1].keys(); the
    TYPE_SWITCH conf path can reach __init__ with any list entry."""
    connector = make_switch_connector()
    options = {CONF_SERVICE_DATA: {"on": 0x41, "off": 0x42}}
    entity = EchonetSwitch(connector, make_config(), options, EVC_SINGLE_ELEM_EPC)
    assert entity._code == EVC_SINGLE_ELEM_EPC
    assert entity._on_value == "on"
    # The single-element list contributed no on/off values.
    assert entity._from_number is False
