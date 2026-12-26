"""The archive folders: where media is saved, and which files the limits remove.

Kept apart from the sensor so the settings can use it without loading ha-birdfy.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import time

ARCHIVE = Path("/media/birdfy_archive")
VIDEO_ARCHIVE = Path("/media/birdfy_archive_videos")
PHOTO_EXTENSIONS = {".jpg", ".png", ".webp"}
VIDEO_EXTENSIONS = {".mp4"}
# Saved favourites live in this folder inside each archive, on the same storage, so
# saving one is a rename. The limits only look at "<day>/<visit>/<file>", never here.
COLLECTION = "collection"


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


def _is_media_name(relative, extensions):
    """True for "<day>/<visit>/<file>" exactly as the archive writes it."""
    parts = relative.split("/")
    return (
        len(parts) == 3
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}", parts[0]) is not None
        and re.fullmatch(r"\d{6}_[A-Za-z0-9_-]+_[a-f0-9]{12}", parts[1]) is not None
        and re.fullmatch(r"[a-f0-9]{16}\.[a-z0-9]+", parts[2]) is not None
        and Path(parts[2]).suffix in extensions
    )


def _archive_files(root, extensions, base=None):
    """Enumerate only the companion's dated and hashed media files.

    With base, the files below it (the Collection), sorted the same way.
    """
    _require_storage(root)
    base = base or root
    if base != root and (not base.is_dir() or base.is_symlink()):
        return []
    return sorted(
        (path for path in base.glob("*/*/*")
         if path.suffix in extensions
         and re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.parent.parent.name)
         and re.fullmatch(r"\d{6}_[A-Za-z0-9_-]+_[a-f0-9]{12}", path.parent.name)
         and re.fullmatch(r"[a-f0-9]{16}", path.stem)
         and path.is_file() and not path.is_symlink()
         and not path.parent.is_symlink() and not path.parent.parent.is_symlink()),
        key=lambda path: str(path.relative_to(base)),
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


def _collection_files(root, extensions):
    return _archive_files(root, extensions, root / COLLECTION)


def _sizes(root, files):
    """(file, size) for files still there: one removed meanwhile is just skipped."""
    found = []
    for path in files:
        try:
            found.append((path, path.stat().st_size))
        except FileNotFoundError:
            _require_storage(root)  # gone because the storage went: that's an error
    return found


def _collection_usage(root, extensions):
    """How many files the Collection holds, and how many bytes."""
    found = _sizes(root, _collection_files(root, extensions))
    return len(found), sum(size for _, size in found)


def _checked_collection(root, extensions, relative):
    """The Collection folder, after checking relative is an archive file name."""
    if not isinstance(relative, str) or not _is_media_name(relative, extensions):
        raise ValueError("Not an archive file")
    collection = root / COLLECTION
    if collection.is_symlink():
        raise ValueError("Not an archive file")
    return collection


def _plain_file(path):
    """A real file, with no link on the way to it inside the archive."""
    return (path.is_file() and not path.is_symlink() and not path.parent.is_symlink()
            and not path.parent.parent.is_symlink())


def _collected(root, extensions, relative):
    """Where an archive file is now: True in the Collection, False outside it."""
    _require_storage(root)
    collection = _checked_collection(root, extensions, relative)
    if _plain_file(collection / relative):
        return True
    if _plain_file(root / relative):
        return False
    raise FileNotFoundError(relative)


def _archive_usage(root, extensions):
    """Bytes and number of files under the limits, and when the oldest was taken."""
    found = _sizes(root, _archive_files(root, extensions))
    return sum(size for _, size in found), len(found), _moment(found[0][0]) if found else None


def _tidy(folder, stop):
    """Remove folders left empty by a move, up to (not including) stop."""
    while folder != stop and stop in folder.parents:
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def _move(root, extensions, relative, into):
    """Move one saved file into the Collection (into=True) or back out of it.

    relative is the file's place outside the Collection, "<day>/<visit>/<file>".
    """
    _require_storage(root)
    collection = _checked_collection(root, extensions, relative)
    outside, inside = root / relative, collection / relative
    source, target = (outside, inside) if into else (inside, outside)
    if not _plain_file(source):
        raise FileNotFoundError(relative)
    if target.is_symlink() or target.parent.is_symlink() or target.parent.parent.is_symlink():
        raise ValueError("Not an archive file")
    if target.exists():
        raise FileExistsError(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    _require_storage(root)
    os.rename(source, target)  # same storage: instant, and never a half file
    _tidy(source.parent, root if into else collection)


def _past_limit(root, extensions, relative, cutoff, limit):
    """Whether the limits would delete this Collection file once taken out of it.

    Returns "age", "space" or None.
    """
    _require_storage(root)
    collection = _checked_collection(root, extensions, relative)
    if not _plain_file(collection / relative):
        raise FileNotFoundError(relative)
    if cutoff and relative.split("/", 1)[0] < cutoff:
        return "age"
    if not limit:
        return None
    size = (root / COLLECTION / relative).stat().st_size
    # Only expired files are left out here: files over the space limit that haven't
    # been deleted yet still compete with this one, as they will when the limits run.
    _, retained = _prune_plan(root, extensions, cutoff, 0)
    items = sorted([(str(path.relative_to(root)), kept) for path, kept in retained] + [(relative, size)])
    total = sum(kept for _, kept in items)
    for name, kept in items:
        if total <= limit:
            return None
        if name == relative:
            return "space"
        total -= kept
    return None


def _deletable(root, extensions, collection):
    """The saved files Delete saved media would remove, with or without the Collection."""
    files = _archive_files(root, extensions)
    if collection:
        files += _collection_files(root, extensions)
    return files


def _delete_preview(root, extensions, collection):
    """How many files, and how many bytes, Delete saved media would remove."""
    found = _sizes(root, _deletable(root, extensions, collection))
    return len(found), sum(size for _, size in found)


class PartlyDeleted(OSError):
    """The storage stopped answering partway: some files were already deleted."""

    def __init__(self, count, size):
        super().__init__("Archive storage became unavailable while deleting")
        self.count = count
        self.size = size


def _delete_saved(root, extensions, collection):
    """Permanently delete the archive's own saved files; returns (count, bytes).

    Only files whose folder and name match what the archive writes are removed, and
    the folders left empty. Anything else in those folders stays. A file removed
    meanwhile is skipped; if the storage stops answering partway, PartlyDeleted says
    how much was already gone.
    """
    count = size = 0
    try:
        for path in _deletable(root, extensions, collection):
            _require_storage(root)
            try:
                length = path.stat().st_size
                path.unlink()
            except FileNotFoundError:
                _require_storage(root)
                continue
            count += 1
            size += length
            _tidy(path.parent, root / COLLECTION if COLLECTION in path.relative_to(root).parts[:1] else root)
    except OSError as err:
        if count:
            raise PartlyDeleted(count, size) from err
        raise
    return count, size


def _leftovers(root):
    """Unfinished downloads in the archive's own visit folders.

    Photos are written as "<16 hex>.<ext>.tmp" and videos as "<16 hex>.part" before
    being renamed; a restart or crash can leave one behind.
    """
    _require_storage(root)
    photos = "|".join(re.escape(extension[1:]) for extension in sorted(PHOTO_EXTENSIONS))
    unfinished = re.compile(rf"[a-f0-9]{{16}}(?:\.(?:{photos})\.tmp|\.part)")
    found = []
    collection = root / COLLECTION
    bases = [root] + ([collection] if collection.is_dir() and not collection.is_symlink() else [])
    for base in bases:
        for path in base.glob("*/*/*"):
            parts = path.relative_to(base).parts
            if not (re.fullmatch(r"\d{4}-\d{2}-\d{2}", parts[0])
                    and re.fullmatch(r"\d{6}_[A-Za-z0-9_-]+_[a-f0-9]{12}", parts[1])
                    and unfinished.fullmatch(parts[2])):
                continue
            if _plain_file(path):
                found.append(path)
    return found


def _remove_leftovers(root):
    """Remove unfinished downloads left by a restart; returns (count, bytes, skipped).

    Raises OSError if the storage itself stops answering; a single file that can't be
    removed (no permission, say) is skipped and counted so the rest still go.
    """
    count = size = skipped = 0
    for path in _leftovers(root):
        _require_storage(root)
        try:
            length = path.stat().st_size
            path.unlink()
        except OSError as err:
            _require_storage(root)  # storage gone: let the caller try again later
            if not isinstance(err, FileNotFoundError):
                skipped += 1
            continue
        count += 1
        size += length
        _tidy(path.parent, root / COLLECTION if COLLECTION in path.relative_to(root).parts[:1] else root)
    return count, size, skipped


class NoRoom(OSError):
    """The new location is too full to take the next file."""


class SameStorage(ValueError):
    """Two archive locations that are really one storage (two mounts of one share, say)."""


class MoveInProgress(Exception):
    """Saved files are being moved to this archive's new location."""


def _archive_roots_ok(source, dest):
    """Both are archive folders of one kind under /media, distinct and not nested."""
    names = {ARCHIVE.name, VIDEO_ARCHIVE.name}

    def placed(root):
        return (root.is_absolute() and ".." not in root.parts and root.name in names
                and (root.parent == ARCHIVE.parent or root.parent.parent == ARCHIVE.parent))

    return (placed(source) and placed(dest) and dest.name == source.name and source != dest
            and source not in dest.parents and dest not in source.parents)


def _same_storage(source, dest):
    """True when two archive locations are the same folder underneath.

    Two mounts of one share have different device numbers, so a probe file is written
    at one and looked for at the other.
    """
    for one, other in ((source.parent, dest.parent), (source, dest)):
        if one.exists() and other.exists() and os.path.samefile(one, other):
            return True
    # Raises OSError if the probe can't be written: then it can't be told, and nothing moves.
    probe = dest.parent / f".birdfy_archive_probe_{os.getpid()}_{time.time_ns()}"
    probe.write_bytes(b"")
    try:
        return (source.parent / probe.name).exists()
    finally:
        probe.unlink(missing_ok=True)


def _move_size(source, extensions):
    """Files and bytes a move would take from source: the archive and its Collection."""
    if source.parent == ARCHIVE.parent and not source.parent.exists():
        return 0, 0
    _require_storage(source)
    if not source.is_dir():
        return 0, 0
    found = _sizes(source, _archive_files(source, extensions) + _collection_files(source, extensions))
    return len(found), sum(size for _, size in found)


def _move_list(source, dest, extensions):
    """The files to move, relative to source; raises SameStorage, ValueError or OSError."""
    if not _archive_roots_ok(source, dest):
        raise ValueError("Not two archive locations")
    _require_storage(source)
    _require_storage(dest)
    if _same_storage(source, dest):
        raise SameStorage("Both locations are the same storage")
    if not source.is_dir():
        return []
    files = _archive_files(source, extensions) + _collection_files(source, extensions)
    return [path.relative_to(source) for path in files]


def _move_places(source, dest, relative):
    """The file, where it goes, and where its twin would be (in or out of the Collection)."""
    collected = relative.parts[0] == COLLECTION
    plain = Path(*relative.parts[1:]) if collected else relative
    other = dest / plain if collected else dest / COLLECTION / plain
    return source / relative, dest / relative, other, collected


def _linked(dest, target):
    """A link anywhere between the archive folder and target."""
    folder = target
    while folder != dest and dest in folder.parents:
        if folder.is_symlink():
            return True
        folder = folder.parent
    return dest.is_symlink()


def _copy_synced(path, temporary):
    """Copy a file and make sure it's on disk; leaves nothing behind if it fails."""
    try:
        with open(path, "rb") as source, open(temporary, "wb") as target:
            shutil.copyfileobj(source, target, 1024 * 1024)
            target.flush()
            os.fsync(target.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _stage_move(source, dest, relative, reserve):
    """Copy one file to a temporary name at the new location, without the file lock.

    Returns (temporary or None, size, conflict). None when there's nothing to copy:
    the file is gone, or something is already at its place (decided in _finish_move).
    conflict is True when the file can't be moved at all (a link on the way, say), so
    _finish_move isn't needed.
    """
    _require_storage(source)
    _require_storage(dest)
    path, target, other, _ = _move_places(source, dest, relative)
    if not _plain_file(path) or _linked(source, path.parent):
        if path.exists() or path.is_symlink():
            return None, 0, True
        _require_storage(source)
        return None, 0, False  # gone
    length = path.stat().st_size
    if target.exists() or target.is_symlink() or other.exists() or other.is_symlink():
        return None, length, False
    if shutil.disk_usage(dest.parent).free < reserve + length:
        raise NoRoom("Not enough free space at the new location")
    if _linked(dest, target.parent):
        return None, length, True
    target.parent.mkdir(parents=True, exist_ok=True)
    if _linked(dest, target.parent):
        return None, length, True
    # The same temporary names as downloads, so leftovers are tidied the same way.
    video = source.name == VIDEO_ARCHIVE.name
    temporary = target.with_name(target.stem + ".part") if video else target.with_name(target.name + ".tmp")
    if temporary.is_symlink() or (temporary.exists() and not _plain_file(temporary)):
        return None, length, True
    _copy_synced(path, temporary)
    _require_storage(dest)
    if temporary.stat().st_size != length:
        temporary.unlink(missing_ok=True)
        raise OSError("A copied file came out the wrong size")
    return temporary, length, False


def _finish_move(source, dest, relative, temporary, length):
    """Under the file lock: put a copied file in place, then delete the original.

    Returns ("moved", bytes copied), ("conflict", 0), ("skipped", 0) when the file is
    gone, or ("retry", 0) when it should be tried again at the next scan. A twin already
    at the new location with the same size just lets the original go; a different
    one is left alone with the original (a conflict).
    """
    _require_storage(source)
    _require_storage(dest)
    path, target, other, collected = _move_places(source, dest, relative)

    def discard():
        if temporary is not None:
            temporary.unlink(missing_ok=True)

    def let_go():
        path.unlink()
        _tidy(path.parent, source / COLLECTION if collected else source)

    if not _plain_file(path) or _linked(source, path.parent):
        discard()
        return ("conflict", 0) if path.exists() or path.is_symlink() else ("skipped", 0)
    for twin in (target, other):
        if twin.exists() or twin.is_symlink():
            discard()
            if _linked(dest, twin) or not _plain_file(twin) or twin.stat().st_size != length:
                return "conflict", 0
            if twin is other and collected:
                # Saved to the Collection at the old place: keep it in the Collection here.
                if _linked(dest, target.parent):
                    return "conflict", 0
                target.parent.mkdir(parents=True, exist_ok=True)
                if _linked(dest, target.parent):
                    return "conflict", 0
                os.replace(other, target)
                _tidy(other.parent, dest)
            let_go()
            return "moved", 0
    if temporary is None:
        return "retry", 0  # its place was taken while copying, then freed: next time
    if _linked(dest, target.parent):
        discard()
        return "conflict", 0
    os.replace(temporary, target)
    _sync_folder(target.parent)
    let_go()
    return "moved", length


def _sync_folder(folder):
    """Make a rename in folder last; some network storage can't, which is fine."""
    try:
        handle = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(handle)
    except OSError:
        pass
    finally:
        os.close(handle)


def _combined_preview(roots, extensions, cutoff, limit):
    """What new limits would delete once the files of several locations are together."""
    sized = {}
    for root in roots:
        if root.parent == ARCHIVE.parent and not root.parent.exists():
            continue
        _require_storage(root)
        if not root.is_dir():
            continue
        for path, length in _sizes(root, _archive_files(root, extensions)):
            sized.setdefault(str(path.relative_to(root)), (path, length))
    expired, retained = [], []
    for relative in sorted(sized):
        path, length = sized[relative]
        (expired if cutoff and path.parent.parent.name < cutoff else retained).append(length)
    total = sum(retained)
    over = []
    for length in retained:
        if not limit or total <= limit:
            break
        over.append(length)
        total -= length
    return len(expired) + len(over), sum(expired) + sum(over)
