"""Local Birdfy visit history and photo archive."""

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, issue_registry as ir

from .const import DOMAIN
from .frontend import async_setup_frontend

STORAGE_ISSUES = (
    "low_space_photo", "low_space_video", "share_unavailable_photo", "share_unavailable_video",
)


COLLECTION_SCHEMA = vol.Schema({vol.Required("media_content_id"): cv.string})
REMOVE_SCHEMA = COLLECTION_SCHEMA.extend({vol.Optional("delete_if_past_limit", default=False): cv.boolean})


async def _collection_action(call):
    entry = next(iter(call.hass.config_entries.async_entries(DOMAIN)), None)
    archive = getattr(entry, "runtime_data", None) if entry and entry.state == ConfigEntryState.LOADED else None
    if archive is None:
        raise HomeAssistantError("The Birdfy archive is unavailable")
    media_id = call.data["media_content_id"]
    kind = "video" if media_id.lower().endswith(".mp4") else "photo"
    save = call.service == "save_to_collection"
    try:
        result = await archive.async_collection(
            kind, media_id, save, call.data.get("delete_if_past_limit", False)
        )
    except ValueError as err:
        raise ServiceValidationError("Not a photo or video in the Birdfy archive") from err
    except FileNotFoundError as err:
        raise ServiceValidationError("That file is no longer in the archive") from err
    except FileExistsError as err:
        raise ServiceValidationError("A file with that name is already there") from err
    except OSError as err:
        raise HomeAssistantError("The archive storage is unavailable") from err
    if result.get("confirm"):
        raise ServiceValidationError(
            "The limits would permanently delete this file once it leaves the Collection. "
            "Set delete_if_past_limit to remove it anyway."
        )


async def async_setup_entry(hass, entry):
    """Load the archive sensor for a single configuration entry."""
    await async_setup_frontend(hass)
    if not hass.services.has_service(DOMAIN, "save_to_collection"):
        hass.services.async_register(DOMAIN, "save_to_collection", _collection_action, COLLECTION_SCHEMA)
        hass.services.async_register(DOMAIN, "remove_from_collection", _collection_action, REMOVE_SCHEMA)
    await hass.config_entries.async_forward_entry_setups(entry, [Platform.SENSOR])
    return True


async def async_migrate_entry(hass, entry):
    """Installs from before 1.10.0 always saved photos: keep doing so."""
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        options = {**entry.options}
        options.setdefault("save_photos", True)
        # Limits an older entry never stored kept their old defaults; don't let the
        # new, smaller defaults delete files on upgrade.
        for key, value in (("photo_retention_days", 90), ("photo_storage_limit_gib", 5),
                           ("video_retention_days", 30), ("video_storage_limit_gib", 5)):
            if key not in entry.data:
                options.setdefault(key, value)
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
    return True


async def async_unload_entry(hass, entry):
    """Unload the sensor before applying changed options."""
    return await hass.config_entries.async_unload_platforms(entry, [Platform.SENSOR])


async def async_remove_entry(hass, entry):
    """Clear the archive's Repairs warnings once the integration is removed."""
    for issue in STORAGE_ISSUES:
        ir.async_delete_issue(hass, DOMAIN, issue)
