"""Bounded, path-free measurements of configured movie, TV and music library folders."""

import hashlib
import json
import logging
import os
import posixpath
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from serversense.models import MediaLibraryChange, MediaLibrarySnapshot, Setting
from serversense.services.timezones import format_local_datetime, local_time

logger = logging.getLogger(__name__)

SETTING_KEY = "media_libraries"
SNAPSHOT_ID = 1
SCAN_INTERVAL = timedelta(hours=1)
MAX_ROOTS = 8
MAX_ENTRIES = 250_000
MAX_TITLES = 20_000
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_SCAN_SECONDS = 90
MAX_FOLDERS_PER_TITLE = 12
MAX_BROWSE_DIRECTORIES = 400
VIDEO_EXTENSIONS = {
    ".avi",
    ".m2ts",
    ".m4v",
    ".mkv",
    ".mov",
    ".mp4",
    ".mpeg",
    ".mpg",
    ".ts",
    ".webm",
    ".wmv",
}
AUDIO_EXTENSIONS = {
    ".aac",
    ".aiff",
    ".alac",
    ".ape",
    ".dsf",
    ".flac",
    ".m4a",
    ".mp3",
    ".ogg",
    ".opus",
    ".wav",
    ".wma",
    ".wv",
}
LIBRARY_KINDS = {"movie", "tv", "music"}
SUBTITLE_EXTENSIONS = {".ass", ".idx", ".srt", ".ssa", ".sub", ".vtt"}
ARTWORK_EXTENSIONS = {".jpeg", ".jpg", ".png", ".tbn", ".webp"}
METADATA_EXTENSIONS = {".nfo", ".xml"}
EXTRA_DIRECTORIES = {
    "behind the scenes",
    "deleted scenes",
    "extras",
    "featurettes",
    "interviews",
    "scenes",
    "shorts",
    "trailers",
}
EXTRA_SUFFIXES = (
    "-behindthescenes",
    "-deleted",
    "-extra",
    "-featurette",
    "-interview",
    "-other",
    "-sample",
    "-scene",
    "-short",
)
CATEGORIES = (
    "video",
    "trailer",
    "extra",
    "audio",
    "subtitle",
    "artwork",
    "metadata",
    "other",
)
_BLOCKED_EXACT = {"/", "/mnt", "/mnt/user"}
_BLOCKED_PREFIXES = ("/config", "/dev", "/proc", "/run", "/sys", "/var/run")
_BROWSE_STARTS = ("/mnt/user", "/media", "/mnt/media")


class LibraryScanError(ValueError):
    """A scan failed without exposing a filesystem path."""


def validate_library_path(value: str) -> str:
    path = value.strip()
    if not path or "\x00" in path or len(path) > 240 or not path.startswith("/"):
        raise ValueError("Library path must be an absolute container path")
    if ".." in Path(path).parts:
        raise ValueError("Library path cannot contain parent-directory segments")
    normalized = posixpath.normpath(path)
    if normalized in _BLOCKED_EXACT or any(
        normalized == prefix or normalized.startswith(prefix + "/") for prefix in _BLOCKED_PREFIXES
    ):
        raise ValueError("Library path is not an allowed media directory")
    return normalized


def normalize_roots(roots: list[dict[str, Any]]) -> list[dict[str, str]]:
    if len(roots) > MAX_ROOTS:
        raise ValueError("At most 8 library folders can be scanned")
    normalized: list[dict[str, str]] = []
    names: set[str] = set()
    paths: set[str] = set()
    for root in roots:
        name = " ".join(str(root.get("name", "")).split())
        kind = str(root.get("kind", ""))
        if not name or len(name) > 80 or kind not in LIBRARY_KINDS:
            raise ValueError("Each library needs a name and a movie, TV or music type")
        path = validate_library_path(str(root.get("path", "")))
        folded = name.casefold()
        if folded in names or path in paths:
            raise ValueError("Library names and paths must be unique")
        names.add(folded)
        paths.add(path)
        root_id = str(root.get("id") or "")
        if not root_id or len(root_id) > 32 or not root_id.isalnum():
            root_id = uuid.uuid4().hex
        normalized.append({"id": root_id, "name": name, "path": path, "kind": kind})
    return normalized


def roots_fingerprint(roots: list[dict[str, str]]) -> str:
    payload = [{"id": root["id"], "path": root["path"]} for root in roots]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def is_trailer(relative: Path) -> bool:
    if relative.suffix.lower() not in VIDEO_EXTENSIONS:
        return False
    stem = relative.stem.lower()
    if stem == "trailer" or stem.endswith("-trailer"):
        return True
    return any(part.lower() == "trailers" for part in relative.parts[:-1])


def file_category(relative_to_title: Path) -> str:
    suffix = relative_to_title.suffix.lower()
    if suffix in SUBTITLE_EXTENSIONS:
        return "subtitle"
    if suffix in ARTWORK_EXTENSIONS:
        return "artwork"
    if suffix in METADATA_EXTENSIONS:
        return "metadata"
    if suffix in AUDIO_EXTENSIONS:
        return "audio"
    if suffix not in VIDEO_EXTENSIONS:
        return "other"
    if is_trailer(relative_to_title):
        return "trailer"
    parents = {part.lower() for part in relative_to_title.parts[:-1]}
    stem = relative_to_title.stem.lower()
    if parents & EXTRA_DIRECTORIES or stem.endswith(EXTRA_SUFFIXES):
        return "extra"
    return "video"


def _inside(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True


def _empty_categories() -> dict[str, dict[str, int]]:
    return {name: {"count": 0, "bytes": 0} for name in CATEGORIES}


def _title_record(root: dict[str, str], title: str, identity: str) -> dict[str, Any]:
    return {
        "library": root["name"],
        "kind": root["kind"],
        "title": title[:300],
        "identity": identity,
        "bytes": 0,
        "file_count": 0,
        "folder_count": 0,
        "categories": _empty_categories(),
        "folders": {},
    }


def _add_file(record: dict[str, Any], folder: str, category: str, size: int) -> None:
    record["bytes"] += size
    record["file_count"] += 1
    bucket = record["categories"][category]
    bucket["count"] += 1
    bucket["bytes"] += size
    folders: dict[str, dict[str, int]] = record["folders"]
    current = folders.setdefault(folder, {"bytes": 0, "file_count": 0})
    current["bytes"] += size
    current["file_count"] += 1


def _finalize_title(record: dict[str, Any]) -> dict[str, Any]:
    folders = [
        {"name": name, "bytes": values["bytes"], "file_count": values["file_count"]}
        for name, values in record["folders"].items()
    ]
    folders.sort(key=lambda item: (-int(item["bytes"]), str(item["name"]).casefold()))
    kept = folders[:MAX_FOLDERS_PER_TITLE]
    remainder = folders[MAX_FOLDERS_PER_TITLE:]
    if remainder:
        kept.append(
            {
                "name": "Other folders",
                "bytes": sum(int(item["bytes"]) for item in remainder),
                "file_count": sum(int(item["file_count"]) for item in remainder),
            }
        )
    categories = {
        name: values
        for name, values in record["categories"].items()
        if values["count"] or values["bytes"]
    }
    return {
        "library": record["library"],
        "kind": record["kind"],
        "title": record["title"],
        "bytes": record["bytes"],
        "file_count": record["file_count"],
        "folder_count": record["folder_count"],
        "categories": categories,
        "folders": kept,
    }


def _measure_file(candidate: Path, resolved_root: Path) -> tuple[Path, int]:
    if candidate.is_symlink():
        target = candidate.resolve()
        if not _inside(resolved_root, target):
            raise LibraryScanError("library_escape")
        if not target.is_file():
            raise LibraryScanError("skip_file")
        return target.relative_to(resolved_root), target.stat().st_size
    if not candidate.is_file():
        raise LibraryScanError("skip_file")
    return candidate.relative_to(resolved_root), candidate.stat().st_size


def scan_library_roots(roots: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
    started = time.monotonic()
    titles: dict[str, dict[str, Any]] = {}
    entries = 0
    normalized_bytes = 0
    for root in roots:
        root_path = Path(validate_library_path(root["path"]))
        if not root_path.is_dir():
            raise LibraryScanError("library_unavailable")
        resolved_root = root_path.resolve()
        if not resolved_root.is_dir():
            raise LibraryScanError("library_unavailable")
        try:
            validate_library_path(str(resolved_root))
        except ValueError as exc:
            raise LibraryScanError("library_unavailable") from exc
        try:
            children = sorted(resolved_root.iterdir(), key=lambda item: item.name.casefold())
        except OSError as exc:
            raise LibraryScanError("library_unreadable") from exc
        loose_files: list[Path] = []
        title_dirs: list[Path] = []
        for child in children:
            if child.name.startswith("."):
                continue
            if child.is_symlink():
                if child.is_dir():
                    continue
                loose_files.append(child)
                continue
            if child.is_dir():
                title_dirs.append(child)
            elif child.is_file():
                loose_files.append(child)
        for title_dir in title_dirs:
            if time.monotonic() - started > MAX_SCAN_SECONDS:
                raise LibraryScanError("scan_runtime_limit")
            identity = title_dir.name
            key = hashlib.sha256(f"{root['id']}:{identity}".encode()).hexdigest()
            record = _title_record(root, title_dir.name, identity)
            resolved_title = title_dir.resolve()
            if not _inside(resolved_root, resolved_title):
                raise LibraryScanError("library_escape")
            for dirpath, dirnames, filenames in os.walk(resolved_title, followlinks=False):
                if time.monotonic() - started > MAX_SCAN_SECONDS:
                    raise LibraryScanError("scan_runtime_limit")
                current = Path(dirpath)
                kept_dirs = []
                for name in dirnames:
                    if name.startswith(".") or (current / name).is_symlink():
                        continue
                    kept_dirs.append(name)
                    record["folder_count"] += 1
                dirnames[:] = kept_dirs
                relative_dir = current.relative_to(resolved_title)
                folder = "Title folder" if relative_dir == Path(".") else relative_dir.parts[0]
                for name in filenames:
                    entries += 1
                    if entries > MAX_ENTRIES:
                        raise LibraryScanError("scan_entry_limit")
                    if name.startswith("."):
                        continue
                    candidate = current / name
                    try:
                        measured_relative, size = _measure_file(candidate, resolved_root)
                    except LibraryScanError as exc:
                        if str(exc) == "skip_file":
                            continue
                        raise
                    except OSError as exc:
                        raise LibraryScanError("library_unreadable") from exc
                    if size < 0:
                        raise LibraryScanError("invalid_file_size")
                    title_relative = (
                        Path(*measured_relative.parts[1:])
                        if len(measured_relative.parts) > 1
                        else Path(name)
                    )
                    _add_file(record, folder, file_category(title_relative), size)
            titles[key] = _finalize_title(record)
            normalized_bytes += len(json.dumps(titles[key]).encode()) + len(key) + 8
            if len(titles) > MAX_TITLES or normalized_bytes > MAX_SNAPSHOT_BYTES:
                raise LibraryScanError("scan_size_limit")
        for loose in loose_files:
            entries += 1
            if entries > MAX_ENTRIES:
                raise LibraryScanError("scan_entry_limit")
            try:
                measured_relative, size = _measure_file(loose, resolved_root)
            except LibraryScanError as exc:
                if str(exc) == "skip_file":
                    continue
                raise
            except OSError as exc:
                raise LibraryScanError("library_unreadable") from exc
            if size < 0:
                raise LibraryScanError("invalid_file_size")
            title = measured_relative.stem or measured_relative.name
            identity = f"file:{measured_relative.name}"
            key = hashlib.sha256(f"{root['id']}:{identity}".encode()).hexdigest()
            record = _title_record(root, title, identity)
            _add_file(record, "Title folder", file_category(Path(measured_relative.name)), size)
            titles[key] = _finalize_title(record)
            normalized_bytes += len(json.dumps(titles[key]).encode()) + len(key) + 8
            if len(titles) > MAX_TITLES or normalized_bytes > MAX_SNAPSHOT_BYTES:
                raise LibraryScanError("scan_size_limit")
    if time.monotonic() - started > MAX_SCAN_SECONDS:
        raise LibraryScanError("scan_runtime_limit")
    return titles


def clear_library_history(db: Session) -> None:
    db.execute(delete(MediaLibraryChange))
    db.execute(delete(MediaLibrarySnapshot))


def persist_library_scan(
    db: Session,
    titles: dict[str, dict[str, Any]],
    captured_at: datetime,
    fingerprint: str,
) -> None:
    snapshot = db.get(MediaLibrarySnapshot, SNAPSHOT_ID)
    if snapshot is None or snapshot.roots_fingerprint != fingerprint:
        clear_library_history(db)
        db.add(
            MediaLibrarySnapshot(
                id=SNAPSHOT_ID,
                baseline_at=captured_at,
                captured_at=captured_at,
                roots_fingerprint=fingerprint,
                titles=titles,
            )
        )
        return
    previous_at = snapshot.captured_at
    aware_previous = previous_at.replace(tzinfo=UTC) if previous_at.tzinfo is None else previous_at
    if captured_at <= aware_previous:
        return
    old = snapshot.titles

    def change(kind: str, before: dict[str, Any] | None, after: dict[str, Any] | None) -> None:
        previous_size = int(before["bytes"]) if before else 0
        current_size = int(after["bytes"]) if after else 0
        db.add(
            MediaLibraryChange(
                previous_at=previous_at,
                observed_at=captured_at,
                change_type=kind,
                before=before,
                after=after,
                net_bytes=current_size - previous_size,
            )
        )

    for key, before in old.items():
        if key not in titles:
            change("removed", before, None)
    for key, after in titles.items():
        before = old.get(key)
        if before is None:
            change("added", None, after)
        elif before != after:
            change("title_changed", before, after)
    snapshot.titles = titles
    snapshot.captured_at = captured_at


def _stored_roots(db: Session) -> tuple[Setting | None, dict[str, Any], list[dict[str, str]]]:
    row = db.get(Setting, SETTING_KEY)
    value = dict(row.value) if row else {}
    raw_roots = value.get("roots")
    roots = raw_roots if isinstance(raw_roots, list) else []
    cleaned: list[dict[str, str]] = []
    for root in roots:
        if isinstance(root, dict) and all(
            isinstance(root.get(key), str) for key in ("id", "name", "path", "kind")
        ):
            cleaned.append(
                {
                    "id": str(root["id"]),
                    "name": str(root["name"]),
                    "path": str(root["path"]),
                    "kind": str(root["kind"]),
                }
            )
    return row, value, cleaned


def _snapshot_totals(
    snapshot: MediaLibrarySnapshot | None,
) -> tuple[int | None, int | None, int | None]:
    if snapshot is None:
        return None, None, None
    titles = [item for item in snapshot.titles.values() if isinstance(item, dict)]
    return (
        len(titles),
        sum(int(item.get("file_count") or 0) for item in titles),
        sum(int(item.get("bytes") or 0) for item in titles),
    )


def public_library_settings(db: Session) -> dict[str, Any]:
    _, value, roots = _stored_roots(db)
    snapshot = db.get(MediaLibrarySnapshot, SNAPSHOT_ID)
    title_count, file_count, total_bytes = _snapshot_totals(snapshot)
    status = value.get("scan_status", "not_configured" if not roots else "pending")
    if roots and snapshot is None and status == "ready":
        status = "pending"
    return {
        "roots": [
            {"id": root["id"], "name": root["name"], "path": root["path"], "kind": root["kind"]}
            for root in roots
        ],
        "scan_status": status,
        "scan_captured_at": value.get("scan_captured_at") if snapshot is not None else None,
        "title_count": title_count,
        "file_count": file_count,
        "library_bytes": total_bytes,
    }


def save_library_roots(db: Session, roots: list[dict[str, Any]]) -> dict[str, Any]:
    normalized = normalize_roots(roots)
    row, value, previous = _stored_roots(db)
    fingerprint = roots_fingerprint(normalized)
    previous_fingerprint = roots_fingerprint(previous) if previous else ""
    value["roots"] = normalized
    value["roots_fingerprint"] = fingerprint
    if fingerprint != previous_fingerprint:
        clear_library_history(db)
        value["scan_status"] = "pending" if normalized else "not_configured"
        value.pop("scan_attempted_at", None)
        value.pop("scan_captured_at", None)
        value.pop("title_count", None)
        value.pop("file_count", None)
        value.pop("library_bytes", None)
        value.pop("trailer_count", None)
        value.pop("trailer_bytes", None)
    else:
        _rewrite_snapshot_library_metadata(db, previous, normalized)
    if row:
        row.value = value
    else:
        db.add(Setting(key=SETTING_KEY, value=value, secret=False))
    db.commit()
    return public_library_settings(db)


def _rewrite_snapshot_library_metadata(
    db: Session,
    previous: list[dict[str, str]],
    current: list[dict[str, str]],
) -> None:
    renamed = {
        old["name"]: (new["name"], new["kind"])
        for old in previous
        for new in current
        if old["id"] == new["id"] and (old["name"] != new["name"] or old["kind"] != new["kind"])
    }
    if not renamed:
        return
    snapshot = db.get(MediaLibrarySnapshot, SNAPSHOT_ID)
    if snapshot is None:
        return
    snapshot.titles = {
        key: (
            {**title, "library": renamed[title["library"]][0], "kind": renamed[title["library"]][1]}
            if isinstance(title, dict) and title.get("library") in renamed
            else title
        )
        for key, title in snapshot.titles.items()
    }


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _category_totals(titles: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    totals = _empty_categories()
    for title in titles:
        categories = title.get("categories")
        if not isinstance(categories, dict):
            continue
        for name, values in categories.items():
            if name not in totals or not isinstance(values, dict):
                continue
            totals[name]["count"] += int(values.get("count") or 0)
            totals[name]["bytes"] += int(values.get("bytes") or 0)
    return {name: values for name, values in totals.items() if values["count"] or values["bytes"]}


def library_contents(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    """Return bounded library evidence without paths or file identities."""
    now = datetime.now(UTC)
    days = min(max(int(args.get("days", 7)), 1), 365)
    cutoff = (
        local_time(db).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        if args.get("today")
        else now - timedelta(days=days)
    )
    limit = min(max(int(args.get("limit", 50)), 1), 100)
    library = str(args.get("library") or "").strip()
    _, value, roots = _stored_roots(db)
    snapshot = db.get(MediaLibrarySnapshot, SNAPSHOT_ID)
    stored = snapshot.titles if snapshot is not None else {}
    selected = [
        item
        for item in stored.values()
        if isinstance(item, dict) and (not library or item.get("library") == library)
    ]
    conditions = [
        MediaLibraryChange.observed_at >= cutoff,
        MediaLibraryChange.observed_at <= now,
    ]
    if library:
        conditions.append(
            or_(
                func.json_extract(MediaLibraryChange.after, "$.library") == library,
                func.json_extract(MediaLibraryChange.before, "$.library") == library,
            )
        )
    totals: dict[str, dict[str, int]] = {}
    net = 0
    for change_type, count, change_bytes in db.execute(
        select(
            MediaLibraryChange.change_type,
            func.count(),
            func.sum(MediaLibraryChange.net_bytes),
        )
        .where(*conditions, MediaLibraryChange.previous_at >= cutoff)
        .group_by(MediaLibraryChange.change_type)
    ):
        totals[str(change_type)] = {"count": int(count), "net_bytes": int(change_bytes or 0)}
        net += int(change_bytes or 0)
    boundary = int(
        db.scalar(
            select(func.count())
            .select_from(MediaLibraryChange)
            .where(*conditions, MediaLibraryChange.previous_at < cutoff)
        )
        or 0
    )
    rows = list(
        db.scalars(
            select(MediaLibraryChange)
            .where(*conditions)
            .order_by(MediaLibraryChange.observed_at.desc(), MediaLibraryChange.id.desc())
            .limit(limit + 1)
        )
    )
    items = []
    for row in rows[:limit]:
        record = row.after or row.before or {}
        items.append(
            {
                "library": record.get("library"),
                "kind": record.get("kind"),
                "title": record.get("title"),
                "change_type": row.change_type,
                "file_count": record.get("file_count"),
                "folder_count": record.get("folder_count"),
                "previous_at": _aware(row.previous_at).isoformat(),
                "previous_at_local_display": format_local_datetime(db, row.previous_at),
                "observed_at": _aware(row.observed_at).isoformat(),
                "observed_at_local_display": format_local_datetime(db, row.observed_at),
                "crosses_requested_window": _aware(row.previous_at) < cutoff,
                "logical_net_bytes": row.net_bytes,
            }
        )
    largest = sorted(selected, key=lambda item: int(item.get("bytes") or 0), reverse=True)[:limit]
    libraries = []
    for root in roots:
        if library and root["name"] != library:
            continue
        library_titles = [
            item
            for item in stored.values()
            if isinstance(item, dict) and item.get("library") == root["name"]
        ]
        libraries.append(
            {
                "library": root["name"],
                "kind": root["kind"],
                "title_count": len(library_titles) if snapshot is not None else None,
                "file_count": (
                    sum(int(item.get("file_count") or 0) for item in library_titles)
                    if snapshot is not None
                    else None
                ),
                "folder_count": (
                    sum(int(item.get("folder_count") or 0) for item in library_titles)
                    if snapshot is not None
                    else None
                ),
                "current_bytes": (
                    sum(int(item.get("bytes") or 0) for item in library_titles)
                    if snapshot is not None
                    else None
                ),
                "categories": _category_totals(library_titles) if snapshot is not None else {},
            }
        )
    status = str(value.get("scan_status") or ("not_configured" if not roots else "pending"))
    if roots and snapshot is None and status == "ready":
        status = "pending"
    return {
        "status": status,
        "configured_library_count": len(roots),
        "window_start_local_display": format_local_datetime(db, cutoff),
        "window_end_local_display": format_local_datetime(db, now),
        "baseline_at_local_display": (
            format_local_datetime(db, snapshot.baseline_at) if snapshot is not None else None
        ),
        "captured_at_local_display": (
            format_local_datetime(db, snapshot.captured_at) if snapshot is not None else None
        ),
        "baseline_covers_requested_start": (
            _aware(snapshot.baseline_at) <= cutoff if snapshot is not None else False
        ),
        "title_count": len(selected) if snapshot is not None else None,
        "file_count": (
            sum(int(item.get("file_count") or 0) for item in selected)
            if snapshot is not None
            else None
        ),
        "folder_count": (
            sum(int(item.get("folder_count") or 0) for item in selected)
            if snapshot is not None
            else None
        ),
        "current_bytes": (
            sum(int(item.get("bytes") or 0) for item in selected) if snapshot is not None else None
        ),
        "categories": _category_totals(selected) if snapshot is not None else {},
        "known_logical_net_bytes": net if snapshot is not None else None,
        "boundary_crossing_changes_excluded_from_totals": boundary,
        "changes": totals,
        "libraries": libraries,
        "titles": [
            {
                "library": item.get("library"),
                "kind": item.get("kind"),
                "title": item.get("title"),
                "bytes": item.get("bytes"),
                "file_count": item.get("file_count"),
                "folder_count": item.get("folder_count"),
                "categories": item.get("categories") or {},
                "folders": item.get("folders") or [],
            }
            for item in largest
        ],
        "titles_truncated": len(selected) > limit,
        "items": items,
        "items_truncated": len(rows) > limit,
        "evidence_note": (
            "Library sizes are logical file sizes from the configured folder scan, including "
            "files in title folders and their subfolders. They are not measured array usage. "
            "The first complete scan is a baseline, not an addition. Totals exclude intervals "
            "crossing the requested start. A missing or failed scan keeps the previous snapshot. "
            "Titles come from the media folder name; in a music library each title is an "
            "artist folder and its subfolders are albums. Paths and file names are not included."
        ),
    }


def collect_media_libraries(db: Session, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    row, value, roots = _stored_roots(db)
    if not roots:
        if db.get(MediaLibrarySnapshot, SNAPSHOT_ID) is not None:
            clear_library_history(db)
            if row:
                row.value = dict(value) | {"scan_status": "not_configured", "roots": []}
            db.commit()
        return
    fingerprint = roots_fingerprint(roots)
    attempted = _parse_time(value.get("scan_attempted_at"))
    snapshot = db.get(MediaLibrarySnapshot, SNAPSHOT_ID)
    if (
        snapshot is not None
        and attempted is not None
        and now - attempted < SCAN_INTERVAL
        and value.get("roots_fingerprint") == fingerprint
        and value.get("scan_status") != "pending"
    ):
        return
    # The directory walk must not hold a SQLite transaction.
    db.commit()
    try:
        titles = scan_library_roots(roots)
        failed = False
    except (LibraryScanError, OSError):
        titles = {}
        failed = True
        logger.warning("Media library collection failed")
    row, value, current = _stored_roots(db)
    if roots_fingerprint(current) != fingerprint:
        db.rollback()
        return
    value = dict(value)
    value["scan_attempted_at"] = now.isoformat()
    value["roots_fingerprint"] = fingerprint
    if failed:
        value["scan_status"] = "collection_failed"
    else:
        persist_library_scan(db, titles, now, fingerprint)
        title_count = len(titles)
        file_count = sum(int(item.get("file_count") or 0) for item in titles.values())
        total_bytes = sum(int(item.get("bytes") or 0) for item in titles.values())
        value["scan_status"] = "ready"
        value["scan_captured_at"] = now.isoformat()
        value["title_count"] = title_count
        value["file_count"] = file_count
        value["library_bytes"] = total_bytes
    if row:
        row.value = value
    else:
        db.add(Setting(key=SETTING_KEY, value=value, secret=False))
    db.commit()


def _browse_allowed(path: str, roots: list[dict[str, str]]) -> bool:
    if path in _BROWSE_STARTS:
        return True
    if any(path == start or path.startswith(start + "/") for start in _BROWSE_STARTS):
        try:
            validate_library_path(path)
        except ValueError:
            return False
        return True
    for root in roots:
        root_path = root["path"]
        if path == root_path or path.startswith(root_path + "/"):
            return True
    try:
        validate_library_path(path)
    except ValueError:
        return False
    return True


def list_directories(
    path: str, allowed: Callable[[str], bool]
) -> tuple[list[dict[str, str]], bool]:
    """The visible folders in a folder, without links, and whether the list was cut short."""
    location = Path(path)
    if location.is_symlink() or not location.is_dir():
        raise ValueError("That folder is not available")
    directories: list[dict[str, str]] = []
    try:
        for child in sorted(location.iterdir(), key=lambda item: item.name.casefold()):
            if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
                continue
            child_path = posixpath.normpath(str(child))
            if not allowed(child_path):
                continue
            if len(directories) >= MAX_BROWSE_DIRECTORIES:
                return directories, True
            directories.append({"name": child.name, "path": child_path})
    except OSError as exc:
        raise ValueError("That folder could not be read") from exc
    return directories, False


def browse_library_directories(db: Session, path: str | None) -> dict[str, Any]:
    """List directories an administrator can choose as a library folder."""
    _, _, roots = _stored_roots(db)
    requested = (path or "").strip()
    if not requested:
        starts = []
        for candidate in _BROWSE_STARTS:
            location = Path(candidate)
            if location.is_dir() and not location.is_symlink():
                starts.append({"name": candidate, "path": candidate})
        for root in roots:
            if all(item["path"] != root["path"] for item in starts):
                starts.append({"name": root["name"], "path": root["path"]})
        return {
            "path": None,
            "parent": None,
            "selectable": False,
            "directories": starts,
            "truncated": False,
        }
    if "\x00" in requested or len(requested) > 240 or not requested.startswith("/"):
        raise ValueError("Library path must be an absolute container path")
    if ".." in Path(requested).parts:
        raise ValueError("Library path cannot contain parent-directory segments")
    normalized = posixpath.normpath(requested)
    if any(
        normalized == prefix or normalized.startswith(prefix + "/") for prefix in _BLOCKED_PREFIXES
    ) or normalized in {"/", "/mnt"}:
        raise ValueError("Library path is not an allowed media directory")
    if not _browse_allowed(normalized, roots):
        raise ValueError("Library path is not an allowed media directory")
    directories, truncated = list_directories(
        normalized, lambda child: _browse_allowed(child, roots)
    )
    parent = str(Path(normalized).parent)
    parent_allowed = parent != normalized and (
        parent in _BROWSE_STARTS or _browse_allowed(parent, roots)
    )
    selectable = True
    try:
        validate_library_path(normalized)
    except ValueError:
        selectable = False
    return {
        "path": normalized,
        "parent": parent if parent_allowed else None,
        "selectable": selectable,
        "directories": directories,
        "truncated": truncated,
    }
