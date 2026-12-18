import logging
import math

import voluptuous as vol
from homeassistant.core import callback
from homeassistant.components.climate import (
    ClimateEntity,
)
from homeassistant.components.climate.const import (
    ATTR_HVAC_MODE,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import (
    ATTR_TEMPERATURE,
    PRECISION_WHOLE,
    UnitOfTemperature,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from pychonet.HomeAirConditioner import (
    AIRFLOW_VERT,
    ENL_AIR_VERT,
    AIRFLOW_HORIZ,
    ENL_AIR_HORZ,
    ENL_AUTO_DIRECTION,
    ENL_FANSPEED,
    ENL_HVAC_MODE,
    ENL_HVAC_ROOM_TEMP,
    ENL_HVAC_SET_HUMIDITY,
    ENL_HVAC_SET_TEMP,
    ENL_HVAC_SILENT_MODE,
    ENL_STATUS,
    ENL_SWING_MODE,
    FAN_SPEED,
    SILENT_MODE,
)
from pychonet.lib.eojx import EOJX_CLASS

from . import get_device_name
from .const import DATA_STATE_ON, DOMAIN, OPTION_HA_UI_SWING
from .base_entity import EchonetEntity

_LOGGER = logging.getLogger(__name__)

DEFAULT_FAN_MODES = list(
    FAN_SPEED.keys()
)  # ["auto","minimum","low","medium-low","medium","medium-high","high","very-high","max"]
DEFAULT_HVAC_MODES = [
    HVACMode.HEAT,
    HVACMode.COOL,
    HVACMode.DRY,
    HVACMode.FAN_ONLY,
    HVACMode.HEAT_COOL,
    HVACMode.OFF,
]
DEFAULT_SWING_MODES = ["auto-vert"] + list(
    AIRFLOW_VERT.keys()
)  # ["auto-vert","upper","upper-central","central","lower-central","lower"]
DEFAULT_SWING_HORIZ_MODES = list(AIRFLOW_HORIZ.keys())
DEFAULT_PRESET_MODES = list(SILENT_MODE.keys())  # ["normal", "high-speed", "silent"]

# The decoded 0xB0 values that are valid HVACMode strings (HVACMode is a
# StrEnum). pychonet's DICT_41_MODES also maps 0xFF to 'off' — a
# legitimate decode accepted silently (016 F1). Anything else (e.g. the
# 'Invalid setting' fallback for unknown bytes, epc_functions.py:108)
# is guarded at every exit point: hvac_mode's else branch, hvac_action's
# unknown branch, and _set_attrs' _last_mode recording.
_HVAC_MODE_VALUES = frozenset(mode.value for mode in HVACMode)

SERVICE_SET_HUMIDIFER_DURING_HEATER = "set_humidifier_during_heater"
ATTR_STATE = "state"
ATTR_HUMIDITY = "humidity"


async def async_setup_entry(hass, config_entry, async_add_devices):
    """Set up entry."""
    entities = []
    for entity in hass.data[DOMAIN][config_entry.entry_id]:
        if (
            entity["instance"]["eojgc"] == 0x01 and entity["instance"]["eojcc"] == 0x30
        ):  # Home Air Conditioner
            entities.append(EchonetClimate(entity["echonetlite"], config_entry))
    async_add_devices(entities, True)

    platform = entity_platform.async_get_current_platform()

    platform.async_register_entity_service(
        SERVICE_SET_HUMIDIFER_DURING_HEATER,
        {
            vol.Required(ATTR_STATE): cv.boolean,
            vol.Required(ATTR_HUMIDITY): cv.byte,
        },
        "async_set_humidifier_during_heater",
    )


class EchonetClimate(EchonetEntity, ClimateEntity):
    """Representation of an ECHONETLite climate device."""

    def __init__(self, coordinator, config):
        """Initialize the climate device.

        Args:
            connector: The ECHONETConnector instance which is also a DataUpdateCoordinator.
            config: The config entry for this integration.
        """
        super().__init__(coordinator, config)
        self._attr_unique_id = self._build_unique_id()
        # The temperature unit of echonet lite is defined as Celsius.
        # Set temperature_unit setting to Celsius,
        # HA's automatic temperature unit conversion function works correctly.
        self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        self._attr_precision = PRECISION_WHOLE
        self._attr_target_temperature_step = 1
        if hasattr(ClimateEntityFeature, "TURN_ON"):
            self._attr_supported_features = ClimateEntityFeature(
                ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
            )
        else:
            self._attr_supported_features = ClimateEntityFeature(0)
        self._attr_supported_features = (
            self._attr_supported_features | ClimateEntityFeature.TARGET_TEMPERATURE
        )
        self._server_state = self.coordinator._api._state[
            self.coordinator._instance._host
        ]
        self._opc_data = {
            ENL_AUTO_DIRECTION: list(
                self.coordinator._instance.EPC_FUNCTIONS[ENL_AUTO_DIRECTION][1].values()
            ),
            ENL_SWING_MODE: list(
                self.coordinator._instance.EPC_FUNCTIONS[ENL_SWING_MODE][1].values()
            ),
        }
        if self.is_settable(ENL_FANSPEED):
            self._attr_supported_features = (
                self._attr_supported_features | ClimateEntityFeature.FAN_MODE
            )
        if self.is_settable(ENL_AIR_VERT) or self.is_settable(ENL_SWING_MODE):
            self._attr_supported_features = (
                self._attr_supported_features | ClimateEntityFeature.SWING_MODE
            )
        if self.is_settable(ENL_AIR_HORZ):
            self._attr_supported_features = (
                self._attr_supported_features
                | ClimateEntityFeature.SWING_HORIZONTAL_MODE
            )
        if self.is_settable(ENL_HVAC_SILENT_MODE):
            self._attr_supported_features = (
                self._attr_supported_features | ClimateEntityFeature.PRESET_MODE
            )
        self._attr_hvac_modes = DEFAULT_HVAC_MODES
        self._attr_preset_modes = DEFAULT_PRESET_MODES

        self._last_mode = HVACMode.OFF
        # 016 F1: warn-once-per-decoded-string seen set for unknown 0xB0
        # decodes, shared by the hvac_mode guard and hvac_action's unknown
        # branch. Pychonet maps every unknown byte to the same 'Invalid
        # setting' string and the raw byte is not reachable from the
        # entity, so the key is the decode, not the byte (review round 1
        # follow-up 2). Initialised here because the properties can be
        # read before any lazy init would run (016 §2 implementation note).
        self._warned_unknown_modes: set = set()

        self._attr_available = True

        self.update_option_listener()
        self._set_attrs()

        # see, https://developers.home-assistant.io/blog/2024/01/24/climate-climateentityfeatures-expanded
        self._enable_turn_on_off_backwards_compatibility = False

    @property
    def native_current_temperature(self) -> float | None:
        """Return the current room temperature."""
        _val = self.coordinator.data.get(ENL_HVAC_ROOM_TEMP)
        # 0x7F: Overflow, 0x80: Underflow, 0x7E: Value cannot be returned
        if _val in {0x7F, 0x80, 0x7E}:
            return None
        return _val

    @property
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach."""
        _val = self.coordinator.data.get(ENL_HVAC_SET_TEMP)
        # -3: Rule of thumb, 0xFD: Temperature indeterminable
        if _val in {-3, 0xFD}:
            return None
        return _val

    @property
    def target_humidity(self) -> int | None:
        """Return the target humidity."""
        return self.coordinator.data.get(ENL_HVAC_SET_HUMIDITY)

    @property
    def hvac_mode(self) -> HVACMode:
        """Return the current operation mode."""
        _val = self.coordinator.data.get(ENL_HVAC_MODE)

        if self.coordinator.data[ENL_STATUS] != DATA_STATE_ON:
            return HVACMode.OFF

        if _val is None:
            # 016 review round 1: no decode available (0xB0 not in getmap,
            # or read before the first poll). Absence of data is not an
            # unknown mode — return OFF silently, no warning. hvac_action
            # carries the parallel silent IDLE branch.
            return HVACMode.OFF

        if _val == "auto":
            return HVACMode.HEAT_COOL
        elif _val == "other":
            if self.coordinator._user_options.get(ENL_HVAC_MODE) == "as_idle":
                # Return last known mode when in 'other' state with as_idle option
                return getattr(self, "_last_mode", HVACMode.OFF)
            else:
                return HVACMode.OFF
        elif _val in _HVAC_MODE_VALUES:
            # Legitimate decodes (cool/heat/dry/fan_only/off) return as-is.
            return _val
        else:
            # 016 F1: an unknown 0xB0 byte decodes to a raw string (e.g.
            # 'Invalid setting') that a HVACMode-typed property must not
            # yield. OFF is the safe mapping: hvac_modes must contain the
            # return value, and OFF is the only universally available
            # member. Warn once per distinct DECODED STRING, then debug
            # (016 §2) — the raw byte is not reachable from the entity, so
            # the seen set is keyed on the decode. The OFF-mode/IDLE-action
            # pairing for an unknown byte is deliberate (review round 1
            # follow-up 3): hvac_action's OFF stays reserved for status-OFF
            # and the 'off' decode, so mapping an unrepresentable mode to
            # OFF would conflate a decode gap with a real off state.
            if _val in self._warned_unknown_modes:
                _LOGGER.debug(f"Unknown HVAC mode {_val}")
            else:
                _LOGGER.warning(f"Unknown HVAC mode {_val}")
                self._warned_unknown_modes.add(_val)
            return HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction:
        """Return the current HVAC action."""
        if self.coordinator.data[ENL_STATUS] != DATA_STATE_ON:
            return HVACAction.OFF

        mode = self.coordinator.data.get(ENL_HVAC_MODE)

        if mode == HVACMode.HEAT:
            return HVACAction.HEATING
        elif mode == HVACMode.COOL:
            return HVACAction.COOLING
        elif mode == HVACMode.DRY:
            return HVACAction.DRYING
        elif mode == HVACMode.FAN_ONLY:
            return HVACAction.FAN
        elif mode in (HVACMode.HEAT_COOL, "auto"):
            _room_temp = self.coordinator.data.get(ENL_HVAC_ROOM_TEMP)
            set_temp = self.coordinator.data.get(ENL_HVAC_SET_TEMP)
            if _room_temp is not None and set_temp is not None:
                if set_temp < _room_temp:
                    return HVACAction.COOLING
                elif set_temp > _room_temp:
                    return HVACAction.HEATING
            return HVACAction.IDLE
        elif mode == "other":
            if self.coordinator._user_options.get(ENL_HVAC_MODE) == "as_idle":
                return HVACAction.IDLE
            else:
                return HVACAction.OFF
        elif mode == HVACMode.OFF:
            # 016 F1: 'off' (0xB0 = 0xFF) is a legitimate decode — map it
            # to OFF silently instead of the unknown branch's warning.
            return HVACAction.OFF
        elif mode is None:
            # 016 review round 1: no decode available — not an unknown
            # mode, so no warning. hvac_mode's silent OFF above is the
            # parallel branch for the same absent-data gap.
            return HVACAction.IDLE
        else:
            # Unknown value: IDLE return unchanged; warn once per distinct
            # DECODED STRING via the shared seen set (016 §2), then debug.
            # The OFF-mode/IDLE-action pairing is deliberate — see
            # hvac_mode's unknown branch for the reasoning.
            if mode in self._warned_unknown_modes:
                _LOGGER.debug(f"Unknown HVAC mode {mode}")
            else:
                _LOGGER.warning(f"Unknown HVAC mode {mode}")
                self._warned_unknown_modes.add(mode)
            return HVACAction.IDLE

    @property
    def is_on(self) -> bool:
        """Return true if the device is on."""
        return self.coordinator.data[ENL_STATUS] == DATA_STATE_ON

    @property
    def fan_mode(self) -> str | None:
        """Return the current fan mode."""
        if ENL_FANSPEED in self.coordinator.data:
            return self.coordinator.data[ENL_FANSPEED]
        return None

    @property
    def preset_mode(self) -> str | None:
        """Return the current preset mode (normal/high-speed/silent)."""
        if ENL_HVAC_SILENT_MODE in self.coordinator.data:
            return self.coordinator.data[ENL_HVAC_SILENT_MODE]
        return None

    @property
    def swing_mode(self) -> str | None:
        """Return the current swing mode."""
        if self.coordinator.data.get(ENL_AUTO_DIRECTION) in getattr(
            self, "_attr_swing_modes", DEFAULT_SWING_MODES
        ):
            return self.coordinator.data.get(ENL_AUTO_DIRECTION)
        elif self.coordinator.data.get(ENL_SWING_MODE) in getattr(
            self, "_attr_swing_modes", DEFAULT_SWING_MODES
        ):
            return self.coordinator.data.get(ENL_SWING_MODE)
        else:
            if ENL_AIR_VERT in self.coordinator.data:
                return self.coordinator.data[ENL_AIR_VERT]
            return None

    @property
    def swing_horizontal_mode(self) -> str | None:
        """Return the current horizontal swing mode."""
        if self.coordinator.data.get(ENL_AUTO_DIRECTION) in getattr(
            self, "_attr_swing_horizontal_modes", []
        ):
            return self.coordinator.data.get(ENL_AUTO_DIRECTION)
        elif self.coordinator.data.get(ENL_SWING_MODE) in getattr(
            self, "_attr_swing_horizontal_modes", []
        ):
            return self.coordinator.data.get(ENL_SWING_MODE)
        else:
            if ENL_AIR_HORZ in self.coordinator.data:
                return self.coordinator.data[ENL_AIR_HORZ]
            return None

    @property
    def min_temp(self) -> float:
        """Return the minimum temperature based on current operation mode."""
        mode = self.hvac_mode

        if mode == HVACMode.HEAT:
            return self.coordinator._user_options.get("min_temp_heat", 16)
        if mode == HVACMode.COOL:
            return self.coordinator._user_options.get("min_temp_cool", 18)

        # Default/Auto (HEAT_COOL), DRY, FAN_ONLY, OFF ranges
        return self.coordinator._user_options.get("min_temp_auto", 16)

    @property
    def max_temp(self) -> float:
        """Return the maximum temperature based on current operation mode."""
        mode = self.hvac_mode

        if mode == HVACMode.HEAT:
            return self.coordinator._user_options.get("max_temp_heat", 30)
        if mode == HVACMode.COOL:
            return self.coordinator._user_options.get("max_temp_cool", 27)

        # Default/Auto (HEAT_COOL), DRY, FAN_ONLY, OFF ranges
        return self.coordinator._user_options.get("max_temp_auto", 30)

    def _set_attrs(self):
        """Update internal state.

        Note: All climate attributes including min/max temperature are now @property
        getters that compute values on demand based on current hvac_mode.
        This method is kept for backward compatibility and to handle side effects like
        updating _last_mode.
        """
        # Update _last_mode based on current hvac mode
        if self.coordinator.data[ENL_STATUS] == DATA_STATE_ON:
            mode = self.coordinator.data.get(ENL_HVAC_MODE)
            # 016 F1: membership guard so _last_mode only ever holds valid
            # HVACMode values; 'off' joins the exclusion list — it is not
            # a running mode, and recording it would make as_idle return
            # OFF instead of the last running mode (016 §2).
            if mode in _HVAC_MODE_VALUES and mode not in ("auto", "other", "off"):
                self._last_mode = mode

    async def async_set_fan_mode(self, fan_mode):
        """Set new fan mode with snappy verification."""
        await self.coordinator.async_set_and_verify(
            [0xA0], self.coordinator._instance.setFanSpeed(fan_mode)
        )

    async def async_set_preset_mode(self, preset_mode):
        """Set new preset mode - This is normal/high-speed/silent"""
        # Assuming 0xB2 is the EPC for Silent/Preset mode
        await self.coordinator.async_set_and_verify(
            [0xB2], self.coordinator._instance.setSilentMode(preset_mode)
        )

    async def async_set_swing_mode(self, swing_mode):
        """Set new swing mode with snappy verification."""
        # 1. Determine which EPC we are actually targeting
        if swing_mode in self._opc_data[ENL_AUTO_DIRECTION]:
            epc, coro = ENL_AUTO_DIRECTION, self.coordinator._instance.setAutoDirection(
                swing_mode
            )
        elif swing_mode in self._opc_data[ENL_SWING_MODE]:
            epc, coro = ENL_SWING_MODE, self.coordinator._instance.setSwingMode(
                swing_mode
            )
        else:
            epc, coro = ENL_AIR_VERT, self.coordinator._instance.setAirflowVert(
                swing_mode
            )

        # 2. Use the helper for the optimistic update and targeted poll
        await self.coordinator.async_set_and_verify([epc], coro)

    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode):
        """Set new horizontal swing mode with snappy verification."""
        if swing_horizontal_mode in self._opc_data[ENL_AUTO_DIRECTION]:
            epc, coro = ENL_AUTO_DIRECTION, self.coordinator._instance.setAutoDirection(
                swing_horizontal_mode
            )
        elif swing_horizontal_mode in self._opc_data[ENL_SWING_MODE]:
            epc, coro = ENL_SWING_MODE, self.coordinator._instance.setSwingMode(
                swing_horizontal_mode
            )
        else:
            epc, coro = ENL_AIR_HORZ, self.coordinator._instance.setAirflowHoriz(
                swing_horizontal_mode
            )

        await self.coordinator.async_set_and_verify([epc], coro)

    async def async_set_temperature(self, **kwargs):
        """Set new target temperatures with snappy verification."""
        # 1. Handle HVAC Mode change if present
        hvac_mode = kwargs.get(ATTR_HVAC_MODE)
        if hvac_mode is not None:
            # This will trigger its own async_set_and_verify within async_set_hvac_mode
            await self.async_set_hvac_mode(hvac_mode)

        # 2. Handle Temperature change
        temp_val = kwargs.get(ATTR_TEMPERATURE)
        if temp_val is not None:
            settemp = self._normalize_settemp(temp_val)
            # Use the helper for the temp EPC (usually 0xB3)
            await self.coordinator.async_set_and_verify(
                [ENL_HVAC_SET_TEMP],  # Replace with your actual EPC constant
                self.coordinator._instance.setOperationalTemperature(settemp),
            )

    async def async_set_humidity(self, humidity: int) -> None:
        """Set new target humidity."""
        # Use the helper for the humidity EPC (usually 0xB4)
        await self.coordinator.async_set_and_verify(
            [ENL_HVAC_SET_HUMIDITY],  # Replace with your actual EPC constant
            self.coordinator._instance.setOperationalHumidity(humidity),
        )

    async def async_set_hvac_mode(self, hvac_mode):
        """Set new operation mode with dual-EPC verification."""
        target_mode = "auto" if hvac_mode == "heat_cool" else hvac_mode

        # We update both Power (0x80) and Mode (0xB0)
        # because 'off' changes 0x80, and 'heat' changes both.
        await self.coordinator.async_set_and_verify(
            [0x80, 0xB0], self.coordinator._instance.setMode(target_mode)
        )

    async def async_turn_on(self):
        """Turn on with snappy verification."""
        # We target 0x80 (Power) and 0xB0 (Mode) to ensure
        # the UI lights up both the power toggle and the mode icon.
        await self.coordinator.async_set_and_verify(
            [0x80, 0xB0],  # Or the appropriate internal state for 'on'
            self.coordinator._instance.on(),
        )

    async def async_turn_off(self):
        """Turn off with snappy verification."""
        await self.coordinator.async_set_and_verify(
            [0x80, 0xB0], self.coordinator._instance.off()
        )

    async def async_set_humidifier_during_heater(self, state, humidity):
        """Handle boost heating service call."""
        await self.coordinator._instance.setHeaterHumidifier(state, humidity)

    async def async_added_to_hass(self):
        """Register callbacks."""
        await super().async_added_to_hass()
        self.coordinator.add_update_option_listener(self.update_option_listener)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        _LOGGER.debug(
            f"Coordinator update callback triggered for {self._device_name} with data: {self.coordinator.data}"
        )
        # We update the local attributes from the central data.
        self._set_attrs()

        # We use the Coordinator's availability status.
        self._attr_available = self.coordinator.last_update_success

        # Inform HA that the state needs writing to the UI.
        self.async_write_ha_state()

    def update_option_listener(self):
        """Update list of available fan and swing modes from options."""

        """list of available fan modes."""
        _modes = self.coordinator._user_options.get(ENL_FANSPEED)
        if _modes:
            self._attr_fan_modes = _modes
        else:
            self._attr_fan_modes = DEFAULT_FAN_MODES

        """list of available swing modes (vertical)."""
        _modes = self.coordinator._user_options.get(OPTION_HA_UI_SWING)
        if _modes and len(_modes):
            # This option is only populated once the user has opened the
            # integration options and submitted the form at least once - it
            # is empty on a fresh config entry. When it IS present (e.g. an
            # existing setup that already configured it), it takes priority
            # over the per-EPC option and the derived list below so that
            # setup isn't changed out from under the user.
            self._attr_swing_modes = list(_modes)
        else:
            _modes = self.coordinator._user_options.get(ENL_AIR_VERT)
            if _modes:
                self._attr_swing_modes = list(_modes)
            else:
                # Derive from the device's SET map as a union of whichever
                # of 0xA1/0xA3/0xA4 are actually settable, rather than
                # assuming 0xA4 (+0xA1) are present.
                _derived = []
                if self.is_settable(ENL_AIR_VERT):
                    _derived.extend(AIRFLOW_VERT.keys())
                if self.is_settable(ENL_AUTO_DIRECTION):
                    if "auto-vert" not in _derived:
                        _derived.insert(0, "auto-vert")
                if self.is_settable(ENL_SWING_MODE):
                    # Per the climate entity docs, a device with no
                    # independent horizontal control (no 0xA5) needs all
                    # of 0xA3's values advertised, or "not-used"/"horiz"
                    # become unreachable via climate.set_swing_mode even
                    # though the device accepts them. Pull the full set
                    # from self._opc_data so this list can never drift
                    # out of sync with what async_set_swing_mode() routes.
                    #
                    # But when 0xA4 is ALSO settable, the swing_mode
                    # property checks 0xA3 before falling back to 0xA4
                    # (see the swing_mode property below), so including
                    # "not-used" here would shadow the 0xA4 vane position
                    # whenever 0xA3 reads not-used. config_flow.py already
                    # excludes exactly this set from ha_ui_swing choices
                    # once 0xA4 is present - mirror it here so the derived
                    # fallback and the config-flow option list agree.
                    # "vert" is kept: it represents active vertical
                    # sweeping, distinct from a static 0xA4 position.
                    _swing_mode_values = self._opc_data[ENL_SWING_MODE]
                    if self.is_settable(ENL_AIR_VERT):
                        _excluded = {
                            "auto",
                            "non-auto",
                            "auto-horiz",
                            "not-used",
                            "horiz",
                            "vert-horiz",
                        }
                        _swing_mode_values = [
                            _sm for _sm in _swing_mode_values if _sm not in _excluded
                        ]
                    for _sm in _swing_mode_values:
                        if _sm not in _derived:
                            _derived.insert(0, _sm)
                self._attr_swing_modes = (
                    _derived if _derived else list(DEFAULT_SWING_MODES)
                )

        """list of available horizontal swing modes."""
        # Always initialize so the ENL_AUTO_DIRECTION / ENL_SWING_MODE blocks
        # below never read an attribute that was never assigned (horizontal
        # support itself is still optional and gated on 0xA5 for the
        # SWING_HORIZONTAL_MODE feature).
        self._attr_swing_horizontal_modes = []
        if self.is_settable(ENL_AIR_HORZ):
            _modes = self.coordinator._user_options.get(ENL_AIR_HORZ)
            if _modes and len(_modes):
                self._attr_swing_horizontal_modes = list(_modes)
            else:
                # 016 F4: no ha_ui_swing fallback here — that option is
                # the VERTICAL list; leaking it into the horizontal one
                # offered modes async_set_swing_horizontal_mode cannot
                # route (KeyError in setAirflowHoriz). An unset
                # swing_horiz falls through to the 0xA5 defaults.
                self._attr_swing_horizontal_modes = list(DEFAULT_SWING_HORIZ_MODES)

        # Add auto-horiz from ENL_AUTO_DIRECTION if that EPC is settable
        if self.is_settable(ENL_AUTO_DIRECTION):
            if "auto-horiz" not in self._attr_swing_horizontal_modes:
                self._attr_swing_horizontal_modes.insert(0, "auto-horiz")

        # Add horiz/vert-horiz from ENL_SWING_MODE if that EPC is settable
        if self.is_settable(ENL_SWING_MODE):
            for _sm in ("horiz", "vert-horiz"):
                if _sm not in self._attr_swing_horizontal_modes:
                    self._attr_swing_horizontal_modes.insert(0, _sm)

        if self.hass:
            self.async_schedule_update_ha_state()

    def _normalize_settemp(self, req: float | int | None) -> int | None:
        """
        Normalize a requested temperature to the 1°C resolution supported by
        ECHONET Lite HVAC devices.

        Matter controllers may send fractional values (e.g., 22.5°C). Since most
        ECHONET air conditioners accept only integer setpoints, this function
        converts the request to a valid value while preserving user intent:
        - Integer values are used as-is.
        - `.5` values are rounded directionally based on the previous target
          temperature (up when increasing, down when decreasing).
        - Other fractions are rounded to the nearest integer.
        """
        if req is None:
            return None

        res = None
        if abs(req - round(req)) < 1e-9:
            res = int(round(req))
        else:
            # Read the *current* setpoint via the native property: the old
            # `_attr_`-form storage for the target temperature is a
            # deprecated alias (HA 2027.11 removal) and was never assigned
            # by this integration anyway, so the old read always saw None
            # (issue #284 / 010).
            prev = self.native_target_temperature
            frac = req - math.floor(req)

            if abs(frac - 0.5) < 1e-9 and prev is not None:
                if req >= prev:
                    res = math.ceil(req)
                if req < prev:
                    res = math.floor(req)
            else:
                res = int(math.floor(req + 0.5))

        return res
