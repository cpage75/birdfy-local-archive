"""Friendly setup and options for Birdfy Local Archive."""

from datetime import timedelta
from pathlib import Path
import re
import shutil

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState, ConfigFlow, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util

from .const import DEFAULTS, DOMAIN, GIB, SETUP_WARNING_FREE_SPACE, STOP_FREE_SPACE
from .storage import (
    ARCHIVE, PHOTO_EXTENSIONS, VIDEO_ARCHIVE, VIDEO_EXTENSIONS,
    _archive_path, _collection_usage, _delete_preview, _prune_preview, _storage_available,
    _combined_preview, _move_size,
)
from homeassistant.components import persistent_notification

DAY_PRESETS = (0, 7, 14, 30, 60, 90, 180, 365)
SIZE_PRESETS = (0, 1, 2, 5, 10, 20, 50, 100)
LOCAL_STORAGE = "/media"


MOUNT_NAME = r"[A-Za-z0-9_]+"
USAGE_LABELS = {"share": "Share", "backup": "Backup"}


def _mounted_storage():
    """Network storage mounted under /media or /share, without probing disconnected shares."""
    found = {}
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as mounts:
            for line in mounts:
                point = line.split()[4]
                for folder, usage in (("/media/", "media"), ("/share/", "share")):
                    name = point.removeprefix(folder)
                    if point.startswith(folder) and re.fullmatch(MOUNT_NAME, name):
                        if found.get(name) != "media":  # usable media storage wins
                            found[name] = usage
    except OSError:
        return {}
    return found


async def _network_storage(hass):
    """Every network storage set up in Home Assistant, by name, with its usage.

    The usage is "media", "share" or "backup". Only media storage can hold the archive:
    the gallery and the media browser read files under /media only.
    """
    mounted = await hass.async_add_executor_job(_mounted_storage)
    try:
        from homeassistant.components.hassio import get_supervisor_client
        from homeassistant.helpers.hassio import is_hassio

        if is_hassio(hass):
            info = await get_supervisor_client(hass).mounts.info()
            supervisor = {
                mount.name: str(getattr(mount.usage, "value", mount.usage))
                for mount in info.mounts if re.fullmatch(MOUNT_NAME, str(mount.name))
            }
            # Storage mounted under /media some other way (a USB drive, say) is kept too.
            return {**{name: usage for name, usage in mounted.items() if usage == "media"}, **supervisor}
    except Exception:  # noqa: BLE001 - no Supervisor, or it didn't answer: the mounts will do
        pass
    return mounted


def _dropdown(values, label, current):
    options = [{"value": f"{value:g}", "label": label(value)} for value in sorted(set(values) | {current})]
    return selector.SelectSelector(
        selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.DROPDOWN, custom_value=True)
    )


def _free_label(free):
    """" · 1.2 TB free" for a storage choice, or "" when its free space can't be read."""
    if free is None:
        return ""
    if free >= 1000 * GIB:
        return f" · {free / 1024**4:.1f} TB free"
    return f" · {free / GIB:.0f} GB free" if free >= 10 * GIB else f" · {free / GIB:.1f} GB free"


def _free_by_mount(kind, mounts):
    """Free space at each storage that can be chosen, "" for Home Assistant's own."""
    names = [""] + [name for name, usage in mounts.items() if usage == "media"]
    return {name: _free_space(_root(kind, name)) for name in names}


def _mount_selector(mounts, current, free=None):
    free = free or {}
    options = [{"value": LOCAL_STORAGE, "label": "Home Assistant (local storage)" + _free_label(free.get(""))}]
    for name, usage in sorted(mounts.items(), key=lambda item: (item[1] != "media", item[0].lower())):
        if usage == "media":
            label = name + _free_label(free.get(name))
        else:
            label = f"{name} (set up as {USAGE_LABELS.get(usage, usage)}: needs Media)"
        options.append({"value": name, "label": label})
    if current and current not in mounts:
        options.append({"value": current, "label": f"{current} (currently disconnected)"})
    return selector.SelectSelector(
        selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.DROPDOWN)
    )


def _schema(settings, kind, mounts, free=None):
    days = settings[f"{kind}_retention_days"]
    size = settings[f"{kind}_storage_limit_gib"]
    mount = settings[f"{kind}_media_mount"]
    fields = {}
    if kind == "photo":
        fields[vol.Required("save_photos", default=settings["save_photos"])] = selector.BooleanSelector()
        fields[vol.Required("save_motion", default=settings["save_motion"])] = selector.BooleanSelector()
        fields[vol.Required("save_animals", default=settings["save_animals"])] = selector.BooleanSelector()
    if kind == "video":
        fields[vol.Required("save_videos", default=settings["save_videos"])] = selector.BooleanSelector()
    fields.update({
        vol.Required(f"{kind}_media_mount", default=mount or LOCAL_STORAGE): _mount_selector(mounts, mount, free),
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


def _deletion_preview(kind, settings, moving_from=None):
    """Files and bytes the chosen limits would permanently delete, or None if it can't be read.

    With moving_from, the files being moved there from the old location count too.
    """
    days = settings[f"{kind}_retention_days"]
    gib = settings[f"{kind}_storage_limit_gib"]
    if not days and not gib:
        return 0, 0  # no limits: nothing can be deleted, even where files can't be read
    root = _root(kind, settings[f"{kind}_media_mount"])
    try:
        if moving_from is not None:
            return _combined_preview(
                [root, moving_from], VIDEO_EXTENSIONS if kind == "video" else PHOTO_EXTENSIONS,
                _cutoff(days), int(gib * GIB),
            )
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


def _belongs(key, kind):
    """A setting of the photo or video archive."""
    return (key.startswith(f"{kind}_") or key == f"save_{kind}s"
            or (kind == "photo" and key in ("save_motion", "save_animals")))


def _mount_of(root):
    """The storage name of an archive folder, "" for Home Assistant's own."""
    return "" if root.parent == ARCHIVE.parent else root.parent.name


def _move_texts(kind, source, mount):
    """The question about moving saved files to a new location; None if there's nothing to move.

    Includes room_ok: whether the new location has room for them all.
    """
    extensions = VIDEO_EXTENSIONS if kind == "video" else PHOTO_EXTENSIONS
    try:
        count, size = _move_size(source, extensions)
        kept, _ = _collection_usage(source, extensions) if count else (0, 0)
    except OSError:
        return None  # the old location can't be read now: nothing can be moved from it
    if not count:
        return None
    free = _free_space(_root(kind, mount))
    room_ok = free is not None and free >= size + STOP_FREE_SPACE
    new = _location(mount)
    if free is None:
        room = f"⚠️ The free space on {new} can't be read right now, so nothing can be moved to it."
    elif room_ok:
        room = f"{free / GIB:.1f} GB is free on {new}."
    else:
        room = (f"⚠️ {new} has only {free / GIB:.1f} GB free, too little for them. "
                "Free some space there, or leave them where they are.")
    return {
        "room_ok": room_ok,
        "amount": _amount(kind, count, size),
        "collection": f", including {kept:,} in your Collection" if kept else "",
        "old": _location(_mount_of(source)),
        "new": new,
        "room": room,
    }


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
                    if key in ("save_photos", "save_motion", "save_animals", "save_videos", f"{kind}_media_mount")
                }
                settings = {**settings, **kept}
                if settings[f"{kind}_media_mount"] == LOCAL_STORAGE:
                    settings[f"{kind}_media_mount"] = ""
            else:
                mount = submitted[f"{kind}_media_mount"]
                usage = (await _network_storage(self.hass)).get(mount, "media") if mount else "media"
                if usage != "media":
                    # Listed so it can be found, but it must be set up for Media to be used.
                    errors["base"] = "storage_not_media"
                    placeholders = {**(placeholders or {}), "storage": mount,
                                    "usage": USAGE_LABELS.get(usage, usage)}
                    settings = {**submitted, f"{kind}_media_mount": previous_mount}
                    return None, await self._storage_view(kind, step, settings, errors, placeholders, False)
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
        return None, await self._storage_view(kind, step, settings, errors, placeholders, nas_hint)

    async def _storage_view(self, kind, step, settings, errors, placeholders, nas_hint):
        mounts = await _network_storage(self.hass)
        mount = settings[f"{kind}_media_mount"]
        free = await self.hass.async_add_executor_job(_free_space, _root(kind, mount))
        space = _space_note(free, mount, nas_hint)
        if note := await self.hass.async_add_executor_job(_collection_note, kind, mount):
            space += "\n\n" + note
        return self.async_show_form(
            step_id=step,
            data_schema=_schema(
                settings, kind, mounts, await self.hass.async_add_executor_job(_free_by_mount, kind, mounts)
            ),
            errors=errors,
            description_placeholders={"storage": "", "usage": "", **(placeholders or {}), "space": space},
        )

    async def _check_deletions(self, kind, settings, then, back, previous=None, moving_from=None):
        """Ask first when the new limits would permanently delete saved files.

        Limits no tighter than the saved ones delete nothing new, so they need no check.
        """
        if not _stricter(kind, settings, previous):
            return await then(settings)
        preview = await self.hass.async_add_executor_job(_deletion_preview, kind, settings, moving_from)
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
        self._move_offer = None  # (kind, settings, back, old location) while asking
        self._move = None  # (kind, old location) once a move is chosen
        self._base = None
        self._kind = None

    def _moves(self):
        """The moves of saved files under way, by kind."""
        archive = self._archive()
        if archive is None:
            return {}
        return {kind: move for kind in ("photo", "video") if (move := archive._active_move(kind))}

    async def async_step_init(self, user_input=None):
        options = ["photos", "videos", "history", "delete_media"]
        if self._moves():
            options.append("stop_move")
        return self.async_show_menu(
            step_id="init", menu_options=options, description_placeholders=_usage(self.hass),
        )

    async def async_step_stop_move(self, user_input=None):
        moves = self._moves()
        if not moves:
            return self.async_abort(reason="nothing_to_confirm")
        lines = []
        for kind, move in moves.items():
            label = "Videos" if kind == "video" else "Photos"
            lines.append(f"{label}: from {_location(_mount_of(Path(move['from'])))} to "
                         f"{_location(_mount_of(Path(move['to'])))}, {move['moved']:,} moved so far.")
        return self.async_show_menu(
            step_id="stop_move", menu_options=["stop_move_now", "stop_move_back"],
            description_placeholders={"moves": "\n".join(lines)},
        )

    async def async_step_stop_move_now(self, user_input=None):
        archive = self._archive()
        if archive is None:
            return self.async_abort(reason="not_running")
        stopped = [kind for kind in self._moves() if await archive.async_cancel_move(kind)]
        return self.async_abort(reason="move_stopped" if stopped else "move_finished")

    async def async_step_stop_move_back(self, user_input=None):
        return await self.async_step_init()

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
            elif any(kind in self._moves() for kind in ticked):
                errors["base"] = "delete_while_moving"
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
            elif result["status"] == "moving":
                problems.append(f"Saved {label} are being moved to a new location, so no {label} were deleted.")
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
        settings = self._current()
        errors = {}
        if user_input is not None:
            archive = self._archive()
            if archive is not None and archive._move_requested:
                return self.async_abort(reason="settings_changed")
            try:
                return self.async_create_entry(data=_settings(settings, user_input))
            except (ValueError, OverflowError):
                errors["base"] = "invalid_limit"
        return self.async_show_form(
            step_id="history", data_schema=_history_schema(settings), errors=errors
        )

    async def _edit(self, kind, step, user_input):
        if self._base is None:
            self._base = self._current()  # what the form started from
        self._kind = kind
        settings = self._draft or self._base
        self._draft = None
        result, form = await self._storage_form(kind, step, settings, user_input, _usage(self.hass))
        if form:
            return form

        async def back(chosen):
            self._draft = chosen
            self._move = None
            return await self._edit(kind, step, None)

        current = self._current()
        moving = self._moves().get(kind)
        if moving:
            if result[f"{kind}_media_mount"] != current[f"{kind}_media_mount"]:
                # One move at a time: the settings stay as they were until it's done or stopped.
                return await self._storage_view(
                    kind, step, {**result, f"{kind}_media_mount": current[f"{kind}_media_mount"]},
                    {"base": "move_in_progress"}, _usage(self.hass), False,
                )
            # Files still on their way count toward the new limits too.
            return await self._check_deletions(kind, result, self._save, back, current, Path(moving["from"]))
        if result[f"{kind}_media_mount"] != current[f"{kind}_media_mount"] and self._archive() is not None:
            source = _root(kind, current[f"{kind}_media_mount"])
            texts = await self.hass.async_add_executor_job(_move_texts, kind, source, result[f"{kind}_media_mount"])
            if texts:
                self._move_offer = (kind, result, back, source, texts.pop("room_ok"))
                self._move_text = texts
                return await self.async_step_move_files()
        return await self._check_deletions(kind, result, self._save, back, current)

    def _current(self):
        """The settings the archive runs with, an older entry's data included."""
        return {**DEFAULTS, **self.config_entry.data, **self.config_entry.options}

    def _archive(self):
        entry = self.config_entry
        return getattr(entry, "runtime_data", None) if entry.state == ConfigEntryState.LOADED else None

    async def async_step_move_files(self, user_input=None):
        if self._move_offer is None:
            return self.async_abort(reason="nothing_to_confirm")
        room = self._move_offer[4]
        return self.async_show_menu(
            step_id="move_files",
            menu_options=["move_now", "move_leave", "move_back"] if room else ["move_leave", "move_back"],
            description_placeholders=self._move_text,
        )

    async def _after_move_choice(self, move):
        if self._move_offer is None:
            return self.async_abort(reason="nothing_to_confirm")
        kind, settings, back, source, _ = self._move_offer
        self._move_offer = None
        self._move = (kind, source) if move else None
        return await self._check_deletions(
            kind, settings, self._save, back, self._current(),
            source if move else None,
        )

    async def async_step_move_now(self, user_input=None):
        return await self._after_move_choice(True)

    async def async_step_move_leave(self, user_input=None):
        return await self._after_move_choice(False)

    async def async_step_move_back(self, user_input=None):
        if self._move_offer is None:
            return self.async_abort(reason="nothing_to_confirm")
        _, settings, back, _, _ = self._move_offer
        self._move_offer = None
        return await back(settings)

    async def _save(self, settings):
        # Save only what this form changed, on top of what's saved now, so another
        # window's changes (another archive's location, say) aren't undone.
        fresh = self._current()
        base = self._base or fresh
        changed = {key: value for key, value in settings.items() if base.get(key) != value}
        archive = self._archive()
        mine = set(changed) | ({key for key in fresh if _belongs(key, self._kind)} if self._kind else set())
        clash = archive is not None and (archive._move_requested or any(
            f"{kind}_media_mount" in changed and archive._active_move(kind) for kind in ("photo", "video")
        ))
        # Anything about this archive changed elsewhere since the form opened: what was
        # checked here (the deletion preview, the move) may no longer hold.
        if clash or any(fresh.get(key) != base.get(key) for key in mine):
            self._move = None
            return self.async_abort(reason="settings_changed")
        settings = {**fresh, **changed}
        if self._move is not None:
            kind, source = self._move
            self._move = None
            if archive is None or _root(kind, fresh[f"{kind}_media_mount"]) != source:
                return self.async_abort(reason="settings_changed")
            if not await archive.async_request_move(kind, source, _root(kind, settings[f"{kind}_media_mount"])) \
                    or self._archive() is not archive:
                return self.async_abort(reason="settings_changed")
            label = "videos" if kind == "video" else "photos"
            persistent_notification.async_create(
                self.hass,
                f"Moving saved {label} from {_location(_mount_of(source))} to "
                f"{_location(settings[f'{kind}_media_mount'])}. They're moved a little at a time in the "
                "background, and new downloads to the new location wait until it's done. "
                "This notification is replaced when the move is finished.",
                title="Birdfy saved media", notification_id=f"{DOMAIN}_move_{kind}",
            )
        return self.async_create_entry(data=settings)
