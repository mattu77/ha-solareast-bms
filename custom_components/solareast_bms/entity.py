"""Shared entity base."""
from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL
from .coordinator import SolarEastCoordinator


class SolarEastEntity(CoordinatorEntity[SolarEastCoordinator]):
    """Base class: one device per battery stack."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SolarEastCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        serial = entry.unique_id or entry.entry_id
        self._key = key
        self._attr_unique_id = f"{serial}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=entry.title,
            serial_number=entry.unique_id,
            configuration_url=None,
        )

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.get(self._key) is not None
