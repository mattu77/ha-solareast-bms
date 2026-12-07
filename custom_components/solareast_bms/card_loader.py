"""Serve a dashboard card file and keep the frontend loading its current version.

The card is loaded through `add_extra_js_url` with a `?v=<version>-<content hash>`
query. The file is served from that exact URL as immutable (cached for a year, like
Home Assistant's own frontend files), so browsers and the companion apps keep a local
copy and the card still loads when the network is slow or not up yet, for example
when the app comes back from the background.

Once a minute the file is hashed again; when it changed (a card update copied in
without a restart), the old URL is replaced by the new one, so the next page load
fetches the new file. Requests with any other `v` (old pages, cached index pages)
get the current file with `Cache-Control: no-cache`, so a stale copy is never stored
under a URL that looks current.

Shared by ha-solareast-bms, ha-solarman-inverter-card and ha-heatpump-energy-card;
keep the three copies identical.
"""
from __future__ import annotations

from datetime import timedelta
import hashlib
from pathlib import Path

from aiohttp import web

from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_track_time_interval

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
        self.current = ""  # the `v` query value the frontend is told to load

    async def get(self, request: web.Request) -> web.FileResponse:
        cache = IMMUTABLE if request.query.get("v") == self.current else "no-cache"
        return web.FileResponse(self.path, headers={"Cache-Control": cache})


async def async_register_card(
    hass: HomeAssistant, domain: str, url: str, path: Path, version: str
) -> None:
    """Serve `path` at `url` and load it in the frontend, following file changes."""
    view = _CardFileView(domain, url, path)
    hass.http.register_view(view)
    loaded: list[str] = []

    async def _refresh(_now=None) -> None:
        try:
            digest = await hass.async_add_executor_job(_hash, path)
        except OSError:
            return  # file being replaced; try again next time
        current = f"{version}-{digest}"
        if current == view.current:
            return
        view.current = current
        for old in loaded:
            remove_extra_js_url(hass, old)
        loaded[:] = [f"{url}?v={current}"]
        add_extra_js_url(hass, loaded[0])

    await _refresh()
    async_track_time_interval(hass, _refresh, CHECK_INTERVAL, name=f"{domain} card file")
