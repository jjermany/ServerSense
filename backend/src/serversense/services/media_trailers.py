"""Bounded, path-free trailer measurements from configured library roots."""

import hashlib
import json
import logging
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from serversense.models import MediaTrailerChange, MediaTrailerSnapshot, Setting
from serversense.services.timezones import format_local_datetime, local_time

logger = logging.getLogger(__name__)

SETTING_KEY = "media_libraries"
SNAPSHOT_ID = 1
SCAN_INTERVAL = timedelta(hours=1)
MAX_ROOTS = 8
MAX_ENTRIES = 250_000
MAX_TRAILERS = 20_000
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_SCAN_SECONDS = 90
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
_BLOCKED_EXACT = {"/", "/mnt", "/mnt/user"}
_BLOCKED_PREFIXES = ("/config", "/dev", "/proc", "/run", "/sys", "/var/run")


class TrailerScanError(ValueError):
    """A scan failed without exposing a filesystem path."""


def validate_library_path(value: str) -> str:
    path = value.strip()
    if not path or "\x00" in path or len(path) > 240 or not path.startswith("/"):
        raise ValueError("Library path must be an absolute container path")
    if ".." in Path(path).parts:
        raise ValueError("Library path cannot contain parent-directory segments")
    normalized = os.path.normpath(path)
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
        if not name or len(name) > 80 or kind not in {"movie", "tv"}:
            raise ValueError("Each library needs a name and a movie or TV type")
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


def trailer_title(relative: Path, library_name: str) -> str:
    parents = relative.parts[:-1]
    if parents and parents[-1].lower() == "trailers":
        title = parents[-2] if len(parents) >= 2 else library_name
    elif parents:
        title = parents[-1]
    else:
        stem = relative.stem
        title = stem[: -len("-trailer")] if stem.lower().endswith("-trailer") else stem
    cleaned = " ".join(title.split()) or library_name
    return cleaned[:300]


def _inside(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True


def scan_library_roots(roots: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
    started = time.monotonic()
    files: dict[str, dict[str, Any]] = {}
    entries = 0
    normalized_bytes = 0
    for root in roots:
        root_path = Path(validate_library_path(root["path"]))
        if not root_path.is_dir():
            raise TrailerScanError("library_unavailable")
        resolved_root = root_path.resolve()
        if not resolved_root.is_dir():
            raise TrailerScanError("library_unavailable")
        for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
            if time.monotonic() - started > MAX_SCAN_SECONDS:
                raise TrailerScanError("scan_runtime_limit")
            current = Path(dirpath)
            dirnames[:] = [
                name
                for name in dirnames
                if not name.startswith(".") and not (current / name).is_symlink()
            ]
            for name in filenames:
                entries += 1
                if entries > MAX_ENTRIES:
                    raise TrailerScanError("scan_entry_limit")
                if name.startswith("."):
                    continue
                candidate = current / name
                try:
                    relative = candidate.relative_to(resolved_root)
                except ValueError as exc:
                    raise TrailerScanError("library_escape") from exc
                if not is_trailer(relative):
                    continue
                try:
                    if candidate.is_symlink():
                        target = candidate.resolve()
                        if not _inside(resolved_root, target) or not target.is_file():
                            raise TrailerScanError("library_escape")
                        measured = target
                        identity = target.relative_to(resolved_root)
                    else:
                        if not candidate.is_file():
                            continue
                        measured = candidate
                        identity = relative
                    size = measured.stat().st_size
                except OSError as exc:
                    raise TrailerScanError("library_unreadable") from exc
                if size < 0:
                    raise TrailerScanError("invalid_trailer_size")
                key = hashlib.sha256(f"{root['id']}:{identity.as_posix()}".encode()).hexdigest()
                if key in files:
                    continue
                item = {
                    "library": root["name"],
                    "kind": root["kind"],
                    "title": trailer_title(identity, root["name"]),
                    "bytes": size,
                }
                files[key] = item
                normalized_bytes += len(json.dumps(item).encode()) + len(key) + 8
                if len(files) > MAX_TRAILERS or normalized_bytes > MAX_SNAPSHOT_BYTES:
                    raise TrailerScanError("scan_size_limit")
    if time.monotonic() - started > MAX_SCAN_SECONDS:
        raise TrailerScanError("scan_runtime_limit")
    return files


def clear_trailer_history(db: Session) -> None:
    db.execute(delete(MediaTrailerChange))
    db.execute(delete(MediaTrailerSnapshot))


def persist_trailer_scan(
    db: Session,
    files: dict[str, dict[str, Any]],
    captured_at: datetime,
    fingerprint: str,
) -> None:
    snapshot = db.get(MediaTrailerSnapshot, SNAPSHOT_ID)
    if snapshot is None or snapshot.roots_fingerprint != fingerprint:
        clear_trailer_history(db)
        db.add(
            MediaTrailerSnapshot(
                id=SNAPSHOT_ID,
                baseline_at=captured_at,
                captured_at=captured_at,
                roots_fingerprint=fingerprint,
                files=files,
            )
        )
        return
    previous_at = snapshot.captured_at
    aware_previous = previous_at.replace(tzinfo=UTC) if previous_at.tzinfo is None else previous_at
    if captured_at <= aware_previous:
        return
    old = snapshot.files

    def change(kind: str, before: dict[str, Any] | None, after: dict[str, Any] | None) -> None:
        previous_size = before["bytes"] if before else 0
        current_size = after["bytes"] if after else 0
        db.add(
            MediaTrailerChange(
                previous_at=previous_at,
                observed_at=captured_at,
                change_type=kind,
                before=before,
                after=after,
                net_bytes=current_size - previous_size,
            )
        )

    for key, before in old.items():
        if key not in files:
            change("removed", before, None)
    for key, after in files.items():
        before = old.get(key)
        if before is None:
            change("added", None, after)
        elif before["bytes"] != after["bytes"]:
            change("file_changed", before, after)
    snapshot.files = files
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


def public_library_settings(db: Session) -> dict[str, Any]:
    _, value, roots = _stored_roots(db)
    snapshot = db.get(MediaTrailerSnapshot, SNAPSHOT_ID)
    return {
        "roots": [
            {"id": root["id"], "name": root["name"], "path": root["path"], "kind": root["kind"]}
            for root in roots
        ],
        "scan_status": value.get("scan_status", "not_configured" if not roots else "pending"),
        "scan_captured_at": value.get("scan_captured_at"),
        "trailer_count": value.get("trailer_count") if snapshot is not None else None,
        "trailer_bytes": value.get("trailer_bytes") if snapshot is not None else None,
    }


def save_library_roots(db: Session, roots: list[dict[str, Any]]) -> dict[str, Any]:
    normalized = normalize_roots(roots)
    row, value, previous = _stored_roots(db)
    fingerprint = roots_fingerprint(normalized)
    previous_fingerprint = roots_fingerprint(previous) if previous else ""
    value["roots"] = normalized
    value["roots_fingerprint"] = fingerprint
    if fingerprint != previous_fingerprint:
        clear_trailer_history(db)
        value["scan_status"] = "pending" if normalized else "not_configured"
        value.pop("scan_attempted_at", None)
        value.pop("scan_captured_at", None)
        value.pop("trailer_count", None)
        value.pop("trailer_bytes", None)
    if row:
        row.value = value
    else:
        db.add(Setting(key=SETTING_KEY, value=value, secret=False))
    db.commit()
    return public_library_settings(db)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def trailer_changes(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    """Return bounded trailer evidence without paths or file identities."""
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
    snapshot = db.get(MediaTrailerSnapshot, SNAPSHOT_ID)
    files = snapshot.files if snapshot is not None else {}
    selected = [
        item
        for item in files.values()
        if isinstance(item, dict) and (not library or item.get("library") == library)
    ]
    current_bytes = sum(int(item.get("bytes") or 0) for item in selected)
    conditions = [
        MediaTrailerChange.observed_at >= cutoff,
        MediaTrailerChange.observed_at <= now,
    ]
    if library:
        conditions.append(
            or_(
                func.json_extract(MediaTrailerChange.after, "$.library") == library,
                func.json_extract(MediaTrailerChange.before, "$.library") == library,
            )
        )
    totals: dict[str, dict[str, int]] = {}
    net = 0
    for change_type, count, change_bytes in db.execute(
        select(
            MediaTrailerChange.change_type,
            func.count(),
            func.sum(MediaTrailerChange.net_bytes),
        )
        .where(*conditions, MediaTrailerChange.previous_at >= cutoff)
        .group_by(MediaTrailerChange.change_type)
    ):
        totals[str(change_type)] = {"count": int(count), "net_bytes": int(change_bytes or 0)}
        net += int(change_bytes or 0)
    boundary = int(
        db.scalar(
            select(func.count())
            .select_from(MediaTrailerChange)
            .where(*conditions, MediaTrailerChange.previous_at < cutoff)
        )
        or 0
    )
    rows = list(
        db.scalars(
            select(MediaTrailerChange)
            .where(*conditions)
            .order_by(MediaTrailerChange.observed_at.desc(), MediaTrailerChange.id.desc())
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
                "previous_at": _aware(row.previous_at).isoformat(),
                "previous_at_local_display": format_local_datetime(db, row.previous_at),
                "observed_at": _aware(row.observed_at).isoformat(),
                "observed_at_local_display": format_local_datetime(db, row.observed_at),
                "crosses_requested_window": _aware(row.previous_at) < cutoff,
                "logical_net_bytes": row.net_bytes,
            }
        )
    libraries = []
    for root in roots:
        if library and root["name"] != library:
            continue
        library_files = [
            item
            for item in files.values()
            if isinstance(item, dict) and item.get("library") == root["name"]
        ]
        libraries.append(
            {
                "library": root["name"],
                "kind": root["kind"],
                "trailer_count": len(library_files) if snapshot is not None else None,
                "current_bytes": (
                    sum(int(item.get("bytes") or 0) for item in library_files)
                    if snapshot is not None
                    else None
                ),
            }
        )
    status = str(value.get("scan_status") or ("not_configured" if not roots else "pending"))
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
        "trailer_count": len(selected) if snapshot is not None else None,
        "current_bytes": current_bytes if snapshot is not None else None,
        "known_logical_net_bytes": net if snapshot is not None else None,
        "boundary_crossing_changes_excluded_from_totals": boundary,
        "changes": totals,
        "libraries": libraries,
        "items": items,
        "items_truncated": len(rows) > limit,
        "evidence_note": (
            "Trailer sizes are logical file sizes from the configured library scan, not measured "
            "array usage. The first complete scan is a baseline, not an addition. Totals exclude "
            "intervals crossing the requested start. A missing or failed scan keeps the previous "
            "snapshot. Titles come from the media folder name. Paths are not included."
        ),
    }


def collect_media_trailers(db: Session, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    row, value, roots = _stored_roots(db)
    if not roots:
        if db.get(MediaTrailerSnapshot, SNAPSHOT_ID) is not None:
            clear_trailer_history(db)
            if row:
                row.value = dict(value) | {"scan_status": "not_configured", "roots": []}
            db.commit()
        return
    fingerprint = roots_fingerprint(roots)
    attempted = _parse_time(value.get("scan_attempted_at"))
    if (
        attempted is not None
        and now - attempted < SCAN_INTERVAL
        and value.get("roots_fingerprint") == fingerprint
        and value.get("scan_status") != "pending"
    ):
        return
    # The directory walk must not hold a SQLite transaction.
    db.commit()
    try:
        files = scan_library_roots(roots)
        failed = False
    except (TrailerScanError, OSError):
        files = {}
        failed = True
        logger.warning("Media trailer collection failed")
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
        persist_trailer_scan(db, files, now, fingerprint)
        value["scan_status"] = "ready"
        value["scan_captured_at"] = now.isoformat()
        value["trailer_count"] = len(files)
        value["trailer_bytes"] = sum(int(item["bytes"]) for item in files.values())
    if row:
        row.value = value
    else:
        db.add(Setting(key=SETTING_KEY, value=value, secret=False))
    db.commit()
