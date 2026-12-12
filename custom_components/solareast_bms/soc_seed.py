"""Start the SOC estimate from what Home Assistant already knows.

1. The anchor stored in the estimated-SOC sensor's last state (normal restart),
   unless it was taken from the voltage alone.
2. Otherwise the last full charge in the recorder history (first start, or an
   upgrade from a version without anchors): the last time the highest cell
   reached FULL_CELL_V, with the BMS energy totals recorded at that moment.

If neither is available the estimator anchors itself on the voltage curve and
becomes exact at the next full charge.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.restore_state import async_get as async_get_restore_state
from homeassistant.util import dt as dt_util

from .decoder import FULL_CELL_V, SocEstimator

_LOGGER = logging.getLogger(__name__)
HISTORY_DAYS = 30
ROUGH_REASON = "voltage only"  # start of SocEstimator's anchor_reason for a voltage-only anchor


def _entity_id(hass: HomeAssistant, entry: ConfigEntry, key: str) -> str | None:
    serial = entry.unique_id or entry.entry_id
    return er.async_get(hass).async_get_entity_id("sensor", entry.domain, f"{serial}_{key}")


def _stored_state(hass: HomeAssistant, entity_id: str):
    """The entity's state saved at the last shutdown (API changed in HA 2026.12)."""
    data = async_get_restore_state(hass)
    if hasattr(data, "async_get_stored_state"):
        return data.async_get_stored_state(entity_id)
    return data.last_states.get(entity_id)


async def async_seed_estimator(hass: HomeAssistant, entry: ConfigEntry, est: SocEstimator) -> None:
    """Never raises; leaves the estimator unanchored when nothing is found."""
    try:
        soc_id = _entity_id(hass, entry, "soc_estimated")
        stored = _stored_state(hass, soc_id) if soc_id else None
        attrs = dict(stored.state.attributes) if stored is not None else {}
        # an anchor taken from the voltage alone is rough: a full charge in the history is better
        rough = str(attrs.get("anchor_reason") or "").startswith(ROUGH_REASON)
        if attrs and not rough and est.restore(attrs):
            _LOGGER.debug("SOC estimate restored: %s", est.info)
            return
        await _async_seed_from_history(hass, entry, est)
        if not est.anchored and attrs and est.restore(attrs):
            _LOGGER.debug("SOC estimate restored (rough, no full charge in the history): %s", est.info)
    except Exception:  # noqa: BLE001 - seeding is best effort
        _LOGGER.exception("Could not seed the SOC estimate; it will start from the voltage")


async def _async_seed_from_history(hass: HomeAssistant, entry: ConfigEntry, est: SocEstimator) -> None:
    if "recorder" not in hass.config.components:
        _LOGGER.debug("No history lookup, recorder not loaded")
        return
    from homeassistant.components.recorder import get_instance, history

    ids = {key: _entity_id(hass, entry, key) for key in ("cell_max_voltage", "charge_total", "discharge_total")}
    if not all(ids.values()):
        _LOGGER.debug("No history lookup, entities missing: %s", ids)
        return
    end = dt_util.utcnow()
    start = end - timedelta(days=HISTORY_DAYS)
    recorder = get_instance(hass)

    changes = await recorder.async_add_executor_job(
        history.state_changes_during_period, hass, start, end, ids["cell_max_voltage"]
    )
    # the end of the last full period: the first reading after the last one at or above FULL_CELL_V
    full_at: datetime | None = None
    full_seen = False
    for state in changes.get(ids["cell_max_voltage"], []):
        try:
            value = float(state.state)
        except ValueError:
            continue
        if value >= FULL_CELL_V:
            full_seen, full_at = True, state.last_updated
        elif full_seen:
            full_at, full_seen = state.last_updated - timedelta(seconds=1), False
    if full_at is None:
        _LOGGER.debug("No full charge in the last %d days of %s", HISTORY_DAYS, ids["cell_max_voltage"])
        return

    totals = {}
    for key in ("charge_total", "discharge_total"):
        totals[key] = await recorder.async_add_executor_job(_last_number_before, hass, ids[key], full_at)
    if None in totals.values():
        _LOGGER.debug("No energy totals recorded before %s: %s", full_at, totals)
        return
    charge, discharge = totals["charge_total"], totals["discharge_total"]
    est.set_anchor(100.0, full_at.timestamp(), "full charge found in history", charge, discharge)
    _LOGGER.info("SOC estimate anchored at the full charge of %s", full_at.isoformat())


def _last_number_before(hass: HomeAssistant, entity_id: str, when: datetime) -> float | None:
    """Latest numeric state of `entity_id` at or before `when` (within a day)."""
    from homeassistant.components.recorder import history

    changes = history.state_changes_during_period(
        hass, when - timedelta(days=1), when, entity_id, descending=True, limit=50
    )
    for state in changes.get(entity_id, []):
        try:
            return float(state.state)
        except ValueError:
            continue
    return None
