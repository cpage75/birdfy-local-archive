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
from homeassistant.components import persistent_notification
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
    _storage_free, MoveInProgress, NoRoom, SameStorage, _archive_roots_ok, _finish_move, _move_list,
    _stage_move,
)
from .history import (
    async_cloud_counts, async_cloud_species, async_event_page, async_stories, async_story_visits,
    animal_names, is_animal, is_bird, media_reference, restore_event, supports_stories,
)

_LOGGER = logging.getLogger(__name__)


class StoryUnavailable(Exception):
    """A nest box story can't be read just now; its visits are tried again later."""
SOURCE_DOMAIN = "birdfy_connect"
# ha-birdfy's own photo and video saving (its options), and the warning shown while
# both it and this archive are saving the same media.
SOURCE_SAVING_ISSUE = "source_saving"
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
# Nest boxes: their list of stories, and a story's recordings with fresh file links.
STORY_LIST_SECONDS = 3600
STORY_FILES_SECONDS = 1800
STORY_RETRY_SECONDS = 600  # a story that couldn't be read is asked again after this
STORY_FRESH_SECONDS = 60  # a read this recent counts as fresh (the import and catch-up share it)
STORYLESS_READS = 3  # catch-ups that must miss a recording's story before it is given up
# Moving saved files to a new location: so long at each scan, a file at a time.
MOVE_SECONDS_PER_SCAN = 90
CATCH_UP_MAX_ERRORS = 8  # with waits of 10, 20, 30 ... minutes: about 5 hours in all
PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend({
    vol.Optional("photo_media_mount", default=""): vol.Match(r"^(?:[A-Za-z0-9_]+)?$"),
    vol.Optional("video_media_mount", default=""): vol.Match(r"^(?:[A-Za-z0-9_]+)?$"),
    vol.Optional("photo_retention_days", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=3650)),
    vol.Optional("photo_storage_limit_gib", default=0): vol.All(vol.Coerce(float), vol.Range(min=0, max=10000)),
})


def _source_saving(hass, option):
    """True when ha-birdfy itself is set to save photos ("save_photos") or videos
    ("save_videos"), in any account."""
    return any(
        entry.options.get(option) is True
        for entry in hass.config_entries.async_entries(SOURCE_DOMAIN)
        if entry.state == ConfigEntryState.LOADED
    )


def _media_id(root):
    return "media-source://media_source/local/" + quote(str(root.relative_to(ARCHIVE.parent)), safe="/")


def _slug(value):
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", value).strip("_")[:70] or "bird"


MOTION = "Motion"
ANIMAL = "Animal"


def _visits(events):
    """Bird visits only: saved motion events and animal visits never count toward statistics."""
    return {key: event for key, event in events.items()
            if not event.get("motion") and not event.get("animal")}


def _animal_labels(record):
    """An animal visit's names, such as ["Squirrel"], or ["Animal"] when Birdfy gave none."""
    names = record.get("animal")
    return [name for name in names if isinstance(name, str) and name] or [ANIMAL] if isinstance(names, list) else [ANIMAL]


def _reclassify_animals(events):
    """Visits saved before animals were told apart that were only an animal (run once).

    ha-birdfy before 0.18 reported a squirrel or a dog as a bird without a species.
    Birdfy's label flags were kept with each visit, so those can still be found:
    they become animal visits and stop counting as visits. Their names weren't kept.
    """
    changed = False
    for record in events.values():
        media = record.get("media")
        if (record.get("motion") or record.get("animal") or record.get("species")
                or not isinstance(media, dict) or media.get("species")):
            continue
        raw = media.get("raw")
        try:
            mask = int(raw.get("labelMask") or 0) if isinstance(raw, dict) else 0
        except (TypeError, ValueError):
            continue
        if mask & 16 and not mask & 32:
            record["animal"] = [ANIMAL]
            changed = True
    return changed


def _media_name(record):
    if record.get("motion"):
        return "motion"
    if record.get("animal"):
        return "animal_" + (_slug("_".join(_animal_labels(record))) if any(
            re.search(r"[a-zA-Z0-9]", name) for name in _animal_labels(record)) else "Animal")
    return _slug("_".join(record["species"]))


def _species(names):
    # Birdfy may identify male and female of one species separately; placeholders
    # such as "Unknown bird" or "Bird (male)" are not species.
    cleaned = (re.sub(r"\s*\((male|female)\)$", "", name.strip(), flags=re.I)
               for name in names if isinstance(name, str))
    return sorted({name for name in cleaned if name.lower() not in {"", "bird", "unknown", "unknown bird", "none"}})


def _waits_for_story(event, record):
    """A nest box recording whose story isn't known yet.

    Its files can only be found there, so it waits for the import or catch-up to read
    its story (a live one, with its links, doesn't).
    """
    media = record.get("media")
    return (isinstance(media, dict) and not media.get("story")
            and (media.get("raw") or {}).get("type") == "story"
            and getattr(event, "story_files", None) is None)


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
                 camera="", camera_names=None, motion=True, collection="", animals=True):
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
    animal_options = set()
    matched = []
    for path in reversed(files):
        relative = path.relative_to(root).as_posix()
        day = path.parent.parent.name
        record = records.get(relative)
        if record:
            cameras.add(record["camera"])
        kind = path.parent.name.split("_", 1)[1]
        is_motion = record.get("motion", False) if record else kind.startswith("motion_")
        is_animal = record.get("animal", False) if record else kind.startswith("animal_")
        if (is_motion and not motion) or (is_animal and not animals):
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
            name = re.sub(r"^\d{6}_|_[a-f0-9]{12}$", "", path.parent.name)
            if is_animal:
                name = name.removeprefix("animal_").replace("_", " ").strip()
                name = name[:1].upper() + name[1:] if name else ANIMAL
            else:
                name = name.replace("_", " ")
            names = [{"bird": "Unidentified bird", "motion": MOTION}.get(name, name)]
        species_options.update(names)
        if is_animal:
            animal_options.update(names)
        if species and species not in names:
            continue
        matched.append((path, relative, day, names, record, is_motion, is_animal))
    entries = []
    photo_available = _storage_available(photo_root)
    for path, relative, day, names, record, is_motion, is_animal in matched[offset:offset + limit]:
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
        if is_animal:
            item["animal"] = True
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
        # Animals are listed after the bird species, and Motion last.
        "species": sorted(species_options, key=lambda name: (
            2 if name == MOTION else 1 if name in animal_options else 0, name)),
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
    hours = [0] * 24
    for event in selected:
        hour = _local_hour(event.get("timestamp"))
        if hour is not None:
            hours[hour] += 1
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
        "hours": hours,
    }


MAX_STALLS = 3


def _page_step(progress, events, count, cursor):
    """After a page of history: "next" to read on, "done", or "stalled" (ha-birdfy's rules).

    progress holds the cursor, or the end of the window ("end_ms") for cameras that send
    no cursor, the oldest moment read so far, the start of the range and a stall count.
    """
    start = progress.get("start_ms")
    oldest = min((int(event.timestamp * 1000) for event in events), default=None)
    previous = progress.get("oldest_ms")
    progressed = oldest is not None and (previous is None or oldest < previous)
    if oldest is not None:
        progress["oldest_ms"] = oldest if previous is None else min(oldest, previous)
    if not count or (start is not None and oldest is not None and oldest < start):
        return "done"
    if cursor and cursor != progress.get("cursor"):
        progress["cursor"] = cursor
        progress.pop("stalls", None)
        return "next"
    if not cursor and progress.get("cursor"):
        return "done"  # a camera that pages with a cursor sends none on its last page
    if oldest is None:
        return "done"
    if not cursor and progressed:
        # No cursor: step the end of the window back. It keeps the oldest moment, so
        # visits sharing it that did not fit on this page are read next.
        progress["end_ms"] = oldest + 1
        progress.pop("stalls", None)
        return "next"
    if not cursor and "end_ms" in progress and all(
        progress["end_ms"] - 1 <= int(event.timestamp * 1000) <= progress["end_ms"] for event in events
    ):
        # Only visits at the very end of the window came back: move past that moment.
        if start is not None and oldest - 1 < start:
            return "done"
        progress["end_ms"] = oldest - 1
        progress.pop("stalls", None)
        return "next"
    progress["stalls"] = progress.get("stalls", 0) + 1
    return "stalled"


def _local_hour(timestamp):
    """The hour of a visit, as recorded in local time ("2026-12-25T10:15:00-05:00")."""
    try:
        hour = int(str(timestamp)[11:13])
    except ValueError:
        return None
    return hour if 0 <= hour < 24 else None


def _life_list_result(events, camera=""):
    """The life list and where the saved history starts, for the card."""
    serials = {}

    def matches(key):
        serial = key.split(":", 1)[0]
        if serial not in serials:
            serials[serial] = _camera_id(serial)
        return serials[serial] == camera

    visits = {key: event for key, event in _visits(events).items() if not camera or matches(key)}
    days = [event.get("day") for event in visits.values() if isinstance(event.get("day"), str)]
    return {"species": _life_list(visits), "earliest_saved_visit": min(days, default=None)}


def _life_list(events, camera=""):
    """Every species in the saved visits, with visits and first and last sighting.

    Ordered by first sighting, so the list reads like a birder's life list.
    """
    found = {}
    for key, event in _visits(events).items():
        if camera and _camera_id(key.split(":", 1)[0]) != camera:
            continue
        moment = dt_util.parse_datetime(str(event.get("timestamp") or ""))
        if moment is None:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=dt_util.get_default_time_zone())
        for name in event.get("species") or []:
            entry = found.setdefault(name, {"species": name, "visits": 0, "first": moment, "last": moment})
            entry["visits"] += 1
            entry["first"] = min(entry["first"], moment)
            entry["last"] = max(entry["last"], moment)
    return [
        {
            "species": entry["species"],
            "visits": entry["visits"],
            "first_seen": entry["first"].isoformat(),
            "last_seen": entry["last"].isoformat(),
        }
        for entry in sorted(found.values(), key=lambda entry: (entry["first"], entry["species"]))
    ]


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
        self._save_animals = bool(config.get("save_animals", False))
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
        self._story_lists = {}  # nest box serial -> (monotonic time, its stories newest first)
        self._story_files = {}  # (serial, story) -> (monotonic time, {recording ID: visit} or None)
        self._story_errors = {}  # nest box serial -> failed catch-ups in a row
        self._story_counted = {}  # (serial, kind, recording, reason) -> the story read it was counted against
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
        self._move_requested = False
        self._cancelling_move = 0
        self._unloading = False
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
        elif stored is not None:
            # The next save replaces the file, so keep a copy: Birdfy only has recent visits.
            backup = Store(self._hass, 1, f"{self._store.key}.unreadable")
            await backup.async_save(stored)
            _LOGGER.warning(
                "Ignoring the stored Birdfy archive history: it has an unexpected format. "
                "A copy was kept in .storage/%s", backup.key,
            )
        self._configure_history_import()
        if not self._data.get("animals_reclassified"):
            _reclassify_animals(self._data["events"])  # saved just below
            self._data["animals_reclassified"] = True
        moves = self._data.get("moves")
        if isinstance(moves, dict):
            # A move recorded for a location this archive no longer uses was never started
            # (or was replaced): it must not wake up if that location is chosen again later.
            for kind in list(moves):
                if kind not in ("photo", "video") or self._active_move(kind) is None:
                    moves.pop(kind, None)
                    persistent_notification.async_dismiss(self._hass, f"{DOMAIN}_move_{kind}")
        await self._store.async_save(self._data)
        self._update_summary()
        self._unsub = async_track_time_interval(self._hass, self._schedule, SCAN_INTERVAL)
        self._schedule(None)

    async def async_will_remove_from_hass(self):
        self._unloading = True
        if self._unsub:
            self._unsub()
        if self._task and not self._task.done():
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
        async with self._files_lock:  # let a Collection move finish recording first
            await self._store.async_save(self._data)

    async def async_media_index(self, kind, month, date, species, offset, limit, camera="", motion=True,
                                collection="", animals=True):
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
                    "species": ([MOTION] if event.get("motion") else _animal_labels(event) if event.get("animal")
                                else event["species"] or ["Unidentified bird"]),
                    "motion": bool(event.get("motion")),
                    "animal": bool(event.get("animal")),
                    "timestamp": event["timestamp"],
                    "photos": tuple(event.get("photos", {}).values()),
                }
        return await self._hass.async_add_executor_job(
            _media_index, root, extensions, self._photo_root, records,
            month, date, species, offset, limit, camera, self._camera_names(), motion, collection, animals
        )

    async def async_life_list(self, camera=""):
        """The life list for the card: every species seen, for one camera or all."""
        events = dict(self._data["events"])
        return await self._hass.async_add_executor_job(_life_list_result, events, camera)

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
        if self._active_move(kind) or self._move_requested:
            raise MoveInProgress(kind)
        return await self._change_collection(kind, media_content_id, save, confirm)

    async def _change_collection(self, kind, media_content_id, save, confirm):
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
                if self._active_move(kind) or self._move_requested:
                    results[kind] = {"status": "moving", "count": 0, "bytes": 0}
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
        if self._deleting_media or self._move_requested or self._cancelling_move:
            return  # no scan while saved media is being deleted, or before a reload for a move
        if self._task is None or self._task.done():
            self._task = self._hass.async_create_task(self._scan())

    @callback
    def _update_summary(self):
        everything = self._data["events"]
        events = _visits(everything)
        motion = [event for event in everything.values() if event.get("motion")]
        animals = [event for event in everything.values() if event.get("animal")]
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
            "animal_enabled": self._save_animals,
            "animal_visits": len(animals),
            "animal_photos": sum(len(event.get("photos", {})) for event in animals),
            "pending_photo_visits": sum(
                not event.get("complete", False) and not event.get("photo_unavailable") and self._wanted(event)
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
                and self._wanted(event) and (not self._video_days or event["day"] >= (today - timedelta(days=self._video_days - 1)).isoformat())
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
            "photo_moving_from": self._moving_from("photo"),
            "video_moving_from": self._moving_from("video"),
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
        # Animal visits likewise, the first time they're turned on.
        if not self._save_animals:
            history.pop("animals_imported", None)
        elif self._import_enabled and not history.get("animals_imported"):
            history["devices"] = {}
            history["animals_imported"] = True

    def _record_event(self, serial, event, story=None, known=False):
        """Merge a source event into the deduplicated local history.

        story is the nest box story a recording belongs to, if it is one; known when it
        was read from that story itself, rather than taken to be the current one.
        """
        if not event.alarm_id or not event.timestamp:
            return False
        bird = is_bird(event)
        animal = not bird and is_animal(event)
        key = f"{serial}:{event.alarm_id}"
        events = self._data["events"]
        if not bird:
            if key in events:
                saved = events[key]
                if saved.get("motion") is not True and not (animal and saved.get("animal")):
                    return False  # a saved visit is never demoted, nor an animal visit to motion
            elif not (self._save_animals if animal else self._save_motion):
                return False  # animal visits and motion events are saved only when enabled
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
        labels = (animal_names(event) or [ANIMAL]) if animal else None
        if not bird and "media" not in record:
            if animal:
                record["animal"] = labels
            else:
                record["motion"] = True
        elif bird:
            # Birdfy identified a bird after first reporting only motion or an animal.
            for name in ("motion", "animal"):
                if record.pop(name, None):
                    changed = True
        elif animal and (record.get("motion") or record.get("animal") != labels
                         and (labels != [ANIMAL] or not record.get("animal"))):
            # An animal recognised later, or named more precisely; a name is never lost.
            record.pop("motion", None)
            record["animal"] = labels
            changed = True
        saved = record["media"].get("story") if isinstance(record.get("media"), dict) else None
        if saved and not known:
            story = saved  # only a read of the story itself moves a recording to another
        elif known and story and saved != story:
            # Found in (another) story: tries counted where its files weren't don't apply.
            for name in ("photo_unavailable", "video_unavailable", "photo_empty_responses",
                         "video_empty_responses", "photo_failed_attempts", "video_failed_attempts"):
                if record.pop(name, None) is not None:
                    changed = True
        reference = media_reference(event, story)
        if story and record.pop("story_reads", None) is not None:
            changed = True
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
        if progress.get("complete") and "stories" not in progress and self._is_nest(serial, coordinator):
            # Imported before nest boxes were read from their Stories: read them once now.
            for name in ("complete", "error", "errors", "retry_at"):
                progress.pop(name, None)
            progress["stories"] = []
        if progress.get("complete") and serial in history["counts"] and "species" in history:
            return
        if not progress.get("complete") and self._is_nest(serial, coordinator):
            await self._import_stories(serial, coordinator, progress)
        elif not progress.get("complete"):
            for _ in range(HISTORY_PAGES_PER_SCAN):
                try:
                    events, next_cursor, count = await async_event_page(coordinator.api, serial, progress)
                    for event in events:
                        self._record_event(serial, event)
                    progress.pop("error", None)
                    progress["pages"] += 1
                    progress["start_ms"] = self._history_start_ms
                    step = _page_step(progress, events, count, next_cursor)
                    if step == "done":
                        progress["complete"] = True
                    elif step == "stalled":
                        # Try again on the next scan, but give up after a few tries so a
                        # stuck import can't go on forever.
                        if progress["stalls"] >= MAX_STALLS:
                            progress["error"] = "Cloud pagination stopped making progress"
                            progress["complete"] = True
                            _LOGGER.warning("Birdfy history paging made no progress; import finished early")
                        await self._store.async_save(self._data)
                        break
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

    def _is_nest(self, serial, coordinator):
        """A nest box, whose recordings are read from its Stories instead of the event list."""
        state = getattr(coordinator, "states", {}).get(serial)
        device = getattr(state, "device", None)
        return bool(getattr(device, "is_nest", False)) and supports_stories(coordinator.api)

    async def _stories(self, serial, coordinator):
        """The stories of a nest box, newest first, looked up at most hourly."""
        cached = self._story_lists.get(serial)
        if cached and time.monotonic() - cached[0] < STORY_LIST_SECONDS:
            return cached[1]
        stories = await async_stories(coordinator.api, serial)
        self._story_lists[serial] = (time.monotonic(), stories)
        return stories

    async def _current_story(self, serial, coordinator):
        """The story a nest box records now: ha-birdfy's own recent note of it, else the list.

        Errors are raised, so a caller can try again later.
        """
        known = getattr(coordinator.api, "_current_story", {}).get(serial)
        if (isinstance(known, tuple) and len(known) >= 2 and known[0]
                and isinstance(known[1], (int, float))
                and time.monotonic() - known[1] < STORY_LIST_SECONDS):
            return str(known[0])
        stories = await self._stories(serial, coordinator)
        if not stories:
            return None
        # An open story first; a brand-new one may not have a start time yet.
        return max(stories, key=lambda story: (
            story.end is None,
            story.start if story.start is not None else (float("inf") if story.end is None else story.end),
        )).story_id

    async def _story_visits(self, serial, coordinator, story, fresh=False):
        """A story's recordings by ID, with file links, read again after a while.

        A failed read is remembered for a while too, so many visits of one story don't
        each ask again. A story Birdfy no longer has (a client error) has no recordings.
        """
        cached = self._story_files.get((serial, story))
        age = time.monotonic() - cached[0] if cached else None
        if cached and cached[1] is None and not fresh and age < STORY_RETRY_SECONDS:
            raise StoryUnavailable
        if cached and cached[1] is not None and age < (STORY_FRESH_SECONDS if fresh else STORY_FILES_SECONDS):
            return cached[1]
        try:
            visits = {event.alarm_id: event
                      for event in await async_story_visits(coordinator.api, serial, story)}
        except asyncio.CancelledError:
            raise
        except Exception as err:
            if getattr(err, "http_status", None) not in (400, 404, 410):
                self._story_files[(serial, story)] = (time.monotonic(), None)
                raise
            visits = {}
        if len(self._story_counted) > 5000:
            self._story_counted.clear()  # only ever a guard against counting twice
        self._story_files[(serial, story)] = (time.monotonic(), visits)
        return visits

    async def _record_story(self, serial, coordinator, story, fresh=False):
        """Record every recording of a story; returns whether anything changed."""
        changed = False
        for event in (await self._story_visits(serial, coordinator, story, fresh)).values():
            changed = self._record_event(serial, event, story, known=True) or changed
        return changed

    async def _import_stories(self, serial, coordinator, progress):
        """Import a nest box's earlier recordings, one story per scan, oldest first.

        Stories that ended before the import range are skipped. Errors wait longer
        each time (as the catch-up does) before the import gives up.
        """
        if progress.get("retry_at", 0) > dt_util.utcnow().timestamp():
            return
        done = progress.setdefault("stories", [])
        try:
            stories = await self._stories(serial, coordinator)
            start = self._history_start_ms
            remaining = [
                story.story_id for story in stories
                if story.story_id not in done
                and not (start and story.end and story.end * 1000 < start)
            ]
            if remaining:
                story = remaining[-1]
                await self._record_story(serial, coordinator, story, fresh=True)
                done.append(story)
                progress["pages"] = progress.get("pages", 0) + 1
            if len(remaining) <= 1:
                progress["complete"] = True
            for name in ("error", "errors", "retry_at"):
                progress.pop(name, None)
        except asyncio.CancelledError:
            raise
        except Exception as err:
            errors = progress["errors"] = progress.get("errors", 0) + 1
            progress["error"] = type(err).__name__
            if errors >= CATCH_UP_MAX_ERRORS:
                progress["complete"] = True
                progress.pop("retry_at", None)
                _LOGGER.warning("Birdfy nest box import gave up: %s", type(err).__name__)
            else:
                progress["retry_at"] = dt_util.utcnow().timestamp() + 600 * errors
                _LOGGER.warning("Birdfy nest box import paused: %s", type(err).__name__)
        await self._store.async_save(self._data)

    async def _story_event(self, serial, coordinator, event, record, kind):
        """The visit with its file links, and when its story was read (None if not from one).

        A nest box recording's links are read from its story. The visit is None when the
        story no longer lists it (Birdfy has deleted it). A miss counts once per read of
        the story, for photos and videos each, so one incomplete read can't use up a
        visit's tries: StoryUnavailable means wait for the next read.
        """
        story = (record.get("media") or {}).get("story")
        if not story or getattr(event, "story_files", None) is not None:
            return event, None
        visits = await self._story_visits(serial, coordinator, story)
        read_at = self._story_files[(serial, story)][0]
        if event.alarm_id in visits:
            if any(self._story_counted.get((serial, kind, event.alarm_id, reason)) == read_at
                   for reason in ("gone", "empty")):
                raise StoryUnavailable  # these links failed already: wait for a new read
            return visits[event.alarm_id], read_at
        if not self._story_once(serial, kind, event.alarm_id, read_at, "missing"):
            raise StoryUnavailable
        return None, read_at

    def _story_once(self, serial, kind, recording, read_at, reason):
        """True the first time a recording fails for this reason against a read of its story."""
        key = (serial, kind, recording, reason)
        if self._story_counted.get(key) == read_at:
            return False
        self._story_counted[key] = read_at
        return True

    def _note_story_gap(self, serial, live, newest):
        """Note when recordings of a nest box may have been missed; True if newly noted.

        That is when the live recordings that count (inside the import range) are all
        newer than the newest saved one. The catch-up then runs now, and keeps at it
        (even across restarts) until a read of the story succeeds. At least one of them
        is saved on that scan, so the same live recordings never note it again.
        """
        start = self._history_start_ms / 1000 if self._history_start_ms else None
        times = [event.timestamp for event in live if event.timestamp]
        floor = max((value for value in (newest, start) if value is not None), default=None)
        pending = self._data.setdefault("story_catch_up", {})
        if (not times or pending.get(serial) or (start is not None and max(times) < start)
                or (floor is not None and min(times) <= floor)):
            return False
        pending[serial] = True
        self._last_catch_up.pop(serial, None)
        return True

    def _wanted(self, record):
        """Whether a record's media is still to be saved: motion events and animal visits
        only while their switch is on (what's already saved is kept)."""
        return not ((record.get("motion") and not self._save_motion)
                    or (record.get("animal") and not self._save_animals))

    def _storyless(self, serial):
        """Saved nest box recordings whose story isn't known yet."""
        prefix = f"{serial}:"
        return [
            record for key, record in self._data["events"].items()
            if key.startswith(prefix) and _waits_for_story(None, record) and self._wanted(record)
            and ((self._save_photos and not record.get("complete") and not record.get("photo_unavailable"))
                 or (self._save_videos and not record.get("video_complete")
                     and not record.get("video_unavailable")))
        ]

    def _give_up_storyless(self, serial):
        """Recordings still without a story after a few reads: Birdfy no longer lists them.

        Only while nothing else could still find their story (the import is done or off).
        """
        imported = self._data.get("history_import", {}).get("devices", {}).get(serial, {})
        if self._import_enabled and not imported.get("complete"):
            return False
        changed = False
        for record in self._storyless(serial):
            record["story_reads"] = record.get("story_reads", 0) + 1
            changed = True
            if record["story_reads"] >= STORYLESS_READS:
                record.pop("story_reads")
                if self._save_photos and not record.get("complete"):
                    record["photo_unavailable"] = True
                if self._save_videos and not record.get("video_complete"):
                    record["video_unavailable"] = True
        return changed

    def _catch_up_due(self, serial, was_connected):
        """After a restart or a lost connection, and every few hours as a safety net."""
        last = self._last_catch_up.get(serial)
        return not was_connected or last is None or dt_util.utcnow() - last >= CATCH_UP_INTERVAL

    def _newest_saved(self, serial):
        """The newest visit saved for a camera, as a Unix time, or None."""
        prefix = f"{serial}:"
        return max((
            record["media"]["timestamp"] for key, record in self._data["events"].items()
            if key.startswith(prefix) and isinstance(record.get("media"), dict) and record["media"].get("timestamp")
        ), default=None)

    async def _catch_up(self, serial, coordinator, newest):
        """Recover the visits between the newest saved one and now.

        newest is taken before this scan records the live events, so the gap they would
        hide is still read. Birdfy lists newest first, so an unfinished catch-up is kept
        (in the history file) and resumed, rather than started again from the newest visit.
        """
        if self._is_nest(serial, coordinator):
            return await self._catch_up_story(serial, coordinator, newest)
        pending = self._data.setdefault("catch_up", {})
        progress = pending.get(serial)
        now_ms = int(dt_util.utcnow().timestamp() * 1000)
        if not isinstance(progress, dict):
            if newest is None:
                # Nothing saved yet to measure a gap from; live events start the record.
                self._last_catch_up[serial] = dt_util.utcnow()
                return False
            # A minute of overlap; deduplication by event ID absorbs the repeats. top_ms
            # is where this catch-up began reading.
            progress = pending[serial] = {"start_ms": int(newest * 1000) - 60_000, "top_ms": now_ms}
        # Resumed in a later scan: another gap may have opened above it meanwhile.
        resumed = "oldest_ms" in progress
        changed = False
        retry = None
        try:
            for _ in range(CATCH_UP_MAX_PAGES):
                events, next_cursor, count = await async_event_page(coordinator.api, serial, progress)
                progress.pop("errors", None)
                for event in events:
                    changed = self._record_event(serial, event) or changed
                step = _page_step(progress, events, count, next_cursor)
                if step == "done":
                    if resumed and isinstance(progress.get("top_ms"), int):
                        # Read again from where it began up to now, so visits missed while
                        # it was unfinished are found too.
                        pending[serial] = {"start_ms": progress["top_ms"] - 60_000, "top_ms": now_ms}
                        retry = timedelta(0)
                    else:
                        pending.pop(serial, None)
                    break
                if step == "stalled":
                    if progress["stalls"] >= MAX_STALLS:
                        _LOGGER.warning("Birdfy catch-up made no progress; finished early")
                        pending.pop(serial, None)
                    else:
                        retry = timedelta(minutes=10)
                    break
                await asyncio.sleep(0.4)
            else:
                # Plenty more to read: carry on at the next scan.
                retry = timedelta(0)
        except asyncio.CancelledError:
            self._last_catch_up.pop(serial, None)  # carry on at the next scan
            raise
        except Exception as err:
            errors = progress["errors"] = progress.get("errors", 0) + 1
            if progress.get("cursor") and "oldest_ms" in progress:
                # The saved cursor may no longer be accepted: read on by time instead.
                progress.pop("cursor", None)
                progress["end_ms"] = progress["oldest_ms"] + 1
            if errors >= CATCH_UP_MAX_ERRORS:
                _LOGGER.warning("Birdfy catch-up gave up after %s failed tries: %s", errors, type(err).__name__)
                pending.pop(serial, None)
            else:
                _LOGGER.warning("Birdfy catch-up paused: %s", type(err).__name__)
                retry = timedelta(minutes=10 * errors)  # waits longer each time
        if retry is None:
            self._last_catch_up[serial] = dt_util.utcnow()
        else:
            # Due again after the wait (the catch-up continues from where it stopped).
            self._last_catch_up[serial] = dt_util.utcnow() - CATCH_UP_INTERVAL + retry
        await self._store.async_save(self._data)
        return changed

    async def _catch_up_story(self, serial, coordinator, newest):
        """Read the current story of a nest box when recordings may have been missed.

        That is after a gap the scan noted (kept until a read succeeds), when a new story
        has begun (the one before is read once more, for its last recordings), or while
        saved recordings don't know their story yet.
        """
        pending = self._data.setdefault("story_catch_up", {})
        seen = self._data.setdefault("stories_seen", {})
        changed = False
        retry = None
        try:
            story = await self._current_story(serial, coordinator)
            previous = seen.get(serial)
            storyless = self._storyless(serial)
            if story and (pending.get(serial) or previous != story or storyless):
                changed = await self._record_story(serial, coordinator, story, fresh=True)
                if previous and previous != story:
                    changed = await self._record_story(serial, coordinator, previous, fresh=True) or changed
                if previous != story:
                    seen[serial] = story
                    changed = True
            if storyless:
                # Not in the current story, the one before or the imported ones.
                changed = self._give_up_storyless(serial) or changed
            if pending.pop(serial, None):
                changed = True
            self._story_errors.pop(serial, None)
        except asyncio.CancelledError:
            self._last_catch_up.pop(serial, None)
            raise
        except Exception as err:
            errors = self._story_errors[serial] = self._story_errors.get(serial, 0) + 1
            if errors >= CATCH_UP_MAX_ERRORS:
                _LOGGER.warning("Birdfy nest box catch-up gave up: %s", type(err).__name__)
                self._story_errors.pop(serial, None)
                pending.pop(serial, None)
                changed = True
            else:
                _LOGGER.warning("Birdfy nest box catch-up paused: %s", type(err).__name__)
                retry = timedelta(minutes=10 * errors)
        self._last_catch_up[serial] = (
            dt_util.utcnow() if retry is None else dt_util.utcnow() - CATCH_UP_INTERVAL + retry
        )
        if changed:
            await self._store.async_save(self._data)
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
        if not was_connected:
            # Every camera is due a catch-up, and stays due if this scan is stopped partway.
            self._last_catch_up.clear()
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
                newest = self._newest_saved(serial)  # before the live events below
                latest = {event.alarm_id for event in device_state.recent_events}
                recent = {event.alarm_id: event for event in device_state.recent_events}
                recent.update(device_state.today_visits)
                story = None
                if self._is_nest(serial, coordinator) and any(
                    getattr(event, "story_files", None) is not None for event in recent.values()
                ):
                    try:
                        story = await self._current_story(serial, coordinator)
                    except asyncio.CancelledError:
                        raise
                    except Exception as err:
                        _LOGGER.debug("Birdfy nest box stories unavailable: %s", type(err).__name__)
                    if any(
                        (events.get(f"{serial}:{event.alarm_id}", {}).get("media") or {}).get("story")
                        not in (None, story)
                        for event in device_state.recent_events
                    ):
                        # The live recordings are from another story than the current one
                        # (ha-birdfy hasn't read the new one yet): the catch-up sorts them out.
                        story = None
                if self._is_nest(serial, coordinator):
                    changed = self._note_story_gap(serial, device_state.recent_events, newest) or changed
                for event in recent.values():
                    # Only the latest recordings are from the current story; earlier ones
                    # today may be from the one before. Those get theirs from the catch-up.
                    in_story = story if (
                        getattr(event, "story_files", None) is not None and event.alarm_id in latest
                    ) else None
                    changed = self._record_event(serial, event, in_story) or changed
                    if getattr(event, "story_files", None) is None or event.alarm_id in latest:
                        # An earlier nest box recording kept only in today's list has old
                        # links: its story gives fresh ones.
                        recent_objects[f"{serial}:{event.alarm_id}"] = event
                await self._import_history(serial, coordinator)
                if self._catch_up_due(serial, was_connected):
                    changed = await self._catch_up(serial, coordinator, newest) or changed
        for key, record in events.items() if self._save_photos or video_enabled else ():
            serial = key.split(":", 1)[0]
            coordinator = coordinators.get(serial)
            if not coordinator or "media" not in record or not self._wanted(record):
                continue
            event = recent_objects.get(key) or restore_event(record["media"])
            if _waits_for_story(event, record):
                continue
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
            # An archive whose saved files are still being moved to it waits: no limits
            # (they'd judge half the files) and no downloads until the move is done.
            moving = await self._continue_moves()
            photo_low = True
            if self._photo_available and "photo" not in moving:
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
            if self._video_available and "video" not in moving:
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

    def _active_move(self, kind):
        """The move of saved files into this archive's location, if one is under way."""
        move = (self._data.get("moves") or {}).get(kind)
        root = self._video_root if kind == "video" else self._photo_root
        if isinstance(move, dict) and move.get("to") == str(root) and isinstance(move.get("from"), str):
            return move
        return None

    def _moving_from(self, kind):
        move = self._active_move(kind)
        return move["from"] if move else None

    async def _stop_scan(self):
        if self._task and not self._task.done():
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task

    async def async_request_move(self, kind, source, dest):
        """Remember to move the saved files at source to dest, the archive's new location.

        Called by the settings just before they reload the archive with the new
        location; the move itself runs in the background, a little at each scan.
        """
        self._move_requested = True  # this archive is about to reload: it moves nothing
        moves = self._data.setdefault("moves", {})
        try:
            await self._stop_scan()
            async with self._files_lock:
                if self._unloading:
                    # Reloaded meanwhile: its successor saved the history without this.
                    self._move_requested = False
                    return False
                moves[kind] = {"from": str(source), "to": str(dest), "moved": 0, "bytes": 0}
                await self._store.async_save(self._data)
            return True
        except BaseException:
            # Not recorded, so there'll be no reload for it: carry on as before.
            moves.pop(kind, None)
            self._move_requested = False
            raise

    async def async_cancel_move(self, kind):
        """Stop a move: files already moved stay at the new location, the rest where they were."""
        if self._active_move(kind) is None:
            return None
        self._cancelling_move += 1  # no new scan until it's stopped
        try:
            await self._stop_scan()
            async with self._files_lock:
                move = self._active_move(kind)  # it may have finished meanwhile
                if move is None:
                    return None
                self._data["moves"].pop(kind, None)
                self._leftovers_cleared.discard(kind)  # an unfinished copy may be left
                await self._store.async_save(self._data)
                try:
                    await self._measure(kind)
                except OSError:
                    pass
        finally:
            self._cancelling_move -= 1
        label = "videos" if kind == "video" else "photos"
        root = self._video_root if kind == "video" else self._photo_root
        persistent_notification.async_create(
            self._hass,
            f"Moving saved {label} was stopped. {move['moved']:,} were moved to {self._location_name(root)}; "
            f"any others are still in {move['from']}.",
            title="Birdfy saved media", notification_id=f"{DOMAIN}_move_{kind}",
        )
        self._update_summary()
        self.async_write_ha_state()
        return move

    def _move_note(self, kind, move, problem, text):
        """Say once why a move is waiting."""
        if move.get("problem") == problem:
            return
        move["problem"] = problem
        _LOGGER.warning("Moving saved Birdfy %s is waiting: %s", kind, problem)
        persistent_notification.async_create(
            self._hass, text, title="Birdfy saved media", notification_id=f"{DOMAIN}_move_{kind}"
        )

    async def _continue_moves(self):
        """Carry on with any move of saved files; returns the archives still moving."""
        moves = self._data.get("moves")
        if not isinstance(moves, dict):
            return set()
        if self._move_requested:
            return {"photo", "video"}
        still = set()
        for kind in ("photo", "video"):
            move = self._active_move(kind)
            if move is None:
                continue  # none, or one for another location (the settings deal with that)
            root = self._video_root if kind == "video" else self._photo_root
            source = Path(move["from"])
            extensions = VIDEO_EXTENSIONS if kind == "video" else PHOTO_EXTENSIONS
            label = "videos" if kind == "video" else "photos"
            where = self._location_name(root)
            if not _archive_roots_ok(source, root):
                moves.pop(kind, None)
                persistent_notification.async_dismiss(self._hass, f"{DOMAIN}_move_{kind}")
                await self._store.async_save(self._data)
                continue
            try:
                files = await self._locked_job(_move_list, source, root, extensions)
            except SameStorage:
                moves.pop(kind, None)
                await self._store.async_save(self._data)
                persistent_notification.async_create(
                    self._hass,
                    f"Nothing was moved: {source} and {where} are the same storage, so the saved {label} are already there.",
                    title="Birdfy saved media", notification_id=f"{DOMAIN}_move_{kind}",
                )
                continue
            except OSError:
                self._move_note(kind, move, "unavailable", (
                    f"Moving saved {label} to {where} is waiting: {source} or {where} isn't available. "
                    f"{move['moved']:,} moved so far. It carries on by itself when both are back, or you can stop "
                    "it in the archive's settings (Configure)."))
                await self._store.async_save(self._data)
                still.add(kind)
                continue
            deadline = time.monotonic() + MOVE_SECONDS_PER_SCAN
            conflicts = 0
            done = True
            retry = False
            stopped = False
            for index, relative in enumerate(files):
                if index and time.monotonic() > deadline:
                    done = False
                    break
                try:
                    # The copy is made without the file lock; only putting it in place
                    # and deleting the original take it.
                    temporary, length, conflict = await self._locked_job(
                        _stage_move, source, root, relative, STOP_FREE_SPACE
                    )
                    if conflict:
                        outcome, copied = "conflict", 0
                    else:
                        async with self._files_lock:
                            if self._active_move(kind) is not move:
                                # Stopped meanwhile: leave this one where it was.
                                if temporary is not None:
                                    with suppress(OSError):
                                        await self._locked_job(temporary.unlink, True)
                                stopped = True
                                break
                            outcome, copied = await self._locked_job(
                                _finish_move, source, root, relative, temporary, length
                            )
                except asyncio.CancelledError:
                    self._leftovers_cleared.discard(kind)  # a copy cut short is tidied next time
                    raise
                except NoRoom:
                    self._move_note(kind, move, "no_room", (
                        f"Moving saved {label} to {where} has stopped: it has too little free space left. "
                        f"{move['moved']:,} moved so far; the rest are still where they were. Free some space "
                        "there and the move carries on by itself, or stop it in the archive's settings."))
                    done = False
                    break
                except OSError:
                    self._move_note(kind, move, "unavailable", (
                        f"Moving saved {label} to {where} is waiting: {source} or {where} isn't answering. "
                        f"{move['moved']:,} moved so far. It carries on by itself, or you can stop it in the "
                        "archive's settings (Configure)."))
                    self._leftovers_cleared.discard(kind)
                    done = False
                    break
                if outcome == "moved":
                    move["moved"] += 1
                    move["bytes"] += copied
                    if move.pop("problem", None):
                        persistent_notification.async_create(
                            self._hass,
                            f"Moving saved {label} to {where} is under way again. {move['moved']:,} moved so far.",
                            title="Birdfy saved media", notification_id=f"{DOMAIN}_move_{kind}",
                        )
                elif outcome == "conflict":
                    conflicts += 1
                elif outcome == "retry":
                    retry = True
                if index % 50 == 49:
                    await self._store.async_save(self._data)
            if stopped:
                continue  # whoever stopped it has said so
            if not done or retry:
                await self._store.async_save(self._data)
                still.add(kind)
                continue
            moves.pop(kind, None)
            await self._store.async_save(self._data)
            async with self._files_lock:
                try:
                    await self._measure(kind)
                except OSError:
                    pass
            text = f"{move['moved']:,} saved {label} ({move['bytes'] / 1024**3:.2f} GB copied) were moved to {where}."
            if conflicts:
                text += (f" {conflicts:,} were left in {source} because a different file with the same "
                         "name is already at the new location.")
            persistent_notification.async_create(
                self._hass, text, title="Birdfy saved media", notification_id=f"{DOMAIN}_move_{kind}"
            )
        return still

    @staticmethod
    def _location_name(root):
        return root.parent.name if root.parent != ARCHIVE.parent else "Home Assistant storage"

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
        if ((self._save_photos and _source_saving(self._hass, "save_photos"))
                or (video_enabled and _source_saving(self._hass, "save_videos"))):
            ir.async_create_issue(
                self._hass, DOMAIN, SOURCE_SAVING_ISSUE,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=SOURCE_SAVING_ISSUE,
            )
        else:
            ir.async_delete_issue(self._hass, DOMAIN, SOURCE_SAVING_ISSUE)
        return unavailable != before

    async def _archive_visit(self, serial, event, coordinator, record):
        try:
            event, read_at = await self._story_event(serial, coordinator, event, record, "photo")
        except StoryUnavailable:
            return False
        urls = await coordinator.api.async_get_event_picture_urls(serial, event) if event else []
        if not urls and event and read_at is not None and \
                not self._story_once(serial, "photo", event.alarm_id, read_at, "empty"):
            return False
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
        if read_at is not None and not self._story_once(serial, "photo", event.alarm_id, read_at, "gone"):
            return changed  # refused again on the same links: count it after a fresh read
        record["photo_failed_attempts"] = record.get("photo_failed_attempts", 0) + 1
        if record["photo_failed_attempts"] >= MEDIA_GONE_ATTEMPTS:
            # Keep any photos already saved; stop requesting the ones that are gone.
            record["complete" if record["photos"] else "photo_unavailable"] = True
            return True
        return changed

    async def _archive_video(self, serial, event, coordinator, record, cutoff, limit):
        """Fetch fresh links, stream clips to disk, and enforce a separate video budget."""
        try:
            event, read_at = await self._story_event(serial, coordinator, event, record, "video")
        except StoryUnavailable:
            return
        urls = await coordinator.api.async_get_event_video_urls(serial, event) if event else []
        if not urls and event and read_at is not None and \
                not self._story_once(serial, "video", event.alarm_id, read_at, "empty"):
            return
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
            # Every remaining clip was refused on fresh links (for a nest box, counted
            # once per read of its story).
            if read_at is None or self._story_once(serial, "video", event.alarm_id, read_at, "gone"):
                record["video_failed_attempts"] = record.get("video_failed_attempts", 0) + 1
            if record.get("video_failed_attempts", 0) >= MEDIA_GONE_ATTEMPTS:
                record["video_complete" if archived else "video_unavailable"] = True
        else:
            # Progress, or a temporary problem such as low space: keep trying.
            record["video_complete"] = False
            record.pop("video_failed_attempts", None)
        await self._prune_videos(cutoff, limit)



