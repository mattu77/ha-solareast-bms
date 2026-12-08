"""Serve a dashboard card file and keep the dashboards loading its current version.

The card is served at `<url>?v=<version>-<content hash>`. Requests for that exact
URL are answered as immutable (cached for a year, like Home Assistant's own
frontend files), so browsers and the companion apps keep a local copy and the card
still loads when the network is slow. Any other `v` gets the current file with
`Cache-Control: no-cache`, so a stale copy is never stored under a current URL.

The URL is registered as a Lovelace dashboard resource (as HACS does), not as a
frontend "extra module". Extra modules are written into the page HTML, which the
Home Assistant service worker caches per page and serves stale-while-revalidate:
a page last opened before a card was installed or updated would load an old card
list and show "Configuration error" until reloaded twice. Dashboards read the
resource list over the websocket on every load, so it is always current. When
dashboard resources are managed in YAML the extra-module route is the fallback.

Once a minute the file is hashed again; when it changed (a card update copied in
without a restart) the resource URL is updated.

Shared by ha-solareast-bms, ha-solarman-inverter-card, ha-heatpump-energy-card,
ha-thermometers-card and ha-cameras-card; keep the copies identical.
"""
from __future__ import annotations

from datetime import timedelta
import hashlib
import logging
from pathlib import Path
from typing import Any

from aiohttp import web

from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_track_time_interval

_LOGGER = logging.getLogger(__name__)
CHECK_INTERVAL = timedelta(seconds=60)
IMMUTABLE = "public, max-age=31536000, immutable"


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


class _CardFileView(HomeAssistantView):
    requires_auth = False

    def __init__(self, domain: str, url: str, path: Path) -> None:
        self.url = url
        self.name = f"{domain}:card"
        self.path = path
        self.current = ""  # the `v` query value the dashboards are told to load

    async def get(self, request: web.Request) -> web.FileResponse:
        cache = IMMUTABLE if request.query.get("v") == self.current else "no-cache"
        return web.FileResponse(self.path, headers={"Cache-Control": cache})


async def _resources(hass: HomeAssistant) -> Any | None:
    """The dashboard resource collection when it is stored in the UI, else None."""
    data = hass.data.get("lovelace")
    if data is None:
        return None
    mode = getattr(data, "resource_mode", None) or getattr(data, "mode", None)
    if mode is None and isinstance(data, dict):
        mode = data.get("resource_mode") or data.get("mode")
    resources = getattr(data, "resources", None)
    if resources is None and isinstance(data, dict):
        resources = data.get("resources")
    if mode != "storage" or resources is None or not hasattr(resources, "async_create_item"):
        return None
    await resources.async_get_info()  # loads the collection from storage
    return resources


def _same_card(item: dict, url: str) -> bool:
    return str(item.get("url", "")).split("?", 1)[0] == url


async def _async_set_resource(hass: HomeAssistant, url: str, full_url: str) -> bool:
    """Point the card's resource at `full_url`; False when resources are not UI-managed."""
    resources = await _resources(hass)
    if resources is None:
        return False
    items = [item for item in resources.async_items() if _same_card(item, url)]
    if not items:
        await resources.async_create_item({"res_type": "module", "url": full_url})
        return True
    first, *duplicates = items
    if first.get("url") != full_url or first.get("type") != "module":
        await resources.async_update_item(first["id"], {"res_type": "module", "url": full_url})
    for item in duplicates:
        await resources.async_delete_item(item["id"])
    return True


async def async_register_card(
    hass: HomeAssistant, domain: str, url: str, path: Path, version: str
) -> None:
    """Serve `path` at `url` and load it in the dashboards, following file changes."""
    view = _CardFileView(domain, url, path)
    hass.http.register_view(view)
    extra: list[str] = []

    async def _refresh(_now=None) -> None:
        if hass.is_stopping:
            return
        try:
            digest = await hass.async_add_executor_job(_hash, path)
        except (OSError, RuntimeError):
            return  # file being replaced, or shutting down; try again next time
        current = f"{version}-{digest}"
        if current == view.current:
            return
        full_url = f"{url}?v={current}"
        try:
            as_resource = await _async_set_resource(hass, url, full_url)
        except Exception:  # noqa: BLE001 - never break the integration over this
            _LOGGER.exception("Could not register %s as a dashboard resource", url)
            as_resource = False
        view.current = current
        for old in extra:
            remove_extra_js_url(hass, old)
        extra.clear()
        if not as_resource:
            extra.append(full_url)
            add_extra_js_url(hass, full_url)

    await _refresh()
    async_track_time_interval(hass, _refresh, CHECK_INTERVAL, name=f"{domain} card file")


async def async_remove_card(hass: HomeAssistant, url: str) -> None:
    """Drop the card's dashboard resource (the integration was removed)."""
    try:
        resources = await _resources(hass)
        if resources is None:
            return
        for item in [i for i in resources.async_items() if _same_card(i, url)]:
            await resources.async_delete_item(item["id"])
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Could not remove the dashboard resource %s", url)
