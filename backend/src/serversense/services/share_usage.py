"""Bounded, read-only measurement of what occupies shares, with hardlink awareness.

The scan reads directory entries and file metadata only; it never opens a file. It
stores share and top-level folder names, sizes and counts, never file names or
paths. With qBittorrent connected it also stores the names of finished downloads (see
``download_cleanup``).
"""

import hashlib
import json
import logging
import os
import posixpath
import re
import shutil
import stat
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from serversense.models import Setting
from serversense.services import download_cleanup
from serversense.services.media_libraries import list_directories
from serversense.services.storage import current_storage_reading
from serversense.services.timezones import format_local_datetime

logger = logging.getLogger(__name__)

SETTING_KEY = "share_usage"
SNAPSHOT_KEY = "share_usage_snapshot"
# Its own row: a running scan rewrites SETTING_KEY and must never restore an older choice.
FILE_ACCESS_KEY = "storage_file_access"
SCAN_INTERVALS = {"manual": None, "daily": timedelta(days=1), "weekly": timedelta(days=7)}
DEFAULT_INTERVAL = "weekly"
FILE_ACCESS = ("read_only", "allow_delete")
MAX_ENTRIES = 10_000_000
MAX_SCAN_SECONDS = 3600
MAX_SHARES = 200
# A scan walks the directories, reads the import history, then judges downloads and compares
# them with qBittorrent. The bar is split by how long each step took in the last scan. Without
# one, the history gets a large part, because the walk can be quick when folders are cached.
STEPS = ("walk", "history", "files")
FIRST_SPLIT = {"walk": 60.0, "history": 28.0, "files": 12.0}
MIN_STEP_SHARE = 0.03
# Before this much of a step is done, its own pace says little about its length.
PACE_FRACTION = 0.05
PACE_SECONDS = 3.0
MAX_EXCLUDED = 50
MAX_FOLDERS_PER_SHARE = 20
MAX_TRACKED_HARDLINKS = 500_000
MAX_TRACKED_LARGE_FILES = 400_000
MAX_LOCATIONS_PER_SIZE = 4
MAX_DUPLICATE_EXAMPLES = 15
MAX_DUPLICATE_PAIRS = 20
MAX_LINK_PAIRS = 20
MAX_LARGEST_FILES = 20
LARGE_FILE_BYTES = 100 * 1000 * 1000
NAME_LIMIT = 120
LOOSE_SHARE = "(files outside shares)"
LOOSE_FOLDER = "(files in share root)"
OTHER_FOLDERS = "Other folders"
_BLOCKED_EXACT = {"/"}
_BLOCKED_PREFIXES = ("/config", "/dev", "/proc", "/run", "/sys", "/var/run", "/etc", "/boot")
_BROWSE_STARTS = ("/mnt", "/media")
_ARRAY_DISK = re.compile(r"^disk\d+$")
# Unraid mount points that repeat disk contents or hold non-pool devices.
_UNRAID_NON_POOLS = {"user", "user0", "disks", "remotes", "rootshare", "addons"}
_DOWNLOAD_TERMS = ("download", "torrent", "usenet", "nzb", "seed", "incomplete")
CATEGORY_EXTENSIONS: dict[str, frozenset[str]] = {
    "video": frozenset(
        {".avi", ".m2ts", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".ts", ".webm", ".wmv"}
    ),
    "audio": frozenset({".aac", ".flac", ".m4a", ".m4b", ".mp3", ".ogg", ".opus", ".wav"}),
    "image": frozenset({".gif", ".heic", ".jpeg", ".jpg", ".png", ".raw", ".tif", ".webp"}),
    "archive": frozenset(
        {".7z", ".bz2", ".gz", ".rar", ".tar", ".tgz", ".xz", ".zip", ".zst", ".bak"}
    ),
    "disk_image": frozenset({".img", ".iso", ".qcow2", ".vdi", ".vhd", ".vhdx", ".vmdk"}),
}
_EXTENSION_CATEGORY = {
    extension: category
    for category, extensions in CATEGORY_EXTENSIONS.items()
    for extension in extensions
}
CATEGORIES = (*CATEGORY_EXTENSIONS, "other")

# Set to stop a running scan promptly, for example at shutdown.
stop_requested = threading.Event()


class ShareScanError(ValueError):
    """A scan failed. The message is a safe category, never a filesystem path."""

    def __init__(self, reason: str, *, share: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.share = share


class ScanProgress:
    """Live progress of the running scan, kept in memory only.

    The scan thread writes it and request threads read it. Every field is one plain
    assignment, so a reader sees a slightly old value at worst.
    """

    def __init__(self, expected_items: int = 0) -> None:
        self.started = time.monotonic()
        self.phase = "connecting"
        self.expected_items = expected_items
        self.expected_bytes = 0
        self.scan: _Scan | None = None
        # Seconds each step took last time, and when each one started this time.
        self.last_seconds: dict[str, float] = {}
        self.step_started: dict[str, float] = {}
        self.checks_downloads = False
        self.check: tuple[str, float, int, int] = ("history", 0.0, 0, 0)

    def plan(self, previous: dict[str, Any]) -> None:
        """Downloads are checked too, so the bar needs room for that."""
        self.checks_downloads = True
        timing = previous.get("step_seconds")
        if isinstance(timing, dict) and all(
            isinstance(timing.get(step), int | float) for step in STEPS
        ):
            self.last_seconds = {step: float(timing[step]) for step in STEPS}

    def start(self, step: str) -> None:
        self.step_started.setdefault(step, time.monotonic())

    def start_checking(self) -> None:
        self.start("history")
        self.phase = "checking"

    def checked(self, step: str, fraction: float, done: int, total: int) -> None:
        if step != "history":
            self.start("files")
        self.check = (step, min(1.0, max(0.0, fraction)), done, total)

    def step_seconds(self) -> dict[str, float]:
        """How long each step took, once all of them are done."""
        marks = [self.step_started.get(step) for step in STEPS] + [time.monotonic()]
        for index in range(len(STEPS) - 1, -1, -1):
            # A step that never started took no time.
            marks[index] = marks[index + 1] if marks[index] is None else marks[index]
        return {
            step: round(float(marks[index + 1] or 0) - float(marks[index] or 0), 2)
            for index, step in enumerate(STEPS)
        }

    def _percent(self, step: str, fraction: float) -> int:
        if not self.checks_downloads:
            return int(99 * fraction) if step == "walk" else 99
        split = self.last_seconds or FIRST_SPLIT
        whole = sum(split.values()) or 1.0
        shares = [max(MIN_STEP_SHARE, split[name] / whole) for name in STEPS]
        position = STEPS.index(step)
        reached = sum(shares[:position]) + shares[position] * fraction
        # The result still has to be saved, so the bar stops just short of the end.
        return int(99 * reached / sum(shares))

    def _seconds_left(self, step: str, fraction: float) -> int | None:
        """This step at its current pace, plus what the later steps took last time."""
        started = self.step_started.get(step)
        later = STEPS[STEPS.index(step) + 1 :] if self.checks_downloads else ()
        if started is None or (later and not self.last_seconds):
            return None
        spent = time.monotonic() - started
        if fraction >= PACE_FRACTION and spent >= PACE_SECONDS:
            left = spent * (1 - fraction) / fraction
        elif step in self.last_seconds:
            left = max(0.0, self.last_seconds[step] - spent)
        else:
            return None
        return round(left + sum(self.last_seconds[name] for name in later))

    def measure(self, scan: "_Scan", volumes: list[str]) -> None:
        if not self.expected_items:
            # A first scan has no earlier count to compare with, so use the space in use.
            self.expected_bytes = _used_bytes(volumes)
        self.scan = scan
        self.start("walk")
        self.phase = "measuring"

    def public(self) -> dict[str, Any]:
        scan, phase = self.scan, self.phase
        items = scan.entries if scan else 0
        measured = scan.measured_bytes if scan else 0
        step, fraction, done, total = self.check
        position: tuple[str, float] | None = None
        if phase == "checking":
            position = ("history" if step == "history" else "files", fraction)
        elif phase == "measuring" and self.expected_items:
            # The total is an estimate, so the walk cannot pass its own part of the bar.
            position = ("walk", min(1.0, items / self.expected_items))
        elif phase == "measuring" and 0 < measured <= self.expected_bytes:
            position = ("walk", measured / self.expected_bytes)
        elif phase == "measuring" and self.expected_bytes and not measured:
            position = ("walk", 0.0)
        # Otherwise the space in use was understated (a ZFS root does not count its datasets).
        percent = self._percent(*position) if position else None
        return {
            "phase": phase,
            "percent": percent,
            "current_share": scan.current_share if scan and phase == "measuring" else None,
            "check_step": step if phase == "checking" else None,
            "check_done": done,
            "check_total": total or None,
            "items_checked": items,
            "expected_items": self.expected_items or None,
            "measured_bytes": measured,
            "expected_bytes": self.expected_bytes or None,
            "seconds_left": self._seconds_left(*position) if position else None,
            "elapsed_seconds": int(time.monotonic() - self.started),
        }


# Held by a scan or by a removal of downloads, so a scan never measures files being removed.
storage_work = threading.Lock()
# Only one scan runs at a time, in this process.
_progress: ScanProgress | None = None


def _used_bytes(paths: list[str]) -> int:
    total = 0
    for path in paths:
        try:
            total += shutil.disk_usage(path).used
        except OSError:
            continue
    return total


def _scan_progress(status: str) -> dict[str, Any] | None:
    current = _progress
    return current.public() if current and status == "scanning" else None


def validate_scan_path(value: str) -> str:
    path = value.strip()
    if not path or "\x00" in path or len(path) > 240 or not path.startswith("/"):
        raise ValueError("Storage path must be an absolute container path")
    if ".." in path.split("/"):
        raise ValueError("Storage path cannot contain parent-directory segments")
    normalized = posixpath.normpath(re.sub(r"/+", "/", path))
    if normalized in _BLOCKED_EXACT or any(
        normalized == prefix or normalized.startswith(prefix + "/") for prefix in _BLOCKED_PREFIXES
    ):
        raise ValueError("Storage path is not an allowed storage directory")
    return normalized


def _clean_name(value: object) -> str:
    # A name that is not valid UTF-8 must still be storable and sendable as JSON.
    text = str(value).encode("utf-8", "replace").decode("utf-8")
    return " ".join(text.split())[:NAME_LIMIT]


def normalize_settings(payload: dict[str, Any]) -> dict[str, Any]:
    enabled = bool(payload.get("enabled"))
    raw_path = str(payload.get("path") or "").strip()
    path = validate_scan_path(raw_path) if raw_path else ""
    if enabled and not path:
        raise ValueError("Choose the storage path to scan")
    interval = str(payload.get("interval") or DEFAULT_INTERVAL)
    if interval not in SCAN_INTERVALS:
        raise ValueError("Scan schedule must be manual, daily or weekly")
    raw_excluded = payload.get("excluded_shares") or []
    if not isinstance(raw_excluded, list) or len(raw_excluded) > MAX_EXCLUDED:
        raise ValueError(f"At most {MAX_EXCLUDED} shares can be excluded")
    excluded: list[str] = []
    for item in raw_excluded:
        name = _clean_name(item)
        if not name or "/" in name or name in {".", ".."}:
            raise ValueError("Excluded shares must be share names, not paths")
        if name.casefold() not in {existing.casefold() for existing in excluded}:
            excluded.append(name)
    return {"enabled": enabled, "path": path, "interval": interval, "excluded_shares": excluded}


def settings_fingerprint(settings: dict[str, Any]) -> str:
    payload = {
        "path": settings.get("path", ""),
        "excluded": sorted(str(item).casefold() for item in settings.get("excluded_shares", [])),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _category(name: str) -> str:
    return _EXTENSION_CATEGORY.get(os.path.splitext(name)[1].lower(), "other")


def _allocated(info: os.stat_result) -> int:
    """Bytes the file occupies on disk; sparse files count only what is allocated."""
    blocks = getattr(info, "st_blocks", None)
    return int(blocks) * 512 if isinstance(blocks, int) else int(info.st_size)


class _Scan:
    def __init__(
        self, excluded: set[str], watch: download_cleanup.DownloadWatch | None = None
    ) -> None:
        self.watch = watch
        self.started = time.monotonic()
        self.excluded = excluded
        self.entries = 0
        self.measured_bytes = 0
        self.shares: dict[str, dict[str, Any]] = {}
        self.volumes: list[dict[str, Any]] = []
        # Identity of each multiply-linked file -> [charged share, charged folder, names left].
        # An entry is dropped once every name has been seen, so this holds open links only.
        self.links: dict[tuple[int, int, int, int], list[Any]] = {}
        self.linked_files = 0
        self.links_truncated = False
        # Directories entered on another filesystem (a dataset or subvolume), visited once.
        self.entered: set[tuple[int, int]] = set()
        self.linked_shares: list[str] = []
        self.link_pairs: dict[tuple[str, str], list[int]] = {}
        self.extra_link_bytes = 0
        # Exact size -> where distinct large files of that size were seen.
        self.large: dict[int, list[tuple[str, str]]] = {}
        self.large_count = 0
        self.large_truncated = False
        self.largest: list[tuple[int, str, str, str]] = []
        self.unreadable_directories = 0
        self.current_share: str | None = None

    def check(self) -> None:
        if stop_requested.is_set():
            raise ShareScanError("interrupted")
        if time.monotonic() - self.started > MAX_SCAN_SECONDS:
            raise ShareScanError("scan_runtime_limit", share=self.current_share)

    def enter(self, info: os.stat_result, parent_device: int) -> bool:
        """Whether to descend into a directory.

        A ZFS dataset or btrfs subvolume inside a share is another filesystem that still
        belongs to it, so it is entered, but only once however it is reached.
        """
        if info.st_dev == parent_device:
            return True
        identity = (int(info.st_dev), int(info.st_ino))
        if identity in self.entered:
            return False
        self.entered.add(identity)
        return True

    def share(self, name: str) -> dict[str, Any]:
        record = self.shares.get(name)
        if record is None:
            if len(self.shares) >= MAX_SHARES:
                raise ShareScanError("scan_share_limit")
            record = self.shares[name] = {
                "name": name,
                "bytes": 0,
                "file_count": 0,
                "array_bytes": 0,
                "pool_bytes": 0,
                "single_link_bytes": 0,
                "hardlinked_bytes": 0,
                "counted_elsewhere_bytes": 0,
                "categories": {key: 0 for key in CATEGORIES},
                "folders": {},
            }
        return record

    def add_file(self, share: dict[str, Any], folder: str, scope: str, name: str, info: Any) -> int:
        size = _allocated(info)
        links = int(info.st_nlink)
        if links > 1:
            identity = (
                int(info.st_dev),
                int(info.st_ino),
                int(info.st_size),
                int(info.st_mtime_ns),
            )
            owner = self.links.get(identity)
            if owner is not None:
                # Another name for a file already counted: it uses no extra space.
                share["counted_elsewhere_bytes"] += size
                share["folders"].setdefault(folder, [0, 0, 0, 0])[3] += size
                self.extra_link_bytes += size
                here = share["name"] if owner[0] != share["name"] else f"{share['name']}/{folder}"
                there = owner[0] if owner[0] != share["name"] else f"{owner[0]}/{owner[1]}"
                if here != there:
                    first, second = sorted((here, there))
                    pair = self.link_pairs.setdefault((first, second), [0, 0])
                    pair[0] += 1
                    pair[1] += size
                owner[2] -= 1
                if owner[2] <= 0:
                    del self.links[identity]
                return 0
            if len(self.links) < MAX_TRACKED_HARDLINKS:
                self.links[identity] = [share["name"], folder, links - 1]
                self.linked_files += 1
            else:
                self.links_truncated = True
            share["hardlinked_bytes"] += size
        else:
            share["single_link_bytes"] += size
        share["bytes"] += size
        self.measured_bytes += size
        share["file_count"] += 1
        if scope == "array":
            share["array_bytes"] += size
        elif scope == "pool":
            share["pool_bytes"] += size
        category = _category(name)
        share["categories"][category] += size
        current = share["folders"].setdefault(folder, [0, 0, 0, 0])
        current[0] += size
        current[1] += 1
        if links <= 1:
            current[2] += size
        apparent = int(info.st_size)
        if apparent >= LARGE_FILE_BYTES:
            self._track_large(apparent, size, share["name"], folder, category)
        return size

    def _track_large(
        self, apparent: int, size: int, share: str, folder: str, category: str
    ) -> None:
        locations = self.large.get(apparent)
        if locations is None:
            if self.large_count >= MAX_TRACKED_LARGE_FILES:
                self.large_truncated = True
            else:
                self.large[apparent] = [(share, folder)]
                self.large_count += 1
        elif len(locations) < MAX_LOCATIONS_PER_SIZE:
            locations.append((share, folder))
        entry = (size, share, folder, category)
        if len(self.largest) < MAX_LARGEST_FILES:
            self.largest.append(entry)
            self.largest.sort()
        elif entry > self.largest[0]:
            self.largest[0] = entry
            self.largest.sort()


def _walk(
    scan: _Scan,
    top: str,
    device: int,
    share: dict[str, Any],
    folder: str,
    scope: str,
    relative: str,
    item: str | None,
) -> int:
    """Count every regular file below ``top`` without following links."""
    total = 0
    watch = scan.watch
    pending = [(top, device, relative, item)]
    while pending:
        scan.check()
        directory, device, relative, item = pending.pop()
        try:
            names = os.listdir(directory)
        except OSError:
            scan.unreadable_directories += 1
            if watch:
                watch.unreadable(item)
            continue
        for name in names:
            scan.entries += 1
            if scan.entries > MAX_ENTRIES:
                raise ShareScanError("scan_entry_limit", share=scan.current_share)
            if scan.entries % 4096 == 0:
                scan.check()
            path = os.path.join(directory, name)
            try:
                info = os.lstat(path)
            except OSError:
                if watch:
                    watch.unreadable(watch.child_item(relative, name, item))
                continue
            mode = info.st_mode
            if stat.S_ISDIR(mode):
                if scan.enter(info, device):
                    owner = watch.child_item(relative, name, item) if watch else None
                    pending.append((path, info.st_dev, f"{relative}/{name}", owner))
            elif stat.S_ISREG(mode):
                total += scan.add_file(share, folder, scope, name, info)
                if watch:
                    owner = watch.child_item(relative, name, item)
                    watch.observe(relative, name, owner, info, _allocated(info))
            elif watch and stat.S_ISLNK(mode):
                watch.observe_link(path)
    return total


def _directories(
    path: str,
    links: list[str] | None = None,
    watch: download_cleanup.DownloadWatch | None = None,
) -> tuple[list[tuple[str, os.stat_result]], list[tuple[str, Any]]]:
    directories: list[tuple[str, os.stat_result]] = []
    files: list[tuple[str, Any]] = []
    for name in sorted(os.listdir(path), key=str.casefold):
        try:
            info = os.lstat(os.path.join(path, name))
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode):
            directories.append((name, info))
        elif stat.S_ISREG(info.st_mode):
            files.append((name, info))
        elif stat.S_ISLNK(info.st_mode):
            if links is not None and len(links) < MAX_EXCLUDED:
                links.append(_clean_name(name))
            if watch:
                watch.observe_link(os.path.join(path, name))
    return directories, files


def _is_download_share(name: str) -> bool:
    lowered = name.casefold()
    return any(term in lowered for term in _DOWNLOAD_TERMS)


def _scan_volume(scan: _Scan, path: str, name: str, scope: str) -> None:
    try:
        device = os.lstat(path).st_dev
        shares, loose = _directories(path, scan.linked_shares, scan.watch)
    except OSError as exc:
        raise ShareScanError("storage_unreadable") from exc
    volume: dict[str, Any] = {"name": name, "scope": scope, "bytes": 0, "file_count": 0}
    scan.volumes.append(volume)
    before = sum(int(item["file_count"]) for item in scan.shares.values())
    for file_name, info in loose:
        scan.entries += 1
        volume["bytes"] += scan.add_file(
            scan.share(LOOSE_SHARE), LOOSE_FOLDER, scope, file_name, info
        )
    # Download shares go last, so a file hardlinked into a library is charged to the library.
    shares.sort(key=lambda item: (_is_download_share(item[0]), item[0].casefold()))
    for share_name, share_info in shares:
        display = _clean_name(share_name)
        if not display or display.casefold() in scan.excluded:
            continue
        if not scan.enter(share_info, device):
            continue
        share_device = share_info.st_dev
        scan.check()
        scan.current_share = display
        share = scan.share(display)
        share_path = os.path.join(path, share_name)
        try:
            folders, files = _directories(share_path, watch=scan.watch)
        except OSError:
            scan.unreadable_directories += 1
            continue
        for file_name, info in files:
            scan.entries += 1
            volume["bytes"] += scan.add_file(share, LOOSE_FOLDER, scope, file_name, info)
            if scan.watch:
                owner = scan.watch.child_item(share_name, file_name, None)
                scan.watch.observe(share_name, file_name, owner, info, _allocated(info))
        # The same order inside a share: a library folder is charged before a download folder.
        folders.sort(key=lambda item: (_is_download_share(item[0]), item[0].casefold()))
        for folder_name, folder_info in folders:
            if not scan.enter(folder_info, share_device):
                continue
            volume["bytes"] += _walk(
                scan,
                os.path.join(share_path, folder_name),
                folder_info.st_dev,
                share,
                _clean_name(folder_name) or LOOSE_FOLDER,
                scope,
                f"{share_name}/{folder_name}",
                scan.watch.child_item(share_name, folder_name, None) if scan.watch else None,
            )
    volume["file_count"] = sum(int(item["file_count"]) for item in scan.shares.values()) - before
    # A hardlink cannot leave its volume, so open links need not be remembered further.
    if scope != "combined":
        scan.links.clear()


def _finalize_share(record: dict[str, Any]) -> dict[str, Any]:
    folders = [
        {
            "name": name,
            "bytes": values[0],
            "file_count": values[1],
            "single_link_bytes": values[2],
            "counted_elsewhere_bytes": values[3],
        }
        for name, values in record["folders"].items()
    ]
    folders.sort(key=lambda item: (-int(item["bytes"]), str(item["name"]).casefold()))
    kept = folders[:MAX_FOLDERS_PER_SHARE]
    remainder = folders[MAX_FOLDERS_PER_SHARE:]
    if remainder:
        kept.append(
            {
                "name": OTHER_FOLDERS,
                "bytes": sum(int(item["bytes"]) for item in remainder),
                "file_count": sum(int(item["file_count"]) for item in remainder),
                "single_link_bytes": sum(int(item["single_link_bytes"]) for item in remainder),
                "counted_elsewhere_bytes": sum(
                    int(item["counted_elsewhere_bytes"]) for item in remainder
                ),
            }
        )
    return {
        **{key: value for key, value in record.items() if key not in {"folders", "categories"}},
        "folder_count": len(folders),
        "categories": [
            {"category": key, "bytes": value}
            for key, value in record["categories"].items()
            if value
        ],
        "folders": kept,
    }


def _duplicates(scan: _Scan) -> dict[str, Any]:
    pairs: dict[tuple[str, str], list[int]] = {}
    examples: list[dict[str, Any]] = []
    files = 0
    extra = 0
    for size, locations in scan.large.items():
        if len(locations) < 2:
            continue
        files += len(locations)
        extra += size * (len(locations) - 1)
        first, second = sorted((locations[0][0], locations[1][0]))
        pair = pairs.setdefault((first, second), [0, 0])
        pair[0] += 1
        pair[1] += size * (len(locations) - 1)
        examples.append(
            {
                "file_bytes": size,
                "locations": [f"{share}/{folder}" for share, folder in locations],
            }
        )
    examples.sort(key=lambda item: -int(item["file_bytes"]))
    ranked = sorted(pairs.items(), key=lambda item: -item[1][1])
    return {
        "file_count": files,
        "extra_bytes": extra,
        "share_pairs": [
            {"shares": list(pair), "size_matches": values[0], "extra_bytes": values[1]}
            for pair, values in ranked[:MAX_DUPLICATE_PAIRS]
        ],
        "examples": examples[:MAX_DUPLICATE_EXAMPLES],
        "truncated": scan.large_truncated,
    }


def scan_storage(
    path: Path | str,
    excluded_shares: list[str] | None = None,
    watch: download_cleanup.DownloadWatch | None = None,
    progress: ScanProgress | None = None,
) -> dict[str, Any]:
    """Measure share usage below ``path``. Raises ShareScanError with a safe reason."""
    root = os.fspath(path)
    try:
        root_info = os.lstat(root)
        if not stat.S_ISDIR(root_info.st_mode):
            raise ShareScanError("storage_unavailable")
        children, _ = _directories(root)
    except OSError as exc:
        raise ShareScanError("storage_unavailable") from exc
    scan = _Scan({name.casefold() for name in excluded_shares or []}, watch)
    disks = [(name, info) for name, info in children if _ARRAY_DISK.match(name)]
    names = {name for name, _info in children}
    # A pool-only Unraid server has no diskN, but still has the repeating user views.
    if disks or {"user", "user0"} <= names:
        # An Unraid /mnt layout: measure each array disk and pool once, directly.
        layout = "unraid_disks"
        disks.sort(key=lambda item: int(item[0][4:]))
        volumes = [(os.path.join(root, name), name, "array") for name, _info in disks]
        for name, info in children:
            if _ARRAY_DISK.match(name) or name in _UNRAID_NON_POOLS or name.startswith("."):
                continue
            # A pool is its own mounted filesystem; a plain folder under the root is not.
            if info.st_dev == root_info.st_dev:
                continue
            volumes.append((os.path.join(root, name), _clean_name(name), "pool"))
    else:
        layout = "user_shares"
        volumes = [(root, "shares", "combined")]
    if watch:
        watch.locate([volume[0] for volume in volumes], scan.excluded, scan.check)
    if progress:
        progress.measure(scan, [volume[0] for volume in volumes])
    for volume_path, name, scope in volumes:
        _scan_volume(scan, volume_path, name, scope)
    scan.check()
    shares = [_finalize_share(record) for record in scan.shares.values()]
    shares.sort(key=lambda item: (-int(item["bytes"]), str(item["name"]).casefold()))
    link_pairs = sorted(scan.link_pairs.items(), key=lambda item: -item[1][1])
    return {
        "layout": layout,
        "duration_seconds": round(time.monotonic() - scan.started, 1),
        "entries": scan.entries,
        "total_bytes": sum(int(item["bytes"]) for item in shares),
        "file_count": sum(int(item["file_count"]) for item in shares),
        "array_bytes": sum(int(item["array_bytes"]) for item in shares),
        "pool_bytes": sum(int(item["pool_bytes"]) for item in shares),
        "unreadable_directories": scan.unreadable_directories,
        "volumes": scan.volumes,
        "shares": shares,
        "hardlinks": {
            "linked_file_count": scan.linked_files,
            "extra_link_bytes": scan.extra_link_bytes,
            "share_pairs": [
                {"shares": list(pair), "file_count": values[0], "shared_bytes": values[1]}
                for pair, values in link_pairs[:MAX_LINK_PAIRS]
            ],
            # When true, some linked files beyond the tracking limit were counted per name.
            "truncated": scan.links_truncated,
        },
        "linked_shares_not_measured": scan.linked_shares,
        "possible_duplicates": _duplicates(scan),
        "largest_files": [
            {"location": f"{share}/{folder}", "category": category, "bytes": size}
            for size, share, folder, category in sorted(scan.largest, reverse=True)
        ],
    }


def _stored(db: Session) -> tuple[Setting | None, dict[str, Any]]:
    row = db.get(Setting, SETTING_KEY)
    return row, dict(row.value) if row else {}


def _snapshot(db: Session, value: dict[str, Any]) -> dict[str, Any] | None:
    row = db.get(Setting, SNAPSHOT_KEY)
    if row is None or row.value.get("fingerprint") != settings_fingerprint(value):
        return None
    data = row.value.get("data")
    return data if isinstance(data, dict) else None


def _write(db: Session, key: str, value: dict[str, Any]) -> None:
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value, secret=False))


def file_access(db: Session) -> str:
    row = db.get(Setting, FILE_ACCESS_KEY)
    # Anything unexpected means read-only.
    return FILE_ACCESS[1] if row and row.value.get("mode") == FILE_ACCESS[1] else FILE_ACCESS[0]


def deleting_allowed(db: Session) -> bool:
    _, value = _stored(db)
    return bool(value.get("enabled")) and file_access(db) == FILE_ACCESS[1]


def can_delete_files() -> bool:
    """Whether the container may write to the user shares at all."""
    return os.access("/mnt/user", os.W_OK)


def _mounted_read_only(path: str) -> bool:
    statvfs = getattr(os, "statvfs", None)  # Missing on Windows, used for development.
    try:
        return bool(statvfs and statvfs(path).f_flag & getattr(os, "ST_RDONLY", 1))
    except OSError:
        return False


def read_only_help() -> str:
    """Which container path mapping to change so the user shares become writable."""
    if _mounted_read_only("/mnt"):
        return "Edit the ServerSense container and set the /mnt path mapping to Read/Write."
    if os.path.ismount("/mnt"):
        # A second mapping lies on top of the first, so it decides about the shares.
        return (
            "The container has a separate read-only /mnt/user mapping on top of /mnt. "
            "Edit the container and remove it; /mnt already includes the user shares."
        )
    return "Edit the ServerSense container and set the /mnt/user path mapping to Read/Write."


def browse_directories(path: str | None) -> dict[str, Any]:
    """List folders an administrator can choose as the storage path."""
    requested = (path or "").strip()
    if not requested:
        starts = [
            {"name": start, "path": start}
            for start in _BROWSE_STARTS
            if os.path.isdir(start) and not os.path.islink(start)
        ]
        return {
            "path": None,
            "parent": None,
            "selectable": False,
            "directories": starts,
            "truncated": False,
        }
    normalized = validate_scan_path(requested)

    def allowed(candidate: str) -> bool:
        try:
            validate_scan_path(candidate)
        except ValueError:
            return False
        return True

    directories, truncated = list_directories(normalized, allowed)
    parent = posixpath.dirname(normalized)
    return {
        "path": normalized,
        "parent": parent if allowed(parent) else None,
        "selectable": True,
        "directories": directories,
        "truncated": truncated,
    }


def public_settings(db: Session) -> dict[str, Any]:
    _, value = _stored(db)
    enabled = bool(value.get("enabled"))
    access = file_access(db)
    # None when it does not matter yet, so the page only warns when it does.
    writable = can_delete_files() if access != FILE_ACCESS[0] else None
    data = _snapshot(db, value) if enabled else None
    status = str(value.get("scan_status") or "pending") if enabled else "not_configured"
    return {
        "enabled": enabled,
        "path": str(value.get("path") or ""),
        "interval": str(value.get("interval") or DEFAULT_INTERVAL),
        "excluded_shares": list(value.get("excluded_shares") or []),
        "file_access": access,
        "storage_writable": writable,
        "storage_help": read_only_help() if writable is False else None,
        "scan_status": status,
        "scan_requested": bool(value.get("scan_requested")),
        "scan_progress": _scan_progress(status),
        "scan_failure": value.get("scan_failure") if status == "failed" else None,
        "scan_failure_share": value.get("scan_failure_share") if status == "failed" else None,
        "scan_captured_at": value.get("scan_captured_at") if data else None,
        "scan_duration_seconds": data.get("duration_seconds") if data else None,
        "layout": data.get("layout") if data else None,
        "share_count": len(data.get("shares", [])) if data else None,
        "file_count": data.get("file_count") if data else None,
        "total_bytes": data.get("total_bytes") if data else None,
    }


def save_settings(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    normalized = normalize_settings(payload)
    _, value = _stored(db)
    # Left out means unchanged.
    if (access := payload.get("file_access")) is not None:
        if access not in FILE_ACCESS:
            raise ValueError("File access must be read-only or allow deleting")
        _write(db, FILE_ACCESS_KEY, {"mode": access})
    changed = settings_fingerprint(normalized) != settings_fingerprint(value) or bool(
        normalized["enabled"]
    ) != bool(value.get("enabled"))
    value |= normalized
    if changed:
        for key in ("scan_attempted_at", "scan_captured_at", "scan_failure", "scan_failure_share"):
            value.pop(key, None)
        value["scan_status"] = "pending" if normalized["enabled"] else "not_configured"
        value["scan_requested"] = bool(normalized["enabled"])
        snapshot = db.get(Setting, SNAPSHOT_KEY)
        if snapshot is not None:
            db.delete(snapshot)
    _write(db, SETTING_KEY, value)
    db.commit()
    return public_settings(db)


def request_scan(db: Session) -> dict[str, Any]:
    row, value = _stored(db)
    if not value.get("enabled"):
        raise ValueError("Turn on the storage usage scan first")
    value["scan_requested"] = True
    _write(db, SETTING_KEY, value)
    db.commit()
    return public_settings(db)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def scan_due(value: dict[str, Any], now: datetime) -> bool:
    if not value.get("enabled") or not value.get("path"):
        return False
    if value.get("scan_requested"):
        return True
    attempted = _parse_time(value.get("scan_attempted_at"))
    if attempted is None:
        return True
    interval = SCAN_INTERVALS.get(str(value.get("interval") or DEFAULT_INTERVAL))
    return interval is not None and now - attempted >= interval


def recover_interrupted_scan(db: Session) -> None:
    """A scan cut off by a restart runs again instead of staying marked as running."""
    _, value = _stored(db)
    if value.get("scan_status") == "scanning":
        value["scan_status"] = "pending"
        value["scan_requested"] = True
        _write(db, SETTING_KEY, value)
        db.commit()


def _prepare_downloads(db: Session) -> tuple[download_cleanup.Context | None, str]:
    """Optional download evidence. Its failure must never fail the storage scan."""
    try:
        return download_cleanup.prepare(db)
    except Exception as exc:
        db.rollback()
        logger.warning("Download cleanup preparation failed: %s", type(exc).__name__)
        return None, "failed"


def _finish_downloads(
    context: download_cleanup.Context | None, status: str, report: download_cleanup.Report
) -> dict[str, Any]:
    if context is None:
        return {"status": status}
    try:
        return download_cleanup.finish(context, report=report)
    except Exception as exc:
        logger.warning("Download cleanup analysis failed: %s", type(exc).__name__)
        return {"status": "failed"}


def download_results(
    db: Session, safe_limit: int, review_limit: int, name: str = ""
) -> dict[str, Any]:
    """What can be removed from the download folders, as of the last completed scan."""
    _, value = _stored(db)
    settings = public_settings(db)
    if not settings["enabled"]:
        return {
            "status": "scan_off",
            "guidance": "Turn on the storage usage scan under Settings, Integrations first.",
        }
    captured = _parse_time(settings["scan_captured_at"])
    return {
        "captured_at": captured.isoformat() if captured else None,
        "captured_at_local_display": format_local_datetime(db, captured) if captured else None,
        "scan_running_or_queued": settings["scan_status"] == "scanning"
        or settings["scan_requested"],
        "delete_allowed": settings["file_access"] == FILE_ACCESS[1],
    } | download_cleanup.public_view(_snapshot(db, value), safe_limit, review_limit, name)


def download_cleanup_tool(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    limit = min(max(int(args.get("limit", 15)), 1), 50)
    return download_results(db, limit, limit, str(args.get("name") or ""))


def scan_evidence(db: Session) -> tuple[dict[str, Any], datetime | None, str, datetime]:
    """The last scan's data, when it finished, its path, and when it started."""
    _, value = _stored(db)
    data = _snapshot(db, value) if value.get("enabled") else None
    if data is None:
        raise ValueError("Run a storage usage scan first")
    captured = _parse_time(value.get("scan_captured_at"))
    started = _parse_time(value.get("scan_attempted_at"))
    if started is None or (captured and started > captured):
        # A newer scan failed, so when this one read a file is no longer known.
        took = timedelta(seconds=float(data.get("duration_seconds") or 0) + MAX_SCAN_SECONDS)
        started = (captured or datetime.now(UTC)) - took
    return data, captured, str(value.get("path")), started


def download_commands(db: Session, ids: list[str]) -> dict[str, Any]:
    data, captured, path, _ = scan_evidence(db)
    return download_cleanup.build_commands(db, data, captured, path, ids)


def forget_downloads(db: Session, ids: set[str]) -> None:
    """Drop removed downloads from the last scan's list, so nobody has to scan again."""
    row = db.get(Setting, SNAPSHOT_KEY)
    data = row.value.get("data") if row else None
    downloads = data.get("downloads") if isinstance(data, dict) else None
    if row is None or not ids or not isinstance(downloads, dict) or not downloads.get("items"):
        return
    updated = dict(downloads)
    kept = []
    for item in downloads["items"]:
        if item["id"] not in ids:
            kept.append(item)
            continue
        groups = ["safe" if item["safe"] else "leftover"]
        if not item["in_qbittorrent"]:
            groups.append("not_in_qbittorrent")
        for group in groups:
            total = updated.get(group) or {"count": 0, "bytes": 0}
            updated[group] = {
                "count": max(0, int(total["count"]) - 1),
                "bytes": max(0, int(total["bytes"]) - int(item["reclaimable_bytes"])),
            }
    updated["items"] = kept
    row.value = dict(row.value) | {"data": dict(data or {}) | {"downloads": updated}}


def collect_share_usage(db: Session, now: datetime | None = None) -> bool:
    """Run one scan when it is due. Returns True when a scan was attempted."""
    global _progress
    now = now or datetime.now(UTC)
    _, value = _stored(db)
    if not scan_due(value, now):
        return False
    if not storage_work.acquire(blocking=False):
        # Downloads are being removed. The scan stays due and runs afterwards.
        return False
    try:
        previous = _snapshot(db, value) or {}
        progress = _progress = ScanProgress(int(previous.get("entries") or 0))
        return _run_scan(db, value, settings_fingerprint(value), now, progress)
    finally:
        _progress = None
        storage_work.release()


def _run_scan(
    db: Session,
    value: dict[str, Any],
    fingerprint: str,
    now: datetime,
    progress: ScanProgress,
) -> bool:
    value["scan_status"] = "scanning"
    value["scan_requested"] = False
    value["scan_attempted_at"] = now.isoformat()
    _write(db, SETTING_KEY, value)
    # The directory walk must not hold a SQLite transaction.
    db.commit()
    failure: ShareScanError | None = None
    data: dict[str, Any] = {}
    context, downloads_status = _prepare_downloads(db)
    if context:
        progress.plan(_snapshot(db, value) or {})
    # Reading the snapshot opened a transaction, and none may stay open during the scan.
    db.commit()
    try:
        data = scan_storage(
            validate_scan_path(str(value["path"])),
            value["excluded_shares"],
            context.watch if context else None,
            progress,
        )
        progress.start_checking()
        data["downloads"] = _finish_downloads(context, downloads_status, progress.checked)
        if context:
            data["step_seconds"] = progress.step_seconds()
    except ShareScanError as exc:
        failure = exc
    except (OSError, ValueError, KeyError):
        failure = ShareScanError("storage_unreadable")
    except Exception as exc:
        # Never leave the status at "scanning"; log only the type, never a path.
        logger.warning("Share usage scan stopped: %s", type(exc).__name__)
        failure = ShareScanError("scan_error")
    # Settings may have changed while the scan ran.
    db.expire_all()
    _, current = _stored(db)
    if settings_fingerprint(current) != fingerprint or not current.get("enabled"):
        # Settings changed during the scan: its result describes something else.
        db.rollback()
        return True
    if failure is not None:
        logger.warning("Share usage scan failed: %s", failure.reason)
        if failure.reason == "interrupted":
            current["scan_status"] = "pending"
            current["scan_requested"] = True
        else:
            # A failed scan keeps the previous snapshot.
            current["scan_status"] = "failed"
            current["scan_failure"] = failure.reason
            current["scan_failure_share"] = failure.share
    else:
        finished = datetime.now(UTC)
        current["scan_status"] = "ready"
        current["scan_captured_at"] = finished.isoformat()
        current.pop("scan_failure", None)
        current.pop("scan_failure_share", None)
        _write(
            db,
            SNAPSHOT_KEY,
            {"fingerprint": fingerprint, "captured_at": finished.isoformat(), "data": data},
        )
    _write(db, SETTING_KEY, current)
    db.commit()
    return True


FAILURE_GUIDANCE = {
    "storage_unavailable": "The storage path is not mounted in the container.",
    "storage_unreadable": "The storage path could not be read.",
    "scan_runtime_limit": "The scan passed its one-hour limit. Exclude a share with very many files.",
    "scan_entry_limit": "The scan passed its file limit. Exclude a share with very many files.",
    "scan_share_limit": "The storage path has more top-level folders than a scan supports.",
    "scan_error": "The scan stopped unexpectedly. Try Scan now again.",
}
EVIDENCE_NOTE = (
    "Sizes are space allocated on disk, from a scheduled read-only scan, and each hardlinked "
    "file is counted once, in its library share rather than a download share where possible. "
    "counted_elsewhere_bytes is space a share "
    "appears to use but shares with another counted name. single_link_bytes is space held by "
    "files with no hardlink: in a download share this is data that is not shared with a media "
    "library. possible_duplicates lists separate large files of exactly equal size; contents "
    "were not compared, so treat them as candidates. array_unaccounted_bytes is used array "
    "space the scan did not see: filesystem overhead, excluded shares, unreadable folders or "
    "changes since the scan. linked_shares_not_measured are shares that are links to another "
    "location and were skipped."
)
LAYOUT_NOTES = {
    "unraid_disks": (
        "Array disks and pools were each measured directly, so array_bytes compares with "
        "measured array usage."
    ),
    "user_shares": (
        "User shares combine array and pool content, so these totals cannot be split by array "
        "or pool and are not compared with array usage."
    ),
}


def _limited_folders(folders: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    """Keep the largest folders and fold the rest into one labeled remainder."""
    if len(folders) <= limit:
        return {"folders": folders, "folders_truncated": False}
    rest = folders[limit:]
    remainder = {
        "name": OTHER_FOLDERS,
        "bytes": sum(int(item.get("bytes") or 0) for item in rest),
        "file_count": sum(int(item.get("file_count") or 0) for item in rest),
        "single_link_bytes": sum(int(item.get("single_link_bytes") or 0) for item in rest),
        "counted_elsewhere_bytes": sum(
            int(item.get("counted_elsewhere_bytes") or 0) for item in rest
        ),
    }
    return {"folders": [*folders[:limit], remainder], "folders_truncated": True}


def share_usage(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    """Normalized share usage evidence for the UI and SENSE."""
    _, value = _stored(db)
    settings = public_settings(db)
    status = settings["scan_status"]
    result: dict[str, Any] = {"status": status, "scan_running_or_queued": False}
    if not settings["enabled"]:
        result["guidance"] = (
            "The storage usage scan is off, so share and folder sizes are not measured. An "
            "administrator can mount the storage root read-only and enable it under Settings, "
            "Integrations, Storage usage scan."
        )
        return result
    result["scan_running_or_queued"] = status == "scanning" or settings["scan_requested"]
    if settings["scan_progress"]:
        result["scan_progress"] = settings["scan_progress"]
    if status == "failed":
        result["failure"] = FAILURE_GUIDANCE.get(
            str(settings["scan_failure"]), "The last scan did not finish."
        )
        if settings["scan_failure_share"]:
            result["failure_share"] = settings["scan_failure_share"]
    data = _snapshot(db, value)
    if data is None:
        result["guidance"] = "No completed scan yet. The first scan can take several minutes."
        return result
    captured = _parse_time(settings["scan_captured_at"])
    limit = min(max(int(args.get("limit", 5)), 1), MAX_FOLDERS_PER_SHARE + 1)
    wanted = _clean_name(args.get("share") or "").casefold()
    shares = [
        item
        for item in data.get("shares", [])
        if isinstance(item, dict) and (not wanted or str(item.get("name", "")).casefold() == wanted)
    ]
    layout = str(data.get("layout"))
    result |= {
        "captured_at": captured.isoformat() if captured else None,
        "captured_at_local_display": format_local_datetime(db, captured) if captured else None,
        "layout": layout,
        "layout_note": LAYOUT_NOTES.get(layout, ""),
        "excluded_shares": settings["excluded_shares"],
        "total_bytes": data.get("total_bytes"),
        "file_count": data.get("file_count"),
        "unreadable_directories": data.get("unreadable_directories", 0),
        "volumes": data.get("volumes", []),
        "share_count": len(data.get("shares", [])),
        "hardlinks": data.get("hardlinks", {}),
        "possible_duplicates": data.get("possible_duplicates", {}),
        "largest_files": data.get("largest_files", []),
        "linked_shares_not_measured": data.get("linked_shares_not_measured", []),
        "evidence_note": EVIDENCE_NOTE,
    }
    if layout == "unraid_disks":
        reading = current_storage_reading(db)
        result["array_bytes"] = data.get("array_bytes")
        result["pool_bytes"] = data.get("pool_bytes")
        if reading is not None:
            result["array_used_bytes"] = int(reading.used_bytes)
            result["array_unaccounted_bytes"] = int(reading.used_bytes) - int(
                data.get("array_bytes") or 0
            )
    # Shares go last so a truncated result still keeps the totals and notes above.
    result["shares"] = [item | _limited_folders(item.get("folders", []), limit) for item in shares]
    return result
