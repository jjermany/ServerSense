"""Delete downloads the administrator selected, when Settings allows it.

This is the only code in ServerSense that removes anything outside ``/config``. It runs only
for a signed-in administrator who typed DELETE, only while file access is set to allow it, and
only on downloads the last scan listed as safe or as a leftover. SENSE has no path to it.

Every download is checked again immediately before it is removed, with the same checks as the
generated command and a few more. Anything that differs from the scan is skipped. A download in
qBittorrent is removed through qBittorrent; any other is removed from the user share.
"""

import logging
import os
import shutil
import stat
import threading
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.orm import Session

from serversense.db import SessionLocal
from serversense.models import Integration, Setting
from serversense.services import download_cleanup, http_requests, share_usage
from serversense.services.timezones import format_local_datetime

logger = logging.getLogger(__name__)

RESULT_KEY = "download_removal"
CONFIRMATION = "DELETE"
USER_SHARES = "/mnt/user"
MAX_REPORTED = 200
# qBittorrent's torrent list is read again at least this often during a long removal.
REFRESH_SECONDS = 60
# qBittorrent answers before it has finished removing the files.
WAIT_SECONDS = 60
POLL_SECONDS = 0.5

REASONS = {
    "gone": "It was already gone.",
    "changed": "Its files changed since the scan.",
    "is_link": "It is a link, or it is reached through one.",
    "unreadable": "Its files could not all be read.",
    "library_copy": "The library copy is missing or changed, so this may be the only copy.",
    "torrent_changed": "Its torrent changed in qBittorrent since the scan.",
    "unexpected_path": "It is not in a place ServerSense deletes from.",
    "qbittorrent_failed": "qBittorrent did not remove it.",
    "files_remain": "qBittorrent removed the torrent, but some files are still there.",
    "not_deleted": "Its files could not all be deleted.",
}
STOPPED = {
    "cancelled": "You stopped it.",
    "turned_off": "Deleting was turned off in Settings.",
    "shutdown": "ServerSense was shutting down.",
    "qbittorrent": "qBittorrent could not be reached to check again.",
    "error": "It stopped unexpectedly.",
    "interrupted": "The last removal was interrupted. Run Scan now to see what is left.",
}


class _Skip(Exception):
    """A download that no longer passes, or could not be removed. Carries a safe reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Stop(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Job:
    def __init__(self, items: list[dict[str, Any]], scan_started: datetime) -> None:
        self.items = items
        self.scan_started = scan_started
        self.started = datetime.now(UTC)
        self.cancel = threading.Event()
        self.done = 0
        self.removed = 0
        self.removed_bytes = 0
        self.skipped_count = 0
        self.skipped: list[dict[str, str]] = []
        self.current: str | None = None
        # Downloads that no longer exist, so they leave the list.
        self.absent: set[str] = set()
        self.stopped: str | None = None

    def public(self) -> dict[str, Any]:
        return {
            "total": len(self.items),
            "done": self.done,
            "removed": self.removed,
            "removed_bytes": self.removed_bytes,
            "skipped_count": self.skipped_count,
            "skipped": list(self.skipped),
            "stopped": STOPPED.get(self.stopped or ""),
            # The counts mean nothing when the end was never recorded.
            "interrupted": self.stopped == "interrupted",
        }


# Held together with share_usage.storage_work, so there is at most one.
_job: Job | None = None


def status(db: Session) -> dict[str, Any]:
    """The running removal, or the result of the last one."""
    job = _job
    if job is not None:
        return {"state": "running", "current": job.current} | job.public()
    row = db.get(Setting, RESULT_KEY)
    return {"state": "finished"} | dict(row.value) if row else {"state": "none"}


def cancel() -> None:
    if (job := _job) is not None:
        job.cancel.set()


# --- Checks made right before removal ----------------------------------------------------


def _resolve(relative: str) -> str:
    """The real location of a path below a user share. Links on the way are refused.

    An Unraid exclusive share is itself a link to the same share on one pool; that is the only
    link accepted.
    """
    parts = relative.split("/")
    if len(parts) < 2 or any(part in {"", ".", ".."} or "\\" in part for part in parts):
        raise _Skip("unexpected_path")
    root = os.path.realpath(USER_SHARES)
    plain = os.path.join(root, parts[0])
    share = os.path.realpath(plain)
    pool, name = os.path.split(share)
    if share != plain and (name != parts[0] or os.path.dirname(pool) != os.path.dirname(root)):
        raise _Skip("is_link")
    parent = os.path.join(share, *parts[1:-1])
    if os.path.realpath(parent) != parent:
        raise _Skip("is_link")
    return os.path.join(parent, parts[-1])


def _measure(path: str, info: os.stat_result) -> tuple[int, int, int, float]:
    """(regular files, apparent bytes, largest file, newest change) without following links."""
    if stat.S_ISREG(info.st_mode):
        return 1, info.st_size, info.st_size, max(info.st_mtime, info.st_ctime)
    count = size = largest = 0
    newest = 0.0
    pending = [path]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                    continue
                found = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(found.st_mode):
                    count += 1
                    size += found.st_size
                    largest = max(largest, found.st_size)
                    newest = max(newest, found.st_mtime, found.st_ctime)
    return count, size, largest, newest


def check(item: dict[str, Any], scan_started: datetime) -> str:
    """Prove a download is still what the scan saw. Returns its real path."""
    path = _resolve(str(item["path"]))
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        # With its folder missing too, the storage itself may be unavailable.
        raise _Skip("gone" if os.path.isdir(os.path.dirname(path)) else "unreadable") from None
    except OSError:
        raise _Skip("unreadable") from None
    if stat.S_ISLNK(info.st_mode):
        raise _Skip("is_link")
    if not stat.S_ISREG(info.st_mode) and not stat.S_ISDIR(info.st_mode):
        raise _Skip("unexpected_path")
    try:
        count, size, _, newest = _measure(path, info)
    except OSError:
        raise _Skip("unreadable") from None
    if (count, size) != (int(item["file_count"]), int(item["apparent_bytes"])):
        raise _Skip("changed")
    if newest > scan_started.timestamp():
        raise _Skip("changed")
    library = item["library"]
    if not library and not item.get("leftover"):
        raise _Skip("library_copy")
    for relative, expected in library:
        if relative == item["path"] or str(relative).startswith(f"{item['path']}/"):
            raise _Skip("library_copy")
        try:
            copy = os.lstat(_resolve(str(relative)))
        except (OSError, _Skip):
            raise _Skip("library_copy") from None
        if not stat.S_ISREG(copy.st_mode) or copy.st_size != int(expected):
            raise _Skip("library_copy")
        if (copy.st_dev, copy.st_ino) == (info.st_dev, info.st_ino):
            raise _Skip("library_copy")
    return path


# --- Removal -----------------------------------------------------------------------------


def _delete_files(path: str) -> None:
    try:
        if os.path.isdir(path):
            # rmtree refuses a link and never follows one inside the folder.
            shutil.rmtree(path)
        else:
            os.unlink(path)
    except OSError as exc:
        logger.warning("A download could not be deleted: %s", type(exc).__name__)
        raise _Skip("not_deleted") from None


def _holds_download(path: str, total: int) -> bool:
    """Whether the download is still there, beyond small extras the torrent never listed."""
    try:
        _, size, largest, _ = _measure(path, os.lstat(path))
        # The scan allowed only extras smaller than this, so a larger file is the torrent's.
        return size * 10 > total or largest >= download_cleanup.UNEXPLAINED_FILE_BYTES
    except FileNotFoundError:
        # A file may vanish while its folder is being read, so ask about the download itself.
        return os.path.lexists(path)
    except OSError:
        return True


def _delete_torrent(client: Integration, hashes: list[str], path: str, total: int) -> None:
    try:
        headers = download_cleanup.qb_login(client)
        http_requests.post(
            f"{download_cleanup.integration_url(client)}/api/v2/torrents/delete",
            data={"hashes": "|".join(hashes), "deleteFiles": "true"},
            headers=headers,
            timeout=httpx.Timeout(60, connect=5),
        )
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("qBittorrent did not remove a download: %s", type(exc).__name__)
        raise _Skip("qbittorrent_failed") from None
    deadline = time.monotonic() + WAIT_SECONDS
    while _holds_download(path, total):
        if time.monotonic() > deadline:
            raise _Skip("files_remain")
        time.sleep(POLL_SECONDS)


def _run(job: Job, live: download_cleanup.LiveCheck) -> None:
    refreshed = time.monotonic()
    for item in job.items:
        job.current = str(item["name"])
        if job.cancel.is_set():
            raise _Stop("cancelled")
        if share_usage.stop_requested.is_set():
            raise _Stop("shutdown")
        with SessionLocal() as db:
            if not share_usage.deleting_allowed(db):
                raise _Stop("turned_off")
            if time.monotonic() - refreshed > REFRESH_SECONDS:
                try:
                    live = download_cleanup.live_check(db)
                except (httpx.HTTPError, ValueError):
                    raise _Stop("qbittorrent") from None
                refreshed = time.monotonic()
        try:
            owners = live.owners(item)
            if owners is None:
                raise _Skip("torrent_changed")
            path = check(item, job.scan_started)
            if owners:
                client = live.clients[owners[0].integration_id]
                hashes = [owner.hash for owner in owners]
                _delete_torrent(client, hashes, path, int(item["apparent_bytes"]))
            else:
                _delete_files(path)
        except _Skip as skip:
            if skip.reason == "gone":
                job.absent.add(item["id"])
            job.skipped_count += 1
            if len(job.skipped) < MAX_REPORTED:
                job.skipped.append({"name": str(item["name"]), "reason": REASONS[skip.reason]})
        else:
            job.absent.add(item["id"])
            job.removed += 1
            job.removed_bytes += int(item["reclaimable_bytes"])
        job.done += 1


def _record(db: Session, job: Job) -> None:
    finished = datetime.now(UTC)
    value = job.public() | {
        "finished_at": finished.isoformat(),
        "finished_at_local_display": format_local_datetime(db, finished),
    }
    row = db.get(Setting, RESULT_KEY)
    if row:
        row.value = value
    else:
        db.add(Setting(key=RESULT_KEY, value=value, secret=False))
    db.commit()


def _finish(job: Job) -> None:
    with SessionLocal() as db:
        _record(db, job)
        share_usage.forget_downloads(db, job.absent)
        db.commit()
    logger.info("Download removal finished: %d removed, %d skipped", job.removed, job.skipped_count)


def _work(job: Job, live: download_cleanup.LiveCheck) -> None:
    global _job
    try:
        try:
            _run(job, live)
        except _Stop as stop:
            job.stopped = stop.reason
        except Exception as exc:
            logger.warning("Download removal stopped: %s", type(exc).__name__)
            job.stopped = "error"
        try:
            _finish(job)
        except Exception as exc:
            logger.warning("Download removal result was not saved: %s", type(exc).__name__)
    finally:
        _job = None
        share_usage.storage_work.release()


def start(db: Session, ids: list[str], confirmation: str) -> dict[str, Any]:
    """Check the selection again and remove it in the background."""
    global _job
    if confirmation != CONFIRMATION:
        raise ValueError("Type DELETE to confirm")
    if not share_usage.deleting_allowed(db):
        raise ValueError("Deleting is turned off. Change File access in Settings, Integrations")
    if not share_usage.storage_work.acquire(blocking=False):
        raise ValueError("Wait for the storage scan or the running removal to finish")
    try:
        data, captured, scan_path, scan_started = share_usage.scan_evidence(db)
        chosen = download_cleanup.choose(data, captured, scan_path, ids)
        live = download_cleanup.live_check(db)
        unowned = any(not item["hashes"] for item in chosen)
        if unowned and not share_usage.can_delete_files():
            raise ValueError(
                "ServerSense can only read the storage. Set the /mnt path mapping to Read/Write "
                "in the container settings, or use a delete command"
            )
        job = Job(chosen, scan_started)
        # Replaced when it ends. Until then this is the truth if ServerSense is stopped.
        job.stopped = "interrupted"
        _record(db, job)
        job.stopped = None
        _job = job
        result = status(db)
        threading.Thread(target=_work, args=(job, live), daemon=True, name="downloads").start()
    except BaseException:
        _job = None
        share_usage.storage_work.release()
        raise
    return result
