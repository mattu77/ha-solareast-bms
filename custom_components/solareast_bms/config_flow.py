"""Config flow: manual IP entry, network scan and DHCP discovery."""
from __future__ import annotations

import asyncio
from ipaddress import ip_network
import logging
from typing import Any

import voluptuous as vol

from homeassistant.components import network
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers.device_registry import format_mac

from .const import (
    CONF_CAPACITY_AH,
    CONF_CELL_RESISTANCE,
    CONF_MIN_INTERVAL,
    DEFAULT_CAPACITY_AH,
    DEFAULT_CELL_RESISTANCE,
    DEFAULT_MIN_INTERVAL,
    DEFAULT_PORT,
    DEFAULT_UNIT,
    DOMAIN,
)
from .decoder import BLOCK_IDENTITY, decode_identity, is_solareast
from .modbus import ModbusError, ModbusNoAnswer, read_registers

_LOGGER = logging.getLogger(__name__)

MAX_SCAN_HOSTS = 1024
RETRY_PAUSE = 32  # the BMS stays silent for ~30 s after any request


class NotSolarEast(Exception):
    """The device answered but is not a SolarEast BMS."""


async def async_probe(host: str, port: int) -> str:
    """Return the battery serial, or raise ModbusError / NotSolarEast."""
    function, address, count = BLOCK_IDENTITY
    try:
        regs = await read_registers(host, port, DEFAULT_UNIT, function, address, count, timeout=6.0)
    except ModbusNoAnswer:
        # Connected but silent: probably asked too soon after another request.
        await asyncio.sleep(RETRY_PAUSE)
        regs = await read_registers(host, port, DEFAULT_UNIT, function, address, count, timeout=6.0)
    identity, serial = decode_identity(regs)
    if not is_solareast(identity) or not serial:
        raise NotSolarEast(identity)
    return serial


async def _port_open(host: str, port: int, sem: asyncio.Semaphore) -> bool:
    async with sem:
        try:
            async with asyncio.timeout(1.0):
                _, writer = await asyncio.open_connection(host, port)
        except (OSError, TimeoutError):
            return False
        writer.close()
        return True


class SolarEastConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._host: str | None = None
        self._port: int = DEFAULT_PORT
        self._serial: str | None = None
        self._found: dict[str, str] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SolarEastOptionsFlow()

    def _create(self) -> ConfigFlowResult:
        return self.async_create_entry(
            title=f"SolarEast BMS {self._serial}",
            data={CONF_HOST: self._host, CONF_PORT: self._port},
        )

    def _configured_hosts(self) -> set[str]:
        return {e.data.get(CONF_HOST) for e in self._async_current_entries()}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=["manual", "scan"])

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._host = user_input[CONF_HOST].strip()
            self._port = user_input[CONF_PORT]
            try:
                self._serial = await async_probe(self._host, self._port)
            except ModbusError:
                errors["base"] = "cannot_connect"
            except NotSolarEast:
                errors["base"] = "not_solareast"
            else:
                await self.async_set_unique_id(self._serial, raise_on_progress=False)
                self._abort_if_unique_id_configured(updates={CONF_HOST: self._host, CONF_PORT: self._port})
                return self._create()
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=(user_input or {}).get(CONF_HOST, "")): str,
                vol.Required(CONF_PORT, default=(user_input or {}).get(CONF_PORT, DEFAULT_PORT)): vol.All(
                    int, vol.Range(min=1, max=65535)
                ),
            }
        )
        return self.async_show_form(step_id="manual", data_schema=schema, errors=errors)

    async def async_step_scan(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Scan the local IPv4 networks for Modbus devices that identify as SolarEast."""
        if user_input is not None:
            self._host = user_input[CONF_HOST]
            self._serial = self._found[self._host]
            await self.async_set_unique_id(self._serial, raise_on_progress=False)
            self._abort_if_unique_id_configured(updates={CONF_HOST: self._host})
            return self._create()

        hosts: set[str] = set()
        for adapter in await network.async_get_adapters(self.hass):
            if not adapter["enabled"]:
                continue
            for ip in adapter["ipv4"]:
                net = ip_network(f"{ip['address']}/{ip['network_prefix']}", strict=False)
                if net.is_loopback or net.num_addresses > MAX_SCAN_HOSTS:
                    continue
                hosts.update(str(h) for h in net.hosts() if str(h) != ip["address"])
        hosts -= self._configured_hosts()  # never disturb a battery that is already polled

        sem = asyncio.Semaphore(128)
        ordered = sorted(hosts)
        results = await asyncio.gather(*(_port_open(h, DEFAULT_PORT, sem) for h in ordered))
        self._found = {}
        for host in (h for h, is_open in zip(ordered, results) if is_open):
            try:
                self._found[host] = await async_probe(host, DEFAULT_PORT)
            except (ModbusError, NotSolarEast) as err:
                _LOGGER.debug("%s has Modbus open but is not a SolarEast BMS: %r", host, err)
        if not self._found:
            return self.async_abort(reason="no_devices_found")
        self._port = DEFAULT_PORT
        schema = vol.Schema(
            {vol.Required(CONF_HOST): vol.In({h: f"{h} ({s})" for h, s in self._found.items()})}
        )
        return self.async_show_form(step_id="scan", data_schema=schema)

    async def async_step_dhcp(self, discovery_info: Any) -> ConfigFlowResult:
        """A device with the ESP32 default hostname appeared; check whether it is a battery."""
        host = discovery_info.ip
        if host in self._configured_hosts():
            return self.async_abort(reason="already_configured")
        try:
            serial = await async_probe(host, DEFAULT_PORT)
        except ModbusError:
            return self.async_abort(reason="cannot_connect")
        except NotSolarEast:
            return self.async_abort(reason="not_solareast")
        await self.async_set_unique_id(serial)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})
        self._host, self._port, self._serial = host, DEFAULT_PORT, serial
        self.context["title_placeholders"] = {"serial": serial, "host": host}
        _LOGGER.debug("Discovered SolarEast BMS %s at %s (%s)", serial, host, format_mac(discovery_info.macaddress))
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self._create()
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"serial": self._serial or "", "host": self._host or ""},
        )


class SolarEastOptionsFlow(OptionsFlow):
    """Polling interval and SOC-estimate parameters."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        opts = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(CONF_MIN_INTERVAL, default=opts.get(CONF_MIN_INTERVAL, DEFAULT_MIN_INTERVAL)): vol.All(
                    vol.Coerce(int), vol.Range(min=15, max=600)
                ),
                vol.Required(CONF_CAPACITY_AH, default=opts.get(CONF_CAPACITY_AH, DEFAULT_CAPACITY_AH)): vol.All(
                    vol.Coerce(float), vol.Range(min=10, max=1000)
                ),
                vol.Required(
                    CONF_CELL_RESISTANCE, default=opts.get(CONF_CELL_RESISTANCE, DEFAULT_CELL_RESISTANCE)
                ): vol.All(vol.Coerce(float), vol.Range(min=0, max=20)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
