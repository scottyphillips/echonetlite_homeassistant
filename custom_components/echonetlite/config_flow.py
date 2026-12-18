"""Config flow for echonetlite integration."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import selector

# from pychonet import Factory
from pychonet import ECHONETAPIClient
from pychonet.HomeAirConditioner import (
    ENL_AIR_VERT,
    ENL_AUTO_DIRECTION,
    ENL_SWING_MODE,
)
from pychonet.lib.const import (
    ENL_GETMAP,
    ENL_SETMAP,
    ENL_STATMAP,
    GET,
)
from pychonet.lib.eojx import EOJX_CLASS, EOJX_GROUP
from pychonet.lib.epc_functions import _null_padded_optional_string

# from aioudp import UDPServer
from pychonet.lib.udpserver import UDPServer

from .const import (
    CONF_OTHER_MODE,
    DOMAIN,
    ENL_HVAC_MODE,
    MISC_OPTIONS,
    OPTION_HA_UI_SWING,
    TEMP_OPTIONS,
    USER_OPTIONS,
)

_LOGGER = logging.getLogger(__name__)

WORD_OF_AUTO_DISCOVERY = "[Auto Discovery]"

# TODO adjust the data schema to the data that you need
STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required("host", default=WORD_OF_AUTO_DISCOVERY): str,
        vol.Required("title", default=WORD_OF_AUTO_DISCOVERY): str,
    }
)

_detected_hosts = {}


async def enumerate_instances(
    hass: HomeAssistant, host: str, newhost: bool = False, init_server=None
) -> list[dict[str, Any]]:
    """Validate the user input allows us to connect."""
    _LOGGER.debug(f"Instance IP address is {host}")
    server = None
    if DOMAIN in hass.data:  # maybe set up by config entry?
        _LOGGER.debug("API listener actively setup, reusing it for enumeration.")
        server = hass.data[DOMAIN]["api"]
        for key in hass.data[DOMAIN]:
            if key != "api":
                entries = hass.data[DOMAIN][key]
                if len(entries):
                    inst = entries[0].get("instance")
                    if inst:
                        if inst.get("host") == host:
                            raise ErrorConnect("already_configured")
    elif init_server:
        _LOGGER.debug("API listener has already been setup in init_discover()")
        server = init_server
    else:
        # This is the FIRST time a server has ever been needed this session.
        # Register it in hass.data IMMEDIATELY — not after discovery completes —
        # so it becomes the single shared server for this HA instance. If we
        # waited and closed it afterward as a "temporary" server, a moment
        # later async_setup_entry would find no server in hass.data and create
        # a SECOND one, discarding the first mid-flight. This was the root
        # cause of intermittent discovery failures: the abandoned server's
        # _send_periodically/_recv_periodically tasks would eventually be
        # garbage collected ("Task was destroyed but it is pending!"),
        # sometimes disrupting the second server's socket state in the process.
        #
        # The UDP server is a shared, long-lived resource for the lifetime of
        # this HA instance — not something to create and discard per discovery
        # call. It is intentionally never closed from this function.
        udp = UDPServer()
        udp.run("0.0.0.0", 3610, loop=hass.loop)
        server = ECHONETAPIClient(server=udp)
        server.configure(
            message_timeout=150,
            logger=_LOGGER.debug,
            debug=True,
        )
        hass.data.setdefault(DOMAIN, {})
        hass.data[DOMAIN]["api"] = server

    try:
        # make sure multicast is registered with the local IP used to reach this host
        server._server.register_multicast_from_host(host)

        instance_list = []
        skipped_instances = []
        _LOGGER.debug("Beginning ECHONETLite node discovery")
        await server.discover(host)

        # Timeout after 10 seconds
        for x in range(0, 1000):
            await asyncio.sleep(0.01)
            if "discovered" in list(server._state[host]):
                _LOGGER.debug("Node Discovery Successful!")
                break
        if "discovered" not in list(server._state[host]):
            _LOGGER.debug("Node Discovery Failed!")
            raise ErrorConnect("cannot_connect")
        state = server._state[host]
        uid = state["uid"]

        # check ip addr changed
        if newhost:
            config_entry = None
            old_host = None
            entries = hass.config_entries.async_entries(DOMAIN)
            entry = None
            instances = None

            for entry in entries:
                instances = []
                _data = entry.data

                for _instance in _data.get("instances", []):
                    instance = _instance.copy()
                    if old_host or instance.get("uid") == uid:
                        old_host = instance["host"]
                        instance["host"] = host

                    instances.append(instance)

                if old_host:
                    config_entry = entry
                    break

            if old_host and old_host != host and entry and instances and config_entry:
                _LOGGER.debug(f"Registered node IP changed from {old_host} to {host}.")
                _LOGGER.debug(f"New instances data is {instances}")

                # Do not move old_host state to host.
                # host has just been discovered and should keep its fresh state.
                server._state.pop(old_host, None)

                data = dict(config_entry.data)
                data["host"] = host
                data["instances"] = instances

                hass.config_entries.async_update_entry(
                    config_entry,
                    data=data,
                )

                try:
                    await hass.config_entries.async_reload(entry.entry_id)
                except Exception:
                    _LOGGER.exception(
                        "Failed to reload ECHONETLite config entry after IP change"
                    )

                raise ErrorIpChanged(host)

        manufacturer = state["manufacturer"]
        host_product_code = state.get("product_code")
        if type(host_product_code) == str:
            host_product_code = str.strip(host_product_code)
        if not isinstance(manufacturer, str):
            # If unable to resolve the manufacturer,
            # the raw identification number will be passed as int.
            _LOGGER.warning(
                f"{host} - Unable to resolve the manufacturer name - {manufacturer}. "
                + "Please report the manufacturer name of your device at the issue tracker on GitHub!"
            )
            manufacturer = f"Unknown({manufacturer})"

        for eojgc in list(state["instances"].keys()):
            for eojcc in list(state["instances"][eojgc].keys()):
                for instance in list(state["instances"][eojgc][eojcc].keys()):
                    _LOGGER.debug(f"ECHONETLite Instance is {instance}")

                    # Proposal 004 F2: pychonet's encoder (buildEchonetMsg,
                    # pychonet/lib/functions.py) raises ValueError for an EOC
                    # outside its tables *before any frame is sent*, so
                    # getAllPropertyMaps below would abort the enumeration for
                    # every device at this host. Skip unencodable objects with
                    # a warning instead. Note EOJX_GROUP maps to the group
                    # *name string* — class membership lives in EOJX_CLASS.
                    if eojgc not in EOJX_GROUP or eojcc not in EOJX_CLASS.get(
                        eojgc, {}
                    ):
                        _LOGGER.warning(
                            f"{host} - Skipping instance {eojgc}-{eojcc}-{instance}: "
                            "EOC not in pychonet's ECHONET Lite tables"
                        )
                        skipped_instances.append((eojgc, eojcc, instance))
                        continue

                    cnt = 0
                    while (
                        await server.getAllPropertyMaps(host, eojgc, eojcc, instance)
                        is False
                    ):
                        cnt += 1
                        if cnt > 2:
                            raise ErrorConnect("cannot_get_property_maps")

                    _LOGGER.debug(
                        f"{host} - Instance {eojgc}-{eojcc}-{instance} map attributes discovered!"
                    )
                    ntfmap = state["instances"][eojgc][eojcc][instance].get(
                        ENL_STATMAP, []
                    )
                    getmap = state["instances"][eojgc][eojcc][instance][ENL_GETMAP]
                    setmap = state["instances"][eojgc][eojcc][instance][ENL_SETMAP]

                    uidi = f"{uid}-{eojgc}-{eojcc}-{instance}"
                    name = None
                    if host_product_code == "WTY2001" and eojcc == 0x91:
                        # Panasonic WTY2001 Advanced Series Link Plus Wireless Adapter
                        await server.echonetMessage(
                            host,
                            eojgc,
                            eojcc,
                            instance,
                            GET,
                            [{"EPC": 0xFD}, {"EPC": 0xFE}],
                        )
                        # Use Use HW ID because the instance number is uncertain
                        # https://github.com/scottyphillips/echonetlite_homeassistant/issues/117#issuecomment-1929151918
                        uidi = _null_padded_optional_string(
                            state["instances"][eojgc][eojcc][instance][0xFE]
                        )
                        name = _null_padded_optional_string(
                            state["instances"][eojgc][eojcc][instance][0xFD]
                        )

                    instance_list.append(
                        {
                            "host": host,
                            "name": name,
                            "eojgc": eojgc,
                            "eojcc": eojcc,
                            "eojci": instance,
                            "ntfmap": ntfmap,
                            "getmap": getmap,
                            "setmap": setmap,
                            "uid": uid,  # Deprecated, for backwards compatibility
                            "uidi": uidi,
                            "manufacturer": manufacturer,
                            "host_product_code": host_product_code,
                        }
                    )

        # Proposal 004 F2: an all-unknown host must not yield a silent empty
        # list — the config flow would create an entry with no devices and no
        # explanation. ErrorConnect names the skipped EOCs and slots into the
        # existing callers (setup ConfigEntryNotReady, flow errors["base"],
        # IP-change logging).
        if not instance_list and skipped_instances:
            codes = ", ".join(f"{gc}-{cc}-{ci}" for gc, cc, ci in skipped_instances)
            raise ErrorConnect(
                f"no supported devices: every discovered instance at {host} "
                f"has an EOC unknown to pychonet ({codes})"
            )

        return instance_list
    finally:
        pass  # server is a shared resource — never closed here


async def async_discover_newhost(hass, host, init_server=None):
    if host not in _detected_hosts.keys():
        try:
            instance_list = await enumerate_instances(
                hass,
                host,
                newhost=True,
                init_server=init_server,
            )
            _LOGGER.debug("Node detected in %s", host)
        except ErrorConnect as e:
            _LOGGER.debug(
                "[IP-CHANGE] ErrorConnect while checking host=%s: %s",
                host,
                e,
            )
        except ErrorIpChanged as e:
            _LOGGER.debug(
                "[IP-CHANGE] IP change handled. New host=%s",
                e,
            )
        except Exception:
            _LOGGER.exception(
                "[IP-CHANGE] unexpected error while checking host=%s",
                host,
            )
        else:
            if len(instance_list):
                _detected_hosts.update({host: instance_list})
            else:
                _LOGGER.debug("[IP-CHANGE] no instances found for host=%s", host)
    else:
        _LOGGER.debug("[IP-CHANGE] host=%s already in _detected_hosts, ignored", host)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for echonetlite."""

    host = None
    title = ""
    discover_task = None
    instance_list = None
    instances = None
    VERSION = 1

    async def init_discover(self):
        server = None

        async def discover_callback(host):
            await async_discover_newhost(self.hass, host, init_server=server)

        if DOMAIN in self.hass.data:  # maybe set up by config entry?
            _LOGGER.debug("Node API listener already setup, reusing it for discovery.")
            server = self.hass.data[DOMAIN]["api"]
        else:
            # See enumerate_instances() for the full rationale: the UDP server
            # is a shared, long-lived resource. Register it in hass.data
            # immediately upon creation and never close it here — closing a
            # "temporary" server just before async_setup_entry needs one is
            # what caused intermittent discovery failures.
            udp = UDPServer()
            udp.run("0.0.0.0", 3610, loop=self.hass.loop)
            server = ECHONETAPIClient(server=udp)
            server.configure(
                message_timeout=150,
                logger=_LOGGER.debug,
                debug=True,
            )
            self.hass.data.setdefault(DOMAIN, {})
            self.hass.data[DOMAIN]["api"] = server

        server.configure(discover_callback=discover_callback)

        # Timeout after 30 seconds
        await server.discover()
        for x in range(0, 3000):
            await asyncio.sleep(0.01)
            if len(_detected_hosts):
                _LOGGER.debug("Node discovery successful.")
                break

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors = {}
        """Handle the initial step."""
        scm = STEP_USER_DATA_SCHEMA
        if user_input is None or user_input.get("host") == WORD_OF_AUTO_DISCOVERY:
            step = "user_man"
            if (
                user_input
                and user_input.get("host") == WORD_OF_AUTO_DISCOVERY
                and not len(_detected_hosts)
            ):
                await self.init_discover()
            if len(_detected_hosts):
                host = list(_detected_hosts.keys()).pop(0)
                title = _detected_hosts[host][0]["manufacturer"]
                if _detected_hosts[host][0]["host_product_code"]:
                    title += " " + _detected_hosts[host][0]["host_product_code"]
            else:
                if user_input is None:
                    host = title = WORD_OF_AUTO_DISCOVERY
                    step = "user"
                else:
                    host = ""
                    title = ""
                    errors["base"] = "not_found"
            scm = scm.extend(
                {
                    vol.Required("host", default=host): str,
                    vol.Required("title", default=title): str,
                }
            )
            return self.async_show_form(step_id=step, data_schema=scm, errors=errors)
        try:
            self.instance_list = await enumerate_instances(
                self.hass, user_input["host"]
            )
            _LOGGER.debug("Node detected")
        except ErrorConnect as e:
            errors["base"] = f"{e}"
        else:
            self.host = user_input["host"]
            self.title = user_input["title"]
            return await self.async_step_finish(user_input)

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    async def async_step_user_man(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return await self.async_step_user(user_input)

    async def async_step_finish(self, user_input=None):
        if len(_detected_hosts) and self.host in _detected_hosts.keys():
            _detected_hosts.pop(self.host)
        return self.async_create_entry(
            title=self.title,
            data={"host": self.host, "instances": self.instance_list},
            options={"other_mode": "as_off"},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return OptionsFlowHandler(config_entry)


class ErrorConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class ErrorIpChanged(HomeAssistantError):
    """Error to indicate we cannot connect."""


def _ha_ui_swing_choices(setmap):
    """The ``ha_ui_swing`` choice dict one HVAC instance's setmap offers
    (017 §2.1 — the pre-017 per-instance list-building, unchanged): the
    merged option lists of 0xA1/0xA3/0xA4 in ``USER_OPTIONS`` order,
    minus the pop-list when 0xA4 (``ENL_AIR_VERT``) is settable. Empty
    when no swing opcode is in the setmap."""
    option_list = {}
    for opt in USER_OPTIONS:
        if opt in setmap and opt in [ENL_AIR_VERT, ENL_AUTO_DIRECTION, ENL_SWING_MODE]:
            option_list.update(USER_OPTIONS[opt]["option_list"])
    if ENL_AIR_VERT in setmap:
        for del_key in [
            "auto",
            "non-auto",
            "auto-horiz",
            "not-used",
            "horiz",
            "vert-horiz",
        ]:
            option_list.pop(del_key, None)
    return option_list


def _common_ha_ui_swing_choices(instances):
    """The choices valid for EVERY HVAC instance in the entry (017 §2):
    the intersection of the per-instance choice dicts over all instances
    with a non-empty list, preserving the first such instance's key
    order (and labels). An empty intersection means the field is not
    offered at all (017 §2.4) — with the option unset, ``climate``
    derives a per-instance list from each device's own setmap."""
    lists = [
        c
        for i in instances
        if i["eojgc"] == 0x01 and i["eojcc"] == 0x30
        if (c := _ha_ui_swing_choices(i["setmap"]))
    ]
    if not lists:
        return {}
    first, *rest = lists
    return {k: v for k, v in first.items() if all(k in r for r in rest)}


class OptionsFlowHandler(config_entries.OptionsFlow):
    def __init__(self, config):
        self._config_entry = config
        self._data = {}

    async def async_step_init(self, user_input=None):
        """Manage the options."""
        data_schema_structure = {}

        # ha_ui_swing is per entry but applied to every HVAC entity, so
        # its choices are computed once across all instances (017 §2) —
        # see _common_ha_ui_swing_choices.
        swing_choices = _common_ha_ui_swing_choices(
            self._config_entry.data["instances"]
        )

        # Handle HVAC and Air Cleaner User configurable options
        for instance in self._config_entry.data["instances"]:
            if (
                instance["eojgc"] == 0x01 and instance["eojcc"] == 0x30
            ):  # HomeAirConditioner
                ha_swing_list = []
                for option in list(USER_OPTIONS.keys()):
                    if option in instance["setmap"]:
                        if option in [ENL_AIR_VERT, ENL_AUTO_DIRECTION, ENL_SWING_MODE]:
                            ha_swing_list.append(option)
                        if (
                            self._config_entry.options.get(
                                USER_OPTIONS[option]["option"]
                            )
                            is not None
                        ):
                            option_default = self._config_entry.options.get(
                                USER_OPTIONS[option]["option"]
                            )
                        else:
                            if isinstance(USER_OPTIONS[option]["option_list"], list):
                                # single select
                                option_default = USER_OPTIONS[option]["option_list"][0][
                                    "value"
                                ]
                            elif isinstance(USER_OPTIONS[option]["option_list"], dict):
                                # multi selectable
                                option_default = list(
                                    USER_OPTIONS[option]["option_list"].keys()
                                )
                            else:
                                option_default = []
                        data_schema_structure.update(
                            {
                                vol.Optional(
                                    USER_OPTIONS[option]["option"],
                                    default=option_default,
                                ): cv.multi_select(USER_OPTIONS[option]["option_list"])
                            }
                        )

                # Handle setting Climate entity UI swing mode
                # (017: one common choice dict for the whole entry, so
                # the repeated dict.update below writes identical keys —
                # the old first-default/last-validator mix is gone).
                if len(ha_swing_list) > 0 and swing_choices:
                    saved = self._config_entry.options.get(OPTION_HA_UI_SWING)
                    # Clamp the default to the allowed choices (017 §2.3);
                    # a hand-edited non-list is treated as unset
                    # (016 F3 hardening). An explicitly saved [] stays [].
                    option_default = (
                        list(swing_choices)
                        if not isinstance(saved, list)
                        else [k for k in saved if k in swing_choices]
                    )
                    data_schema_structure.update(
                        {
                            vol.Optional(
                                OPTION_HA_UI_SWING,
                                default=option_default,
                            ): cv.multi_select(swing_choices)
                        }
                    )

                # Handle setting temperature ranges for various modes of operation
                for option in list(TEMP_OPTIONS.keys()):
                    default_temp = TEMP_OPTIONS[option]["min"]
                    if self._config_entry.options.get(option) is not None:
                        default_temp = self._config_entry.options.get(option)
                    else:
                        default_temp = TEMP_OPTIONS[option]["default"]
                    data_schema_structure.update(
                        {
                            vol.Required(option, default=default_temp): vol.All(
                                vol.Coerce(int),
                                vol.Range(
                                    min=TEMP_OPTIONS[option]["min"],
                                    max=TEMP_OPTIONS[option]["max"],
                                ),
                            )
                        }
                    )

                # Handle setting for the operation mode "Other"
                option_default = "as_off"
                if self._config_entry.options.get(CONF_OTHER_MODE) is not None:
                    option_default = self._config_entry.options.get(CONF_OTHER_MODE)
                data_schema_structure.update(
                    {
                        vol.Optional(
                            USER_OPTIONS[ENL_HVAC_MODE]["option"],
                            default=option_default,
                        ): selector(
                            {
                                "select": {
                                    "options": USER_OPTIONS[ENL_HVAC_MODE][
                                        "option_list"
                                    ],
                                    "mode": "dropdown",
                                }
                            }
                        )
                    }
                )

            elif instance["eojgc"] == 0x01 and instance["eojcc"] == 0x35:  # AirCleaner
                for option in list(USER_OPTIONS.keys()):
                    if option in instance["setmap"]:
                        option_default = []
                        if (
                            self._config_entry.options.get(
                                USER_OPTIONS[option]["option"]
                            )
                            is not None
                        ):
                            option_default = self._config_entry.options.get(
                                USER_OPTIONS[option]["option"]
                            )
                        data_schema_structure.update(
                            {
                                vol.Optional(
                                    USER_OPTIONS[option]["option"],
                                    default=option_default,
                                ): cv.multi_select(USER_OPTIONS[option]["option_list"])
                            }
                        )

        for key, option in MISC_OPTIONS.items():
            if "min" in option and "max" in option:
                _type = vol.All(
                    vol.Coerce(option["type"]),
                    vol.Range(min=option["min"], max=option["max"]),
                )
            else:
                _type = option["type"]
            if type(option["default"]) == list and type(option["default"][0]) == dict:
                option_default = None
                for instance in self._config_entry.data["instances"]:
                    option_default = (
                        option["default"][0]
                        .get(instance["eojgc"], {})
                        .get(instance["eojcc"])
                    )
                    if option_default != None:
                        break
                if option_default == None:
                    option_default = option["default"][1]
            else:
                option_default = option["default"]
            data_schema_structure.update(
                {
                    vol.Required(
                        key,
                        default=self._config_entry.options.get(key, option_default),
                    ): _type
                }
            )

        if user_input is not None or not any(data_schema_structure):
            if user_input is not None:
                self._data.update(user_input)
            return self.async_create_entry(title="", data=self._data)
            # return await self.async_step_misc()
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(data_schema_structure),
        )

    async def async_step_misc(self, user_input=None):
        """Manage the options."""
        data_schema_structure = {}

        for key, option in MISC_OPTIONS.items():
            data_schema_structure.update(
                {
                    vol.Optional(
                        key,
                        default=self._config_entry.options.get(key, option["default"]),
                    ): option["type"]
                }
            )

        if user_input is not None:
            self._data.update(user_input)
            return self.async_create_entry(title="", data=self._data)
        return self.async_show_form(
            step_id="misc",
            data_schema=vol.Schema(data_schema_structure),
        )
