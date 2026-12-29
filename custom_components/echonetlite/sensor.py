"""Support for ECHONETLite sensors."""

import logging
import voluptuous as vol
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from typing import Any, List, Optional

from homeassistant.const import (
    CONF_ICON,
    CONF_NAME,
    CONF_SERVICE,
    CONF_TYPE,
    CONF_UNIT_OF_MEASUREMENT,
    UnitOfVolume,
)
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util.unit_conversion import VolumeConverter
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.sensor import SensorStateClass
from .sharp import SHARP_FAHRENHEIT_MODELS
from .sharp_entity import SharpFieldEntity
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from .base_entity import EchonetEntity
from homeassistant.exceptions import InvalidStateError, NoEntitySpecifiedError

from pychonet.lib.epc_functions import EPC_SUPER_FUNCTIONS

from . import (
    get_name_by_epc_code,
    get_unit_by_device_class,
    get_device_name,
)
from .connectors import (
    regist_as_inputs,
    regist_as_binary_sensor,
)
from .const import (
    DOMAIN,
    ENABLE_SUPER_ENERGY_DEFAULT,
    ENL_OP_CODES,
    CONF_STATE_CLASS,
    ENL_SUPER_CODES,
    ENL_SUPER_ENERGES,
    NON_SETUP_SINGLE_ENTITY,
    TYPE_SWITCH,
    TYPE_SELECT,
    TYPE_TIME,
    TYPE_NUMBER,
    SERVICE_SET_ON_TIMER_TIME,
    SERVICE_SET_INT_1B,
    CONF_ENABLE_SUPER_ENERGY,
    TYPE_DATA_DICT,
    TYPE_DATA_DICT_OVERRIDES,
    TYPE_DATA_ARRAY_WITH_SIZE_OPCODE,
    TYPE_DATA_ARRAY_WITH_DICT_ITEMS,
    CONF_DISABLED_DEFAULT,
    CONF_MULTIPLIER,
    CONF_MULTIPLIER_OPCODE,
    CONF_MULTIPLIER_OPTIONAL_OPCODE,
    CONF_ICON_POSITIVE,
    CONF_ICON_NEGATIVE,
    CONF_ICON_ZERO,
)

_LOGGER = logging.getLogger(__name__)

# ECHONET Lite 0x0282/0xE0 is an unsigned four-byte counter in liters.
MAX_GAS_METER_LITERS = 999_999_999
# Allow up to five cubic meters between lower readings while a reset is in
# question. During ordinary operation the full increase is used, even offline.
MAX_GAS_RESET_DELTA_LITERS = 5_000


class SharpSensor(SharpFieldEntity, SensorEntity):
    """Validated temperature, humidity and PM2.5 observations."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, config, key):
        super().__init__(coordinator, config, key)
        self._attr_device_class, self._attr_native_unit_of_measurement = {
            "temperature": (SensorDeviceClass.TEMPERATURE, "°C"),
            "humidity": (SensorDeviceClass.HUMIDITY, "%"),
            "pm25": (SensorDeviceClass.PM25, "µg/m³"),
        }[key]
        if (
            key == "temperature"
            and coordinator._object_product_code in SHARP_FAHRENHEIT_MODELS
        ):
            self._attr_native_unit_of_measurement = "°F"

    @property
    def native_value(self):
        return self.sharp_state


@dataclass
class ProcessingContext:
    """Carries state through the value processing pipeline."""

    raw_value: Any  # The original value from the coordinator
    current_value: Any  # The value as it evolves through the pipeline
    attributes: dict  # Sensor configuration attributes
    coordinator: Any  # DataUpdateCoordinator
    op_code: int


class ValueProcessor(ABC):
    """Base class for all pipeline stages."""

    @abstractmethod
    def process(self, context: ProcessingContext) -> ProcessingContext:
        pass


class ExtractionProcessor(ValueProcessor):
    """Handles extracting the value from dicts or arrays."""

    def process(self, context: ProcessingContext) -> ProcessingContext:
        val = context.raw_value
        attrs = context.attributes

        if "dict_key" in attrs:
            if hasattr(val, "get"):
                context.current_value = val.get(attrs["dict_key"])
            else:
                context.current_value = None
        elif "accessor_lambda" in attrs:
            # Guard against None — EPC data may be absent if a batch was
            # skipped during setup or a poll returned partial results.
            context.current_value = (
                attrs["accessor_lambda"](val, attrs["accessor_index"])
                if val is not None
                else None
            )
        return context


class MultiplierProcessor(ValueProcessor):
    """Handles coefficient and multiplier logic."""

    def process(self, context: ProcessingContext) -> ProcessingContext:
        val = context.current_value
        if not isinstance(val, (int, float)):
            return context

        attrs = context.attributes
        res = val

        # Direct Multiplier
        if CONF_MULTIPLIER in attrs:
            res *= attrs[CONF_MULTIPLIER]

        # Opcode-based Multipliers
        for key in [CONF_MULTIPLIER_OPCODE, CONF_MULTIPLIER_OPTIONAL_OPCODE]:
            if key in attrs:
                multiplier_opcode = attrs[key]
                m_val = context.coordinator.data.get(multiplier_opcode)
                if m_val is not None:
                    res *= m_val
                elif key == CONF_MULTIPLIER_OPCODE or (
                    multiplier_opcode in context.coordinator._getPropertyMap
                ):
                    # A required multiplier that is missing invalidates the
                    # value. So does an optional one the device implements
                    # (its opcode is in the get map): absence there means a
                    # failed or incomplete read, and reporting at the wrong
                    # scale would spike long-term statistics when the value
                    # finally arrives.
                    context.current_value = None
                    return context
                # An optional multiplier not in the get map is not
                # implemented: treat it as a coefficient of 1 (APPENDIX
                # Release R rev.4, Coefficient EPC=0xD3: "If this property
                # is not implemented, the coefficient shall be treated as 1").

        context.current_value = res
        return context


class NormalizationProcessor(ValueProcessor):
    """Handles device-specific edge cases and sensor class overrides."""

    def process(self, context: ProcessingContext) -> ProcessingContext:
        val = context.current_value
        if val is None:
            return context

        attrs = context.attributes
        device_class = attrs.get(CONF_TYPE)

        # Temperature/Humidity edge cases (126/253)
        if device_class in [SensorDeviceClass.TEMPERATURE, SensorDeviceClass.HUMIDITY]:
            if val in [126, 253]:
                context.current_value = None
                return context

        # Power underflow (65534 -> 1)
        elif device_class == SensorDeviceClass.POWER:
            if val == 65534:
                context.current_value = 1
                return context

        # Generic safety check for other types
        elif isinstance(val, (int, float)):
            pass
        elif len(str(val)) < 255:
            pass
        else:
            context.current_value = None

        return context


class IconProcessor(ValueProcessor):
    """Handles dynamic icon changes based on value."""

    def process(self, context: ProcessingContext) -> ProcessingContext:
        val = context.current_value
        attrs = context.attributes

        if (
            val is not None
            and isinstance(val, (int, float))
            and CONF_ICON_POSITIVE in attrs
        ):
            if val > 0:
                attrs[CONF_ICON] = attrs[CONF_ICON_POSITIVE]
            elif val < 0:
                attrs[CONF_ICON] = attrs[CONF_ICON_NEGATIVE]
            else:
                attrs[CONF_ICON] = attrs[CONF_ICON_ZERO]

        return context


async def async_setup_entry(hass, config, async_add_entities, discovery_info=None):
    entities = []
    platform = entity_platform.async_get_current_platform()
    for entity in hass.data[DOMAIN][config.entry_id]:
        if (
            entity["echonetlite"].is_sharp_air_cleaner
            and 0xF1 in entity["echonetlite"]._getPropertyMap
        ):
            entities.extend(
                SharpSensor(entity["echonetlite"], config, key)
                for key in ("temperature", "humidity", "pm25")
            )
        _LOGGER.debug(f"Configuring ECHONETLite sensor {entity}")
        _LOGGER.debug(
            f"Update flags for this sensor are {entity['echonetlite']._update_flags_full_list}"
        )
        eojgc = entity["instance"]["eojgc"]
        eojcc = entity["instance"]["eojcc"]

        if entity["echonetlite"]._user_options.get(
            CONF_ENABLE_SUPER_ENERGY,
            ENABLE_SUPER_ENERGY_DEFAULT.get(eojgc, {}).get(eojcc, True),
        ):
            _enl_super_codes = ENL_SUPER_CODES
        else:
            _enl_super_codes = {
                k: v for k, v in ENL_SUPER_CODES.items() if not k in ENL_SUPER_ENERGES
            }
        coordinator = entity["echonetlite"]
        _enl_op_codes = coordinator._enl_op_codes | _enl_super_codes
        _epc_functions = coordinator._instance.EPC_FUNCTIONS | EPC_SUPER_FUNCTIONS
        # For all other devices, sensors will be configured but customise if applicable.
        for op_code in list(
            set(entity["echonetlite"]._update_flags_full_list)
            - NON_SETUP_SINGLE_ENTITY.get(eojgc, {}).get(eojcc, set())
        ):
            if (eojgc, eojcc, op_code) == (
                0x02,
                0x82,
                0xE0,
            ) and coordinator._manufacturer == "Rinnai":
                entities.append(
                    RinnaiGasSensor(
                        coordinator, config, op_code, _enl_op_codes[op_code]
                    )
                )
                continue
            if entity["echonetlite"].is_sharp_air_cleaner and op_code in (
                0xF1,
                0xF2,
                0xF3,
            ):
                continue  # Dedicated validated fields, not raw vendor blobs.
            # Check DeviceClass or regist_as_binary_sensor()
            if isinstance(
                _enl_op_codes.get(op_code, {}).get(CONF_TYPE), BinarySensorDeviceClass
            ) or regist_as_binary_sensor(_epc_functions.get(op_code, None)):
                continue
            # Is settable
            _is_settable = op_code in entity["instance"]["setmap"]
            # Conf Keys list
            _keys = _enl_op_codes.get(op_code, {}).keys()
            # For backward compatibility (Deprecated)
            _has_conf_service = CONF_SERVICE in _keys
            # Check this op_code will be configured as input(switch, select ot time) entity
            if (
                _is_settable
                and not _has_conf_service
                and regist_as_inputs(_epc_functions.get(op_code, None))
            ):
                continue
            # Configuration check with ENL_OP_CODE definition
            if len(_keys):
                if (
                    _is_settable
                    and not _has_conf_service
                    and (
                        TYPE_SWITCH in _keys
                        or TYPE_SELECT in _keys
                        or TYPE_TIME in _keys
                        or TYPE_NUMBER in _keys
                    )
                ):
                    continue  # dont configure as sensor, it will be configured as switch, select or time instead.

                # For backward compatibility (Deprecated)
                if (
                    _is_settable and _has_conf_service
                ):  # Some devices support advanced service calls.
                    _enl_op_codes[op_code][CONF_DISABLED_DEFAULT] = True
                    for service_name in _enl_op_codes.get(op_code, {}).get(
                        CONF_SERVICE
                    ):
                        if service_name == SERVICE_SET_ON_TIMER_TIME:
                            platform.async_register_entity_service(
                                service_name,
                                {vol.Required("timer_time"): cv.time_period},
                                "async_" + service_name,
                            )
                        elif service_name == SERVICE_SET_INT_1B:
                            platform.async_register_entity_service(
                                service_name,
                                {
                                    vol.Required("value"): cv.positive_int,
                                    vol.Optional(
                                        "epc", default=op_code
                                    ): cv.positive_int,
                                },
                                "async_" + service_name,
                            )

                if TYPE_DATA_DICT in _keys:
                    type_data = _enl_op_codes.get(op_code, {}).get(TYPE_DATA_DICT)
                    dict_overrides = _enl_op_codes.get(op_code, {}).get(
                        TYPE_DATA_DICT_OVERRIDES, {}
                    )
                    if isinstance(type_data, list):
                        for attr_key in type_data:
                            base_attrs = _enl_op_codes.get(op_code)
                            # Apply override if defined for this specific dict key
                            if attr_key in dict_overrides:
                                entity_attrs = (
                                    base_attrs
                                    | {"dict_key": attr_key}
                                    | dict_overrides[attr_key]
                                )
                            else:
                                entity_attrs = base_attrs | {"dict_key": attr_key}
                            entities.append(
                                EchonetSensor(
                                    entity["echonetlite"],
                                    config,
                                    op_code,
                                    entity_attrs,
                                )
                            )
                        continue
                    else:
                        continue
                if TYPE_DATA_ARRAY_WITH_SIZE_OPCODE in _keys:
                    array_size_op_code = _enl_op_codes[op_code][
                        TYPE_DATA_ARRAY_WITH_SIZE_OPCODE
                    ]
                    array_max_size = await entity["echonetlite"]._instance.update(
                        array_size_op_code
                    )
                    for x in range(0, array_max_size):
                        attr = _enl_op_codes[op_code].copy()
                        attr["accessor_index"] = x
                        attr["accessor_lambda"] = lambda value, index: (
                            value["values"][index] if index < value["range"] else None
                        )
                        entities.append(
                            EchonetSensor(
                                entity["echonetlite"],
                                config,
                                op_code,
                                attr,
                            )
                        )
                    continue
                if TYPE_DATA_ARRAY_WITH_DICT_ITEMS in _keys:  # NEW BLOCK STARTS HERE
                    array_size_op_code = _enl_op_codes[op_code][
                        TYPE_DATA_ARRAY_WITH_SIZE_OPCODE
                    ]
                    array_max_size = await entity["echonetlite"]._instance.update(
                        array_size_op_code
                    )
                    type_data = _enl_op_codes.get(op_code, {}).get(TYPE_DATA_DICT)
                    dict_overrides = _enl_op_codes.get(op_code, {}).get(
                        TYPE_DATA_DICT_OVERRIDES, {}
                    )
                    for x in range(0, array_max_size):
                        for attr_key in type_data:
                            base_attrs = _enl_op_codes.get(op_code)
                            # Apply override if defined for this specific dict key
                            if attr_key in dict_overrides:
                                entity_attrs = (
                                    base_attrs
                                    | {"dict_key": attr_key}
                                    | dict_overrides[attr_key]
                                )
                            else:
                                entity_attrs = base_attrs | {"dict_key": attr_key}
                            # Set up accessor for nested array with dict items
                            entity_attrs["accessor_index"] = x
                            entity_attrs["accessor_lambda"] = (
                                lambda value, index, key=attr_key: (
                                    value["values"][index][key]
                                    if index < value.get("range", 0)
                                    and value.get("values")
                                    and isinstance(value.get("values"), list)
                                    and index < len(value.get("values", []))
                                    else None
                                )
                            )
                            entities.append(
                                EchonetSensor(
                                    entity["echonetlite"],
                                    config,
                                    op_code,
                                    entity_attrs,
                                )
                            )
                    continue  # NEW BLOCK ENDS HERE
                else:
                    entities.append(
                        EchonetSensor(
                            entity["echonetlite"],
                            config,
                            op_code,
                            _enl_op_codes.get(
                                op_code,
                                ENL_OP_CODES["default"] | {CONF_DISABLED_DEFAULT: True},
                            ),
                        )
                    )
                continue
            entities.append(
                EchonetSensor(
                    entity["echonetlite"],
                    config,
                    op_code,
                    ENL_OP_CODES["default"],
                )
            )
    async_add_entities(entities, True)


class EchonetSensor(EchonetEntity, SensorEntity):
    """Representation of an ECHONETLite Temperature Sensor."""

    def __init__(self, coordinator, config, epc_code, attributes) -> None:
        """Initialize the sensor.

        Args:
            connector: The ECHONETConnector instance which is also a DataUpdateCoordinator.
            config: The config entry for this integration.
            op_code: The EPC code for this sensor.
            attributes: Sensor configuration attributes.
            hass: Home Assistant instance (optional).
        """
        super().__init__(coordinator, config)

        name = get_device_name(coordinator, config)
        self._op_code = epc_code
        # Copy: the setup paths in async_setup_entry pass module-level
        # config dicts by reference and IconProcessor mutates them on
        # every update; a shared dict leaks one entity's sign-based icon
        # into every other entity on the same op_code (018 §1, finding F2).
        self._sensor_attributes = dict(attributes)
        self._attr_unique_id = self._build_unique_id(self._op_code)
        self._device_name = name
        self._server_state = self.coordinator._api._state[
            self.coordinator._instance._host
        ]

        _attr_keys = self._sensor_attributes.keys()

        self._attr_device_class = self._sensor_attributes.get(CONF_TYPE)
        self._attr_state_class = self._sensor_attributes.get(CONF_STATE_CLASS)

        # Create name based on sensor description from EPC codes, super class codes or fallback to using the sensor type
        self._attr_name = f"{name} {get_name_by_epc_code(self.coordinator._eojgc, self.coordinator._eojcc, self._op_code, self._attr_device_class, self.coordinator._enl_op_codes.get(self._op_code, {}).get(CONF_NAME))}"

        if "dict_key" in _attr_keys:
            self._attr_unique_id += f'-{self._sensor_attributes["dict_key"]}'
            if type(self._sensor_attributes[TYPE_DATA_DICT]) == int:
                # As of Version 3.8.0, no configuration is defined that uses this definition.
                self._attr_name += f' {str(self._sensor_attributes["accessor_index"] + 1).zfill(len(str(self._sensor_attributes[TYPE_DATA_DICT])))}'
            else:
                self._attr_name += f' {self._sensor_attributes["dict_key"]}'

        if "accessor_index" in _attr_keys:
            self._attr_unique_id += f'-{self._sensor_attributes["accessor_index"]}'
            self._attr_name += f' {str(self._sensor_attributes["accessor_index"] + 1).zfill(len(str(self._sensor_attributes[TYPE_DATA_ARRAY_WITH_SIZE_OPCODE])))}'

        self._attr_native_unit_of_measurement = self._sensor_attributes.get(
            CONF_UNIT_OF_MEASUREMENT
        )
        if not self._attr_native_unit_of_measurement:
            self._attr_native_unit_of_measurement = get_unit_by_device_class(
                self._attr_device_class
            )
        self._attr_entity_registry_enabled_default = not bool(
            self._sensor_attributes.get(CONF_DISABLED_DEFAULT)
        )

        self._attr_available = True

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return self.get_attr_native_value()

    @property
    def icon(self):
        """Return the icon, re-read each access so the dynamic sign-based
        icon written by IconProcessor reaches the entity. Shadows HA's
        Entity.icon cached_property, which would serve the init-time
        _attr_icon snapshot forever."""
        return self._sensor_attributes.get(CONF_ICON)

    def get_attr_native_value(self):
        """Return the state of the sensor using a processing pipeline.

        This method orchestrates several processors to transform raw data into
        the final sensor value.
        """
        if self._op_code not in self.coordinator.data:
            return None

        # 1. Initialize context
        context = ProcessingContext(
            raw_value=self.coordinator.data[self._op_code],
            current_value=self.coordinator.data[self._op_code],
            attributes=self._sensor_attributes,
            coordinator=self.coordinator,
            op_code=self._op_code,
        )

        # 2. Define the pipeline (could be moved to __init__ for performance)
        pipeline: List[ValueProcessor] = [
            ExtractionProcessor(),
            MultiplierProcessor(),
            NormalizationProcessor(),
            IconProcessor(),
        ]

        # 3. Execute the pipeline
        for processor in pipeline:
            context = processor.process(context)

        return context.current_value

    async def async_set_on_timer_time(self, timer_time):
        val = str(timer_time).split(":")
        mes = {"EPC": 0x91, "PDC": 0x02, "EDT": int(val[0]) * 256 + int(val[1])}
        if await self.coordinator._instance.setMessages([mes]):
            pass
        else:
            raise InvalidStateError(
                "The state setting is not supported or is an invalid value."
            )

    async def async_set_value_int_1b(self, value, epc=None):
        if epc:
            value = int(value)
            if await self.coordinator._instance.setMessage(epc, value):
                pass
            else:
                raise InvalidStateError(
                    "The state setting is not supported or is an invalid value."
                )
        else:
            raise NoEntitySpecifiedError(
                "The required parameter EPC has not been specified."
            )


@dataclass(frozen=True)
class RinnaiGasReading(ExtraStoredData):
    """Keep the published total and the last readings in whole liters."""

    high: int
    previous: int
    total: int
    total_at_high: int

    def as_dict(self) -> dict[str, int]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Optional["RinnaiGasReading"]:
        try:
            reading = cls(**data)
        except TypeError:
            return None
        if any(type(value) is not int for value in data.values()):
            return None
        if (
            not 0 <= reading.previous <= reading.high <= MAX_GAS_METER_LITERS
            or not reading.high <= reading.total_at_high <= reading.total
        ):
            return None
        return reading

    def advance(self, liters: int) -> "RinnaiGasReading":
        if liters >= self.high:
            # A rebound can replay the pre-disconnect total. Only the part
            # above that reading is new on the original counter's timeline.
            total = max(self.total, self.total_at_high + liters - self.high)
            return RinnaiGasReading(liters, liters, total, total)

        # A real reset can continue below the old reading. Use observed small
        # increases there and skip abrupt jumps between conflicting readings.
        delta = liters - self.previous
        total = self.total
        if 0 < delta <= MAX_GAS_RESET_DELTA_LITERS:
            total += delta
        return RinnaiGasReading(self.high, liters, total, self.total_at_high)


class RinnaiGasSensor(EchonetSensor, RestoreEntity):
    """Publish a gas total that survives temporary counter resets."""

    _reading: Optional[RinnaiGasReading] = None

    def __init__(self, coordinator, config, epc_code, attributes) -> None:
        super().__init__(coordinator, config, epc_code, attributes)
        # MultiplierProcessor is bypassed for this sensor; derive the
        # liters-per-unit divisor from the same CONF_MULTIPLIER the
        # attributes carry so the two cannot diverge. 1/0.001 == 1000.0
        # exactly, so this is behaviour-neutral.
        self._liters_per_unit = 1 / attributes[CONF_MULTIPLIER]

    @property
    def native_value(self):
        if self._reading is not None:
            return self._reading.total / self._liters_per_unit
        return None

    @property
    def extra_restore_state_data(self) -> Optional[RinnaiGasReading]:
        return self._reading

    async def async_added_to_hass(self) -> None:
        if (stored := await self.async_get_last_extra_data()) is not None:
            self._reading = RinnaiGasReading.from_dict(stored.as_dict())
        if self._reading is None and "recorder" in self.hass.config.components:
            # Older versions used a regular sensor. Use Recorder's last meter
            # state to keep a low first reading from becoming a new baseline.
            if (liters := await self._async_get_recorded_liters()) is not None:
                self._reading = RinnaiGasReading(liters, liters, liters, liters)
        self._update_reading()
        await super().async_added_to_hass()

    async def _async_get_recorded_liters(self) -> Optional[int]:
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import (
            get_last_short_term_statistics,
            get_last_statistics,
            get_metadata,
        )

        def get_recorded_reading():
            metadata = get_metadata(self.hass, statistic_ids={self.entity_id}).get(
                self.entity_id
            )
            if metadata is None:
                return None
            _, statistic = metadata
            unit = statistic["unit_of_measurement"]
            if not statistic["has_sum"] or unit not in VolumeConverter.VALID_UNITS:
                return None
            for get_statistics in (get_last_short_term_statistics, get_last_statistics):
                rows = get_statistics(
                    self.hass, 1, self.entity_id, False, {"state"}
                ).get(self.entity_id)
                if rows and (value := rows[0].get("state")) is not None:
                    liters = VolumeConverter.convert(value, unit, UnitOfVolume.LITERS)
                    if 0 <= liters <= MAX_GAS_METER_LITERS:
                        return round(liters)
            return None

        try:
            recorder = get_instance(self.hass)
            if not await recorder.async_db_ready:
                return None
            return await recorder.async_add_executor_job(get_recorded_reading)
        except Exception:
            # Any failure of the backfill must not lose the entity: an
            # exception escaping async_added_to_hass makes EntityPlatform
            # roll back and re-raise, and _async_add_entities catches per
            # entity, so the gas sensor alone is dropped for this setup.
            # Fall back to the first reading as the baseline instead.
            # Warning, not debug: a swallowed failure can leave the meter
            # with the wrong baseline, so it must stay findable in the log.
            _LOGGER.warning("Could not restore the Rinnai gas reading", exc_info=True)
            return None

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_reading()
        super()._handle_coordinator_update()

    @callback
    def _update_reading(self) -> None:
        if not self.coordinator.last_update_success:
            return
        liters = self.coordinator.data.get(self._op_code)
        if type(liters) is not int or not 0 <= liters <= MAX_GAS_METER_LITERS:
            return
        if self._reading is None:
            self._reading = RinnaiGasReading(liters, liters, liters, liters)
        else:
            self._reading = self._reading.advance(liters)
