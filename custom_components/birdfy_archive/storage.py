"""The archive folders: where media is saved, and which files the limits remove.

Kept apart from the sensor so the settings can use it without loading ha-birdfy.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil

ARCHIVE = Path("/media/birdfy_archive")
VIDEO_ARCHIVE = Path("/media/birdfy_archive_videos")
PHOTO_EXTENSIONS = {".jpg", ".png", ".webp"}
VIDEO_EXTENSIONS = {".mp4"}


def _moment(path):
    """When a saved file's visit happened, as "YYYY-MM-DD/HHMMSS" in local time."""
    return f"{path.parent.parent.name}/{path.parent.name[:6]}"


def _archive_path(default, mount):
    return default.parent / mount / default.name if mount else default


def _storage_available(root):
    """Require an actual mount for external targets; never create its mount point."""
    parent = root.parent
    if not parent.is_dir() or root.is_symlink() or parent.is_symlink():
        return False
    if parent != ARCHIVE.parent:
        try:
            with open("/proc/self/mountinfo", encoding="utf-8") as mountinfo:
                mounted = any(line.split()[4] == str(parent) for line in mountinfo)
        except OSError:
            mounted = parent.is_mount()
        if not mounted:
            return False
    return os.access(parent, os.W_OK)


def _require_storage(root):
    if not _storage_available(root):
        raise OSError("Archive storage is unavailable")


def _storage_free(root):
    _require_storage(root)
    return shutil.disk_usage(root.parent).free


def _archive_files(root, extensions):
    """Enumerate only the companion's dated and hashed media files."""
    _require_storage(root)
    return sorted(
        (path for path in root.glob("*/*/*")
         if path.suffix in extensions
         and re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.parent.parent.name)
         and re.fullmatch(r"\d{6}_[A-Za-z0-9_-]+_[a-f0-9]{12}", path.parent.name)
         and re.fullmatch(r"[a-f0-9]{16}", path.stem)
         and path.is_file() and not path.is_symlink()
         and not path.parent.is_symlink() and not path.parent.parent.is_symlink()),
        key=lambda path: str(path.relative_to(root)),
    )


def _prune_plan(root, extensions, cutoff, limit):
    """Which files the limits remove: expired ones, then the oldest until the budget fits."""
    expired = []
    retained = []
    for path in _archive_files(root, extensions):
        size = path.stat().st_size
        (expired if cutoff and path.parent.parent.name < cutoff else retained).append((path, size))
    total = sum(size for _, size in retained)
    over = []
    for item in retained:
        if not limit or total <= limit:
            break
        over.append(item)
        total -= item[1]
    return expired + over, retained[len(over):]


def _prune_preview(root, extensions, cutoff, limit):
    """How many files, and how many bytes, new limits would permanently delete."""
    if root.parent == ARCHIVE.parent and not root.parent.exists():
        return 0, 0  # no local media folder, so nothing saved there to delete
    _require_storage(root)  # an unavailable share can't be checked: OSError
    if not root.is_dir():
        return 0, 0
    removed, _ = _prune_plan(root, extensions, cutoff, limit)
    return len(removed), sum(size for _, size in removed)


def _prune_media(root, extensions, cutoff, limit):
    """Remove expired media, then oldest files until the configured budget fits.

    Returns the bytes and number of files kept, and when the oldest one kept was taken.
    """
    removed, retained = _prune_plan(root, extensions, cutoff, limit)
    for path, _ in removed:
        _require_storage(root)
        path.unlink()
    return sum(size for _, size in retained), len(retained), _moment(retained[0][0]) if retained else None
