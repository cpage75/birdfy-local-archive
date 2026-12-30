# Birdfy Local Archive

A Home Assistant companion integration for [ha-birdfy](https://github.com/adkulik/ha-birdfy). It keeps a permanent, local record of your bird feeder visits, can save the photos and videos to your own storage, and adds statistics and dashboard cards. It uses ha-birdfy's existing account connection, so there is no second Birdfy login.

<p align="center">
  <img src="docs/recap-card.png" alt="Bird visits card showing this month's visits, species, active days, photos, new species, visits by time of day and a species breakdown" width="560">
</p>

> This is an independent community project. It is not affiliated with, endorsed by, or supported by Birdfy or the ha-birdfy project. Birdfy is a trademark of its respective owner.

## Features

- **Visit history that lasts.** Every bird visit is stored once, so restarts never double-count. Visits missed while Home Assistant was offline are recovered automatically.
- **Import earlier visits.** On setup, choose to import older visits from your Birdfy account: all available history, or a set number of days.
- **Statistics.** Visits, species, active days and photos for today, yesterday, this week, this month, last month, every past month and all time, with a species breakdown and your Birdfy species collection with first-seen dates. With more than one camera, every figure is also available per camera.
- **New species.** The Bird visits card highlights species seen for the first time, compared with every earlier saved visit and your Birdfy account's species collection.
- **Local photos and videos.** Save photos, videos or both once you turn them on. Each has its own retention period, storage limit and storage location, and free space is watched so the disk never fills up.
- **Network storage.** Save to a NAS added in Home Assistant's storage settings. When you change the location, the files already saved can be moved there in the background, checked file by file.
- **Nest boxes.** A Birdfy Nest's recordings count as visits, and its photos and clips (inside and outside camera) are saved like a feeder's, including recordings from earlier Stories.
- **Motion events (optional).** Also save the photos and videos of events where Birdfy saw motion but identified no bird. They appear in the gallery under **Motion** and never count toward visit statistics.
- **Animal visits (optional).** Also save the photos and videos of animals Birdfy recognizes, such as squirrels and dogs. They appear in the gallery under the animal's name and never count toward visit statistics.
- **Your Collection.** Save favourite photos and videos from the gallery to keep them forever. The time and space limits never delete them.
- **Delete saved media** from the settings when you want the space back, with your Collection kept unless you say otherwise.
- **Dashboard cards.** Latest visitor, monthly recap, a species life list and a media gallery, all with visual editors. No YAML needed.

## Requirements

- Home Assistant 2026.3 or later.
- [ha-birdfy](https://github.com/adkulik/ha-birdfy), installed and signed in. Tested with v0.15.2. Nest boxes need v0.13.1 or later.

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
2. Choose whether to save photos and videos, where to keep them, how long to keep them, and whether to import earlier visits.
3. Refresh your browser. The dashboard cards are registered automatically.

To change settings later, choose **Configure** on the integration and pick **Photo storage and retention**, **Video storage and retention**, **History import** or **Delete saved media**. While saved files are being moved to a new location, **Stop moving saved files** is there too.

## Dashboard cards

Edit a dashboard, choose **Add card**, and search for **Birdfy**:

| Card | Shows |
|---|---|
| **Birdfy Latest Visitor** | The latest photo, species, visit time and feeder battery. Small, medium or large; tap for full size. |
| **Birdfy Monthly Recap** | Visits, species, active days and photos, today's activity, visits by time of day and a species breakdown, with new species highlighted. Choose today, yesterday, this week, this month, last month, all history, a past month or your Birdfy species collection. |
| **Birdfy Life List** | Every species in your saved visits, with its visits and first and last sighting. Sort by newest species, in order seen (numbered from #1), recently seen, most visits or name. |
| **Birdfy Media Gallery** | Photos, videos or both, filtered by month, date and species. Saved motion events are listed under **Motion** and animal visits under the animal's name in the species filter, and the card can hide either. Tap to view full size. Videos download completely before autoplay by default, with optional streaming. |

<p>
  <img src="docs/latest-card.png" alt="Latest visitor card with a photo, species, visit time and battery" width="300">
  <img src="docs/life-list-card.png" alt="Species life list card sorted by newest species, with visits and first and last sighting" width="390">
</p>
<p>
  <img src="docs/gallery-card.png" alt="Bird gallery card with photo thumbnails, month, date and species filters, a Collection button and stars on saved favourites" width="740">
</p>

<sub>Screenshots use demo data, and the bird pictures are illustrations, not camera photos.</sub>

With more than one camera on your Birdfy account, the recap, life list and gallery cards show a camera picker, and the card editors let you choose a camera to show by default. With one camera, nothing changes.

Each card has a visual editor. To add them in YAML instead:

```yaml
type: custom:birdfy-archive-latest
```

```yaml
type: custom:birdfy-archive-recap
rows: 8   # species to show; 0 shows all
```

To keep the recap card small, set **Species to show** (next to Statistics layout in the editor). The card lists that many species, and a **Show all** link expands the rest in place. It applies to the species breakdown and the Birdfy species collection.

```yaml
type: custom:birdfy-archive-life-list
sort: newest        # newest, first (from #1), recent, count or name
show_dates: true    # first and last sighting
rows: 0             # species to show; 0 shows all
```

```yaml
type: custom:birdfy-archive-media-card
media_type: both
thumbnail_size: medium
rows_per_page: 2
show_motion: true
show_animals: true
video_playback: buffered
```

The gallery's **Video playback** setting defaults to downloading the complete video before playing, with progress displayed while it loads. This helps prevent interruptions on slower connections. Choose **Streaming** to start playback as media becomes available. Buffered playback supports videos up to 128 MiB to limit browser memory use. The viewer remembers volume and mute preferences while the card is open; browser autoplay restrictions may require muted playback or a tap on Play.

The recap, life list and gallery cards also accept `camera`, set to a camera ID from the archive sensor's `cameras` attribute. The visual editor fills this in for you.

[dashboard-example.yaml](dashboard-example.yaml) is a complete Birds view, and [video-dashboard-example.yaml](video-dashboard-example.yaml) is a video-only gallery.

## Settings

| Setting | Default |
|---|---|
| Save photos | Off |
| Photo storage | Home Assistant local media |
| Keep photos for | 7 days |
| Maximum photo storage | 1 GB |
| Save motion events | Off |
| Save animal visits | Off |
| Save videos | Off |
| Video storage | Home Assistant local media |
| Keep videos for | 7 days |
| Maximum video storage | 1 GB |
| Import earlier visits | On |
| History range | All available |

New installs start with photo and video saving off; turning either on starts it at the smallest limits. Installs from before 1.10.0 keep saving photos and keep their settings. The settings screens show how much storage is in use and how much space is free. Pick a suggested value, **Keep forever** or **No storage limit**, or enter your own.

Media past a limit is **permanently deleted**, oldest first. For example, with photos set to 90 days and 5 GB, any photo older than 90 days is deleted, and if the rest still use more than 5 GB, the oldest are deleted until they fit. If new limits would delete saved media, the settings ask you to confirm first and say how much. Your visit history and statistics are always kept, even after the media is removed, and removed media is not downloaded again.

Free space is watched on the disk each archive is saved to, whatever its limits say:

| Free space | What happens |
|---|---|
| Below 16 GB | The settings screen warns and suggests keeping the limits low or using a NAS |
| Below 4 GB | A warning in **Settings → Repairs** |
| Below 2 GB | Nothing more is saved until there is more space; the Repairs warning says so |

Deleting by age only happens while the clock looks right: ha-birdfy is connected, the clock has been checked against Birdfy's servers within the last day and agrees to within a day, and it hasn't jumped since. Space limits apply either way.

## Your Collection

Open a photo or video in the gallery card and select **Save to Collection** to keep it forever. Saved files show a star in the gallery.

- **Kept forever:** the time and space limits never delete files in the Collection, and they don't count toward the space limits. They still use disk space, so they count for the free-space checks. The settings screens show how much the Collection holds.
- **Browsing:** the gallery's **Collection** button shows only saved files. For a separate "My Collection" card, add another gallery card and turn on **Show only my Collection** in its editor.
- **Removing:** in the full-size view, **Remove from Collection** puts the file back under the limits. If the limits would then delete it, the card says so and asks first, for example: "This photo is older than your 30 day limit, so it will be permanently deleted."
- **Where it's kept:** in a `collection` folder inside the same archive folder (`birdfy_archive/collection` or `birdfy_archive_videos/collection`, on the same storage), so saving is instant and takes no extra space. If the storage is unavailable, nothing changes.
- **Actions:** `birdfy_archive.save_to_collection` and `birdfy_archive.remove_from_collection` take a file's `media_content_id`. Removing a file the limits would delete needs `delete_if_past_limit: true`.

## Storing media on a network share

On Home Assistant OS, add the share under **Settings → System → Storage → Add network storage** with the usage set to **Media**. It then appears as a choice in the photo and video storage settings. Home Assistant manages the share's credentials. Network storage set up as **Share** or **Backup** is listed too, marked as needing Media: the gallery and the media browser only read files under `/media`, so change its usage to Media (or remove it and add it again as Media) before choosing it.

If the share disconnects, saving pauses for that media type and resumes when it reconnects. If it stays unavailable for more than a day, a warning appears in **Settings → Repairs**. Photos and videos are handled independently. When you choose a share, the settings suggest raising the limits, since the share's own free space is still watched. Each storage choice shows its free space, for example "Backyard_NAS · 2.3 TB free". Tested on a real NAS over NFS, including moving a whole archive to it and the share disconnecting and coming back.

When you change the storage location in **Configure** and photos or videos are already saved, the settings ask whether to **move them** or **leave them where they are**. A move runs in the background a little at a time: each file is copied, checked and only then deleted from the old location, your Collection moves too, and new downloads to the new location wait until it's done. A notification says when it's finished. A move survives restarts, waits while either location is unavailable, and stops (keeping every file) if the new location runs low on space. While it runs, Collection changes, **Delete saved media** and another location change for that archive wait; **Configure → Stop moving saved files** ends it early, leaving the moved files at the new location and the rest where they were. Two names for the same share are recognised, and nothing is moved between them. Files left behind stay where they are, but the gallery, the Collection and the limits only use the new location.

## Where data is kept

| Data | Location |
|---|---|
| Photos | `/media/birdfy_archive` (or the chosen share) |
| Videos | `/media/birdfy_archive_videos` (or the chosen share) |
| Visit history | `/config/.storage/birdfy_archive.history` |

Include these in your backups. Home Assistant's backups include the media folder (but not network shares) when it's selected, so saved photos and videos can make backups much larger.

## Deleting saved media and removing the integration

- **Turning saving off** stops new downloads and leaves saved files where they are; the limits still apply to them.
- **Delete saved media**, in the archive's settings, permanently deletes saved photos, videos or both. Files in your Collection are kept unless you also tick **Also delete my Collection**. It shows what each archive holds and asks for confirmation first. Your visit history and statistics are kept, and deleted files aren't downloaded again.
- **Removing the integration** never deletes saved media, because Home Assistant can't ask anything during removal and people sometimes remove and add an integration again to fix a problem. A notification says where the files are and how much space they used when last measured. To delete them first, use **Delete saved media** before removing the integration. The visit history file is kept too, so adding the integration again picks up where it left off, and files already saved, including your Collection, aren't downloaded again.

## How it works

- **New visits** come from ha-birdfy every two minutes. After a restart or reconnection, and every six hours, the archive also asks Birdfy for any visits newer than the newest one it has, so visits missed while offline are recovered.
- **The history import** pages through your Birdfy event history in the background, and resumes after a restart.
- **Downloads** are paced, newest first, with larger batches while an import is catching up. Once a space limit is full, only visits newer than the oldest saved file are downloaded, so nothing is downloaded just to be deleted; raising the limit fetches the others while Birdfy still serves them. Downloads stop when less than 2 GB of free space remains.
- **Motion events.** With **Save motion events** on, events where Birdfy identified no bird are saved with their photos and videos, if photo or video saving is on, using the same retention and storage limits as visits. They are kept out of every visit, species and per-camera statistic; the archive sensor reports them separately as `motion_events`. Turning the setting on also reads the history import range once more to find past motion events; visits already saved are not duplicated. If Birdfy identifies a bird later, the event becomes a normal visit.
- **Animal visits.** With **Save animal visits** on, events where Birdfy recognized another animal (a squirrel, a dog) and no bird are saved the same way, under the animal's name, and reported separately as `animal_visits`. They never count as visits, with any ha-birdfy version: before ha-birdfy 0.18 animals were reported as birds without a species, so the archive tells them apart by Birdfy's own animal flag. Visits saved earlier that were only an animal are moved out of the statistics when the archive starts. An event with both a bird and an animal stays a bird visit. Turning **Save motion events** or **Save animal visits** off stops downloading them, including any still waiting; files already saved stay until the limits remove them.
- **Nest boxes** record Stories (a nesting season) instead of a visit list. Each recording becomes a visit, with a cover photo and a clip from each camera. Earlier recordings are imported story by story, within the history import range, and catching up reads the whole current story. Birdfy's links to these files play without a login, so they are never stored: the archive keeps only the story and recording IDs, and reads fresh links from the story when it downloads. Birdfy still lists some old recordings whose files are gone; those are given up after a few tries. Nest box support is new and hasn't been tested on a real nest box yet.
- **Unfinished downloads.** Files are written under a temporary name and renamed once complete, so a restart or crash never leaves a broken photo or video. Anything a restart cut off is downloaded again in full, and the leftover temporary files are removed when Birdfy Local Archive starts.
- **A history file that can't be read.** If `.storage/birdfy_archive.history` holds something unexpected (edited by hand, for example), the archive starts a new history and keeps a copy of the old file as `.storage/birdfy_archive.history.unreadable`, with a warning in the log, because Birdfy only keeps recent visits.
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
