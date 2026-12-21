"""Automatically make the archive cards available in Home Assistant."""

from pathlib import Path
import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL, add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.loader import async_get_integration

from .const import DOMAIN

CARD_URL = f"/{DOMAIN}/cards.js"
CARD_FILE = Path(__file__).parent / "frontend" / "cards.js"


async def async_setup_frontend(hass):
    """Register the module once per Home Assistant process."""
    key = f"{DOMAIN}_frontend"
    if hass.data.get(key) or DATA_EXTRA_MODULE_URL not in hass.data:
        return
    await hass.http.async_register_static_paths([
        StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=False)
    ])
    # The manifest version changes with every release, so browsers fetch new cards.
    integration = await async_get_integration(hass, DOMAIN)
    add_extra_js_url(hass, f"{CARD_URL}?v={integration.version}")
    websocket_api.async_register_command(hass, ws_media_index)
    hass.data[key] = True


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/media_index",
    vol.Required("kind"): vol.In(("photo", "video")),
    vol.Optional("month", default=""): str,
    vol.Optional("date", default=""): str,
    vol.Optional("species", default=""): str,
    vol.Optional("camera", default=""): str,
    vol.Optional("motion", default=True): bool,
    vol.Optional("offset", default=0): vol.All(int, vol.Range(min=0)),
    vol.Optional("limit", default=24): vol.All(int, vol.Range(min=1, max=160)),
})
@websocket_api.async_response
async def ws_media_index(hass, connection, message):
    """List only media in the configured archive, with bounded page sizes."""
    entry = next(iter(hass.config_entries.async_entries(DOMAIN)), None)
    archive = getattr(entry, "runtime_data", None)
    if archive is None:
        connection.send_error(message["id"], "not_found", "The Birdfy archive is unavailable")
        return
    try:
        result = await archive.async_media_index(
            message["kind"], message["month"], message["date"], message["species"],
            message["offset"], message["limit"], message["camera"], message["motion"]
        )
    except OSError:
        connection.send_error(message["id"], "storage_unavailable", "Archive storage unavailable")
        return
    connection.send_result(message["id"], result)
