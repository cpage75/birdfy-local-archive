"""Local Birdfy visit history and photo archive."""

from homeassistant.const import Platform
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN
from .frontend import async_setup_frontend

STORAGE_ISSUES = (
    "low_space_photo", "low_space_video", "share_unavailable_photo", "share_unavailable_video",
)


async def async_setup_entry(hass, entry):
    """Load the archive sensor for a single configuration entry."""
    await async_setup_frontend(hass)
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
