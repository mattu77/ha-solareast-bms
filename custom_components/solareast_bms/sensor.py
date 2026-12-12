"""Sensors for the SolarEast PowerCool BMS."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import SolarEastCoordinator
from .decoder import ALARM_BY_KEY, ALARMS, LEVELS, alarm_thresholds
from .entity import SolarEastEntity

V = UnitOfElectricPotential.VOLT
C = UnitOfTemperature.CELSIUS
DIAG = EntityCategory.DIAGNOSTIC
MEAS = SensorStateClass.MEASUREMENT
TOTAL = SensorStateClass.TOTAL_INCREASING

# 0.3.x: "current limit (unconfirmed)" turned out to be fixed maximums, and
# registers 154/155/178/188 were identified as duplicates of existing values.
REMOVED_KEYS = ("charge_current_limit", "discharge_current_limit", "raw_154", "raw_155", "raw_178", "raw_188")


@dataclass(frozen=True, kw_only=True)
class Desc(SensorEntityDescription):
    """Sensor description; `key` is the key in the coordinator data."""


def _volt(key: str, name: str, precision: int = 1, **kw: Any) -> Desc:
    return Desc(key=key, name=name, native_unit_of_measurement=V, device_class=SensorDeviceClass.VOLTAGE,
                state_class=MEAS, suggested_display_precision=precision, **kw)


def _temp(key: str, name: str, **kw: Any) -> Desc:
    return Desc(key=key, name=name, native_unit_of_measurement=C, device_class=SensorDeviceClass.TEMPERATURE,
                state_class=MEAS, suggested_display_precision=1, **kw)


def _raw(key: str, name: str) -> Desc:
    return Desc(key=key, name=name, entity_category=DIAG, entity_registry_enabled_default=False)


SENSORS: tuple[Desc, ...] = (
    _volt("pack_voltage", "Pack voltage"),
    _volt("bus_voltage", "Bus voltage"),
    Desc(key="current", name="Current", native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
         device_class=SensorDeviceClass.CURRENT, state_class=MEAS, suggested_display_precision=1),
    Desc(key="power", name="Power", native_unit_of_measurement=UnitOfPower.WATT,
         device_class=SensorDeviceClass.POWER, state_class=MEAS, suggested_display_precision=0),
    Desc(key="battery_state", name="Battery state", device_class=SensorDeviceClass.ENUM,
         options=["charging", "discharging", "standing"], translation_key="battery_state"),
    Desc(key="soc", name="State of charge (BMS)", native_unit_of_measurement=PERCENTAGE,
         device_class=SensorDeviceClass.BATTERY, state_class=MEAS),
    Desc(key="soc_voltage_estimate", name="State of charge (voltage only)", native_unit_of_measurement=PERCENTAGE,
         state_class=MEAS, suggested_display_precision=0, entity_category=DIAG, icon="mdi:battery-unknown"),
    Desc(key="soh", name="State of health", native_unit_of_measurement=PERCENTAGE, state_class=MEAS,
         icon="mdi:battery-heart-variant"),
    _volt("cell_max_voltage", "Highest cell voltage", 3),
    _volt("cell_min_voltage", "Lowest cell voltage", 3),
    _volt("cell_avg_voltage", "Average cell voltage", 3),
    Desc(key="cell_voltage_delta", name="Cell voltage difference",
         native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT, device_class=SensorDeviceClass.VOLTAGE,
         state_class=MEAS, suggested_display_precision=0),
    Desc(key="cell_max_number", name="Highest cell number", entity_category=DIAG, icon="mdi:numeric"),
    Desc(key="cell_min_number", name="Lowest cell number", entity_category=DIAG, icon="mdi:numeric"),
    _temp("temp_max", "Highest cell temperature"),
    _temp("temp_min", "Lowest cell temperature"),
    _temp("temp_avg", "Average cell temperature"),
    _temp("temp_delta", "Cell temperature difference"),
    Desc(key="temp_max_sensor", name="Warmest sensor number", entity_category=DIAG, icon="mdi:numeric"),
    Desc(key="temp_min_sensor", name="Coolest sensor number", entity_category=DIAG, icon="mdi:numeric"),
    _temp("board_temperature", "BMS circuit board temperature", entity_category=DIAG),
    _volt("board_voltage", "BMS circuit board voltage", entity_category=DIAG),
    Desc(key="cycles", name="Cycle count", state_class=TOTAL, icon="mdi:battery-sync"),
    Desc(key="charge_total", name="Accumulated charging energy", native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
         device_class=SensorDeviceClass.ENERGY, state_class=TOTAL, suggested_display_precision=1),
    Desc(key="discharge_total", name="Accumulated discharging energy",
         native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR, device_class=SensorDeviceClass.ENERGY,
         state_class=TOTAL, suggested_display_precision=1),
    Desc(key="single_charge", name="Single charging energy", native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
         device_class=SensorDeviceClass.ENERGY, state_class=TOTAL, suggested_display_precision=1),
    Desc(key="active_alarms", name="Active alarms", icon="mdi:alert-circle-outline"),
    Desc(key="single_discharge", name="Single discharging energy",
         native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR, device_class=SensorDeviceClass.ENERGY,
         state_class=TOTAL, suggested_display_precision=1),
    # Fixed configuration values, not the live limits sent to the inverter.
    Desc(key="max_charge_current", name="Maximum charge current",
         native_unit_of_measurement=UnitOfElectricCurrent.AMPERE, device_class=SensorDeviceClass.CURRENT,
         suggested_display_precision=0, entity_category=DIAG, icon="mdi:battery-arrow-up-outline"),
    Desc(key="max_discharge_current", name="Maximum discharge current",
         native_unit_of_measurement=UnitOfElectricCurrent.AMPERE, device_class=SensorDeviceClass.CURRENT,
         suggested_display_precision=0, entity_category=DIAG, icon="mdi:battery-arrow-down-outline"),
    # --- values whose meaning is not confirmed ---
    *(_temp(f"box_temperature_{i}", f"Control box temperature {i} (unconfirmed)", entity_category=DIAG)
      for i in range(1, 5)),
    *(_volt(f"half_voltage_{i}", f"Half-pack voltage {i} (unconfirmed)", entity_category=DIAG,
            entity_registry_enabled_default=False) for i in range(1, 7)),
    _raw("insulation_positive", "Insulation resistance positive (unconfirmed)"),
    _raw("insulation_negative", "Insulation resistance negative (unconfirmed)"),
    Desc(key="pack_soc_max", name="Highest pack state of charge", native_unit_of_measurement=PERCENTAGE,
         entity_category=DIAG, entity_registry_enabled_default=False),
    Desc(key="pack_soc_min", name="Lowest pack state of charge", native_unit_of_measurement=PERCENTAGE,
         entity_category=DIAG, entity_registry_enabled_default=False),
    Desc(key="pack_soh_min", name="Lowest pack state of health", native_unit_of_measurement=PERCENTAGE,
         entity_category=DIAG, entity_registry_enabled_default=False),
    *(_raw(f"raw_{a}", f"Unknown register {a}") for a in (1, 2, 3, 7, 156, 157, 158, 159, 160)),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator: SolarEastCoordinator = entry.runtime_data
    # Entities that earlier versions created and that no longer exist.
    registry = er.async_get(hass)
    serial = entry.unique_id or entry.entry_id
    for key in REMOVED_KEYS:
        if entity_id := registry.async_get_entity_id("sensor", DOMAIN, f"{serial}_{key}"):
            registry.async_remove(entity_id)
    entities: list[SensorEntity] = [SolarEastSensor(coordinator, d) for d in SENSORS]
    entities.append(EstimatedSocSensor(coordinator))
    entities.append(OverviewSensor(coordinator))
    entities.extend(AlarmLevelSensor(coordinator, a.key) for a in ALARMS)
    async_add_entities(entities)

    # Per-cell voltages and per-sensor temperatures appear once their block
    # has been read (the pack count is not known beforehand).
    known: set[str] = set()

    @callback
    def _add_dynamic() -> None:
        new: list[SensorEntity] = []
        for key in coordinator.data:
            if key in known:
                continue
            prefix, _, index = key.partition("_")
            if not index.isdigit():
                continue
            if prefix == "cell":
                known.add(key)
                new.append(SolarEastSensor(coordinator, _volt(key, f"Cell {int(index):02d} voltage", 3, entity_category=DIAG)))
            elif prefix == "temp":
                known.add(key)
                new.append(SolarEastSensor(coordinator, _temp(key, f"Temperature sensor {int(index):02d}", entity_category=DIAG)))
        if new:
            async_add_entities(new)

    _add_dynamic()
    entry.async_on_unload(coordinator.async_add_listener(_add_dynamic))


class SolarEastSensor(SolarEastEntity, SensorEntity):
    """A value read from (or derived from) the BMS registers."""

    entity_description: Desc

    def __init__(self, coordinator: SolarEastCoordinator, description: Desc) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.coordinator.data.get(self._key)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        data = self.coordinator.data
        if self._key in ("cell_max_voltage", "cell_min_voltage"):
            which = self._key[5:8]
            return {"cell": data.get(f"cell_{which}_number"), "pack": data.get(f"cell_{which}_pack")}
        if self._key in ("temp_max", "temp_min"):
            return {"sensor": data.get(f"{self._key}_sensor"), "pack": data.get(f"{self._key}_pack")}
        if self._key == "active_alarms":
            return {"source": "computed from live values and the BMS's stored thresholds"}
        return None


class EstimatedSocSensor(SolarEastEntity, RestoreSensor):
    """SOC counted with the BMS energy totals from the last full charge.

    A RestoreSensor so that Home Assistant stores the last state; its
    attributes carry the anchor, which `soc_seed` reads back at start-up.
    """

    _attr_name = "State of charge (estimated)"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_state_class = MEAS
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: SolarEastCoordinator) -> None:
        super().__init__(coordinator, "soc_estimated")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.get("soc_estimated")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        info = dict(self.coordinator.estimator.info)
        ts = info.get("anchor_timestamp")
        if ts:
            info["anchored_at"] = dt_util.utc_from_timestamp(ts).isoformat()
        return info


class AlarmLevelSensor(SolarEastEntity, SensorEntity):
    """Alarm class (none / 1st / 2nd / 3rd) for one protection."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(LEVELS)
    _attr_translation_key = "alarm_level"
    _attr_icon = "mdi:shield-alert-outline"

    def __init__(self, coordinator: SolarEastCoordinator, alarm_key: str) -> None:
        super().__init__(coordinator, f"alarm_{alarm_key}")
        self._alarm = ALARM_BY_KEY[alarm_key]
        self._attr_name = f"{self._alarm.name} alarm"

    @property
    def native_value(self) -> str | None:
        return self.coordinator.data.get(self._key)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self.coordinator
        attrs: dict[str, Any] = {"source": "computed", "unit": self._alarm.unit}
        value = self._alarm.value(c.data)
        if value is not None:
            attrs["value"] = round(value, 3)
        if c.trip is not None and c.release is not None:
            trip, release = alarm_thresholds(self._alarm, c.data.get("battery_state", "standing"), c.trip, c.release)
            for i in range(3):
                attrs[f"class_{i + 1}_trip"] = round(trip[i], 3)
                attrs[f"class_{i + 1}_release"] = round(release[i], 3)
        return attrs


# Figures of the battery card that have an entity of their own (cell_<n> are added per cell).
OVERVIEW_ENTITY_KEYS = (
    "pack_voltage", "power", "current", "cell_voltage_delta", "temp_max", "temp_min",
    "soh", "cycles", "soc", "soc_estimated",
)


class OverviewSensor(SolarEastEntity, SensorEntity):
    """Carries the whole battery picture in its attributes for the dashboard card."""

    _attr_name = "Battery overview"
    _attr_icon = "mdi:battery-charging-high"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["charging", "discharging", "standing"]
    _attr_translation_key = "battery_state"
    # Large and fast-changing: keep it out of the recorder database.
    _unrecorded_attributes = frozenset({"packs", "alarms", "cell_limits", "entities"})

    def __init__(self, coordinator: SolarEastCoordinator) -> None:
        super().__init__(coordinator, "overview")

    @property
    def native_value(self) -> str | None:
        return self.coordinator.data.get("battery_state")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "solareast_overview": True,
            **(self.coordinator.data.get("overview") or {}),
            "entities": self._entities(),
        }

    def _entities(self) -> dict[str, str]:
        """The entity ids of the figures the card shows, so it can open their history."""
        registry = er.async_get(self.hass)
        serial = self.coordinator.config_entry.unique_id or self.coordinator.config_entry.entry_id
        keys = [*OVERVIEW_ENTITY_KEYS, *(k for k in self.coordinator.data if k.startswith("cell_") and k[5:].isdigit())]
        found = {}
        for key in keys:
            if entity_id := registry.async_get_entity_id("sensor", DOMAIN, f"{serial}_{key}"):
                found[key] = entity_id
        return found
