"""Configuration defaults for Birdfy Local Archive."""

DOMAIN = "birdfy_archive"

DEFAULTS = {
    "photo_media_mount": "",
    "video_media_mount": "",
    # New installs start with limits; Keep forever and No storage limit remain one choice away.
    "photo_retention_days": 90,
    "photo_storage_limit_gib": 5,
    "save_videos": False,
    "save_motion": False,
    "video_retention_days": 30,
    "video_storage_limit_gib": 5,
    "import_history": True,
    "history_days": 0,
}
