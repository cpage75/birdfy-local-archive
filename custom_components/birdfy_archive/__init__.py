"""Local Birdfy visit history and photo archive."""

from homeassistant.const import Platform
from .frontend import async_setup_frontend


async def async_setup_entry(hass, entry):
    """Load the archive sensor for a single configuration entry."""
    await async_setup_frontend(hass)
    await hass.config_entries.async_forward_entry_setups(entry, [Platform.SENSOR])
    return True


async def async_unload_entry(hass, entry):
    """Unload the sensor before applying changed options."""
    return await hass.config_entries.async_unload_platforms(entry, [Platform.SENSOR])
