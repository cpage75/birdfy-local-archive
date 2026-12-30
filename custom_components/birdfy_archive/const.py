"""Configuration defaults for Birdfy Local Archive."""

DOMAIN = "birdfy_archive"

DEFAULTS = {
    "photo_media_mount": "",
    "video_media_mount": "",
    # New installs start at the smallest limits; raising them, up to Keep forever and
    # No storage limit, is the user's choice. Existing installs keep their settings.
    # New installs start with saving off; installs from before 1.10.0 are migrated
    # with photo saving on, as it always was.
    "save_photos": False,
    "photo_retention_days": 7,
    "photo_storage_limit_gib": 1,
    "save_videos": False,
    "save_motion": False,
    "save_animals": False,
    "video_retention_days": 7,
    "video_storage_limit_gib": 1,
    "import_history": True,
    "history_days": 0,
}

GIB = 1024**3
# Free space on the disk each archive is saved to, whatever its limits say.
SETUP_WARNING_FREE_SPACE = 16 * GIB  # a warning when choosing the storage
LOW_FREE_SPACE = 4 * GIB  # a Repairs warning
STOP_FREE_SPACE = 2 * GIB  # nothing more is written
