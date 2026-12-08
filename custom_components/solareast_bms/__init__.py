"""SolarEast PowerCool-LFP-HV battery (BMS) integration."""
from __future__ import annotations

from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .card_loader import async_register_card, async_remove_card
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
from .soc_seed import async_seed_estimator

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CARD_FILE = "solareast-battery-card.js"
CARD_URL = f"/{DOMAIN}/{CARD_FILE}"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the dashboard card and load it in the frontend."""
    integration = await async_get_integration(hass, DOMAIN)
    await async_register_card(
        hass, DOMAIN, CARD_URL, Path(__file__).parent / "frontend" / CARD_FILE, str(integration.version)
    )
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
    await async_seed_estimator(hass, entry, coordinator.estimator)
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


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the card's dashboard resource when the last entry is deleted."""
    others = [e for e in hass.config_entries.async_entries(DOMAIN) if e.entry_id != entry.entry_id]
    if not others:
        await async_remove_card(hass, CARD_URL)
