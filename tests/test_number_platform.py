"""Offline regression tests for the echonetlite number platform (proposal 006).

Three groups, all offline (no device, no network — only the conftest frame
bootstrap and stub connectors):

- F1 (defect): ``is_label_decoded_epc`` must tolerate the single-element
  ``EPC_FUNCTIONS`` lists that some pychonet 2.8.2 device classes define
  (``ElectricVehicleCharger`` 0xC5 ``[_unsigned_long]``,
  ``MicromotionSensor`` 0xB2 ``[_int]``). The pre-006 inline guard in
  number.py/select.py indexed ``[1]`` after only a ``type(...) == list``
  check, so such an EPC in a device's runtime setmap raised ``IndexError``
  and took down the whole platform setup.
- F2 (regression lock, PR #285): the 0x02/0x6B number setup skips EPC 0xE8,
  which pychonet decodes to an 8-entry label dict ("Level 1".."Level 8"),
  and still creates the other 8 TYPE_NUMBER entities.
- F3 (regression lock, issue #279): ``EchonetNumber.native_value`` returns
  None before the first poll and never touches the connector's (nonexistent
  since the 4.0.0 rewrite) ``_update_data`` attribute.
"""

from types import SimpleNamespace

import pytest

from custom_components.echonetlite import const
from custom_components.echonetlite.epc_utils import is_label_decoded_epc
from custom_components.echonetlite.number import EchonetNumber, async_setup_entry
from pychonet.ElectricWaterHeater import ElectricWaterHeater

# The nine EPCs const.py marks TYPE_NUMBER for the electric water heater;
# 0xE8 is the label-decoded one select.py owns (proposal 006 F2).
WATER_HEATER_NUMBER_EPCS = {
    epc
    for epc, opts in const.ENL_OP_CODES[0x02][0x6B].items()
    if isinstance(opts, dict) and const.TYPE_NUMBER in opts
}


def _identity(value):
    """Stand-in for a pychonet decode function such as ``_int``."""
    return value


def make_connector(epc_functions=None, enl_op_codes=None):
    """Minimal offline stand-in for ECHONETConnector.

    Mirrors the attributes EchonetNumber/base_entity touch at construction
    and setup time: get_device_name reads ``_name``/``_instance._eojci``,
    _build_unique_id reads ``_uid``/``_uidi``/``_eojgc``/``_eojcc``/``_eojci``,
    and the platforms read ``_enl_op_codes`` and ``_instance.EPC_FUNCTIONS``.
    Deliberately has **no** ``_update_data`` attribute (F3).
    """
    return SimpleNamespace(
        _name=None,
        _eojgc=0x02,
        _eojcc=0x6B,
        _eojci=1,
        _uid="test-uid",
        _uidi=None,
        _enl_op_codes=(
            const.ENL_OP_CODES[0x02][0x6B] if enl_op_codes is None else enl_op_codes
        ),
        _instance=SimpleNamespace(
            EPC_FUNCTIONS=(
                ElectricWaterHeater.EPC_FUNCTIONS
                if epc_functions is None
                else epc_functions
            ),
            _host="127.0.0.1",
            _eojci=1,
        ),
        data={},
    )


def make_config():
    return SimpleNamespace(title="Test Water Heater", entry_id="test-entry")


def make_hass(connector, setmap):
    return SimpleNamespace(
        data={
            const.DOMAIN: {
                "test-entry": [
                    {
                        "instance": {"eojgc": 0x02, "eojcc": 0x6B, "setmap": setmap},
                        "echonetlite": connector,
                    }
                ]
            }
        }
    )


# ---------------------------------------------------------------------------
# F1 — shared predicate tolerates single-element EPC_FUNCTIONS lists
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "epc_function_data,expected",
    [
        (None, False),
        (_identity, False),  # bare decode function
        ([_identity], False),  # single-element list (EVC 0xC5 / MS 0xB2 shape)
        ([_identity, {}], False),  # empty label dict
        ([_identity, {0x41: "On", 0x42: "Off"}], False),  # exactly 2 entries
        (
            [_identity, {0x31: "Level 1", 0x32: "Level 2", 0x33: "Level 3"}],
            True,
        ),  # >2 entries: select-style
        ([_identity, "Level 1"], False),  # non-dict second element
    ],
    ids=[
        "none",
        "bare-fn",
        "single-elem-list",
        "empty-dict",
        "two-entries",
        "three-entries",
        "non-dict-second",
    ],
)
def test_is_label_decoded_epc(epc_function_data, expected):
    assert is_label_decoded_epc(epc_function_data) is expected


def test_single_element_list_does_not_raise_index_error():
    """Documents the pre-006 defect and the helper's contract.

    The old inline guard raised IndexError on single-element lists; the
    shared predicate must return False instead.
    """
    epc_function_data = [_identity]
    with pytest.raises(IndexError):
        # the exact pre-006 expression from number.py / select.py
        type(epc_function_data) == list and type(epc_function_data[1]) == dict
    assert is_label_decoded_epc(epc_function_data) is False


@pytest.mark.asyncio
async def test_number_setup_tolerates_single_element_epc_function_list():
    """A single-element EPC_FUNCTIONS list in the setmap must not break setup.

    Pre-fix this raises IndexError from the inline guard and takes down
    number.async_setup_entry; post-fix setup completes with zero entities
    (0xC5 carries no TYPE_NUMBER entry, and is not label-decoded either).
    """
    connector = make_connector(epc_functions={0xC5: [_identity]}, enl_op_codes={})
    hass = make_hass(connector, {0xC5})
    created = []

    # HA's platform async_add_entities is a sync @callback — mirror that.
    def collector(ents, update=True):
        created.extend(ents)

    await async_setup_entry(hass, make_config(), collector)
    assert created == []


# ---------------------------------------------------------------------------
# F2 — regression lock: 0x026B label-decoded EPC 0xE8 gets no number entity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_number_setup_skips_label_decoded_epc_0xe8():
    """PR #285 behaviour: E8 is select-style, the other 8 numbers are created."""
    assert 0xE8 in WATER_HEATER_NUMBER_EPCS  # const.py defines E8 as TYPE_NUMBER
    connector = make_connector()
    hass = make_hass(connector, WATER_HEATER_NUMBER_EPCS)
    created = []

    # HA's platform async_add_entities is a sync @callback — mirror that.
    def collector(ents, update=True):
        created.extend(ents)

    await async_setup_entry(hass, make_config(), collector)
    codes = {entity._code for entity in created}
    assert 0xE8 not in codes
    assert codes == WATER_HEATER_NUMBER_EPCS - {0xE8}
    assert len(codes) == 8  # the author's emulator result, locked in


# ---------------------------------------------------------------------------
# F3 — regression lock: native_value before the first poll (#279)
# ---------------------------------------------------------------------------


def test_native_value_is_none_before_first_poll():
    """#279(1): the pre-#285 fallback read _update_data, which does not exist
    since the 4.0.0 Data-Coordinator rewrite — AttributeError at add time.
    The stub connector deliberately has no _update_data attribute."""
    connector = make_connector()
    assert not hasattr(connector, "_update_data")
    entity = EchonetNumber(
        connector, make_config(), const.ENL_OP_CODES[0x02][0x6B][0xB3], 0xB3
    )
    assert connector.data == {}
    assert entity.native_value is None


def test_native_value_reads_coordinator_data():
    connector = make_connector()
    connector.data = {0xB3: 60}
    entity = EchonetNumber(
        connector, make_config(), const.ENL_OP_CODES[0x02][0x6B][0xB3], 0xB3
    )
    assert entity.native_value == 60


def test_native_value_applies_as_zero_offset():
    """0xE8's const entry uses CONF_AS_ZERO 0x30; the offset must survive."""
    connector = make_connector()
    connector.data = {0xE8: 0x35}
    entity = EchonetNumber(
        connector, make_config(), const.ENL_OP_CODES[0x02][0x6B][0xE8], 0xE8
    )
    assert entity.native_value == 0x35 - 0x30
