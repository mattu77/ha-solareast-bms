"""Overall alarm binary sensor."""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .entity import SolarEastEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    async_add_entities([AlarmBinarySensor(entry.runtime_data, "alarm_any")])


class AlarmBinarySensor(SolarEastEntity, BinarySensorEntity):
    """On while any (computed) alarm is active."""

    _attr_name = "Alarm"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.get("alarm_any")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "active_alarms": self.coordinator.data.get("active_alarm_list", []),
            "source": "computed from live values and the BMS's stored thresholds",
        }
