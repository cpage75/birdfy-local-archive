"""Friendly setup and options for Birdfy Local Archive."""

import re

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import DEFAULTS, DOMAIN

DAY_PRESETS = (0, 7, 14, 30, 60, 90, 180, 365)
SIZE_PRESETS = (0, 1, 2, 5, 10, 20, 50, 100)
LOCAL_STORAGE = "/media"


def _mounted_media():
    """Return named mounts under /media, without probing disconnected shares."""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as mounts:
            names = {
                line.split()[4].removeprefix("/media/")
                for line in mounts
                if line.split()[4].startswith("/media/")
            }
    except OSError:
        return []
    return sorted(name for name in names if re.fullmatch(r"[A-Za-z0-9_]+", name))


def _dropdown(values, label, current):
    options = [{"value": f"{value:g}", "label": label(value)} for value in sorted(set(values) | {current})]
    return selector.SelectSelector(
        selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.DROPDOWN, custom_value=True)
    )


def _mount_selector(mounts, current):
    options = [{"value": LOCAL_STORAGE, "label": "Home Assistant (local storage)"}]
    options.extend({"value": name, "label": name} for name in mounts)
    if current and current not in mounts:
        options.append({"value": current, "label": f"{current} (currently disconnected)"})
    return selector.SelectSelector(
        selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.DROPDOWN)
    )


def _schema(settings, kind, mounts):
    days = settings[f"{kind}_retention_days"]
    size = settings[f"{kind}_storage_limit_gib"]
    mount = settings[f"{kind}_media_mount"]
    fields = {}
    if kind == "photo":
        fields[vol.Required("save_motion", default=settings["save_motion"])] = selector.BooleanSelector()
    if kind == "video":
        fields[vol.Required("save_videos", default=settings["save_videos"])] = selector.BooleanSelector()
    fields.update({
        vol.Required(f"{kind}_media_mount", default=mount or LOCAL_STORAGE): _mount_selector(mounts, mount),
        vol.Required(f"{kind}_retention_days", default=f"{days:g}"): _dropdown(
            DAY_PRESETS, lambda value: "Keep forever" if value == 0 else f"{value} days", days
        ),
        vol.Required(f"{kind}_storage_limit_gib", default=f"{size:g}"): _dropdown(
            SIZE_PRESETS, lambda value: "No storage limit" if value == 0 else f"{value:g} GB", size
        ),
    })
    return vol.Schema(fields)


def _settings(existing, submitted):
    settings = {**DEFAULTS, **existing, **submitted}
    for kind in ("photo", "video"):
        if settings[f"{kind}_media_mount"] == LOCAL_STORAGE:
            settings[f"{kind}_media_mount"] = ""
        settings[f"{kind}_retention_days"] = int(settings[f"{kind}_retention_days"])
        settings[f"{kind}_storage_limit_gib"] = float(settings[f"{kind}_storage_limit_gib"])
        if not 0 <= settings[f"{kind}_retention_days"] <= 3650:
            raise ValueError("invalid retention")
        if not 0 <= settings[f"{kind}_storage_limit_gib"] <= 10000:
            raise ValueError("invalid storage limit")
    settings["history_days"] = int(settings["history_days"])
    if not 0 <= settings["history_days"] <= 3650:
        raise ValueError("invalid history range")
    return settings


def _history_schema(settings):
    return vol.Schema({
        vol.Required("import_history", default=settings["import_history"]): selector.BooleanSelector(),
        vol.Required("history_days", default=f"{settings['history_days']:g}"): _dropdown(
            DAY_PRESETS, lambda value: "All available history" if value == 0 else f"Past {value} days",
            settings["history_days"],
        ),
    })


def _usage(hass):
    state = hass.states.get("sensor.birdfy_local_monthly_recap")
    attrs = state.attributes if state else {}
    return {
        "photos": f"{attrs.get('photos_on_disk', 0):,}",
        "videos": f"{attrs.get('video_count', 0):,}",
        "photo_size": f"{attrs.get('photo_bytes', 0) / 1024**3:.2f} GB",
        "video_size": f"{attrs.get('video_bytes', 0) / 1024**3:.2f} GB",
    }


class BirdfyArchiveConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up storage and choose whether to import earlier visits."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return BirdfyArchiveOptionsFlow()

    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")
        errors = {}
        if user_input is not None:
            try:
                self.settings = _settings(DEFAULTS, user_input)
                return await self.async_step_videos()
            except (ValueError, OverflowError):
                errors["base"] = "invalid_limit"
        mounts = await self.hass.async_add_executor_job(_mounted_media)
        return self.async_show_form(step_id="user", data_schema=_schema(DEFAULTS, "photo", mounts), errors=errors)

    async def async_step_videos(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                self.settings = _settings(self.settings, user_input)
                return await self.async_step_history()
            except (ValueError, OverflowError):
                errors["base"] = "invalid_limit"
        mounts = await self.hass.async_add_executor_job(_mounted_media)
        return self.async_show_form(step_id="videos", data_schema=_schema(self.settings, "video", mounts), errors=errors)

    async def async_step_history(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                settings = _settings(self.settings, user_input)
                return self.async_create_entry(title="Birdfy Local Archive", data={}, options=settings)
            except (ValueError, OverflowError):
                errors["base"] = "invalid_limit"
        return self.async_show_form(
            step_id="history", data_schema=_history_schema(self.settings), errors=errors
        )

    async def async_step_import(self, user_input):
        """Migrate a legacy YAML installation once."""
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")
        settings = _settings(DEFAULTS, user_input)
        if any(not re.fullmatch(r"[A-Za-z0-9_]*", settings[field])
               for field in ("photo_media_mount", "video_media_mount")):
            return self.async_abort(reason="invalid_mount")
        return self.async_create_entry(title="Birdfy Local Archive", data={}, options=settings)


class BirdfyArchiveOptionsFlow(OptionsFlowWithReload):
    """Choose the archive to configure, then save only its settings."""

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(
            step_id="init",
            menu_options=["photos", "videos", "history"],
            description_placeholders=_usage(self.hass),
        )

    async def async_step_photos(self, user_input=None):
        return await self._edit("photo", "photos", user_input)

    async def async_step_videos(self, user_input=None):
        return await self._edit("video", "videos", user_input)

    async def async_step_history(self, user_input=None):
        settings = {**DEFAULTS, **self.config_entry.options}
        errors = {}
        if user_input is not None:
            try:
                return self.async_create_entry(data=_settings(settings, user_input))
            except (ValueError, OverflowError):
                errors["base"] = "invalid_limit"
        return self.async_show_form(
            step_id="history", data_schema=_history_schema(settings), errors=errors
        )

    async def _edit(self, kind, step, user_input):
        settings = {**DEFAULTS, **self.config_entry.options}
        errors = {}
        if user_input is not None:
            try:
                return self.async_create_entry(data=_settings(settings, user_input))
            except (ValueError, OverflowError):
                errors["base"] = "invalid_limit"
        mounts = await self.hass.async_add_executor_job(_mounted_media)
        return self.async_show_form(
            step_id=step,
            data_schema=_schema(settings, kind, mounts),
            errors=errors,
            description_placeholders=_usage(self.hass),
        )

