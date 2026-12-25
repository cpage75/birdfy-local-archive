"""Friendly setup and options for Birdfy Local Archive."""

from datetime import timedelta
import re
import shutil

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState, ConfigFlow, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util

from .const import DEFAULTS, DOMAIN, GIB, SETUP_WARNING_FREE_SPACE
from .storage import (
    ARCHIVE, PHOTO_EXTENSIONS, VIDEO_ARCHIVE, VIDEO_EXTENSIONS,
    _archive_path, _collection_usage, _delete_preview, _prune_preview, _storage_available,
)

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
        fields[vol.Required("save_photos", default=settings["save_photos"])] = selector.BooleanSelector()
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


def _saved_summary(settings):
    """What each archive holds now, outside and inside the Collection, for the delete step.

    By kind: ((count, bytes) outside, (count, bytes) Collection), or None if unreadable.
    """
    result = {}
    for kind in ("photo", "video"):
        root = _root(kind, settings[f"{kind}_media_mount"])
        extensions = VIDEO_EXTENSIONS if kind == "video" else PHOTO_EXTENSIONS
        if root.parent == ARCHIVE.parent and not root.parent.exists():
            result[kind] = ((0, 0), (0, 0))  # no local media folder: nothing saved there
            continue
        try:
            if not _storage_available(root):
                result[kind] = None
                continue
            result[kind] = (_delete_preview(root, extensions, False), _collection_usage(root, extensions))
        except OSError:
            result[kind] = None
    return result


def _amount(kind, count, size):
    noun = ("video" if kind == "video" else "photo") + ("" if count == 1 else "s")
    return f"{count:,} {noun} ({_size(size)})" if count else f"no {noun}"


def _summary_line(kind, summary):
    label = "Videos" if kind == "video" else "Photos"
    if summary is None:
        return f"{label}: the storage can't be read right now."
    (count, size), (kept, kept_size) = summary
    line = f"{label}: {_amount(kind, count, size)}"
    if kept:
        line += f", plus {_amount(kind, kept, kept_size)} in your Collection"
    return line + "."


def _root(kind, mount):
    return _archive_path(VIDEO_ARCHIVE if kind == "video" else ARCHIVE, mount)


def _collection_note(kind, mount):
    """A line on the Collection's size, or "" when it's empty or can't be read."""
    root = _root(kind, mount)
    try:
        if not _storage_available(root):
            return ""
        count, size = _collection_usage(root, VIDEO_EXTENSIONS if kind == "video" else PHOTO_EXTENSIONS)
    except OSError:
        return ""
    if not count:
        return ""
    noun = ("video" if kind == "video" else "photo") + ("" if count == 1 else "s")
    return (f"Your Collection holds {count:,} {noun} ({_size(size)}) here. "
            "The limits never delete them, but they still use free space.")


def _free_space(root):
    """Free bytes on the disk an archive is saved to, or None when it can't be read."""
    try:
        if not _storage_available(root):
            return None
        return shutil.disk_usage(root.parent).free
    except OSError:
        # A share can stay listed as mounted while it no longer answers.
        return None


def _cutoff(days):
    return (dt_util.now().date() - timedelta(days=days - 1)).isoformat() if days else None


def _deletion_preview(kind, settings):
    """Files and bytes the chosen limits would permanently delete, or None if it can't be read."""
    days = settings[f"{kind}_retention_days"]
    gib = settings[f"{kind}_storage_limit_gib"]
    if not days and not gib:
        return 0, 0  # no limits: nothing can be deleted, even where files can't be read
    root = _root(kind, settings[f"{kind}_media_mount"])
    try:
        return _prune_preview(
            root,
            VIDEO_EXTENSIONS if kind == "video" else PHOTO_EXTENSIONS,
            _cutoff(days),
            int(gib * GIB),
        )
    except OSError:
        return None


def _stricter(kind, settings, previous):
    """True when the limits are tighter than before, or apply to another location."""
    if previous is None or settings[f"{kind}_media_mount"] != previous.get(f"{kind}_media_mount"):
        return True
    for key in (f"{kind}_retention_days", f"{kind}_storage_limit_gib"):
        new, old = settings[key], previous.get(key, 0)
        if new and (not old or new < old):
            return True
    return False


def _size(size):
    if size < 0.1 * GIB:
        return f"{max(size / 1024**2, 0.1):.1f} MB"
    return f"{size / GIB:.2f} GB"


def _location(mount):
    return mount or "Home Assistant storage"


def _space_note(free, mount, nas_hint=False):
    """The free space line shown when choosing where and how long to keep media."""
    lines = []
    if nas_hint:
        lines.append(
            f"You chose {mount}. Its own free space is watched too, so you can raise the limits, "
            "or choose Keep forever and No storage limit. The smallest limits are mainly there "
            "to protect Home Assistant's own storage. Select Submit again to keep these limits."
        )
    if free is None:
        lines.append(f"The free space on {_location(mount)} can't be read right now.")
    elif free < SETUP_WARNING_FREE_SPACE:
        advice = "Keep the limits low." if mount else (
            "Keep the limits low, or save to a NAS added in Settings › System › Storage."
        )
        lines.append(f"⚠️ Only {free / GIB:.1f} GB is free on {_location(mount)}. {advice}")
    else:
        lines.append(f"{free / GIB:.1f} GB is free on {_location(mount)}.")
    if not mount:
        lines.append(
            "Home Assistant backups include this storage's media folder when it's selected, "
            "so saved media can make backups much larger."
        )
    return "\n\n".join(lines)


def _at_minimum(settings, kind):
    """Both limits still at, or below, the smallest starting values."""
    days = settings[f"{kind}_retention_days"]
    size = settings[f"{kind}_storage_limit_gib"]
    return (0 < days <= DEFAULTS[f"{kind}_retention_days"]
            and 0 < size <= DEFAULTS[f"{kind}_storage_limit_gib"])


class _StorageSteps:
    """Shared by setup and options: free space, the NAS suggestion and the deletion check."""

    _nas_hinted: set
    _pending: tuple | None
    _confirm: dict

    def _storage_init(self):
        self._nas_hinted = set()
        self._pending = None
        self._confirm = {}
        self._form_error = None

    async def _storage_form(self, kind, step, settings, user_input, placeholders=None):
        """Show or validate one archive's storage form.

        Returns (settings to save, None), or (None, a form to show).
        """
        errors = {"base": self._form_error} if self._form_error else {}
        self._form_error = None
        nas_hint = False
        previous_mount = settings[f"{kind}_media_mount"]
        if user_input is not None:
            try:
                submitted = _settings(settings, user_input)
            except (ValueError, OverflowError):
                errors["base"] = "invalid_limit"
                # Keep the chosen location and switches; the limits go back to valid values.
                kept = {
                    key: value for key, value in user_input.items()
                    if key in ("save_photos", "save_motion", "save_videos", f"{kind}_media_mount")
                }
                settings = {**settings, **kept}
                if settings[f"{kind}_media_mount"] == LOCAL_STORAGE:
                    settings[f"{kind}_media_mount"] = ""
            else:
                mount = submitted[f"{kind}_media_mount"]
                free = await self.hass.async_add_executor_job(_free_space, _root(kind, mount))
                if (
                    mount and mount != previous_mount
                    and kind not in self._nas_hinted
                    and submitted["save_photos" if kind == "photo" else "save_videos"]
                    and _at_minimum(submitted, kind)
                    and free is not None and free >= SETUP_WARNING_FREE_SPACE
                ):
                    # Once: on a roomy NAS, suggest raising the limits, then accept either way.
                    self._nas_hinted.add(kind)
                    nas_hint = True
                    settings = submitted
                else:
                    return submitted, None
        mounts = await self.hass.async_add_executor_job(_mounted_media)
        mount = settings[f"{kind}_media_mount"]
        free = await self.hass.async_add_executor_job(_free_space, _root(kind, mount))
        space = _space_note(free, mount, nas_hint)
        if note := await self.hass.async_add_executor_job(_collection_note, kind, mount):
            space += "\n\n" + note
        return None, self.async_show_form(
            step_id=step,
            data_schema=_schema(settings, kind, mounts),
            errors=errors,
            description_placeholders={**(placeholders or {}), "space": space},
        )

    async def _check_deletions(self, kind, settings, then, back, previous=None):
        """Ask first when the new limits would permanently delete saved files.

        Limits no tighter than the saved ones delete nothing new, so they need no check.
        """
        if not _stricter(kind, settings, previous):
            return await then(settings)
        preview = await self.hass.async_add_executor_job(_deletion_preview, kind, settings)
        if preview is None:
            # The saved files can't be read, so what the limits would delete is unknown.
            self._form_error = "storage_unreadable"
            return await back(settings)
        count, size = preview
        if not count:
            return await then(settings)
        self._pending = (settings, then, back)
        noun = ("video" if kind == "video" else "photo") + ("" if count == 1 else "s")
        self._confirm = {"count": f"{count:,}", "files": noun, "size": _size(size)}
        return await self.async_step_confirm_limits()

    async def async_step_confirm_limits(self, user_input=None):
        if self._pending is None:
            return self.async_abort(reason="nothing_to_confirm")
        return self.async_show_menu(
            step_id="confirm_limits",
            menu_options=["apply_limits", "cancel_limits"],
            description_placeholders=self._confirm,
        )

    async def async_step_apply_limits(self, user_input=None):
        if self._pending is None:
            return self.async_abort(reason="nothing_to_confirm")
        settings, then, _ = self._pending
        self._pending = None
        return await then(settings)

    async def async_step_cancel_limits(self, user_input=None):
        """Back to the form, showing what was chosen, without saving anything."""
        if self._pending is None:
            return self.async_abort(reason="nothing_to_confirm")
        settings, _, back = self._pending
        self._pending = None
        return await back(settings)


class BirdfyArchiveConfigFlow(_StorageSteps, ConfigFlow, domain=DOMAIN):
    """Set up storage and choose whether to import earlier visits."""

    VERSION = 1
    # 2: the Save photos switch (1.10.0).
    MINOR_VERSION = 2

    def __init__(self):
        super().__init__()
        self.settings = dict(DEFAULTS)
        self._storage_init()

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return BirdfyArchiveOptionsFlow()

    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")
        settings, form = await self._storage_form("photo", "user", self.settings, user_input)
        if form:
            return form
        return await self._check_deletions("photo", settings, self._photos_chosen, self._photos_back)

    async def _photos_chosen(self, settings):
        self.settings = settings
        return await self.async_step_videos()

    async def _photos_back(self, settings):
        self.settings = settings
        return await self.async_step_user()

    async def async_step_videos(self, user_input=None):
        settings, form = await self._storage_form("video", "videos", self.settings, user_input)
        if form:
            return form
        return await self._check_deletions("video", settings, self._videos_chosen, self._videos_back)

    async def _videos_chosen(self, settings):
        self.settings = settings
        return await self.async_step_history()

    async def _videos_back(self, settings):
        self.settings = settings
        return await self.async_step_videos()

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


class BirdfyArchiveOptionsFlow(_StorageSteps, OptionsFlowWithReload):
    """Choose the archive to configure, then save only its settings."""

    def __init__(self):
        super().__init__()
        self._storage_init()
        self._draft = None
        self._deleting = None
        self._delete_text = {}

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(
            step_id="init",
            menu_options=["photos", "videos", "history", "delete_media"],
            description_placeholders=_usage(self.hass),
        )

    async def async_step_delete_media(self, user_input=None):
        """Choose which saved media to delete permanently; the Collection only if ticked."""
        # The same settings the archive runs with, older entries' data included.
        settings = {**DEFAULTS, **self.config_entry.data, **self.config_entry.options}
        summary = await self.hass.async_add_executor_job(_saved_summary, settings)
        errors = {}
        if user_input is not None:
            ticked = [kind for kind in ("photo", "video") if user_input.get(f"delete_{kind}s")]
            collection = bool(user_input.get("delete_collection"))
            if not ticked:
                errors["base"] = "nothing_selected"
            elif any(summary[kind] is None for kind in ticked):
                errors["base"] = "delete_unreadable"
            else:
                # Only archives with something to delete, so nothing unseen is touched.
                amounts = {}
                for kind in ticked:
                    (count, size), (kept, kept_size) = summary[kind]
                    if collection:
                        count, size = count + kept, size + kept_size
                    if count:
                        amounts[kind] = (count, size, kept)
                if not amounts:
                    errors["base"] = "nothing_to_delete"
                else:
                    kept = sum(item[2] for item in amounts.values())
                    note = ""
                    if kept:
                        files = "1 file" if kept == 1 else f"{kept:,} files"
                        note = (f" This includes {files} in your Collection." if collection
                                else f" The {files} in your Collection {'is' if kept == 1 else 'are'} kept.")
                    saving = [kind for kind in amounts if settings[f"save_{kind}s"]]
                    if saving:
                        note += (f" {' and '.join(saving).capitalize()} saving is still on, so new visits "
                                 "will keep being saved.")
                    self._deleting = (
                        {kind: str(_root(kind, settings[f"{kind}_media_mount"])) for kind in amounts},
                        collection,
                    )
                    self._delete_text = {
                        "amount": " and ".join(_amount(kind, count, size) for kind, (count, size, _) in amounts.items()),
                        "kept": note,
                    }
                    return await self.async_step_confirm_delete()
        return self.async_show_form(
            step_id="delete_media",
            data_schema=vol.Schema({
                vol.Required("delete_photos", default=False): selector.BooleanSelector(),
                vol.Required("delete_videos", default=False): selector.BooleanSelector(),
                vol.Required("delete_collection", default=False): selector.BooleanSelector(),
            }),
            errors=errors,
            description_placeholders={
                "photos": _summary_line("photo", summary["photo"]),
                "videos": _summary_line("video", summary["video"]),
            },
        )

    async def async_step_confirm_delete(self, user_input=None):
        if self._deleting is None:
            return self.async_abort(reason="nothing_to_confirm")
        return self.async_show_menu(
            step_id="confirm_delete",
            menu_options=["delete_now", "delete_cancel"],
            description_placeholders=self._delete_text,
        )

    async def async_step_delete_cancel(self, user_input=None):
        self._deleting = None
        return await self.async_step_delete_media()

    async def async_step_delete_now(self, user_input=None):
        if self._deleting is None:
            return self.async_abort(reason="nothing_to_confirm")
        roots, collection = self._deleting
        self._deleting = None
        entry = self.config_entry
        archive = getattr(entry, "runtime_data", None) if entry.state == ConfigEntryState.LOADED else None
        if archive is None:
            return self.async_abort(reason="archive_not_loaded")
        results = await archive.async_delete_media(roots, collection)
        deleted = " and ".join(
            _amount(kind, result["count"], result["bytes"])
            for kind, result in results.items() if result["count"]
        )
        problems = []
        for kind, result in results.items():
            label = "videos" if kind == "video" else "photos"
            if result["status"] == "partly":
                problems.append(f"The {label} storage stopped answering partway, so some {label} are still there.")
            elif result["status"] == "unreachable":
                problems.append(f"The {label} storage couldn't be reached, so no {label} were deleted.")
            elif result["status"] == "moved":
                problems.append(f"The {label} storage location changed, so no {label} were deleted.")
        if not deleted:
            return self.async_abort(
                reason="media_not_deleted",
                description_placeholders={"problems": " ".join(problems) or "The files were already gone."},
            )
        return self.async_abort(
            reason="media_partly_deleted" if problems else "media_deleted",
            description_placeholders={"deleted": deleted, "problems": " ".join(problems)},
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
        settings = self._draft or {**DEFAULTS, **self.config_entry.options}
        self._draft = None
        result, form = await self._storage_form(kind, step, settings, user_input, _usage(self.hass))
        if form:
            return form

        async def back(chosen):
            self._draft = chosen
            return await self._edit(kind, step, None)

        return await self._check_deletions(
            kind, result, self._save, back, {**DEFAULTS, **self.config_entry.options}
        )

    async def _save(self, settings):
        return self.async_create_entry(data=settings)
