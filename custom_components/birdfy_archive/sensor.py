"""Track visits and archive all available Birdfy event photos locally."""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import suppress
from datetime import timedelta
from email.utils import parsedate_to_datetime
import hashlib
import logging
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
from urllib.parse import quote, unquote

from aiohttp import ClientResponseError
import voluptuous as vol
from homeassistant.components.sensor import PLATFORM_SCHEMA, SensorEntity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DEFAULTS, DOMAIN, GIB, LOW_FREE_SPACE, STOP_FREE_SPACE
from .storage import (
    ARCHIVE, COLLECTION, PHOTO_EXTENSIONS, VIDEO_ARCHIVE, VIDEO_EXTENSIONS,
    _archive_files, _archive_path, _archive_usage, _collected, _collection_files, _is_media_name,
    PartlyDeleted, _delete_saved, _plain_file, _remove_leftovers, _tidy,
    _collection_usage, _move, _past_limit, _prune_media, _require_storage, _storage_available,
    _storage_free,
)
from .history import (
    PAGE_SIZE, async_cloud_counts, async_cloud_species, async_event_page,
    is_bird, media_reference, restore_event,
)

_LOGGER = logging.getLogger(__name__)
SOURCE_DOMAIN = "birdfy_connect"
VIDEO_ENABLED = "input_boolean.birdfy_archive_save_videos"
VIDEO_DAYS = "input_number.birdfy_archive_video_retention_days"
VIDEO_LIMIT = "input_number.birdfy_archive_video_storage_gib"
SCAN_INTERVAL = timedelta(minutes=2)
PHOTOS_PER_SCAN = 12
VIDEOS_PER_SCAN = 3
HISTORY_PAGES_PER_SCAN = 8
HISTORY_PHOTOS_PER_SCAN = 30
HISTORY_VIDEOS_PER_SCAN = 6
# Nothing is deleted for age while the clock disagrees with Birdfy's servers by more than this.
CLOCK_TOLERANCE = timedelta(days=1)
# A clock that moves this much further than the time that really passed has jumped.
CLOCK_JUMP = timedelta(hours=1)
# The clock is confirmed against Birdfy's servers this often, and a confirmation this old
# no longer counts: without a recent one, nothing is deleted by age.
SERVER_TIME_CHECK = timedelta(hours=12)
SERVER_TIME_MAX_AGE = timedelta(days=1)
SERVER_TIME_RETRY = timedelta(minutes=10)
# A chosen network share that stays unavailable this long raises a Repairs warning.
SHARE_WARNING_AFTER = timedelta(days=1)
MAX_PHOTO_SIZE = 30 * 1024 * 1024
# Consecutive attempts, each with freshly requested links, that Birdfy must
# refuse before a visit's media is treated as permanently unavailable.
MEDIA_GONE_ATTEMPTS = 5
CATCH_UP_INTERVAL = timedelta(hours=6)
CATCH_UP_MAX_PAGES = 20
PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend({
    vol.Optional("photo_media_mount", default=""): vol.Match(r"^(?:[A-Za-z0-9_]+)?$"),
    vol.Optional("video_media_mount", default=""): vol.Match(r"^(?:[A-Za-z0-9_]+)?$"),
    vol.Optional("photo_retention_days", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=3650)),
    vol.Optional("photo_storage_limit_gib", default=0): vol.All(vol.Coerce(float), vol.Range(min=0, max=10000)),
})


def _media_id(root):
    return "media-source://media_source/local/" + quote(str(root.relative_to(ARCHIVE.parent)), safe="/")


def _slug(value):
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", value).strip("_")[:70] or "bird"


MOTION = "Motion"


def _visits(events):
    """Bird visits only: saved motion events never count toward statistics."""
    return {key: event for key, event in events.items() if not event.get("motion")}


def _media_name(record):
    return "motion" if record.get("motion") else _slug("_".join(record["species"]))


def _species(names):
    # Birdfy may identify male and female of one species separately; placeholders
    # such as "Unknown bird" or "Bird (male)" are not species.
    cleaned = (re.sub(r"\s*\((male|female)\)$", "", name.strip(), flags=re.I)
               for name in names if isinstance(name, str))
    return sorted({name for name in cleaned if name.lower() not in {"", "bird", "unknown", "unknown bird", "none"}})


def _save_photo(root, folder, filename, data):
    _require_storage(root)
    if _storage_free(root) < STOP_FREE_SPACE + len(data):
        raise OSError("Insufficient free archive space")
    target = folder / filename
    kept = root / COLLECTION / target.relative_to(root)
    if not (root / COLLECTION).is_symlink() and _plain_file(kept):
        return str(kept.relative_to(root))  # already saved to the Collection
    folder.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_bytes(data)
        _require_storage(root)
        temporary.replace(target)
    return str(target.relative_to(root))


def _commit_video(root, temporary, target, size=None):
    """Put a finished download in place, unless the same clip is in the Collection.

    With size, the file on disk must be exactly that long; if not, it's discarded and
    None returned, so the clip is downloaded again later.
    """
    _require_storage(root)
    if size is not None and temporary.stat().st_size != size:
        temporary.unlink(missing_ok=True)
        return None
    kept = root / COLLECTION / target.relative_to(root)
    if not (root / COLLECTION).is_symlink() and _plain_file(kept):
        temporary.unlink(missing_ok=True)
        _tidy(temporary.parent, root)
        return str(kept.relative_to(root))
    temporary.replace(target)
    return str(target.relative_to(root))


def _camera_id(serial):
    """A short, stable camera ID, so serial numbers never appear in states or cards."""
    return hashlib.sha256(f"camera:{serial}".encode()).hexdigest()[:10]


def _media_index(root, extensions, photo_root, records, month, date, species, offset, limit,
                 camera="", camera_names=None, motion=True, collection=""):
    """Index actual retained files so expired media is never shown in the gallery.

    Collection files are listed among the others, newest first, or alone with
    collection="only".
    """
    kept = _collection_files(root, extensions)
    if collection == "only":
        files = kept
    else:
        files = sorted(
            _archive_files(root, extensions) + kept,
            key=lambda path: str(path.relative_to(root)).removeprefix(COLLECTION + "/"),
        )
    cameras = set()
    months = set()
    dates = set()
    species_options = set()
    matched = []
    for path in reversed(files):
        relative = path.relative_to(root).as_posix()
        day = path.parent.parent.name
        record = records.get(relative)
        if record:
            cameras.add(record["camera"])
        is_motion = record.get("motion", False) if record else path.parent.name.split("_", 1)[1].startswith("motion_")
        if is_motion and not motion:
            continue
        if camera and (not record or record["camera"] != camera):
            continue
        months.add(day[:7])
        if month and not day.startswith(month):
            continue
        dates.add(day)
        if date and day != date:
            continue
        if record:
            names = record["species"]
        else:
            name = re.sub(r"^\d{6}_|_[a-f0-9]{12}$", "", path.parent.name).replace("_", " ")
            names = [{"bird": "Unidentified bird", "motion": MOTION}.get(name, name)]
        species_options.update(names)
        if species and species not in names:
            continue
        matched.append((path, relative, day, names, record, is_motion))
    entries = []
    photo_available = _storage_available(photo_root)
    for path, relative, day, names, record, is_motion in matched[offset:offset + limit]:
        time = path.parent.name[:6]
        item = {
            "media_content_id": _media_id(root) + "/" + quote(relative, safe="/"),
            "collected": relative.startswith(COLLECTION + "/"),
            "species": ", ".join(names),
            "date": day,
            "time": time[:2] + ":" + time[2:4],
        }
        if is_motion:
            item["motion"] = True
        if record and camera_names:
            item["camera"] = camera_names.get(record["camera"], "Camera")
        if path.suffix == ".mp4" and record and photo_available:
            for reference in record["photos"]:
                candidate = Path(reference)
                if candidate.is_absolute() or ".." in candidate.parts:
                    continue
                picture = photo_root / candidate
                if picture.is_file() and not picture.is_symlink():
                    item["poster_media_content_id"] = _media_id(photo_root) + "/" + quote(reference, safe="/")
                    break
        entries.append(item)
    return {
        "total": len(matched),
        "months": sorted(months, reverse=True),
        "dates": sorted(dates, reverse=True),
        # Motion is listed after the bird species.
        "species": sorted(species_options, key=lambda name: (name == MOTION, name)),
        "cameras": sorted(
            ({"id": cid, "name": (camera_names or {}).get(cid, "Camera")} for cid in cameras),
            key=lambda item: item["name"].casefold(),
        ),
        "items": entries,
    }


def _visit_moment(record, timestamp):
    """When a visit happened, as "YYYY-MM-DD/HHMMSS" in local time, like its folder."""
    return f"{record['day']}/{dt_util.as_local(dt_util.utc_from_timestamp(timestamp)):%H%M%S}"


def _room_for(moment, limit, used, count, oldest):
    """False once the space limit is about full and this visit is older than everything kept.

    Such a visit would be deleted again straight away. It is not marked as done, so
    raising the limit makes it wanted again.
    """
    if not limit or not count or not oldest or used + used / count <= limit:
        return True
    return moment > oldest


def _prepare_video_file(root, folder, filename):
    _require_storage(root)
    target = folder / filename
    kept = root / COLLECTION / target.relative_to(root)
    if not (root / COLLECTION).is_symlink() and _plain_file(kept):
        return kept, None  # already saved to the Collection
    folder.mkdir(parents=True, exist_ok=True)
    return target, target.with_suffix(".part")


def _write_chunk(root, path, chunk):
    _require_storage(root)
    path.parent.mkdir(parents=True, exist_ok=True)  # a Collection move may have tidied it away
    with path.open("ab") as output:
        output.write(chunk)


def _number(hass, entity, default, minimum, maximum):
    state = hass.states.get(entity)
    try:
        return max(minimum, min(maximum, int(float(state.state))))
    except (AttributeError, TypeError, ValueError):
        return default


def _media_gone(err):
    """True when Birdfy refused a fresh link: the media has expired or been removed.

    Rate limiting and request timeouts are temporary and are retried.
    """
    return (
        isinstance(err, ClientResponseError)
        and 400 <= err.status < 500
        and err.status not in (408, 429)
    )


def _image_extension(data):
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    return None


# Countries whose calendars usually start the week on Sunday; elsewhere, Monday.
SUNDAY_FIRST = {"US", "CA", "MX", "BR", "JP", "IL", "PH", "KR", "TW", "HK", "IN", "ZA", "SA", "PE", "CO"}


def _week_start(today, country):
    return today - timedelta(days=(today.weekday() + 1) % 7 if country in SUNDAY_FIRST else today.weekday())


def _first_seen(visits, cloud_species):
    """The first day each species was known: in saved visits or Birdfy's account collection."""
    first = {}
    for event in visits.values():
        for name in event["species"]:
            if name not in first or event["day"] < first[name]:
                first[name] = event["day"]
    for item in cloud_species or []:
        try:
            day = dt_util.as_local(dt_util.utc_from_timestamp(int(item["first_seen"]) / 1000)).date().isoformat()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        for name in _species([item.get("species")]):
            if name not in first or day < first[name]:
                first[name] = day
    return first


def _summary(events, month, first=None, start=None, end=None):
    """Statistics for a month or day prefix, or for the days from start to end.

    With first-seen days, also lists the species never known before the period began.
    """
    if start is None:
        selected = [event for event in events.values() if event["day"].startswith(month)]
        start = (month if len(month) == 10 else f"{month}-01") if month else None
    else:
        selected = [event for event in events.values() if start <= event["day"] <= end]
    counts = Counter(species for event in selected for species in event["species"])
    ordered = dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    extra = {"start": start, "end": end} if end else {}
    if first is not None and start:
        extra["new_species"] = [name for name in ordered if first.get(name, start) >= start]
    return {
        **extra,
        "month": month,
        "visits": len(selected),
        "species_count": len(ordered),
        "species": ordered,
        "top_species": next(iter(ordered), None),
        "days_with_visits": len({event["day"] for event in selected}),
        "photos_saved": sum(len(event.get("photos", {})) for event in selected),
    }


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    """Import a legacy YAML installation after helper states have restored."""
    async def import_settings(_hass):
        if hass.config_entries.async_entries(DOMAIN):
            return
        settings = {**DEFAULTS, **{key: config[key] for key in DEFAULTS if key in config}}
        settings["save_photos"] = True  # YAML installs always saved photos
        settings["save_videos"] = hass.states.is_state(VIDEO_ENABLED, "on")
        settings["video_retention_days"] = _number(hass, VIDEO_DAYS, 30, 1, 365)
        settings["video_storage_limit_gib"] = _number(hass, VIDEO_LIMIT, 5, 1, 100)
        await hass.config_entries.flow.async_init(DOMAIN, context={"source": "import"}, data=settings)

    async_at_started(hass, import_settings)


async def async_setup_entry(hass, entry, async_add_entities):
    """Set up the same archive sensor from integration options."""
    settings = {**DEFAULTS, **entry.data, **entry.options}
    archive = BirdfyArchiveSensor(hass, settings)
    entry.runtime_data = archive
    async_add_entities([archive])


class BirdfyArchiveSensor(SensorEntity):
    _attr_name = "Birdfy Local Monthly Recap"
    _attr_unique_id = "birdfy_local_monthly_recap"
    _attr_icon = "mdi:bird"
    _attr_should_poll = False
    _attr_native_unit_of_measurement = "visits"
    # Large, derived attributes: the cards read them live; the database does not need copies.
    _unrecorded_attributes = frozenset({"cameras", "monthly_history", "cloud_species"})

    def __init__(self, hass, config):
        self._hass = hass
        self._store = Store(hass, 1, "birdfy_archive.history")
        self._data = {"started": dt_util.now().isoformat(), "events": {}}
        self._task = None
        self._unsub = None
        self._storage_low = False
        self._source_connected = False
        self._video_bytes = 0
        self._video_count = 0
        self._photo_root = _archive_path(ARCHIVE, config["photo_media_mount"])
        self._video_root = _archive_path(VIDEO_ARCHIVE, config["video_media_mount"])
        self._photo_days = config["photo_retention_days"]
        self._photo_limit = int(config["photo_storage_limit_gib"] * 1024**3)
        self._save_photos = bool(config["save_photos"])
        self._save_videos = config["save_videos"]
        self._save_motion = bool(config.get("save_motion", False))
        self._video_days = int(config["video_retention_days"])
        self._video_limit_gib = float(config["video_storage_limit_gib"])
        self._import_enabled = bool(config["import_history"])
        self._history_days = int(config["history_days"])
        self._history_start_ms = None
        self._photo_available = False
        self._video_available = False
        self._photo_bytes = 0
        self._photo_count = 0
        self._last_catch_up = {}
        self._photo_free = None
        self._video_free = None
        self._photo_oldest = None
        self._video_oldest = None
        # Files in the Collection (count, bytes) by kind, and the lock that keeps the
        # limits and Collection moves from touching the same file at once.
        self._collection = {"photo": (0, 0), "video": (0, 0)}
        # Archives measured since their figures were last recorded for the removal notice.
        self._measured = set()
        self._deleting_media = 0
        # Archives whose unfinished downloads from before this start were removed.
        self._leftovers_cleared = set()
        self._files_lock = asyncio.Lock()
        # Local time minus the time Birdfy's servers reported, and when that was.
        self._server_skew = None
        self._server_checked = None
        self._server_time_failed = None
        self._clock_reference = None
        self._clock_jumped = False

    async def async_added_to_hass(self):
        stored = await self._store.async_load()
        if isinstance(stored, dict) and isinstance(stored.get("events"), dict):
            self._data = stored
        self._configure_history_import()
        await self._store.async_save(self._data)
        self._update_summary()
        self._unsub = async_track_time_interval(self._hass, self._schedule, SCAN_INTERVAL)
        self._schedule(None)

    async def async_will_remove_from_hass(self):
        if self._unsub:
            self._unsub()
        if self._task and not self._task.done():
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
        async with self._files_lock:  # let a Collection move finish recording first
            await self._store.async_save(self._data)

    async def async_media_index(self, kind, month, date, species, offset, limit, camera="", motion=True,
                                collection=""):
        """Provide a paginated index of retained media and available filters."""
        root = self._video_root if kind == "video" else self._photo_root
        extensions = VIDEO_EXTENSIONS if kind == "video" else PHOTO_EXTENSIONS
        records = {}
        for key, event in self._data["events"].items():
            paths = event.get("videos" if kind == "video" else "photos", {})
            camera_id = _camera_id(key.split(":", 1)[0])
            for path in paths.values():
                records[path] = {
                    "camera": camera_id,
                    "species": [MOTION] if event.get("motion") else event["species"] or ["Unidentified bird"],
                    "motion": bool(event.get("motion")),
                    "timestamp": event["timestamp"],
                    "photos": tuple(event.get("photos", {}).values()),
                }
        return await self._hass.async_add_executor_job(
            _media_index, root, extensions, self._photo_root, records,
            month, date, species, offset, limit, camera, self._camera_names(), motion, collection
        )

    def _relative_from_id(self, kind, media_content_id):
        """The file's place in its archive from a gallery media ID; ValueError if foreign."""
        root = self._video_root if kind == "video" else self._photo_root
        prefix = _media_id(root) + "/"
        if not isinstance(media_content_id, str) or not media_content_id.startswith(prefix):
            raise ValueError("Not an archive file")
        relative = unquote(media_content_id[len(prefix):]).removeprefix(COLLECTION + "/")
        if not _is_media_name(relative, VIDEO_EXTENSIONS if kind == "video" else PHOTO_EXTENSIONS):
            raise ValueError("Not an archive file")
        return root, relative

    async def async_collection(self, kind, media_content_id, save, confirm=False):
        """Save a gallery file to the Collection, or take it back out.

        Taking out a file the limits would then delete needs confirm=True; without it
        the answer says why, and nothing changes.
        """
        root, relative = self._relative_from_id(kind, media_content_id)
        extensions = VIDEO_EXTENSIONS if kind == "video" else PHOTO_EXTENSIONS
        days = self._video_days if kind == "video" else self._photo_days
        limit = int(self._video_limit_gib * GIB) if kind == "video" else self._photo_limit
        cutoff = (dt_util.now().date() - timedelta(days=days - 1)).isoformat() if days else None
        async with self._files_lock:
            # Where the file really is now, whatever the card last saw.
            collected = await self._hass.async_add_executor_job(_collected, root, extensions, relative)
            if save == collected:
                where = (COLLECTION + "/" + relative) if collected else relative
                return {"collected": collected, "deleted": False,
                        "media_content_id": _media_id(root) + "/" + quote(where, safe="/")}
            if not save and not confirm:
                reason = await self._hass.async_add_executor_job(
                    _past_limit, root, extensions, relative, cutoff, limit
                )
                if reason:
                    return {"collected": True, "media_content_id": media_content_id, "confirm": reason,
                            "days": days, "limit_gib": limit / GIB}
            await self._hass.async_add_executor_job(_move, root, extensions, relative, save)
            new = (COLLECTION + "/" + relative) if save else relative
            old = relative if save else (COLLECTION + "/" + relative)
            for event in self._data["events"].values():
                paths = event.get("videos" if kind == "video" else "photos", {})
                for key, path in paths.items():
                    if path == old:
                        paths[key] = new
            await self._store.async_save(self._data)
            deleted = False
            try:
                if save:
                    # Counted once, in the Collection: refresh the figures without deleting.
                    await self._measure(kind)
                else:
                    # Under the limits again: apply them now, so a confirmed removal deletes it.
                    if kind == "video":
                        await self._prune_videos_locked(cutoff, limit)
                    else:
                        await self._prune_photos_locked(cutoff)
                    deleted = (
                        await self._hass.async_add_executor_job(_storage_available, root)
                        and not await self._hass.async_add_executor_job((root / relative).exists)
                    )
            except OSError:
                pass  # the next scan applies the limits and refreshes the figures
            pending_clock = bool(
                not save and not deleted and cutoff and relative.split("/", 1)[0] < cutoff
                and not self._clock_ok()
            )
            await self._refresh_collection_locked()
            if self._record_usage():
                await self._store.async_save(self._data)
        self._update_summary()
        self.async_write_ha_state()
        return {
            "collected": save,
            "deleted": deleted,
            "pending_clock": pending_clock,
            "media_content_id": None if deleted else _media_id(root) + "/" + quote(new, safe="/"),
        }

    async def async_delete_media(self, roots, collection):
        """Permanently delete saved photos and/or videos, the Collection only if asked.

        roots maps each kind to the folder the user was shown; a kind whose folder has
        changed since is left alone. Returns, by kind, a dict with status ("deleted",
        "partly", "unreachable" or "moved"), count and bytes. Visit records keep their
        entries, so deleted files are not downloaded again.
        """
        self._deleting_media += 1
        try:
            return await self._delete_media(roots, collection)
        finally:
            self._deleting_media -= 1

    async def _delete_media(self, roots, collection):
        # Stop a running scan first, so a download in progress can't land afterwards.
        if self._task and not self._task.done():
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
        results = {}
        async with self._files_lock:
            for kind, expected in roots.items():
                root = self._video_root if kind == "video" else self._photo_root
                extensions = VIDEO_EXTENSIONS if kind == "video" else PHOTO_EXTENSIONS
                if str(root) != str(expected):
                    results[kind] = {"status": "moved", "count": 0, "bytes": 0}
                    continue
                try:
                    count, size = await self._locked_job(_delete_saved, root, extensions, collection)
                    results[kind] = {"status": "deleted", "count": count, "bytes": size}
                except PartlyDeleted as err:
                    results[kind] = {"status": "partly", "count": err.count, "bytes": err.size}
                except OSError:
                    results[kind] = {"status": "unreachable", "count": 0, "bytes": 0}
                    continue  # don't keep knocking on storage that isn't answering
                await self._measure(kind)
            await self._refresh_collection_locked()
            if self._record_usage():
                await self._store.async_save(self._data)
            # Check both archives now, so the warnings below go by what's true now.
            self._photo_available = await self._hass.async_add_executor_job(_storage_available, self._photo_root)
            self._video_available = await self._hass.async_add_executor_job(_storage_available, self._video_root)
        # Space was freed: let the free-space warnings catch up now.
        self._storage_low = (
            (self._save_photos and self._photo_available and self._photo_free is not None
             and self._photo_free < STOP_FREE_SPACE)
            or (self._save_videos and self._video_available and self._video_free is not None
                and self._video_free < STOP_FREE_SPACE)
        )
        if self._update_storage_issues(self._save_videos):
            await self._store.async_save(self._data)
        self._update_summary()
        self.async_write_ha_state()
        return results

    async def _measure(self, kind):
        """Re-measure one archive without deleting anything (inside the lock)."""
        root = self._video_root if kind == "video" else self._photo_root
        extensions = VIDEO_EXTENSIONS if kind == "video" else PHOTO_EXTENSIONS
        try:
            usage = await self._hass.async_add_executor_job(_archive_usage, root, extensions)
            free = await self._hass.async_add_executor_job(_storage_free, root)
        except OSError:
            return
        if kind == "video":
            self._video_bytes, self._video_count, self._video_oldest = usage
            self._video_free = free
            self._video_available = True
        else:
            self._photo_bytes, self._photo_count, self._photo_oldest = usage
            self._photo_free = free
            self._photo_available = True
        self._measured.add(kind)

    def _record_usage(self):
        """Remember where media is and how much, for the notice shown on removal.

        Returns whether it changed. Removal can't wait on a share that's offline, so
        it uses these figures rather than measuring. Only archives actually measured
        since the last record are updated: an offline share keeps its last figures.
        """
        recorded = self._data.get("usage")
        usage = dict(recorded) if isinstance(recorded, dict) else {}
        for kind in self._measured:
            count, size = (self._video_count, self._video_bytes) if kind == "video" else (
                self._photo_count, self._photo_bytes)
            kept, kept_size = self._collection[kind]
            root = self._video_root if kind == "video" else self._photo_root
            usage[kind] = {"location": str(root), "count": count + kept, "bytes": size + kept_size}
        self._measured = set()
        if self._data.get("usage") == usage:
            return False
        self._data["usage"] = usage
        return True

    async def _refresh_collection(self):
        async with self._files_lock:  # one consistent count, never one from before a move
            await self._refresh_collection_locked()

    async def _refresh_collection_locked(self):
        for kind, root, extensions in (
            ("photo", self._photo_root, PHOTO_EXTENSIONS),
            ("video", self._video_root, VIDEO_EXTENSIONS),
        ):
            try:
                self._collection[kind] = await self._hass.async_add_executor_job(
                    _collection_usage, root, extensions
                )
            except OSError:
                self._measured.discard(kind)  # half a measurement isn't one

    def _camera_names(self):
        """Camera names by camera ID, from ha-birdfy, remembered while it is offline."""
        names = self._data.get("cameras", {})
        serials = {key.split(":", 1)[0] for key in self._data["events"]} | set(names)
        return {
            _camera_id(serial): names.get(serial) or f"Camera {index}"
            for index, serial in enumerate(sorted(serials), 1)
        }

    @callback
    def _schedule(self, _now):
        if self._deleting_media:
            return  # no scan, and so no downloads, while saved media is being deleted
        if self._task is None or self._task.done():
            self._task = self._hass.async_create_task(self._scan())

    @callback
    def _update_summary(self):
        everything = self._data["events"]
        events = _visits(everything)
        motion = [event for event in everything.values() if event.get("motion")]
        history = self._data.get("history_import", {})
        devices = history.get("devices", {})
        today = dt_util.now().date()
        previous = today.replace(day=1) - timedelta(days=1)
        first = _first_seen(events, history.get("species", {}).get("species"))
        week = _week_start(today, self._hass.config.country)
        current_summary = _summary(events, today.strftime("%Y-%m"), first)
        previous_summary = _summary(events, previous.strftime("%Y-%m"), first)
        today_summary = _summary(events, today.isoformat(), first)
        months = sorted({event["day"][:7] for event in events.values()}, reverse=True)
        self._attr_native_value = current_summary["visits"]
        self._attr_extra_state_attributes = {
            "current_month": current_summary,
            "previous_month": previous_summary,
            "today": today_summary,
            "yesterday": _summary(events, (today - timedelta(days=1)).isoformat(), first),
            "this_week": _summary(events, "", first, week.isoformat(), today.isoformat()),
            "all_time": _summary(events, ""),
            "monthly_history": {month: _summary(events, month, first) for month in months},
            "tracking_started": self._data["started"],
            "earliest_saved_visit": min((event["day"] for event in events.values()), default=None),
            "total_visits": len(events),
            "total_photos": sum(len(event.get("photos", {})) for event in events.values()),
            "motion_enabled": self._save_motion,
            "motion_events": len(motion),
            "motion_photos": sum(len(event.get("photos", {})) for event in motion),
            "pending_photo_visits": sum(
                not event.get("complete", False) and not event.get("photo_unavailable")
                and (not self._photo_days or event["day"] >= (today - timedelta(days=self._photo_days - 1)).isoformat())
                for event in everything.values()
            ) if self._save_photos else 0,
            "unavailable_photo_visits": sum(bool(event.get("photo_unavailable")) for event in everything.values()),
            "history_import_status": (
                "disabled" if not self._import_enabled else
                ("partial" if any(device.get("error") for device in devices.values()) else "complete")
                if devices and all(device.get("complete") for device in devices.values())
                else "importing" if devices else "waiting"
            ),
            "history_pages_imported": sum(device.get("pages", 0) for device in devices.values()),
            "history_import_enabled": self._import_enabled,
            "history_import_days": self._history_days,
            "history_import_errors": [device["error"] for device in devices.values() if device.get("error")],
            "cloud_species_count": history.get("species", {}).get("total"),
            "cloud_species": history.get("species", {}).get("species", []),
            "cloud_counts": history.get("counts", {}),
            "cameras": self._camera_summaries(today, previous, months, first, week),
            "pending_video_visits": sum(
                bool(event.get("media")) and not event.get("video_complete") and not event.get("video_unavailable")
                and (not self._video_days or event["day"] >= (today - timedelta(days=self._video_days - 1)).isoformat())
                for event in everything.values()
            ) if self._save_videos else 0,
            "unavailable_video_visits": sum(bool(event.get("video_unavailable")) for event in everything.values()),
            "source_connected": self._source_connected,
            "storage_low": self._storage_low,
            "archive_location": str(self._photo_root),
            "photo_media_source": _media_id(self._photo_root),
            "photo_enabled": self._save_photos,
            "photo_storage_available": self._photo_available,
            "photos_on_disk": self._photo_count,
            "collection_photos": self._collection["photo"][0],
            "collection_videos": self._collection["video"][0],
            "collection_bytes": self._collection["photo"][1] + self._collection["video"][1],
            "photo_bytes": self._photo_bytes,
            "photo_retention_days": self._photo_days,
            "photo_storage_limit_gib": self._photo_limit / 1024**3,
            "video_enabled": self._save_videos,
            "video_count": self._video_count,
            "video_bytes": self._video_bytes,
            "video_archive_location": str(self._video_root),
            "video_media_source": _media_id(self._video_root),
            "video_storage_available": self._video_available,
            "video_retention_days": self._video_days,
            "video_storage_limit_gib": self._video_limit_gib,
        }

    def _camera_summaries(self, today, previous, months, first=None, week=None):
        """Names for every camera; statistics too when there is more than one."""
        names = self._camera_names()
        by_camera = {camera_id: {} for camera_id in names}
        for key, event in _visits(self._data["events"]).items():
            by_camera.setdefault(_camera_id(key.split(":", 1)[0]), {})[key] = event
        cameras = {}
        for camera_id, events in by_camera.items():
            cameras[camera_id] = {"name": names.get(camera_id, "Camera")}
            if len(by_camera) < 2:
                # One camera: its statistics are the totals already shown.
                continue
            # New species are new to the whole account, not just to this camera.
            week = week or _week_start(today, None)
            cameras[camera_id].update({
                "current_month": _summary(events, today.strftime("%Y-%m"), first),
                "previous_month": _summary(events, previous.strftime("%Y-%m"), first),
                "today": _summary(events, today.isoformat(), first),
                "yesterday": _summary(events, (today - timedelta(days=1)).isoformat(), first),
                "this_week": _summary(events, "", first, week.isoformat(), today.isoformat()),
                "all_time": _summary(events, ""),
                "monthly_history": {month: _summary(events, month, first) for month in months},
                "earliest_saved_visit": min((event["day"] for event in events.values()), default=None),
                "total_visits": len(events),
            })
        return cameras

    def _configure_history_import(self):
        """Keep a fixed import boundary and resume only the selected history range."""
        history = self._data.setdefault("history_import", {"devices": {}, "counts": {}})
        previous = history.get("selection")
        selection = {"enabled": self._import_enabled, "days": self._history_days}
        if not self._import_enabled:
            started = dt_util.parse_datetime(self._data["started"]) or dt_util.now()
            selection["start_ms"] = int(started.timestamp() * 1000)
        elif previous and previous.get("enabled") and previous.get("days") == self._history_days:
            selection["start_ms"] = previous.get("start_ms")
        else:
            selection["start_ms"] = (
                int((dt_util.now() - timedelta(days=self._history_days)).timestamp() * 1000)
                if self._history_days else None
            )
        # Existing v1.5 archives already imported all available history.
        # Preserve that cursor on upgrade; changed selections start a new
        # deduplicated pass without deleting anything already archived.
        if previous and previous != selection and self._import_enabled:
            history["devices"] = {}
        history["selection"] = selection
        self._history_start_ms = selection["start_ms"]
        # Turning on motion events re-reads the selected history once to find
        # past ones; visits already saved are deduplicated, not duplicated.
        if not self._save_motion:
            history.pop("motion_imported", None)
        elif self._import_enabled and not history.get("motion_imported"):
            history["devices"] = {}
            history["motion_imported"] = True

    def _record_event(self, serial, event):
        """Merge a source event into the deduplicated local history."""
        if not event.alarm_id or not event.timestamp:
            return False
        bird = is_bird(event)
        key = f"{serial}:{event.alarm_id}"
        events = self._data["events"]
        if not bird and (events[key].get("motion") is not True if key in events else not self._save_motion):
            # Motion events are saved only when enabled, and a saved visit is never demoted.
            return False
        if key not in events and self._history_start_ms and event.timestamp * 1000 < self._history_start_ms:
            return False
        date = dt_util.as_local(dt_util.utc_from_timestamp(event.timestamp))
        names = _species(event.species)
        record = events.setdefault(key, {
            "day": date.date().isoformat(),
            "timestamp": date.isoformat(),
            "species": names,
            "photos": {},
            "complete": False,
        })
        changed = False
        if not bird and "media" not in record:
            record["motion"] = True
        elif bird and record.pop("motion", None):
            # Birdfy identified a bird after first reporting only motion.
            changed = True
        reference = media_reference(event)
        if record.get("media") != reference:
            changed = True
        if changed:
            record["media"] = reference
        # A later, incomplete recognition never erases an identified species.
        if record["species"] != names and (names or not record["species"]):
            record["species"] = names
            changed = True
        return changed

    async def _import_history(self, serial, coordinator):
        """Resume paging through the retained cloud history for this feeder."""
        if not self._import_enabled:
            return
        history = self._data.setdefault("history_import", {"devices": {}, "counts": {}})
        progress = history["devices"].setdefault(serial, {"pages": 0, "start_ms": self._history_start_ms})
        if progress.get("complete") and serial in history["counts"] and "species" in history:
            return
        if not progress.get("complete"):
            for _ in range(HISTORY_PAGES_PER_SCAN):
                try:
                    events, next_cursor, count = await async_event_page(coordinator.api, serial, progress)
                    oldest = min((int(event.timestamp * 1000) for event in events), default=None)
                    for event in events:
                        self._record_event(serial, event)
                    progress.pop("error", None)
                    progress["pages"] += 1
                    previous_oldest = progress.get("oldest_ms")
                    if oldest is not None:
                        progress["oldest_ms"] = min(oldest, previous_oldest or oldest)
                    previous_cursor = progress.get("cursor")
                    if not count:
                        progress["complete"] = True
                    elif self._history_start_ms and oldest and oldest <= self._history_start_ms:
                        progress["complete"] = True
                    elif next_cursor and next_cursor != previous_cursor:
                        progress["cursor"] = next_cursor
                    elif count >= PAGE_SIZE and oldest and (previous_oldest is None or oldest < previous_oldest):
                        # Some devices omit the cursor; move the end boundary backward. It
                        # keeps the oldest moment, so visits sharing it that did not fit on
                        # this page are read next (repeats are deduplicated by event ID).
                        progress.pop("cursor", None)
                        progress["end_ms"] = oldest + 1
                    elif count >= PAGE_SIZE and oldest and not next_cursor and oldest - 1 < progress.get("end_ms", float("inf")):
                        # A full page at a single moment: move past it to read anything older.
                        progress["end_ms"] = oldest - 1
                    elif next_cursor and next_cursor == previous_cursor:
                        progress["error"] = "Cloud pagination stopped making progress"
                        progress["complete"] = True
                    else:
                        progress["complete"] = True
                    await self._store.async_save(self._data)
                    if progress.get("complete"):
                        break
                    await asyncio.sleep(0.4)
                except asyncio.CancelledError:
                    raise
                except Exception as err:
                    progress["error"] = type(err).__name__
                    _LOGGER.warning("Birdfy history import paused: %s", type(err).__name__)
                    await self._store.async_save(self._data)
                    break
        # These cloud summaries are separate from exact, deduplicated local visits.
        # Read them once so a large media backlog does not repeatedly call the API.
        if serial not in history["counts"]:
            try:
                history["counts"][serial] = await async_cloud_counts(coordinator.api, serial)
            except Exception as err:
                _LOGGER.debug("Cloud count import unavailable: %s", type(err).__name__)
        if "species" not in history:
            try:
                history["species"] = await async_cloud_species(coordinator.api)
            except Exception as err:
                _LOGGER.debug("Cloud species import unavailable: %s", type(err).__name__)
        await self._store.async_save(self._data)

    def _catch_up_due(self, serial, was_connected):
        """After a restart or a lost connection, and every few hours as a safety net."""
        last = self._last_catch_up.get(serial)
        return not was_connected or last is None or dt_util.utcnow() - last >= CATCH_UP_INTERVAL

    async def _catch_up(self, serial, coordinator):
        """Recover visits newer than the newest saved one that fell outside the recent-events window."""
        prefix = f"{serial}:"
        newest = max((
            record["media"]["timestamp"] for key, record in self._data["events"].items()
            if key.startswith(prefix) and record.get("media", {}).get("timestamp")
        ), default=None)
        if newest is None:
            # Nothing saved yet to measure a gap from; live events start the record.
            self._last_catch_up[serial] = dt_util.utcnow()
            return False
        # A minute of overlap; deduplication by event ID absorbs the repeats.
        progress = {"start_ms": int(newest * 1000) - 60_000}
        changed = False
        try:
            for _ in range(CATCH_UP_MAX_PAGES):
                events, next_cursor, count = await async_event_page(coordinator.api, serial, progress)
                for event in events:
                    changed = self._record_event(serial, event) or changed
                oldest = min((int(event.timestamp * 1000) for event in events), default=None)
                if count < PAGE_SIZE:
                    break
                if next_cursor and next_cursor != progress.get("cursor"):
                    progress["cursor"] = next_cursor
                elif oldest and oldest > progress["start_ms"] and oldest + 1 < progress.get("end_ms", float("inf")):
                    # Keep the oldest moment, so visits sharing it are read next.
                    progress.pop("cursor", None)
                    progress["end_ms"] = oldest + 1
                elif oldest and oldest > progress["start_ms"] and oldest - 1 < progress.get("end_ms", float("inf")):
                    # A full page at a single moment: move past it.
                    progress.pop("cursor", None)
                    progress["end_ms"] = oldest - 1
                else:
                    break
                await asyncio.sleep(0.4)
            else:
                _LOGGER.warning("Birdfy catch-up stopped after %s pages", CATCH_UP_MAX_PAGES)
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.warning("Birdfy catch-up paused: %s", type(err).__name__)
            # Retry in about ten minutes rather than on every scan.
            self._last_catch_up[serial] = dt_util.utcnow() - CATCH_UP_INTERVAL + timedelta(minutes=10)
            return changed
        self._last_catch_up[serial] = dt_util.utcnow()
        return changed

    async def _scan(self):
        events = self._data["events"]
        candidates = []
        video_candidates = []
        video_enabled = self._save_videos
        video_days = self._video_days
        video_limit = int(self._video_limit_gib * 1024**3)
        cutoff = (dt_util.now().date() - timedelta(days=video_days - 1)).isoformat() if video_days else None
        photo_cutoff = (
            (dt_util.now().date() - timedelta(days=self._photo_days - 1)).isoformat()
            if self._photo_days else None
        )
        changed = False
        coordinators = {}
        recent_objects = {}
        was_connected = self._source_connected
        self._source_connected = False
        time_source = None
        for entry in self._hass.config_entries.async_entries(SOURCE_DOMAIN):
            if entry.state != ConfigEntryState.LOADED:
                continue
            coordinator = getattr(entry, "runtime_data", None)
            if coordinator is None or not getattr(coordinator, "last_update_success", False):
                continue
            self._source_connected = True
            time_source = time_source or coordinator
            for serial, device_state in coordinator.states.items():
                coordinators[serial] = coordinator
                name = getattr(getattr(device_state, "device", None), "name", None)
                if isinstance(name, str) and name.strip():
                    names = self._data.setdefault("cameras", {})
                    if names.get(serial) != name.strip():
                        names[serial] = name.strip()
                        changed = True
                recent = {event.alarm_id: event for event in device_state.recent_events}
                recent.update(device_state.today_visits)
                for event in recent.values():
                    changed = self._record_event(serial, event) or changed
                    recent_objects[f"{serial}:{event.alarm_id}"] = event
                await self._import_history(serial, coordinator)
                if self._catch_up_due(serial, was_connected):
                    changed = await self._catch_up(serial, coordinator) or changed
        for key, record in events.items() if self._save_photos or video_enabled else ():
            serial = key.split(":", 1)[0]
            coordinator = coordinators.get(serial)
            if not coordinator or "media" not in record:
                continue
            event = recent_objects.get(key) or restore_event(record["media"])
            if self._save_photos and (not photo_cutoff or record["day"] >= photo_cutoff) and not record.get("complete", False) and not record.get("photo_unavailable"):
                candidates.append((event.timestamp, serial, event, coordinator, key))
            if video_enabled and (not cutoff or record["day"] >= cutoff) and not record.get("video_complete") and not record.get("video_unavailable"):
                video_candidates.append((event.timestamp, serial, event, coordinator, key))
        if changed:
            await self._store.async_save(self._data)

        self._check_clock_jump()
        if time_source is not None and self._server_time_due():
            await self._check_server_time(time_source)
        video_low = True
        try:
            self._photo_available = await self._hass.async_add_executor_job(_storage_available, self._photo_root)
            self._video_available = await self._hass.async_add_executor_job(_storage_available, self._video_root)
            await self._clear_leftovers()
            photo_low = True
            if self._photo_available:
                try:
                    await self._prune_photos(photo_cutoff)
                    photo_low = self._photo_free < STOP_FREE_SPACE
                except OSError:
                    self._photo_available = False
            if self._save_photos and self._photo_available and not photo_low:
                batch = HISTORY_PHOTOS_PER_SCAN if len(candidates) > PHOTOS_PER_SCAN else PHOTOS_PER_SCAN
                # Newest first: once the space limit is full, older visits would only be
                # deleted again, so they wait until the limit is raised.
                for _, serial, event, coordinator, key in sorted(
                    candidates, key=lambda item: (events[item[4]].get("photo_attempt", 0), -item[0])
                ):
                    if batch <= 0:
                        break
                    record = events[key]
                    if not _room_for(
                        _visit_moment(record, event.timestamp), self._photo_limit,
                        self._photo_bytes, self._photo_count, self._photo_oldest,
                    ):
                        continue
                    batch -= 1
                    record["photo_attempt"] = dt_util.utcnow().timestamp()
                    try:
                        saved = await self._archive_visit(serial, event, coordinator, record)
                    except OSError as err:
                        # Storage unavailable or nearly full: stop until the next scan.
                        _LOGGER.warning("Could not archive a Birdfy visit: %s", type(err).__name__)
                        self._leftovers_cleared.discard("photo")  # it may have left a file
                        await self._store.async_save(self._data)
                        break
                    except (TimeoutError, ValueError) as err:
                        _LOGGER.warning("Could not archive a Birdfy visit: %s", type(err).__name__)
                        saved = False
                    except Exception as err:
                        _LOGGER.warning("Birdfy photo request failed: %s", type(err).__name__)
                        saved = False
                    await self._store.async_save(self._data)
                    if saved and self._photo_limit:
                        # Keep the space figures current, so the next visit is judged right.
                        try:
                            await self._prune_photos(photo_cutoff)
                        except OSError:
                            self._photo_available = False
                            break
                    if self._photo_free is not None and self._photo_free < STOP_FREE_SPACE:
                        break
                    await asyncio.sleep(0.2)
                try:
                    await self._prune_photos(photo_cutoff)
                except OSError:
                    self._photo_available = False
            if self._video_available:
                try:
                    await self._prune_videos(cutoff, video_limit)
                    video_low = self._video_free < STOP_FREE_SPACE
                except OSError:
                    self._video_available = False
            if video_enabled and self._video_available and not video_low:
                batch = HISTORY_VIDEOS_PER_SCAN if len(video_candidates) > VIDEOS_PER_SCAN else VIDEOS_PER_SCAN
                for _, serial, event, coordinator, key in sorted(
                    video_candidates,
                    key=lambda item: (events[item[4]].get("video_attempt", 0), -item[0]),
                ):
                    if batch <= 0 or not self._save_videos:
                        break
                    record = events[key]
                    if not _room_for(
                        _visit_moment(record, event.timestamp), video_limit,
                        self._video_bytes, self._video_count, self._video_oldest,
                    ):
                        continue
                    batch -= 1
                    record["video_attempt"] = dt_util.utcnow().timestamp()
                    try:
                        await self._archive_video(serial, event, coordinator, record, cutoff, video_limit)
                    except asyncio.CancelledError:
                        raise
                    except OSError as err:
                        _LOGGER.warning("Birdfy video archive failed: %s", type(err).__name__)
                        self._leftovers_cleared.discard("video")  # it may have left a file
                        await self._store.async_save(self._data)
                        break
                    except Exception as err:
                        _LOGGER.warning("Birdfy video archive failed: %s", type(err).__name__)
                    await self._store.async_save(self._data)
                    if self._video_free is not None and self._video_free < STOP_FREE_SPACE:
                        break
                try:
                    await self._prune_videos(cutoff, video_limit)
                except OSError:
                    self._video_available = False
        except Exception as err:
            _LOGGER.warning("Birdfy archive scan failed: %s", type(err).__name__)
        finally:
            self._storage_low = (
                (self._save_photos and self._photo_available and self._photo_free is not None
                 and self._photo_free < STOP_FREE_SPACE)
                or (video_enabled and self._video_available and self._video_free is not None
                    and self._video_free < STOP_FREE_SPACE)
            )
            if self._update_storage_issues(video_enabled):
                await self._store.async_save(self._data)
            await self._refresh_collection()
            if self._record_usage():
                await self._store.async_save(self._data)
            self._update_summary()
            self.async_write_ha_state()

    async def _prune_photos(self, cutoff):
        """Apply the photo limits and refresh the space figures."""
        async with self._files_lock:
            await self._prune_photos_locked(cutoff)

    async def _clear_leftovers(self):
        """Once per start and archive, before its first download: remove unfinished files.

        Nothing downloads to an archive before this has run for it, so every temporary
        file found is from before this start.
        """
        for kind, root, available in (
            ("photo", self._photo_root, self._photo_available),
            ("video", self._video_root, self._video_available),
        ):
            if not available:
                # Clean it again when it's back: a download it lost may have left a file.
                self._leftovers_cleared.discard(kind)
                continue
            if kind in self._leftovers_cleared:
                continue
            try:
                async with self._files_lock:
                    count, size, skipped = await self._locked_job(_remove_leftovers, root)
            except OSError:
                # The storage stopped answering: treat it as unavailable for this scan.
                if kind == "video":
                    self._video_available = False
                else:
                    self._photo_available = False
                continue
            self._leftovers_cleared.add(kind)
            if count:
                _LOGGER.info("Removed %s unfinished Birdfy %s download(s), %s bytes", count, kind, size)
            if skipped:
                _LOGGER.warning("Couldn't remove %s unfinished Birdfy %s download(s) in %s", skipped, kind, root)

    async def _locked_job(self, func, *args):
        """Run file work held under the lock; if cancelled, wait for the disk work to end.

        Cancelling only stops the wait, not the worker thread: without this, the lock
        would be released while the thread is still deleting or writing files.
        """
        job = self._hass.async_add_executor_job(func, *args)
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            while not job.done():  # a second cancel mustn't end the wait early either
                with suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(job)
            raise

    async def _prune_photos_locked(self, cutoff):
        self._photo_bytes, self._photo_count, self._photo_oldest = await self._locked_job(
            _prune_media, self._photo_root, PHOTO_EXTENSIONS, self._age_cutoff(cutoff), self._photo_limit
        )
        self._photo_free = await self._hass.async_add_executor_job(_storage_free, self._photo_root)
        self._measured.add("photo")

    async def _prune_videos(self, cutoff, limit):
        """Apply the video limits and refresh the space figures."""
        async with self._files_lock:
            await self._prune_videos_locked(cutoff, limit)

    async def _prune_videos_locked(self, cutoff, limit):
        self._video_bytes, self._video_count, self._video_oldest = await self._locked_job(
            _prune_media, self._video_root, VIDEO_EXTENSIONS, self._age_cutoff(cutoff), limit
        )
        self._video_free = await self._hass.async_add_executor_job(_storage_free, self._video_root)
        self._measured.add("video")

    def _age_cutoff(self, cutoff):
        """The cutoff for deleting by age, or None while the clock may be wrong.

        Checked again before every pruning, so a download that shows the clock is wrong
        stops deletion by age straight away.
        """
        if cutoff and not self._clock_ok():
            _LOGGER.debug("Birdfy archive: not deleting by age until the clock is confirmed")
            return None
        return cutoff

    def _clock_ok(self):
        """True only when the clock was recently confirmed against Birdfy's servers.

        That also needs ha-birdfy connected: a clock far off breaks its secure connection.
        """
        if not self._source_connected or self._clock_jumped or self._server_skew is None:
            return False
        if not timedelta(0) <= dt_util.utcnow() - self._server_checked <= SERVER_TIME_MAX_AGE:
            return False
        return abs(self._server_skew) <= CLOCK_TOLERANCE

    def _check_clock_jump(self):
        """Notice when the clock moves differently from the time that really passed."""
        now = dt_util.utcnow()
        monotonic = time.monotonic()
        if self._clock_reference is not None:
            wall, steady = self._clock_reference
            if abs((now - wall) - timedelta(seconds=monotonic - steady)) > CLOCK_JUMP:
                # A clock change, or a suspended host: confirm the time again first.
                self._clock_jumped = True
                self._server_skew = None
                self._server_time_failed = None
        self._clock_reference = (now, monotonic)

    def _server_time_due(self):
        now = dt_util.utcnow()
        if self._server_time_failed and timedelta(0) <= now - self._server_time_failed < SERVER_TIME_RETRY:
            return False
        return self._server_skew is None or not timedelta(0) <= now - self._server_checked <= SERVER_TIME_CHECK

    async def _check_server_time(self, coordinator):
        """Ask Birdfy's server for its time: one small request, nothing sent but the request."""
        api = getattr(coordinator, "api", None)
        base = getattr(api, "api_base", None)
        # ha-birdfy may be using its fallback address while the main one is unreachable.
        with suppress(Exception):
            if isinstance(base, str) and callable(getattr(api, "_url", None)):
                base = api._url(base)
        if not isinstance(base, str) or not base.startswith("https://"):
            return
        self._server_time_failed = None
        checked = self._server_checked
        try:
            async with async_get_clientsession(self._hass).head(
                base, timeout=15, allow_redirects=False
            ) as response:
                self._note_server_time(response)
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.debug("Birdfy server time check failed: %s", type(err).__name__)
        if self._server_checked == checked:
            # No time came back: try again in a while rather than on every scan.
            self._server_time_failed = dt_util.utcnow()

    def _note_server_time(self, response):
        """Remember how far the local clock is from the time Birdfy's servers report."""
        with suppress(KeyError, TypeError, ValueError, IndexError):
            server = parsedate_to_datetime(response.headers["Date"])
            if server.tzinfo is not None:
                self._server_skew = dt_util.utcnow() - server
                self._server_checked = dt_util.utcnow()
                self._clock_jumped = False

    @callback
    def _update_storage_issues(self, video_enabled):
        """Repairs warnings for low free space and for a share that stays unavailable.

        Returns True when the stored record of an unavailable share changed.
        """
        unavailable = self._data.setdefault("storage_unavailable_since", {})
        before = dict(unavailable)
        now = dt_util.utcnow()
        for kind, enabled, available, free, root in (
            ("photo", self._save_photos, self._photo_available, self._photo_free, self._photo_root),
            ("video", video_enabled, self._video_available, self._video_free, self._video_root),
        ):
            mount = root.parent != ARCHIVE.parent
            label = "photos" if kind == "photo" else "videos"
            location = root.parent.name if mount else "Home Assistant storage"
            space_issue = f"low_space_{kind}"
            if enabled and available and free is not None and free < LOW_FREE_SPACE:
                ir.async_create_issue(
                    self._hass, DOMAIN, space_issue,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="storage_paused" if free < STOP_FREE_SPACE else "storage_low",
                    translation_placeholders={
                        "archive": label, "location": location, "free": f"{free / GIB:.1f} GB",
                    },
                )
            elif not enabled or available:
                ir.async_delete_issue(self._hass, DOMAIN, space_issue)
            share_issue = f"share_unavailable_{kind}"
            if enabled and mount and not available:
                record = unavailable.get(kind)
                if not isinstance(record, dict) or record.get("location") != location:
                    record = unavailable[kind] = {"location": location, "since": now.isoformat()}
                started = dt_util.parse_datetime(str(record.get("since"))) or now
                if now - started >= SHARE_WARNING_AFTER:
                    ir.async_create_issue(
                        self._hass, DOMAIN, share_issue,
                        is_fixable=False,
                        severity=ir.IssueSeverity.WARNING,
                        translation_key="share_unavailable",
                        translation_placeholders={"archive": label, "location": location},
                    )
                else:
                    # Not yet a day for this share; an older share's warning no longer applies.
                    ir.async_delete_issue(self._hass, DOMAIN, share_issue)
            else:
                unavailable.pop(kind, None)
                ir.async_delete_issue(self._hass, DOMAIN, share_issue)
        return unavailable != before

    async def _archive_visit(self, serial, event, coordinator, record):
        urls = await coordinator.api.async_get_event_picture_urls(serial, event)
        if not urls:
            record["photo_empty_responses"] = record.get("photo_empty_responses", 0) + 1
            if record["photo_empty_responses"] >= 3:
                record["photo_unavailable"] = True
            return False
        record.pop("photo_empty_responses", None)
        stamp = dt_util.as_local(dt_util.utc_from_timestamp(event.timestamp))
        identity = hashlib.sha256(f"{serial}:{event.alarm_id}".encode()).hexdigest()[:12]
        name = _media_name(record)
        folder = self._photo_root / record["day"] / f"{stamp:%H%M%S}_{name}_{identity}"
        session = async_get_clientsession(self._hass)
        changed = False
        failures = False
        gone = False
        for url in urls:
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.netloc:
                failures = gone = True
                continue
            photo_key = hashlib.sha256(parsed.path.encode()).hexdigest()[:16]
            if photo_key in record["photos"]:
                continue
            try:
                async with session.get(url, timeout=30) as response:
                    self._note_server_time(response)
                    response.raise_for_status()
                    chunks = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        chunks.extend(chunk)
                        if len(chunks) > MAX_PHOTO_SIZE:
                            break
                    data = bytes(chunks)
                extension = _image_extension(data)
                if len(data) > MAX_PHOTO_SIZE or not extension:
                    failures = gone = True
                    continue
            except asyncio.CancelledError:
                raise
            except Exception as err:
                _LOGGER.debug("Birdfy photo download failed: %s", type(err).__name__)
                failures = True
                gone = gone or _media_gone(err)
                continue
            # Storage errors propagate: a disconnected share must not count
            # against the photo, and the scan pauses until it returns.
            async with self._files_lock:
                relative = await self._locked_job(
                    _save_photo, self._photo_root, folder, photo_key + extension, data
                )
            record["photos"][photo_key] = relative
            changed = True
        if not failures and len(record["photos"]) >= max(1, event.picture_count):
            record["complete"] = True
            record.pop("photo_failed_attempts", None)
            return True
        if changed or not gone:
            # Progress, or only transient errors such as timeouts: keep trying.
            record.pop("photo_failed_attempts", None)
            return changed
        record["photo_failed_attempts"] = record.get("photo_failed_attempts", 0) + 1
        if record["photo_failed_attempts"] >= MEDIA_GONE_ATTEMPTS:
            # Keep any photos already saved; stop requesting the ones that are gone.
            record["complete" if record["photos"] else "photo_unavailable"] = True
            return True
        return changed

    async def _archive_video(self, serial, event, coordinator, record, cutoff, limit):
        """Fetch fresh links, stream clips to disk, and enforce a separate video budget."""
        urls = await coordinator.api.async_get_event_video_urls(serial, event)
        if not urls:
            record["video_empty_responses"] = record.get("video_empty_responses", 0) + 1
            if record["video_empty_responses"] >= 3:
                record["video_unavailable"] = True
            return
        record.pop("video_empty_responses", None)
        stamp = dt_util.as_local(dt_util.utc_from_timestamp(event.timestamp))
        identity = hashlib.sha256(f"{serial}:{event.alarm_id}".encode()).hexdigest()[:12]
        name = _media_name(record)
        folder = self._video_root / record["day"] / f"{stamp:%H%M%S}_{name}_{identity}"
        archived = record.setdefault("videos", {})
        session = async_get_clientsession(self._hass)
        too_large = 0
        gone = 0
        saved = False
        for url in urls:
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.netloc:
                gone += 1
                continue
            key = hashlib.sha256(parsed.path.encode()).hexdigest()[:16]
            if key in archived:
                continue
            async with self._files_lock:
                target, temporary = await self._locked_job(
                    _prepare_video_file, self._video_root, folder, key + ".mp4"
                )
                if temporary is None or await self._hass.async_add_executor_job(target.is_file):
                    archived[key] = str(target.relative_to(self._video_root))
                    saved = True
                    continue
            await self._hass.async_add_executor_job(_require_storage, self._video_root)
            await self._locked_job(temporary.unlink, True)
            size = 0
            try:
                async with session.get(url, timeout=180) as response:
                    self._note_server_time(response)
                    response.raise_for_status()
                    if limit and response.content_length and response.content_length > limit:
                        # A clip larger than the whole budget can never be kept.
                        too_large += 1
                        continue
                    if response.content_length:
                        free = await self._hass.async_add_executor_job(_storage_free, self._video_root)
                        if free < STOP_FREE_SPACE + response.content_length:
                            # Not enough room for the whole clip: try again once there is.
                            break
                    async for chunk in response.content.iter_chunked(1024 * 1024):
                        size += len(chunk)
                        if limit and size > limit:
                            too_large += 1
                            break
                        free = await self._hass.async_add_executor_job(
                            _storage_free, self._video_root
                        )
                        if free < STOP_FREE_SPACE + len(chunk):
                            break
                        await self._locked_job(_write_chunk, self._video_root, temporary, chunk)
                    else:
                        if size and (not response.content_length or size == response.content_length):
                            async with self._files_lock:
                                committed = await self._locked_job(
                                    _commit_video, self._video_root, temporary, target, size
                                )
                            if committed:
                                archived[key] = committed
                                saved = True
                                await self._prune_videos(cutoff, limit)
            except ClientResponseError as err:
                if not _media_gone(err):
                    raise
                gone += 1
            finally:
                if await self._hass.async_add_executor_job(_storage_available, self._video_root):
                    await self._locked_job(temporary.unlink, True)
        if too_large:
            record["video_too_large"] = too_large
        if len(archived) + too_large >= len(urls):
            record["video_complete"] = True
            record.pop("video_failed_attempts", None)
        elif gone and not saved and len(archived) + too_large + gone >= len(urls):
            # Every remaining clip was refused on fresh links.
            record["video_failed_attempts"] = record.get("video_failed_attempts", 0) + 1
            if record["video_failed_attempts"] >= MEDIA_GONE_ATTEMPTS:
                record["video_complete" if archived else "video_unavailable"] = True
        else:
            # Progress, or a temporary problem such as low space: keep trying.
            record["video_complete"] = False
            record.pop("video_failed_attempts", None)
        await self._prune_videos(cutoff, limit)



