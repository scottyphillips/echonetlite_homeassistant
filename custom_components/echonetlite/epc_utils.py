"""Pure helpers shared across echonetlite platform setup modules.

Dependency-free on purpose so the helpers stay unit-testable without a
running Home Assistant instance (proposal 006 F1, proposal 002 direction).
"""


def is_label_decoded_epc(epc_function_data) -> bool:
    """Return True if pychonet decodes this EPC to a select-style label dict.

    pychonet ``EPC_FUNCTIONS`` entries are either a bare decode function
    (e.g. ``_int``) or a list whose second element is a label dict used to
    decode raw values to human-readable labels (e.g. ``[_int, {0x31: "Level 1", ...}]``).

    Entries whose label dict has more than 2 items are treated as
    select-style across the platforms: ``select.py`` creates a select entity
    for them, and ``number.py`` must skip them so it does not create a
    duplicate entity that would crash on ``int(label)``.

    The ``len(epc_function_data) > 1`` term matters: some pychonet device
    classes define single-element lists (e.g. ``ElectricVehicleCharger``
    0xC5 ``[_unsigned_long]``, ``MicromotionSensor`` 0xB2 ``[_int]``), and
    indexing ``[1]`` on those raises ``IndexError`` (proposal 006 F1).
    """
    return (
        isinstance(epc_function_data, list)
        and len(epc_function_data) > 1
        and isinstance(epc_function_data[1], dict)
        and len(epc_function_data[1]) > 2
    )
