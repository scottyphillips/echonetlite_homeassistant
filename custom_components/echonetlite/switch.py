"""Support for ECHONETLite switches."""

import asyncio
import logging
from homeassistant.const import CONF_ICON, CONF_SERVICE_DATA, CONF_NAME
from homeassistant.components.switch import SwitchEntity
from .base_entity import EchonetEntity
from .sharp_entity import SharpFieldEntity
from . import get_name_by_epc_code
from .const import (
    CONF_DISABLED_DEFAULT,
    DOMAIN,
    CONF_ON_VALUE,
    CONF_OFF_VALUE,
    NON_SETUP_SINGLE_ENTITY,
    SWITCH_POWER,
    CONF_ENSURE_ON,
    TYPE_SWITCH,
    TYPE_NUMBER,
    ENL_STATUS,
    ENL_POWER_SAVING,
)
from pychonet.lib.eojx import EOJX_CLASS
from pychonet.lib.epc_functions import EPC_SUPER_FUNCTIONS

_LOGGER = logging.getLogger(__name__)

# Overlay only the power-saving operation setting from the super class table.
# pychonet decodes 0x8F with the super class function (its update() checks
# EPC_SUPER_FUNCTIONS before the class specific table), so a class specific
# 0x8F definition would derive on/off values that never match the state.
_POWER_SAVING_EPC_FUNCTIONS = {ENL_POWER_SAVING: EPC_SUPER_FUNCTIONS[ENL_POWER_SAVING]}


class SharpSwitch(SharpFieldEntity, SwitchEntity):
    """Proven binary LED/child-lock/humidify commands with actual GET confirmation."""

    @property
    def is_on(self):
        return self.sharp_state

    async def async_turn_on(self, **kwargs):
        await self.coordinator.async_set_sharp_setting(self._sharp_key, True)

    async def async_turn_off(self, **kwargs):
        await self.coordinator.async_set_sharp_setting(self._sharp_key, False)


async def async_setup_entry(hass, config, async_add_entities, discovery_info=None):
    """Set up the ECHONETLite switch platform."""
    entities = []
    for entity in hass.data[DOMAIN][config.entry_id]:
        if entity["echonetlite"].sharp_controls_available:
            entities.extend(
                SharpSwitch(entity["echonetlite"], config, key)
                for key in ("led", "child-lock", "humidify")
                if key in entity["echonetlite"].sharp_fields
            )
        eojgc = entity["instance"]["eojgc"]
        eojcc = entity["instance"]["eojcc"]
        set_enl_status = False
        _enl_op_codes = entity["echonetlite"]._enl_op_codes
        _epc_functions = (
            entity["echonetlite"]._instance.EPC_FUNCTIONS | _POWER_SAVING_EPC_FUNCTIONS
        )

        # Configure switch entities by looking up full ENL_OP_CODE dict
        for op_code in list(
            set(entity["instance"]["setmap"])
            - NON_SETUP_SINGLE_ENTITY.get(eojgc, {}).get(eojcc, set())
        ):
            epc_function_data = _epc_functions.get(op_code, None)
            # len > 1 guard before indexing [1] (proposal 006 F1).
            _by_epc_func = (
                type(epc_function_data) == list
                and len(epc_function_data) > 1
                and type(epc_function_data[1]) == dict
                and len(epc_function_data[1]) == 2
            )
            _enl_op_code_dict = _enl_op_codes.get(op_code, {})
            if _by_epc_func or TYPE_SWITCH in _enl_op_code_dict.keys():
                entities.append(
                    EchonetSwitch(
                        entity["echonetlite"],
                        config,
                        _enl_op_code_dict,
                        op_code,
                    )
                )
                if op_code == ENL_STATUS:
                    set_enl_status = True
            if (
                switch_conf := _enl_op_codes.get(op_code, {})
                .get(TYPE_NUMBER, {})
                .get(TYPE_SWITCH)
            ):
                switch_conf.update(_enl_op_codes[op_code].copy())
                entities.append(
                    EchonetSwitch(
                        entity["echonetlite"],
                        config,
                        switch_conf,
                        op_code,
                    )
                )

        # Auto configure of the power switch
        if (eojgc == 0x01 and eojcc in (0x30, 0x35)) or (  #
            # if (eojgc == 0x01 and eojcc == 0x35) or (  # For testing if required
            eojgc == 0x02
            and eojcc in (0x90, 0x91)
        ):
            # Home air conditioner, Air cleaner, General Lighting, Single Function Lighting
            continue
        if not set_enl_status and ENL_STATUS in entity["instance"]["setmap"]:
            entities.append(
                EchonetSwitch(
                    entity["echonetlite"],
                    config,
                    {
                        CONF_ICON: "mdi:power-settings",
                        CONF_SERVICE_DATA: SWITCH_POWER,
                    },
                    ENL_STATUS,
                )
            )
    async_add_entities(entities, True)


class EchonetSwitch(EchonetEntity, SwitchEntity):
    """Representation of an ECHONETLite switch."""

    def __init__(
        self,
        coordinator,
        config,
        options,
        epc_code,
    ) -> None:
        """Initialize the switch.

        Args:
            connector: The ECHONETConnector coordinator instance.
            config: The config entry for this device.
            code: The EPC operation code for this switch.
            options: Configuration options for this switch entity.
        """
        # Initialize coordinator first - must call parent before setting other properties
        super().__init__(coordinator, config)

        self._code = epc_code
        self._options = options

        # Process EPC function data to determine on/off values
        epc_function_data = (
            coordinator._instance.EPC_FUNCTIONS | _POWER_SAVING_EPC_FUNCTIONS
        ).get(epc_code, None)
        # Guards (proposal 006 F1): single-element EPC_FUNCTIONS lists must not
        # be indexed at [1]; a dict of >=2 entries is required for on/off.
        if (
            type(epc_function_data) == list
            and len(epc_function_data) > 1
            and type(epc_function_data[1]) == dict
            and len(epc_function_data[1]) >= 2
        ):
            data_keys = list(epc_function_data[1].keys())
            data_items = list(epc_function_data[1].values())
            options.update(
                {
                    CONF_SERVICE_DATA: {
                        "on": data_keys[0],
                        "off": data_keys[1],
                    },
                    CONF_ON_VALUE: data_items[0],
                    CONF_OFF_VALUE: data_items[1],
                }
            )

        # Determine on values for state checking (supports various formats)
        self._on_value = options.get(CONF_ON_VALUE, "on")
        service_data_on = options[CONF_SERVICE_DATA].get(
            "on", options[CONF_SERVICE_DATA].get("OFF", 1)
        )
        self._on_vals = [
            self._on_value,
            service_data_on,
            (
                hex(service_data_on)[2:]
                if isinstance(service_data_on, int)
                else str(service_data_on)
            ),
        ]

        # Determine if this is a number-type switch
        self._from_number = True if options.get(TYPE_NUMBER) else False

        # Build unique_id and name
        self._attr_unique_id = self._build_unique_id(self._code)
        if self._from_number:
            self._attr_unique_id += "-switch"
            self._attr_name = (
                f"{config.title} {get_name_by_epc_code(self.coordinator._eojgc, self.coordinator._eojcc, self._code, None, self.coordinator._enl_op_codes.get(self._code, {}).get(CONF_NAME))} "
                + options.get(CONF_NAME, "Switch")
            )
        else:
            self._attr_name = f"{config.title} {get_name_by_epc_code(self.coordinator._eojgc, self.coordinator._eojcc, self._code, None, self.coordinator._enl_op_codes.get(self._code, {}).get(CONF_NAME))}"

        # Set icon and enabled default from options
        self._attr_icon = options.get(CONF_ICON)
        self._attr_entity_registry_enabled_default = not bool(
            options.get(CONF_DISABLED_DEFAULT)
        )

    @property
    def is_on(self) -> bool | None:
        """Return True if switch is on.

        Checks the coordinator's data for the current EPC code value
        and compares against known on-values.
        """
        raw_val = self.coordinator.data.get(self._code)
        if raw_val is None:
            return None
        return raw_val in self._on_vals

    async def async_turn_on(self, **kwargs) -> None:
        """Turn switch on."""
        coordinator = self.coordinator
        main_sw_code = None

        # Check ensure turn on switch. For some devices this ensures the
        # main switch is switched on first.
        if CONF_ENSURE_ON in self._options:
            main_sw_code = self._options[CONF_ENSURE_ON]

        # Turn on the specified switch
        if main_sw_code is not None and coordinator.data.get(main_sw_code) != "on":
            if not await coordinator._instance.setMessage(
                main_sw_code, SWITCH_POWER["on"]
            ):
                # Can't turn on main switch
                return
            # Wait about 2 seconds until the On state is stabilized on the device side
            await asyncio.sleep(2)

        if main_sw_code is None or coordinator.data.get(main_sw_code) == "on":
            await coordinator._instance.setMessage(
                self._code, self._options[CONF_SERVICE_DATA]["on"]
            )

    async def async_turn_off(self, **kwargs) -> None:
        """Turn switch off."""
        await self.coordinator._instance.setMessage(
            self._code, self._options[CONF_SERVICE_DATA]["off"]
        )
