"""Read older Birdfy event pages using the connected account's API client."""

import json
from urllib.parse import urlsplit

from custom_components.birdfy_connect.api import BirdfyEvent, _unwrap

PAGE_SIZE = 100


async def async_event_page(api, serial, progress):
    """Read one page and return the next cursor without issuing another login."""
    params = {"limit": PAGE_SIZE, "ignoreAiLabels": "false", "reverse": 1}
    if progress.get("cursor"):
        cursor = progress["cursor"]
        params["startKey"] = json.dumps(cursor, separators=(",", ":")) if isinstance(cursor, dict) else cursor
    if progress.get("end_ms"):
        params["endTime"] = progress["end_ms"]
    if progress.get("start_ms"):
        params["startTime"] = progress["start_ms"]
    response = _unwrap(await api._get(f"{api.api_base}/devices/{serial}/events", params=params))
    if not isinstance(response, (dict, list)):
        raise ValueError("Unexpected Birdfy history response")
    if isinstance(response, dict) and "events" not in response:
        raise ValueError("Birdfy event list missing")
    rows = response.get("events", []) if isinstance(response, dict) else response
    events = [event for row in rows if isinstance(row, dict)
              if (event := BirdfyEvent.from_api(row)) is not None and event.timestamp]
    cursor = response.get("startKey") if isinstance(response, dict) else None
    return events, cursor, len(rows)


BIRD_MASK = 32  # labelMask bit: Birdfy saw a bird, named or not
ANIMAL_MASK = 16  # labelMask bit: Birdfy saw another animal, such as a squirrel


def _label_mask(event):
    try:
        return int((getattr(event, "raw", None) or {}).get("labelMask") or 0)
    except (TypeError, ValueError):
        return 0


def animal_names(event):
    """The animals Birdfy named in an event, most frequent first.

    ha-birdfy 0.18 and later give them as event.animals; earlier versions only keep
    Birdfy's labels, so they're read from those. A bare "Animal" is dropped when a
    real name (such as "Squirrel") is there too.
    """
    names = getattr(event, "animals", None)
    if isinstance(names, list) and names:
        found = [name.strip() for name in names if isinstance(name, str) and name.strip()]
    else:
        counts = {}
        labels = (getattr(event, "details", None) or {}).get("aiLabels")
        for frame in labels.values() if isinstance(labels, dict) else ():
            for group in frame if isinstance(frame, list) else ():
                if not isinstance(group, dict) or group.get("name") != "animal":
                    continue
                for item in group.get("objects") or ():
                    name = str(item.get("desc") or "").strip() if isinstance(item, dict) else ""
                    if name:
                        counts[name] = counts.get(name, 0) + 1
        found = sorted(counts, key=lambda name: -counts[name])
    unique = list(dict.fromkeys(found))
    return [name for name in unique if name.casefold() != "animal"] or unique


def is_bird(event):
    """Accept identified birds and Birdfy's generic bird detection flag.

    An event with only another animal (a squirrel, a dog) is not a bird visit, even on
    ha-birdfy versions before 0.18 that still reported it as one.
    """
    if event.species or _label_mask(event) & BIRD_MASK:
        return True
    if _label_mask(event) & ANIMAL_MASK or animal_names(event):
        return False
    return bool(event.is_bird)


def is_animal(event):
    """Another animal, and no bird, was seen."""
    return not is_bird(event) and bool(_label_mask(event) & ANIMAL_MASK or animal_names(event))


def media_reference(event, story=None):
    """Keep the source's stable object keys, never temporary signed download URLs.

    A nest box recording's files are links that play without a login, so they are
    never kept: only its story, from which fresh links are read when needed.
    """
    def stable(value):
        return not isinstance(value, str) or not (
            value.startswith(("http://", "https://")) and urlsplit(value).query
        )

    raw = {key: event.raw[key] for key in ("type", "labelMask") if key in event.raw}
    if stable(event.raw.get("pic")):
        raw["pic"] = event.raw.get("pic") or ""
    raw["pictureList"] = [picture for picture in event.pictures if stable(picture)]
    details = {}
    for key in ("recordDir", "recordUrl", "aiRecordDir"):
        value = event.details.get(key)
        if isinstance(value, str) and not urlsplit(value).query:
            details[key] = value
    reference = {
        "alarm_id": event.alarm_id,
        "timestamp": event.timestamp,
        "ai_status": event.ai_status,
        "species": event.species,
        "bird_count": event.bird_count,
        "confidence": event.confidence,
        "candidates": event.candidates,
        "raw": raw,
        "details": details,
    }
    if story:
        reference["story"] = str(story)
    return reference


def restore_event(reference):
    """Reconstruct the source event needed to request a fresh media link."""
    return BirdfyEvent(**{key: value for key, value in reference.items() if key != "story"})


def supports_stories(api):
    """ha-birdfy 0.13.1 and later read the recordings of nest boxes (Stories)."""
    return (hasattr(api, "async_get_stories") and hasattr(api, "async_get_story_moments")
            and hasattr(BirdfyEvent, "from_story"))


async def async_stories(api, serial):
    """The stories of a nest box, newest first (ID, start and end only)."""
    return list(await api.async_get_stories(serial))


async def async_story_visits(api, serial, story_id):
    """Every recording of a story as a visit, newest first, with its file links."""
    return [BirdfyEvent.from_story(moment) for moment in await api.async_get_story_moments(serial, story_id)]


async def async_cloud_counts(api, serial):
    """Read Birdfy's own aggregate counts separately from the local event log."""
    response = _unwrap(await api._get(
        f"{api.api_base}/birdData/eventCount", params={"serialnumber": serial}
    ))
    if not isinstance(response, dict):
        raise ValueError("Unexpected Birdfy count response")
    counts = {}
    for item in response.get("birdCountList", []):
        if isinstance(item, dict) and item.get("tag") and isinstance(item.get("count"), (int, float)):
            counts[str(item["tag"])] = int(item["count"])
    return counts


async def async_cloud_species(api):
    """Read the account species list, retaining names and first-seen times only."""
    response = _unwrap(await api._get(f"{api.api_base}/birdData/summary", params={"pageSize": 100}))
    if not isinstance(response, dict):
        raise ValueError("Unexpected Birdfy species response")
    birds = []
    for item in response.get("birds", []):
        if isinstance(item, dict) and item.get("birdName"):
            birds.append({"species": str(item["birdName"]), "first_seen": item.get("createTime")})
    return {"total": response.get("total", len(birds)), "species": birds}
