"""SolarEast PowerCool-LFP-HV battery (BMS) integration."""
from __future__ import annotations

from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .const import (
    DOMAIN,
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
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CARD_FILE = "solareast-battery-card.js"
CARD_URL = f"/{DOMAIN}/{CARD_FILE}"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the dashboard card and load it in the frontend."""
    integration = await async_get_integration(hass, DOMAIN)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(Path(__file__).parent / "frontend" / CARD_FILE), False)]
    )
    # the version query makes browsers fetch the new file after an update
    add_extra_js_url(hass, f"{CARD_URL}?v={integration.version}")
    return True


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
