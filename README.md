# Birdfy Local Archive

A Home Assistant companion integration for [ha-birdfy](https://github.com/adkulik/ha-birdfy). It keeps a permanent, local record of your bird feeder visits, saves the photos and (optionally) the videos to your own storage, and adds statistics and dashboard cards. It uses ha-birdfy's existing account connection, so there is no second Birdfy login.

<p align="center">
  <img src="docs/recap-card.png" alt="Bird visits card showing this month's visits, species, active days, photos and a species breakdown" width="560">
</p>

> This is an independent community project. It is not affiliated with, endorsed by, or supported by Birdfy or the ha-birdfy project. Birdfy is a trademark of its respective owner.

## Features

- **Visit history that lasts.** Every bird visit is stored once, so restarts never double-count. Visits missed while Home Assistant was offline are recovered automatically.
- **Import earlier visits.** On setup, choose to import older visits from your Birdfy account: all available history, or a set number of days.
- **Statistics.** Visits, species, active days and photos for today, yesterday, this week, this month, last month, every past month and all time, with a species breakdown and your Birdfy species collection with first-seen dates. With more than one camera, every figure is also available per camera.
- **New species.** The Bird visits card highlights species seen for the first time, compared with every earlier saved visit and your Birdfy account's species collection.
- **Local photos and videos.** Photos are saved automatically; videos are optional. Each has its own retention period, storage limit and storage location, including a network share.
- **Motion events (optional).** Also save the photos and videos of events where Birdfy saw motion but identified no bird. They appear in the gallery under **Motion** and never count toward visit statistics.
- **Dashboard cards.** Latest visitor, monthly recap and a media gallery, all with visual editors. No YAML needed.

## Requirements

- Home Assistant 2026.3 or later.
- [ha-birdfy](https://github.com/adkulik/ha-birdfy), installed and signed in. Tested with v0.12.0.

## Installation

### Marketplace (Home Assistant 2026.11 or later)

1. Go to **Settings → Marketplace** and select **Add from link** in the upper-right corner.
2. Enter `https://github.com/cpage75/birdfy-local-archive` and select **Add**. If asked for a type, choose **Integration** and select **Add** again.
3. Open **Birdfy Local Archive**, select **Install**, then **Install** again to confirm.
4. Restart Home Assistant.

On Home Assistant 2026.10 or earlier, add the same link in HACS under **Custom repositories**, with the type **Integration**.

### Manual

1. Copy `custom_components/birdfy_archive` to `/config/custom_components/birdfy_archive`.
2. Restart Home Assistant.

### Set up

1. Go to **Settings → Devices & services → Add integration** and choose **Birdfy Local Archive**.
2. Choose where to keep photos and videos, how long to keep them, and whether to import earlier visits.
3. Refresh your browser. The dashboard cards are registered automatically.

To change settings later, choose **Configure** on the integration and pick **Photo storage and retention**, **Video storage and retention** or **History import**.

## Dashboard cards

Edit a dashboard, choose **Add card**, and search for **Birdfy**:

| Card | Shows |
|---|---|
| **Birdfy Latest Visitor** | The latest photo, species, visit time and feeder battery. Small, medium or large; tap for full size. |
| **Birdfy Monthly Recap** | Visits, species, active days and photos, today's activity and a species breakdown, with new species highlighted. Choose today, yesterday, this week, this month, last month, all history, a past month or your Birdfy species collection. |
| **Birdfy Media Gallery** | Photos, videos or both, filtered by month, date and species. Saved motion events are listed under **Motion** in the species filter, and the card can hide them. Tap to view full size. Videos download completely before autoplay by default, with optional streaming. |

<p>
  <img src="docs/latest-card.png" alt="Latest visitor card" width="300">
  <img src="docs/recap-card.png" alt="Bird visits card" width="430">
</p>
<p>
  <img src="docs/gallery-card.png" alt="Bird gallery card with photo thumbnails and month, date and species filters" width="740">
</p>

<sub>Screenshots use demo data, and the bird pictures are illustrations, not camera photos.</sub>

With more than one camera on your Birdfy account, the recap and gallery cards show a camera picker, and the card editors let you choose a camera to show by default. With one camera, nothing changes.

Each card has a visual editor. To add them in YAML instead:

```yaml
type: custom:birdfy-archive-latest
```

```yaml
type: custom:birdfy-archive-recap
```

```yaml
type: custom:birdfy-archive-media-card
media_type: both
thumbnail_size: medium
rows_per_page: 2
show_motion: true
video_playback: buffered
```

The gallery's **Video playback** setting defaults to downloading the complete video before playing, with progress displayed while it loads. This helps prevent interruptions on slower connections. Choose **Streaming** to start playback as media becomes available. Buffered playback supports videos up to 128 MiB to limit browser memory use. The viewer remembers volume and mute preferences while the card is open; browser autoplay restrictions may require muted playback or a tap on Play.

The recap and gallery cards also accept `camera`, set to a camera ID from the archive sensor's `cameras` attribute. The visual editor fills this in for you.

[dashboard-example.yaml](dashboard-example.yaml) is a complete Birds view, and [video-dashboard-example.yaml](video-dashboard-example.yaml) is a video-only gallery.

## Settings

| Setting | Default |
|---|---|
| Photo storage | Home Assistant local media |
| Keep photos for | 90 days |
| Maximum photo storage | 5 GB |
| Save motion events | Off |
| Save videos | Off |
| Video storage | Home Assistant local media |
| Keep videos for | 30 days |
| Maximum video storage | 5 GB |
| Import earlier visits | On |
| History range | All available |

The settings screens show how much storage is in use. Pick a suggested value, **Keep forever** or **No storage limit**, or enter your own. When a limit is reached, the oldest media is removed first. Your visit history and statistics are always kept, even after the media is removed, and removed media is not downloaded again.

## Storing media on a network share

On Home Assistant OS, add the share under **Settings → System → Storage → Add network storage** with the usage set to **Media**. It then appears as a choice in the photo and video storage settings. Home Assistant manages the share's credentials.

If the share disconnects, saving pauses for that media type and resumes when it reconnects. Photos and videos are handled independently.

To move existing media to a new location, copy the `birdfy_archive` and/or `birdfy_archive_videos` folders to the new storage, keeping their folder structure, then change the storage setting. Keep the original copy until you have checked the gallery.

## Where data is kept

| Data | Location |
|---|---|
| Photos | `/media/birdfy_archive` (or the chosen share) |
| Videos | `/media/birdfy_archive_videos` (or the chosen share) |
| Visit history | `/config/.storage/birdfy_archive.history` |

Include these in your backups.

## How it works

- **New visits** come from ha-birdfy every two minutes. After a restart or reconnection, and every six hours, the archive also asks Birdfy for any visits newer than the newest one it has, so visits missed while offline are recovered.
- **The history import** pages through your Birdfy event history in the background, and resumes after a restart.
- **Downloads** are paced, with larger batches while an import is catching up. Downloads stop when less than 1 GB of free space remains.
- **Motion events.** With **Save motion events** on, events where Birdfy identified no bird are saved with their photos and, if video saving is on, their videos, using the same retention and storage limits as visits. They are kept out of every visit, species and per-camera statistic; the archive sensor reports them separately as `motion_events`. Turning the setting on also reads the history import range once more to find past motion events; visits already saved are not duplicated. If Birdfy identifies a bird later, the event becomes a normal visit.
- **Unavailable media.** Birdfy removes old media from its cloud over time, so older photos and videos can only be saved while Birdfy still serves them. When Birdfy refuses a visit's media five times in a row, the archive stops requesting it. Timeouts, rate limiting and storage problems are retried. A video larger than the whole video storage limit is skipped.
- **Cameras** are identified by a short ID derived from the serial number, so serial numbers never appear in entity attributes or on the cards. Camera names come from ha-birdfy and are remembered while it is offline. The per-camera and month-by-month statistics are not written to the recorder database, to keep it small.
- **History is permanent.** Each visit's date, time, species and camera are kept forever, separately from the media, so every statistic, including all time, stays complete after photos and videos are removed by retention or storage limits.
- **New species** are those never seen before the start of the chosen period, in any saved visit or in your Birdfy species collection. A week starts on Sunday or Monday according to your Home Assistant country setting.
- **Birdfy's own totals.** The recap also shows Birdfy's account species collection. These cloud figures are kept separate from the visits counted locally.

## Compatibility

This integration uses parts of ha-birdfy that are not a public interface, so a ha-birdfy update could require an update here. Updating ha-birdfy never removes your archive or its history.

## Credits and license

- [ha-birdfy](https://github.com/adkulik/ha-birdfy) by Adam Kulik provides the Birdfy account connection, the event model and the photo and video link methods this integration builds on.
- Event history pagination and the aggregate count endpoints were informed by the API notes in [rgilijamse/ha_birdfy](https://github.com/rgilijamse/ha_birdfy).

Released under the [MIT License](LICENSE).
