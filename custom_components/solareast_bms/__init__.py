"""SolarEast PowerCool-LFP-HV battery (BMS) integration."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant

from .const import (
    CONF_CAPACITY_AH,
    CONF_CELL_RESISTANCE,
    CONF_MIN_INTERVAL,
    DEFAULT_CAPACITY_AH,
    DEFAULT_CELL_RESISTANCE,
    DEFAULT_MIN_INTERVAL,
    DEFAULT_PORT,
    DEFAULT_UNIT,
)
from .coordinator import SolarEastCoordinator
from .modbus import SolarEastClient

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one battery."""
    interval = entry.options.get(CONF_MIN_INTERVAL, DEFAULT_MIN_INTERVAL)
    client = SolarEastClient(
        entry.data[CONF_HOST],
        entry.data.get(CONF_PORT, DEFAULT_PORT),
        DEFAULT_UNIT,
        # the coordinator ticks at `interval`; keep the hard gap just below it
        max(1.0, interval - 2),
    )
    coordinator = SolarEastCoordinator(
        hass,
        entry,
        client,
        interval,
        entry.options.get(CONF_CAPACITY_AH, DEFAULT_CAPACITY_AH),
        entry.options.get(CONF_CELL_RESISTANCE, DEFAULT_CELL_RESISTANCE),
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a battery."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
