# Birdfy Local Archive: a proposal for the ha-birdfy maintainer

Birdfy Local Archive is a companion integration for ha-birdfy. It keeps a permanent, local record of bird visits, along with the photos and (optionally) the videos, and adds statistics and dashboard cards on top. It builds entirely on ha-birdfy's authenticated account connection; it has no login of its own.

I would like to offer it to the ha-birdfy project, in whatever form fits best.

## What it does

- **Long-term visit history.** Every bird visit is stored once, keyed by camera serial and event ID, so restarts and repeated polls never double-count. Records persist in `.storage/birdfy_archive.history`.
- **History import.** On setup, users can choose to import earlier visits from the cloud's paginated event history (all available, or the past N days). The import resumes if Home Assistant restarts partway through. After it finishes, new visits come from the coordinator's recent events. After a restart or reconnection the archive pages forward from its newest saved visit, so visits missed while offline are recovered.
- **Statistics.** This month, last month, today, all time and per-month totals: visits, species, active days, photos and a species breakdown. With more than one camera, every figure is also available per camera. It also reads Birdfy's own aggregate counts and the account's species collection with first-seen dates, kept separate from the locally counted visits.
- **Local media.** It saves available photos automatically and can optionally save videos. Photos and videos each have their own retention period, storage limit and storage location (local media or a Home Assistant network mount). Downloads stop at 1 GiB of free space, and the visit history survives when old media is deleted.
- **Dashboard cards.** Latest visitor, Bird visits (recap) and a media gallery with camera, month, date and species filters. All three appear in the card picker and have visual editors.
- **Setup.** A graphical config and options flow; no YAML.

It complements ha-birdfy's own media browser and live card: those show recent visits through short-lived links, and the archive keeps copies for the long term.

## Status

- New in December 2026. Version 1.7.0 runs with ha-birdfy v0.12.0.
- Tested on one camera model (Birdfy Feeder Metal 2 4K), and not yet over a long period. The history import, photo and video archiving, statistics and cards have all been used with real data. Per-camera statistics have only been tested with simulated data, as I have one camera.

## How it depends on ha-birdfy

The archive reads the coordinator from the ha-birdfy config entry and uses:

| Used | Purpose |
|---|---|
| `coordinator.states[serial].recent_events`, `.today_visits`, `last_update_success` | New visits |
| `api.async_get_event_picture_urls`, `api.async_get_event_video_urls` | Fresh media links |
| `BirdfyEvent(...)`, `BirdfyEvent.from_api` | Rebuilding an event later to request fresh links |
| `api._get`, `api.api_base`, and `_unwrap` from `api.py` | Event history pages, `birdData/eventCount` and `birdData/summary` |

The last row uses private methods. A small public method for reading an event history page would be enough to make the companion safe across ha-birdfy releases.

## Possible paths

1. **Fold parts into ha-birdfy.** For example, the persistent visit statistics discussed in issue #47, the history import, or both. The code is MIT licensed and free to borrow, and I can answer questions about it.
2. **Keep it as a companion.** ha-birdfy stays focused on current state and events, exposes a public history method, and could link to the archive for users who want long-term records.
3. **Not a fit.** That is fine too. I would publish it separately as an unofficial companion, with clear credit to ha-birdfy.

## Credits

Built on [ha-birdfy](https://github.com/adkulik/ha-birdfy) by Adam Kulik. Event history pagination and the aggregate count endpoints were informed by the API notes in [rgilijamse/ha_birdfy](https://github.com/rgilijamse/ha_birdfy). MIT licensed.
