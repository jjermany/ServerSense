"""Find completed downloads that can be removed without touching a media library.

Everything here is read-only. A download is called safe only when independent evidence
agrees: qBittorrent says it is complete and has seeded long enough, the files on disk are the
torrent's files, Sonarr/Radarr imported every one that matters and still has a file for each
title, and the disk scan saw each of those library files as a separate file outside the
download folders. Anything unproven is left for review. A leftover is different: no client or
media manager knows it, so it may be the only copy and only the administrator can choose it.
Nothing here deletes. This module writes a command for the administrator to run, and gives
``download_removal`` the checks it repeats before it removes anything.
"""

import hashlib
import logging
import os
import posixpath
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from serversense.models import Integration, Setting
from serversense.services import http_requests
from serversense.services.media_inventory import fetch_inventory
from serversense.services.secrets import decrypt_secret

logger = logging.getLogger(__name__)

DEFAULT_MIN_SEED_DAYS = 30
ORPHAN_MIN_AGE_DAYS = 30
LEFTOVER_MIN_AGE_DAYS = 1
MIN_ITEM_BYTES = 100 * 1000 * 1000
# Larger files must each match an import; smaller ones may only add up to this much.
UNEXPLAINED_FILE_BYTES = 10 * 1000 * 1000
UNEXPLAINED_TOTAL_BYTES = 50 * 1000 * 1000
SAMPLE_BYTES = 300 * 1000 * 1000
MAX_TORRENTS = 20_000
MAX_LOOSE_TORRENTS = 2_000
TORRENT_PAGE = 500
PLEX_PAGE = 500
MAX_PLEX_PARTS = 200_000
HISTORY_PAGE = 500
MAX_HISTORY_PAGES = 400
MAX_NETWORK_SECONDS = 600
MAX_LISTED_DIRECTORIES = 20_000
MAX_LIST_ATTEMPTS = 300_000
MAX_WATCHED_ITEMS = 50_000
MAX_LINK_NAMES = 200_000
MAX_FILES_PER_ITEM = 5_000
MAX_ITEM_FILES = 500_000
MAX_STORED_ITEMS = 3_000
# A larger selection becomes several commands, so each stays small enough to paste.
MAX_COMMAND_ITEMS = 500
MAX_COMMAND_CHARS = 150_000
MAX_COMMAND_SCAN_AGE = timedelta(hours=48)
_VIDEO = frozenset(
    {".avi", ".m2ts", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".ts", ".webm", ".wmv"}
)
_SIDE_FILES = frozenset(
    {".ass", ".idx", ".jpeg", ".jpg", ".nfo", ".png", ".sfv", ".srt", ".sub", ".sup", ".txt"}
)
_SAMPLE = re.compile(r"(?<![a-z])sample(?![a-z])")
_RELEASE_MARKERS = (
    re.compile(r"(?<!\d)(19|20)\d\d(?!\d)"),
    re.compile(r"s\d\d(?!\d)|\d{4}[. _-]\d\d[. _-]\d\d"),
    re.compile(r"(?<!\d)\d{3,4}[pi](?![a-z])"),
)
_PARTIAL = (".!qb", ".part", ".parts", ".partial", ".tmp")
_BUSY_STATES = ("checking", "moving", "allocating", "dl", "metadl", "error", "missing", "unknown")

REASONS = {
    "library_copy_verified": "Your library has its own separate file for everything in this download.",
    "not_seeded_long_enough": "It has not seeded for the minimum time you set.",
    "not_complete": "qBittorrent is still downloading, checking or moving it, or reports a problem.",
    "recently_changed": "Files changed in the last 30 days, so another program may still use it.",
    "partial_files": "It contains unfinished files.",
    "no_import_record": "Sonarr and Radarr have no record of importing it, so it may be the only copy.",
    "not_in_library": "The library no longer has a file for a title in it, so it may be the only copy.",
    "unimported_files": "It holds files that were never imported, so they may exist nowhere else.",
    "contents_differ": "The files on disk are not exactly the files qBittorrent would delete.",
    "contents_not_checked": "Its files could not all be read or compared with qBittorrent.",
    "library_file_not_seen": "The library's file was not found on disk outside the download folders.",
    "used_by_plex": "Plex plays a file from this download folder.",
    "used_by_link": "A symbolic link points at it or at a folder it is in.",
    "inside_library": "It is inside a configured media library folder.",
    "plex_unavailable": "Plex could not be checked during the scan.",
    "links_not_fully_checked": "There were too many symbolic links to check them all.",
    "shared_with_torrent": "Another torrent may use the same files.",
    "other_client": "A qBittorrent connection is turned off in Settings, so it may still be seeding there.",
    "grabbed_not_imported": "Sonarr or Radarr grabbed it but has not imported it.",
    "changed_today": "Its files changed in the last day, so something may still be using it.",
    "managers_not_checked": "Sonarr and Radarr could not be fully checked, so they may know it.",
    "holds_library_file": "It may hold a file that Sonarr or Radarr uses as the library copy.",
    "not_one_release": "Its name does not look like one release, so it may hold other things.",
    "unsupported_name": "Its name contains characters that are unsafe in a command.",
}


# --- qBittorrent and Plex: fixed read-only endpoints -------------------------------------


@dataclass(frozen=True)
class Torrent:
    integration_id: int
    hash: str
    name: str
    parent: str
    # True when the torrent has no folder of its own and its files sit loose in the save path.
    loose: bool
    save_path: str
    complete: bool
    state: str
    ratio: float
    seeding_seconds: int
    # Only for loose torrents: every file, relative to the save path.
    files: tuple[str, ...] = ()

    @property
    def key(self) -> tuple[int, str]:
        return self.integration_id, self.hash


def integration_url(integration: Integration) -> str:
    from serversense.services.integrations import normalize_url

    return normalize_url(str(integration.config.get("url", "")))


def _secret(integration: Integration) -> str:
    encrypted = str(integration.config.get("api_key_encrypted", ""))
    return decrypt_secret(encrypted) if encrypted else ""


_TIMEOUT = httpx.Timeout(30, connect=5)


def qb_login(integration: Integration) -> dict[str, str]:
    """Return request headers for a session. Local-bypass setups need no credentials."""
    url = integration_url(integration)
    headers = {"Referer": url, "Accept": "application/json"}
    username = str(integration.config.get("username") or "")
    if not username:
        return headers
    response = http_requests.post(
        f"{url}/api/v2/auth/login",
        data={"username": username, "password": _secret(integration)},
        headers=headers,
        timeout=_TIMEOUT,
    )
    cookies = "; ".join(f"{name}={value}" for name, value in response.cookies.items())
    if response.text.strip().casefold().startswith("fail"):
        raise ValueError("qBittorrent rejected the username or password")
    return headers | ({"Cookie": cookies} if cookies else {})


def _number(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _posix(value: Any) -> str:
    # Windows clients report backslashes; both forms become plain components.
    text = str(value or "").replace("\\", "/").rstrip("/")
    return str(PurePosixPath(text)) if text else ""


def _components(path: str) -> tuple[str, ...]:
    """Comparable path components."""
    return tuple(part.casefold() for part in path.split("/") if part)


def _torrent(integration_id: int, raw: dict[str, Any]) -> Torrent:
    content = _posix(raw.get("content_path"))
    save = _posix(raw.get("save_path"))
    identity = str(raw.get("hash") or "").lower()
    if not identity.isalnum() or len(identity) not in {40, 64}:
        raise ValueError("qBittorrent returned an unexpected torrent list")
    loose = not content or content == save
    path = PurePosixPath(content or "/")
    if not loose and save and content.startswith(save.rstrip("/") + "/"):
        # A one-file torrent reports the file itself, even inside its own folder. The top
        # entry in the save path is what other torrents could share.
        path = PurePosixPath(save) / content[len(save.rstrip("/")) + 1 :].split("/")[0]
    return Torrent(
        integration_id=integration_id,
        hash=identity,
        name=path.name or str(raw.get("name") or ""),
        parent=str(path.parent),
        loose=loose,
        save_path=save,
        complete=_number(raw.get("progress")) >= 1,
        state=str(raw.get("state") or "unknown")[:40],
        ratio=round(_number(raw.get("ratio")), 2),
        seeding_seconds=int(_number(raw.get("seeding_time"))),
    )


def fetch_torrents(integration: Integration) -> list[Torrent]:
    """The complete torrent list, or an error: a partial list would misname files as unused."""
    headers = qb_login(integration)
    url = f"{integration_url(integration)}/api/v2/torrents/info"
    torrents: dict[str, Torrent] = {}
    for page in range(MAX_TORRENTS // TORRENT_PAGE + 1):
        payload = http_requests.get(
            url,
            params={"sort": "hash", "limit": TORRENT_PAGE, "offset": page * TORRENT_PAGE},
            headers=headers,
            timeout=_TIMEOUT,
        ).json()
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise ValueError("qBittorrent returned an unexpected torrent list")
        for raw in payload:
            item = _torrent(integration.id, raw)
            torrents[item.hash] = item
        if len(payload) < TORRENT_PAGE:
            break
    else:
        raise ValueError("qBittorrent has more torrents than ServerSense supports")
    loose = [item for item in torrents.values() if item.loose]
    if len(loose) > MAX_LOOSE_TORRENTS:
        raise ValueError("qBittorrent has more loose torrents than ServerSense supports")
    for item in loose:
        listed = _files(integration, headers, item.hash)
        if listed is None:
            del torrents[item.hash]
        else:
            torrents[item.hash] = replace(item, files=tuple(name for name, _, _ in listed))
    return list(torrents.values())


def _files(
    integration: Integration, headers: dict[str, str], identity: str
) -> list[tuple[str, int, bool]] | None:
    """A torrent's (path below the save path, size, selected) entries, or None once removed."""
    try:
        payload = http_requests.get(
            f"{integration_url(integration)}/api/v2/torrents/files",
            params={"hash": identity},
            headers=headers,
            timeout=_TIMEOUT,
        ).json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return None
        raise
    if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
        raise ValueError("qBittorrent returned an unexpected file list")
    files = [
        (_posix(raw.get("name")), int(_number(raw.get("size"))), _number(raw.get("priority")) > 0)
        for raw in payload
    ]
    return [entry for entry in files if ".pad" not in entry[0].split("/")]


def fetch_torrent_files(
    integration: Integration, hashes: Iterable[str]
) -> dict[str, list[tuple[str, int, bool]]]:
    """File lists for torrents that are otherwise safe. A missing entry proves nothing."""
    result: dict[str, list[tuple[str, int, bool]]] = {}
    deadline = time.monotonic() + MAX_NETWORK_SECONDS
    try:
        headers = qb_login(integration)
        for identity in hashes:
            if time.monotonic() > deadline:
                break
            files = _files(integration, headers, identity)
            if files is not None:
                result[identity] = files
    except _NETWORK_ERRORS as exc:
        logger.warning("qBittorrent file lists failed: %s", type(exc).__name__)
    return result


def _plex_get(integration: Integration, path: str, start: int | None = None) -> dict[str, Any]:
    headers = {"X-Plex-Token": _secret(integration), "Accept": "application/json"}
    if start is not None:
        headers |= {
            "X-Plex-Container-Start": str(start),
            "X-Plex-Container-Size": str(PLEX_PAGE),
        }
    payload = http_requests.get(
        f"{integration_url(integration)}/{path}", headers=headers, timeout=_TIMEOUT
    ).json()
    container = payload.get("MediaContainer") if isinstance(payload, dict) else None
    if not isinstance(container, dict):
        raise ValueError("Plex returned an unexpected response")
    return container


PlexFile = tuple[tuple[str, ...], int]


def fetch_plex_files(integration: Integration) -> list[PlexFile]:
    """Every file Plex plays, as (path components, size)."""
    used: list[PlexFile] = []
    parts = 0
    for section in _plex_get(integration, "library/sections").get("Directory") or []:
        kind = {"movie": 1, "show": 4}.get(str(section.get("type")))
        if kind is None:
            continue
        key = str(section.get("key") or "")
        if not key.isdigit():
            raise ValueError("Plex returned an unexpected response")
        start = 0
        while True:
            container = _plex_get(integration, f"library/sections/{key}/all?type={kind}", start)
            rows = container.get("Metadata") or []
            for row in rows:
                for media in row.get("Media") or []:
                    for part in media.get("Part") or []:
                        parts += 1
                        if parts > MAX_PLEX_PARTS:
                            raise ValueError("Plex has more files than ServerSense supports")
                        size = int(_number(part.get("size")))
                        used.append((_components(_posix(part.get("file"))), size))
            start += len(rows)
            total = int(_number(container.get("totalSize")))
            if not rows or (start >= total if total else len(rows) < PLEX_PAGE):
                if start < total:
                    raise ValueError("Plex returned an incomplete library")
                break
    return used


def test_connection(integration: Integration) -> dict[str, str]:
    if integration.provider == "qbittorrent":
        headers = qb_login(integration)
        response = http_requests.get(
            f"{integration_url(integration)}/api/v2/app/version", headers=headers, timeout=_TIMEOUT
        )
        return {"detail": f"Connected to qBittorrent {response.text.strip()[:40]}."}
    sections = _plex_get(integration, "library/sections").get("Directory") or []
    return {"detail": f"Connected to Plex with {len(sections)} libraries."}


# --- Observation during the disk scan ----------------------------------------------------


def _prefixes(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[: index + 1]) for index in range(len(parts))]


@dataclass
class Item:
    path: str
    bytes: int = 0
    unlinked_bytes: int = 0
    # (path inside the download, or "" when it is one file; apparent size)
    files: list[tuple[str, int]] = field(default_factory=list)
    newest: float = 0.0
    partial: bool = False
    # Something in it could not be read or recorded, so it is not fully known.
    incomplete: bool = False


class DownloadWatch:
    """Collects per-download evidence while the storage scan walks the disks."""

    def __init__(self, torrents: list[Torrent], library_sizes: set[int]) -> None:
        self.library_sizes = library_sizes
        # Two clients may use one container path for different folders, so keep them apart.
        self.parents: dict[tuple[int, str], set[str]] = defaultdict(set)
        for item in torrents:
            if not item.loose:
                self.parents[(item.integration_id, item.parent)].add(item.name)
        self.names = {name for names in self.parents.values() for name in names}
        self.volumes: list[str] = []
        self.directories: dict[tuple[int, str], str] = {}
        self.watched: set[str] = set()
        self.protected: set[str] = set()
        self.items: dict[str, Item] = {}
        self.item_files = 0
        self.library_files: dict[int, list[str]] = {}
        self.link_names: set[str] = set()
        self.link_targets: set[str] = set()
        self.link_tails: set[tuple[str, ...]] = set()
        self.links_truncated = False
        self.items_truncated = False
        self.search_incomplete = False

    def locate(self, volumes: Iterable[str], excluded: set[str], check: Callable[[], None]) -> None:
        """Find where each qBittorrent save folder is on disk.

        Containers see different paths, so a folder is recognized by its contents: the
        directory holding the most of that save folder's torrents is the match. A wrong match
        is harmless, because every file is later compared with qBittorrent's own list.
        """
        self.volumes = [str(volume).replace("\\", "/").rstrip("/") for volume in volumes]
        found: dict[str, set[str]] = defaultdict(set)
        children: dict[str, list[str]] = {}
        listed = attempts = 0

        def visit(path: str) -> None:
            nonlocal listed, attempts
            if path in children or (path and path.split("/")[0].casefold() in excluded):
                return
            names: dict[str, None] = {}
            children[path] = []
            for volume in self.volumes:
                check()
                if listed >= MAX_LISTED_DIRECTORIES or attempts >= MAX_LIST_ATTEMPTS:
                    self.search_incomplete = True
                    return
                attempts += 1
                try:
                    with os.scandir(os.path.join(volume, path)) as entries:
                        listed += 1
                        for entry in entries:
                            if entry.name in self.names:
                                found[entry.name].add(path)
                            elif entry.is_dir(follow_symlinks=False):
                                names[entry.name] = None
                except OSError:
                    continue
            children[path] = list(names)

        def rank(key: tuple[int, str]) -> list[tuple[int, int, str]]:
            check()
            hits = Counter(path for name in self.parents[key] for path in found.get(name, ()))
            tail = key[1].split("/")[::-1]
            ranked = []
            for path, count in hits.items():
                if not path:
                    continue
                common = 0
                for left, right in zip(path.split("/")[::-1], tail, strict=False):
                    if left != right:
                        break
                    common += 1
                ranked.append((count, common, path))
            return sorted(ranked, reverse=True)

        # First join the end of the client's path to a share; that is right almost always.
        visit("")
        shares = list(children[""])
        for _, parent in self.parents:
            parts = [part for part in parent.split("/") if part]
            for length in range(1, len(parts) + 1):
                suffix = "/".join(parts[-length:])
                for base in ["", *shares]:
                    visit(f"{base}/{suffix}" if base else suffix)
        unsettled = any(
            not (ranked := rank(key)) or ranked[0][0] * 2 < len(names)
            for key, names in self.parents.items()
        )
        if unsettled:
            queue = [(name, 1) for name in shares]
            for path, depth in queue:
                visit(path)
                if depth < 3:
                    queue += [(f"{path}/{name}", depth + 1) for name in children.get(path, [])]
        for key in self.parents:
            ranked = rank(key)
            # An even match cannot be told apart, so that save folder stays unmatched.
            if ranked and (len(ranked) == 1 or ranked[0][:2] != ranked[1][:2]):
                self.directories[key] = ranked[0][2]
        # A save folder inside another torrent's folder would hide that torrent.
        owned = {
            f"{path}/{name}" for key, path in self.directories.items() for name in self.parents[key]
        }
        self.directories = {
            key: path
            for key, path in self.directories.items()
            if not any(prefix in owned for prefix in _prefixes(path))
        }
        self.watched = set(self.directories.values())
        for path in self.watched:
            self.protected.update(_prefixes(path))

    def child_item(self, directory: str, name: str, item: str | None) -> str | None:
        """The download an entry belongs to, if any."""
        if item is not None:
            return item
        if directory not in self.watched:
            return None
        path = f"{directory}/{name}"
        return None if path in self.protected else path

    def observe(self, directory: str, name: str, item: str | None, info: Any, size: int) -> None:
        apparent = int(info.st_size)
        if item is None:
            if apparent in self.library_sizes:
                # A file in a folder named like a torrent is a download, not a library copy.
                if any(part in self.names for part in directory.split("/")):
                    return
                locations = self.library_files.setdefault(apparent, [])
                if len(locations) < 2:
                    locations.append(f"{directory}/{name}")
            return
        record = self._record(item)
        if record is None:
            return
        record.bytes += size
        record.newest = max(record.newest, float(info.st_mtime), float(info.st_ctime))
        if int(info.st_nlink) <= 1:
            record.unlinked_bytes += size
        if name.casefold().endswith(_PARTIAL):
            record.partial = True
        if len(record.files) >= MAX_FILES_PER_ITEM or self.item_files >= MAX_ITEM_FILES:
            record.incomplete = True
            return
        self.item_files += 1
        record.files.append((f"{directory}/{name}"[len(item) + 1 :], apparent))

    def _record(self, item: str) -> Item | None:
        record = self.items.get(item)
        if record is None:
            if len(self.items) >= MAX_WATCHED_ITEMS:
                self.items_truncated = True
                return None
            record = self.items[item] = Item(item)
        return record

    def unreadable(self, item: str | None) -> None:
        """Part of a download could not be read, so nothing may be concluded about it."""
        if item is not None and (record := self._record(item)):
            record.incomplete = True

    def observe_link(self, path: str) -> None:
        try:
            target = os.readlink(path).replace("\\", "/")
        except OSError:
            # An unreadable link could point anywhere, so nothing can be ruled out.
            self.links_truncated = True
            return
        if len(self.link_names) >= MAX_LINK_NAMES or len(self.link_targets) >= MAX_LINK_NAMES:
            self.links_truncated = True
            return
        self.note_link(path.replace("\\", "/"), target)

    def note_link(self, path: str, target: str) -> None:
        parts = [part for part in target.split("/") if part]
        self.link_names.update(parts)
        if not target.startswith("/"):
            target = f"{path.rpartition('/')[0]}/{target}"
        target = posixpath.normpath(target)
        relative = self._on_volume(target)
        if relative is not None:
            self.link_targets.add(relative)
        elif len(parts) >= 2:
            # A path as some container sees it: only its last folders can be compared.
            self.link_tails.add(tuple(parts[-2:]))

    def _on_volume(self, path: str) -> str | None:
        for volume in self.volumes:
            if path.startswith(volume + "/"):
                return path[len(volume) + 1 :]
        parts = path.split("/")
        return "/".join(parts[3:]) if parts[:2] == ["", "mnt"] and len(parts) > 3 else None

    def linked(self, path: str) -> bool:
        """Whether a symbolic link leads to this download or to a folder it is in."""
        return path.rpartition("/")[2] in self.link_names or any(
            prefix in self.link_targets
            or (prefix.count("/") and tuple(prefix.split("/")[-2:]) in self.link_tails)
            for prefix in _prefixes(path)
        )


# --- Preparing and judging ---------------------------------------------------------------


# Called with the step, how far it is (0 to 1), and what is done of what total.
Report = Callable[[str, float, int, int], None]


def _unreported(step: str, fraction: float, done: int, total: int) -> None:
    pass


@dataclass
class Context:
    clients: list[Integration]
    disabled_client: bool
    torrents: list[Torrent]
    managers: list[Integration]
    inventories: dict[int, dict[int, dict[str, Any]]]
    minimum_days: dict[int, int]
    plex: str
    plex_files: list[PlexFile]
    library_roots: list[str]
    library_mounts: list[str]
    unavailable: set[str]
    watch: DownloadWatch


def _client_disabled(db: Session) -> bool:
    statement = select(Integration.id).where(
        Integration.provider == "qbittorrent", Integration.enabled.is_(False)
    )
    return db.scalar(statement.limit(1)) is not None


def _integrations(db: Session, providers: tuple[str, ...]) -> list[Integration]:
    """Detached copies, usable for network work without a database transaction."""
    rows = db.scalars(
        select(Integration).where(
            Integration.enabled.is_(True), Integration.provider.in_(providers)
        )
    )
    return [
        Integration(id=row.id, provider=row.provider, name=row.name, config=dict(row.config))
        for row in rows
    ]


def minimum_seed_days(integration: Integration) -> int:
    value = integration.config.get("min_seed_days", DEFAULT_MIN_SEED_DAYS)
    return value if isinstance(value, int) and value >= 0 else DEFAULT_MIN_SEED_DAYS


def _library_roots(db: Session) -> tuple[list[str], list[str]]:
    """Library folders as paths below a share, and those mounted under another path."""
    row = db.get(Setting, "media_libraries")
    roots = row.value.get("roots") if row else None
    shares, mounts = [], []
    for root in roots if isinstance(roots, list) else []:
        path = _posix(root.get("path")) if isinstance(root, dict) else ""
        for prefix in ("/mnt/user/", "/mnt/user0/"):
            if path.startswith(prefix):
                shares.append(path[len(prefix) :])
                break
        else:
            if path:
                mounts.append(path)
    return shares, mounts


_NETWORK_ERRORS = (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError)


def prepare(db: Session) -> tuple[Context | None, str]:
    """Collect client evidence before the scan. Returns a context or a safe status."""
    clients = _integrations(db, ("qbittorrent",))
    if not clients:
        return None, "not_configured"
    managers = _integrations(db, ("sonarr", "radarr"))
    servers = _integrations(db, ("plex",))
    roots, mounts = _library_roots(db)
    disabled = _client_disabled(db)
    # A manager that is turned off may still know a download, so its silence proves nothing.
    unavailable = set(
        db.scalars(
            select(Integration.name).where(
                Integration.provider.in_(("sonarr", "radarr")), Integration.enabled.is_(False)
            )
        )
    )
    # No database transaction may stay open during network requests or the scan.
    db.commit()
    torrents: list[Torrent] = []
    for client in clients:
        try:
            torrents.extend(fetch_torrents(client))
        except _NETWORK_ERRORS as exc:
            logger.warning("qBittorrent collection failed: %s", type(exc).__name__)
            return None, "qbittorrent_unavailable"
    plex = "ready" if servers else "not_configured"
    plex_files: list[PlexFile] = []
    for server in servers:
        try:
            plex_files += fetch_plex_files(server)
        except _NETWORK_ERRORS as exc:
            logger.warning("Plex collection failed: %s", type(exc).__name__)
            plex = "unavailable"
    inventories: dict[int, dict[int, dict[str, Any]]] = {}
    for manager in managers:
        try:
            files = fetch_inventory(manager)
        except _NETWORK_ERRORS as exc:
            logger.warning("Media inventory for cleanup failed: %s", type(exc).__name__)
            unavailable.add(manager.name)
            continue
        inventories[manager.id] = {
            media_id: record for record in files.values() for media_id in record["media_ids"]
        }
    sizes = {
        int(record["bytes"])
        for inventory in inventories.values()
        for record in inventory.values()
        if record.get("bytes")
    }
    return (
        Context(
            clients=clients,
            disabled_client=disabled,
            torrents=torrents,
            managers=[item for item in managers if item.id in inventories],
            inventories=inventories,
            minimum_days={item.id: minimum_seed_days(item) for item in clients},
            plex=plex,
            plex_files=plex_files,
            library_roots=roots,
            library_mounts=mounts,
            unavailable=unavailable,
            watch=DownloadWatch(torrents, sizes),
        ),
        "ready",
    )


@dataclass
class _Record:
    media: set[tuple[int, int]] = field(default_factory=set)
    # What was imported, and the full path it was imported from.
    imports: list[tuple[tuple[int, int], tuple[str, ...]]] = field(default_factory=list)


def _distinctive(name: str) -> bool:
    """Whether a name identifies one release, unlike "01.mkv" or "Season 1"."""
    return sum(bool(pattern.search(name.casefold())) for pattern in _RELEASE_MARKERS) >= 2


def _history_sizes(managers: list[Integration]) -> list[int]:
    """How many history records each manager holds, for progress only."""
    from serversense.services.integrations import _integer, _request

    sizes = []
    for manager in managers:
        try:
            payload = _request(manager, "history", {"page": 1, "pageSize": 1})
            sizes.append(max(0, _integer(payload.get("totalRecords")) or 0))
        except _NETWORK_ERRORS:
            sizes.append(0)
    return sizes


def fetch_history(
    managers: list[Integration],
    hashes: set[str],
    names: set[str],
    unavailable: set[str],
    report: Report = _unreported,
) -> tuple[dict[str, _Record], dict[str, _Record], set[str]]:
    """What each download was imported for, by hash and by path, and every grabbed release."""
    from serversense.services.integrations import _integer, _mapping, _request

    by_hash: dict[str, _Record] = defaultdict(_Record)
    by_name: dict[str, _Record] = defaultdict(_Record)
    releases = {_release(name) for name in names}
    grabbed: set[str] = set()
    deadline = time.monotonic() + MAX_NETWORK_SECONDS
    sizes = _history_sizes(managers)
    everything, finished = sum(sizes), 0
    for manager, size in zip(managers, sizes, strict=True):
        seen = 0
        identity = "episodeId" if manager.provider == "sonarr" else "movieId"
        for page in range(1, MAX_HISTORY_PAGES + 1):
            if time.monotonic() > deadline:
                unavailable.add(manager.name)
                break
            try:
                payload = _request(
                    manager,
                    "history",
                    {
                        "page": page,
                        "pageSize": HISTORY_PAGE,
                        "sortKey": "date",
                        "sortDirection": "descending",
                    },
                )
                records = payload["records"]
                if not isinstance(records, list):
                    raise ValueError("unexpected history")
            except _NETWORK_ERRORS as exc:
                # Every file needs its own import record, so missing history means review.
                logger.warning("Media history for cleanup failed: %s", type(exc).__name__)
                unavailable.add(manager.name)
                break
            for raw in records:
                if not isinstance(raw, dict):
                    continue
                event = str(raw.get("eventType") or "").casefold()
                if event not in {"grabbed", "downloadfolderimported"}:
                    continue
                media_id = _integer(raw.get(identity))
                if not media_id:
                    continue
                if event == "grabbed":
                    title = _release(str(raw.get("sourceTitle") or ""))
                    if title in releases:
                        grabbed.add(title)
                media = (manager.id, media_id)
                dropped = _components(_posix(_mapping(raw.get("data")).get("droppedPath")))
                targets = []
                download = str(raw.get("downloadId") or "").lower()
                if download in hashes:
                    targets.append(by_hash[download])
                targets += [by_name[name] for name in set(dropped) & names]
                for target in targets:
                    target.media.add(media)
                    if event == "downloadfolderimported" and dropped:
                        target.imports.append((media, dropped))
            seen += len(records)
            if everything:
                read = finished + min(seen, size)
                report("history", read / everything, read, everything)
            if len(records) < HISTORY_PAGE:
                break
        else:
            unavailable.add(manager.name)
        finished += size
    return by_hash, by_name, grabbed


def _named_evidence(record: _Record, path: str) -> _Record:
    """Imports from this exact download, for one that no import names by hash."""
    parts = _components(path)
    name, parent = parts[-1], parts[-2] if len(parts) > 1 else ""
    result = _Record()
    for media, dropped in record.imports:
        index = dropped.index(name)
        same_parent = index > 0 and dropped[index - 1] == parent and len(name) >= 12
        if _distinctive(name) or same_parent:
            result.media.add(media)
            result.imports.append((media, dropped))
    return result


def _all_imported(item: Item, evidence: _Record) -> bool:
    """Whether every file that matters was itself imported."""
    name = PurePosixPath(item.path).name
    imported = {dropped for _, dropped in evidence.imports}
    final = {dropped[-1] for dropped in imported}
    bases = Counter(_components(f"{name}/{relative}")[-1] for relative, _ in item.files)
    matched, others = [], []
    for relative, size in item.files:
        parts = _components(f"{name}/{relative}")
        exact = any(dropped[-len(parts) :] == parts for dropped in imported)
        # The manager may see another folder name, but a repeated file name proves nothing.
        if exact or (parts[-1] in final and bases[parts[-1]] == 1):
            matched.append(size)
        else:
            others.append((parts, size))
    if not matched:
        return False
    small = 0
    for parts, size in others:
        extension = os.path.splitext(parts[-1])[1]
        if extension in _SIDE_FILES:
            continue
        if (
            extension in _VIDEO
            and any(_SAMPLE.search(part) for part in parts[1:])
            and size <= min(SAMPLE_BYTES, max(matched) // 5)
        ):
            continue
        if size >= UNEXPLAINED_FILE_BYTES:
            return False
        small += size
    return small <= UNEXPLAINED_TOTAL_BYTES


def _release(name: str) -> str:
    stem, extension = os.path.splitext(name)
    return (stem if extension.lower() in _VIDEO else name).casefold()


class _TorrentIndex:
    """Finds torrents that may use a download's files without being its known owner."""

    def __init__(self, torrents: list[Torrent]) -> None:
        self.mentions: dict[str, set[tuple[int, str]]] = defaultdict(set)
        self.names: dict[str, set[tuple[int, str]]] = defaultdict(set)
        for torrent in torrents:
            paths = [torrent.save_path, *torrent.files]
            if not torrent.loose:
                paths = [torrent.parent, torrent.name]
                self.names[torrent.name.casefold()].add(torrent.key)
            for path in paths:
                for part in _components(path):
                    self.mentions[part].add(torrent.key)

    def shared(self, path: str, owners: list[Torrent]) -> bool:
        keys = {owner.key for owner in owners}
        if len({owner.integration_id for owner in owners}) > 1:
            return True
        *folders, name = _components(path)
        for owner in owners:
            folders += _components(owner.parent)
        return bool(self.mentions.get(name, set()) - keys) or any(
            self.names.get(folder, set()) - keys for folder in folders
        )


def _contents_reason(
    item: Item, owners: list[Torrent], lists: dict[str, list[tuple[str, int, bool]]]
) -> str | None:
    """Compare the files on disk with exactly what qBittorrent would delete."""
    name = PurePosixPath(item.path).name
    disk = dict(item.files)
    known: set[str] = set()
    for owner in owners:
        files = lists.get(owner.hash)
        if not files:
            return "contents_not_checked"
        selected = 0
        for path, size, wanted in files:
            top, _, relative = path.partition("/")
            if top != name:
                return "contents_differ"
            known.add(relative)
            if wanted:
                selected += 1
                if disk.get(relative) != size:
                    return "contents_differ"
        if not selected:
            return "contents_differ"
    extra = [size for relative, size in item.files if relative not in known]
    return "contents_differ" if any(size >= UNEXPLAINED_FILE_BYTES for size in extra) else None


class _PlexIndex:
    def __init__(self, files: list[PlexFile]) -> None:
        self.files: dict[str, list[tuple[str, int]]] = defaultdict(list)
        self.folders: set[str] = set()
        for parts, size in files:
            if parts:
                self.files[parts[-1]].append((parts[-2] if len(parts) > 1 else "", size))
                self.folders.update(parts[:-1])

    def plays(self, item: Item, library: Iterable[str]) -> bool:
        """Whether Plex plays a file of this download rather than the library's own copy."""
        parts = _components(item.path)
        folders = {part for path in library for part in _components(path)[:-1]}
        copies = {_components(path)[-2:] for path in library}
        if parts[-1] in self.folders and parts[-1] not in folders:
            return True
        for relative, size in item.files:
            *above, base = [*parts, *_components(relative)]
            own = above[-1] if above else ""
            for parent, played in self.files.get(base, []):
                if (parent, base) in copies and parent != own:
                    continue
                if parent == own or played in (0, size):
                    return True
        return False


def _inside_mount(path: str, mounts: list[str]) -> bool:
    """Whether a library folder mounted under another path contains this download."""
    parts = path.split("/")
    return any(
        parts[-1] in mount.split("/")
        or any(os.path.lexists(os.path.join(mount, *parts[index:])) for index in range(len(parts)))
        for mount in mounts
    )


def _torrent_reasons(torrents: list[Torrent], minimum_days: dict[int, int]) -> list[str]:
    reasons = []
    for torrent in torrents:
        state = torrent.state.casefold()
        if not torrent.complete or any(
            state.startswith(word) or state.endswith(word) for word in _BUSY_STATES
        ):
            reasons.append("not_complete")
        days = minimum_days.get(torrent.integration_id, DEFAULT_MIN_SEED_DAYS)
        if torrent.seeding_seconds < days * 86400:
            reasons.append("not_seeded_long_enough")
    return reasons


def _safe_text(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return value.isprintable()


def _display(value: str) -> str:
    text = value.encode("utf-8", "replace").decode("utf-8")
    return "".join(char if char.isprintable() else "?" for char in text)[:240]


def _overlaps(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/") or root.startswith(path + "/")


# What is allowed against a leftover. Any other objection keeps it in review.
_LEFTOVER_REASONS = frozenset({"no_import_record", "recently_changed"})


def _leftover_objections(
    context: Context, item: Item, unavailable: set[str], grabbed: set[str], now: datetime
) -> list[str]:
    """Reasons an unknown download may still be in use or be more than one download."""
    reasons = []
    # Unread managers cannot be said to have no record of it.
    if unavailable or not context.managers:
        reasons.append("managers_not_checked")
    if _release(PurePosixPath(item.path).name) in grabbed:
        reasons.append("grabbed_not_imported")
    if now.timestamp() - item.newest < LEFTOVER_MIN_AGE_DAYS * 86400:
        reasons.append("changed_today")
    if any(
        size in context.watch.library_sizes and not context.watch.library_files.get(size)
        for _, size in item.files
    ):
        reasons.append("holds_library_file")
    folders = {relative.split("/")[0] for relative, _ in item.files if "/" in relative}
    # "tv-1080p" is a category, and several releases inside one folder are several downloads.
    if (
        not _distinctive(PurePosixPath(item.path).name)
        or sum(_distinctive(folder) for folder in folders) >= 2
    ):
        reasons.append("not_one_release")
    if _inside_mount(item.path, context.library_mounts):
        reasons.append("inside_library")
    return reasons


def _location(clients: Iterable[Integration], torrent: Torrent) -> list[str]:
    """What must stay the same for a torrent to still mean the scanned files."""
    url = next((integration_url(item) for item in clients if item.id == torrent.integration_id), "")
    return [url, torrent.parent, torrent.name]


def finish(
    context: Context, now: datetime | None = None, report: Report = _unreported
) -> dict[str, Any]:
    """Judge every watched download that holds space of its own."""
    now = now or datetime.now(UTC)
    watch = context.watch
    owners: dict[str, list[Torrent]] = defaultdict(list)
    for torrent in context.torrents:
        directory = watch.directories.get((torrent.integration_id, torrent.parent))
        if directory and not torrent.loose:
            owners[f"{directory}/{torrent.name}"].append(torrent)
    index = _TorrentIndex(context.torrents)
    plex = _PlexIndex(context.plex_files)
    unavailable = set(context.unavailable)
    records = [item for item in watch.items.values() if item.unlinked_bytes >= MIN_ITEM_BYTES]
    by_hash, by_name, grabbed = fetch_history(
        context.managers,
        {torrent.hash for item in records for torrent in owners.get(item.path, [])},
        {PurePosixPath(item.path).name.casefold() for item in records},
        unavailable,
        report,
    )
    report("judging", 0.0, 0, 0)
    results: list[dict[str, Any]] = []
    candidates: list[tuple[dict[str, Any], Item, list[Torrent]]] = []
    for item in records:
        name = PurePosixPath(item.path).name
        torrents = owners.get(item.path, [])
        reasons: list[str] = []
        if torrents:
            reasons += _torrent_reasons(torrents, context.minimum_days)
        else:
            if now.timestamp() - item.newest < ORPHAN_MIN_AGE_DAYS * 86400:
                reasons.append("recently_changed")
        if context.disabled_client:
            reasons.append("other_client")
        if index.shared(item.path, torrents):
            reasons.append("shared_with_torrent")
        if item.partial:
            reasons.append("partial_files")
        if item.incomplete:
            reasons.append("contents_not_checked")
        elif len({relative for relative, _ in item.files}) != len(item.files):
            # Two disks hold the same path, so a share shows only one of the files.
            reasons.append("contents_differ")
        evidence = _Record()
        for torrent in torrents:
            found = by_hash.get(torrent.hash)
            if found:
                evidence.media |= found.media
                evidence.imports += found.imports
        if not evidence.imports and (named := by_name.get(name.casefold())):
            named = _named_evidence(named, item.path)
            evidence.media |= named.media
            evidence.imports += named.imports
        library: dict[str, int] = {}
        titles: list[str] = []
        if not evidence.imports:
            reasons.append("no_import_record")
        elif not _all_imported(item, evidence):
            reasons.append("unimported_files")
        for manager_id, media_id in sorted(evidence.media):
            record = context.inventories.get(manager_id, {}).get(media_id)
            if record is None:
                reasons.append("not_in_library")
                continue
            title = str(record.get("series") or record.get("title") or "")
            if title and title not in titles:
                titles.append(title)
            size = int(record.get("bytes") or 0)
            locations = watch.library_files.get(size, [])
            # Two files of one exact size cannot be told apart, so neither proves anything.
            if len(locations) != 1:
                reasons.append("library_file_not_seen")
            else:
                library[locations[0]] = size
        if plex.plays(item, library):
            reasons.append("used_by_plex")
        if context.plex == "unavailable":
            reasons.append("plex_unavailable")
        if watch.linked(item.path):
            reasons.append("used_by_link")
        if watch.links_truncated:
            reasons.append("links_not_fully_checked")
        if any(_overlaps(item.path, root) for root in context.library_roots) or (
            not reasons and _inside_mount(item.path, context.library_mounts)
        ):
            reasons.append("inside_library")
        usable = all(_safe_text(value) for value in (item.path, *library))
        if not usable:
            reasons.append("unsupported_name")
        leftover = (
            not torrents and "no_import_record" in reasons and _LEFTOVER_REASONS.issuperset(reasons)
        )
        if leftover and (
            objections := _leftover_objections(context, item, unavailable, grabbed, now)
        ):
            leftover = False
            reasons = objections + reasons
        entry: dict[str, Any] = {
            "id": hashlib.sha256(item.path.encode("utf-8", "replace")).hexdigest()[:20],
            "name": _display(name),
            # Exact for a command, or a harmless placeholder when it can never be used.
            "path": item.path if usable else _display(item.path),
            "titles": [_display(title) for title in titles[:3]],
            "reasons": list(dict.fromkeys(reasons)),
            "leftover": leftover,
            "unchanged_days": max(0, int((now.timestamp() - item.newest) // 86400)),
            "in_qbittorrent": bool(torrents),
            "reclaimable_bytes": item.unlinked_bytes,
            "file_count": len(item.files),
            "apparent_bytes": sum(size for _, size in item.files),
            "seeding_days": (
                min(torrent.seeding_seconds for torrent in torrents) // 86400 if torrents else None
            ),
            "ratio": min(torrent.ratio for torrent in torrents) if torrents else None,
            "integration_id": torrents[0].integration_id if torrents else None,
            "hashes": sorted(torrent.hash for torrent in torrents),
            # Where each torrent kept these files, because qBittorrent deletes wherever it
            # points when asked, not where the scan looked.
            "locations": {
                torrent.hash: _location(context.clients, torrent) for torrent in torrents
            },
            "library": [[path, size] for path, size in sorted(library.items())] if usable else [],
        }
        results.append(entry)
        if torrents and not reasons:
            candidates.append((entry, item, torrents))
    # Only downloads with no other objection need their file lists fetched.
    total_hashes = sum(len(row[0]["hashes"]) for row in candidates)
    asked = 0

    def asking(identities: list[str]) -> Iterator[str]:
        nonlocal asked
        for identity in identities:
            report("files", asked / total_hashes, asked, total_hashes)
            asked += 1
            yield identity

    for client in context.clients:
        mine = [row for row in candidates if row[0]["integration_id"] == client.id]
        if not mine:
            continue
        lists = fetch_torrent_files(
            client, asking([identity for row in mine for identity in row[0]["hashes"]])
        )
        for entry, item, torrents in mine:
            if reason := _contents_reason(item, torrents, lists):
                entry["reasons"] = [reason]
    for entry in results:
        entry["safe"] = not entry["reasons"]
        entry["reasons"] = entry["reasons"] or ["library_copy_verified"]
    results.sort(
        key=lambda entry: (
            not entry["safe"],
            not entry["leftover"],
            -int(entry["reclaimable_bytes"]),
        )
    )

    def total(rows: list[dict[str, Any]]) -> dict[str, int]:
        return {"count": len(rows), "bytes": sum(int(row["reclaimable_bytes"]) for row in rows)}

    review: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unproven = [entry for entry in results if not entry["safe"] and not entry["leftover"]]
    for entry in unproven:
        review[entry["reasons"][0]].append(entry)
    review_reasons: list[dict[str, Any]] = [
        {"reason": reason, **total(rows)} for reason, rows in review.items()
    ]
    review_reasons.sort(key=lambda entry: -int(entry["bytes"]))
    return {
        "status": "ready",
        "plex": context.plex,
        "torrent_count": len(context.torrents),
        "unmatched_torrents": sum(
            1
            for item in context.torrents
            if item.loose or (item.integration_id, item.parent) not in watch.directories
        ),
        "safe": total([entry for entry in results if entry["safe"]]),
        "leftover": total([entry for entry in results if entry["leftover"]]),
        "review": total(unproven),
        "not_in_qbittorrent": total([entry for entry in results if not entry["in_qbittorrent"]]),
        "review_reasons": review_reasons,
        "unavailable_managers": sorted(_display(name) for name in unavailable),
        "search_incomplete": watch.search_incomplete,
        "truncated": watch.items_truncated or len(results) > MAX_STORED_ITEMS,
        "items": results[:MAX_STORED_ITEMS],
    }


# --- Presentation ------------------------------------------------------------------------

GUIDANCE = {
    "not_configured": (
        "Add qBittorrent under Settings, Integrations, then run Scan now to see which "
        "downloads can be removed."
    ),
    "qbittorrent_unavailable": (
        "qBittorrent could not be read during the last scan. Test the connection under "
        "Settings, Integrations, then run Scan now."
    ),
    "failed": "Downloads could not be checked during the last scan. Run Scan now again.",
    "pending": "Run Scan now to check downloads.",
}
NOTE = (
    "Safe means qBittorrent reports the download complete and seeded for the minimum time, "
    "Sonarr or Radarr imported every file that matters in it and still has a file for every "
    "title, the files on disk match what qBittorrent would delete, and the scan saw "
    "each of those library files on disk as a separate file. Reclaimable size is only the part "
    "no hardlink shares. A safe download with in_qbittorrent false is not seeded by any "
    "connected qBittorrent, so it has no seed time or ratio; in place of seeding, its files must "
    f"have gone unchanged for {ORPHAN_MIN_AGE_DAYS} days, with the same import and library "
    "checks. Such a download is in review until then and first appears as safe on the first scan "
    f"after it reaches {ORPHAN_MIN_AGE_DAYS} days, so compare its unchanged_days with that. "
    "These results are the last completed scan only; earlier scans are not kept, so do not say "
    "what they listed. When these results are present the lookup worked: say what they lack, "
    "never that a lookup failed or is unavailable. Leftovers are not proven safe: no connected qBittorrent, Sonarr or "
    "Radarr knows them, so each may be the only copy or in use by an app that is not "
    "connected, and only the administrator can decide. You cannot delete anything: the administrator does that "
    "on the Storage page. Never write or suggest a deletion command in an answer."
)
PLEX_NOTES = {
    "ready": "Plex was checked: no safe download is a file Plex plays.",
    "not_configured": (
        "Plex is not connected, so a Plex library that points directly at a download folder "
        "would not be noticed."
    ),
    "unavailable": "Plex could not be checked, so nothing is marked safe.",
}
_PUBLIC_FIELDS = (
    "id",
    "name",
    "titles",
    "safe",
    "in_qbittorrent",
    "unchanged_days",
    "reclaimable_bytes",
    "file_count",
    "seeding_days",
    "ratio",
)


def public_view(
    data: dict[str, Any] | None, safe_limit: int, review_limit: int, name: str = ""
) -> dict[str, Any]:
    """Results without paths, hashes or client identities.

    A name keeps only the listed downloads whose name contains it; totals stay complete.
    """
    downloads = (data or {}).get("downloads")
    if not isinstance(downloads, dict) or downloads.get("status") != "ready":
        status = str((downloads or {}).get("status") or "pending")
        return {"status": status, "guidance": GUIDANCE.get(status, GUIDANCE["failed"])}
    items = [
        {key: item.get(key) for key in _PUBLIC_FIELDS}
        | {"reasons": [REASONS.get(reason, reason) for reason in item.get("reasons", [])]}
        for item in downloads.get("items", [])
    ]
    leftover_ids = {item["id"] for item in downloads.get("items", []) if item.get("leftover")}
    wanted = name.strip().casefold()
    matches: dict[str, int] = {}
    if wanted:
        items = [item for item in items if wanted in str(item["name"]).casefold()]
        matches = {"name_matches": len(items)}
    safe = [item for item in items if item["safe"]]
    leftover = [item for item in items if item["id"] in leftover_ids]
    review = [item for item in items if not item["safe"] and item["id"] not in leftover_ids]
    return {
        "status": "ready",
        "safe": downloads["safe"],
        "leftover": downloads.get("leftover", {"count": 0, "bytes": 0}),
        "review": downloads["review"],
        "not_in_qbittorrent": downloads["not_in_qbittorrent"],
        "review_reasons": [
            row | {"reason": REASONS.get(row["reason"], row["reason"])}
            for row in downloads["review_reasons"]
        ],
        "plex": downloads["plex"],
        "plex_note": PLEX_NOTES.get(downloads["plex"], ""),
        "torrent_count": downloads["torrent_count"],
        "unmatched_torrents": downloads["unmatched_torrents"],
        "unavailable_managers": downloads.get("unavailable_managers", []),
        "search_incomplete": bool(downloads.get("search_incomplete")),
        "truncated": bool(downloads["truncated"]),
        "note": NOTE,
        "safe_items": safe[:safe_limit],
        "leftover_items": leftover[:safe_limit],
        "review_items": review[:review_limit],
    } | matches


# --- Command for the administrator -------------------------------------------------------


def _quote(value: str) -> str:
    """Single-quote for bash. "!" is written as an escape so history expansion cannot fire."""
    if not _safe_text(value):
        raise ValueError("A name contains characters that are unsafe in a command")
    return "'" + value.replace("'", "'\\''").replace("!", "'$'\\x21''") + "'"


_SCRIPT_HEAD = r"""bash <<'SERVERSENSE_END'
# Written by ServerSense. Nothing is deleted until you type DELETE.
main() {
set -u
check() {
  local p="$1" want="$3" have; shift 3
  case "$p" in /mnt/user/*/*) ;; *) echo "SKIP unexpected path: $p"; return 1;; esac
  [ -e "$p" ] || { echo "SKIP already gone: $p"; return 1; }
  [ -L "$p" ] && { echo "SKIP is a link: $p"; return 1; }
  [ "$*" = LEFTOVER ] || [ $# -ge 2 ] || { echo "SKIP no library copy listed: $p"; return 1; }
  have="$(find "$p" -type f -printf '%s\n' | awk '{n++; s+=$1} END {printf "%d:%.0f", n, s}')"
  [ "$have" = "$want" ] || { echo "SKIP files changed since the scan: $p"; return 1; }
  while [ $# -ge 2 ]; do
    case "$1" in "$p"|"$p"/*) echo "SKIP library copy is inside it: $p"; return 1;; esac
    [ -f "$1" ] && [ "$(stat -c %s -- "$1")" = "$2" ] || { echo "SKIP library copy missing or changed: $1"; return 1; }
    [ "$1" -ef "$p" ] && { echo "SKIP same file as the library: $p"; return 1; }
    shift 2
  done
  return 0
}
"""
_SCRIPT_REVIEW = r"""show() { check "$@" && { echo "OK   $1"; ready=$((ready+1)); }; }
ready=0; removed=0
items show
echo
echo "$ready of __COUNT__ downloads passed the check. __NOTICE__"
[ "$ready" -gt 0 ] || return 0
printf 'Type DELETE to permanently remove them: '
answer=; read -r answer </dev/tty
[ "$answer" = DELETE ] || { echo "Nothing was deleted."; return 0; }
"""
_NOTICES = {
    False: "Library files are not touched.",
    True: "WARNING: no library copy was found. These may be your only copies.",
}
_SCRIPT_QBITTORRENT = r"""URL=__URL__
NAME=__USER__
printf 'qBittorrent address [%s]: ' "$URL"; read -r typed </dev/tty; URL="${typed:-$URL}"; URL="${URL%/}"
jar="$(mktemp)"; trap 'rm -f "$jar"' EXIT
if [ -n "$NAME" ]; then
  printf 'qBittorrent password for %s: ' "$NAME"; read -rs secret </dev/tty; echo
  reply="$(printf %s "$secret" | curl -sS -f -m 30 -c "$jar" -H "Referer: $URL" --data-urlencode "username=$NAME" --data-urlencode password@- "$URL/api/v2/auth/login")" || { echo "Could not sign in to qBittorrent. Nothing was deleted."; return 1; }
  case "$reply" in Fail*) echo "qBittorrent rejected the password. Nothing was deleted."; return 1;; esac
fi
curl -sS -f -m 30 -o /dev/null -b "$jar" -H "Referer: $URL" "$URL/api/v2/app/version" || { echo "Could not reach qBittorrent. Nothing was deleted."; return 1; }
remove() {
  check "$@" || return 0
  if curl -sS -f -m 60 -o /dev/null -b "$jar" -H "Referer: $URL" --data-urlencode "hashes=$2" --data-urlencode "deleteFiles=true" "$URL/api/v2/torrents/delete"; then
    echo "REMOVED $1"; removed=$((removed+1))
  else echo "FAILED  $1"; fi
}
"""
_SCRIPT_FILES = r"""remove() {
  check "$@" || return 0
  if rm -rf -- "$1"; then echo "REMOVED $1"; removed=$((removed+1)); else echo "FAILED  $1"; fi
}
"""
_SCRIPT_TAIL = """if [ "$answer" = DELETE ]; then items remove; fi
echo "$removed downloads removed. Run Scan now in ServerSense to refresh its results."
}
main
SERVERSENSE_END
"""


def _line(item: dict[str, Any], leftover: bool = False) -> str:
    values = [f"/mnt/user/{item['path']}", "|".join(item["hashes"]) or "-"]
    values.append(f"{int(item['file_count'])}:{int(item['apparent_bytes'])}")
    for path, size in item["library"]:
        values += [f"/mnt/user/{path}", str(int(size))]
    if leftover:
        values.append("LEFTOVER")
    return '  "$1" ' + " ".join(_quote(value) for value in values)


def _batches(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    batches: list[list[dict[str, Any]]] = []
    length = 0
    for item in items:
        size = len(_line(item))
        if (
            not batches
            or len(batches[-1]) >= MAX_COMMAND_ITEMS
            or length + size > MAX_COMMAND_CHARS
        ):
            batches.append([])
            length = 0
        batches[-1].append(item)
        length += size
    return batches


def _script(items: list[dict[str, Any]], client: Integration | None, leftover: bool = False) -> str:
    lines = [_line(item, leftover) for item in items]
    body = "items() {\n" + "\n".join(lines) + "\n}\n"
    script = _SCRIPT_HEAD + body + _SCRIPT_REVIEW.replace("__COUNT__", str(len(items)))
    script = script.replace("__NOTICE__", _NOTICES[leftover])
    if client is None:
        return script + _SCRIPT_FILES + _SCRIPT_TAIL
    connect = _SCRIPT_QBITTORRENT.replace("__URL__", _quote(integration_url(client))).replace(
        "__USER__", _quote(str(client.config.get("username") or ""))
    )
    return script + connect + _SCRIPT_TAIL


def choose(
    data: dict[str, Any], captured: datetime | None, scan_path: str, ids: list[str]
) -> list[dict[str, Any]]:
    """The selected downloads, only if a recent scan listed every one as safe or a leftover."""
    if scan_path not in {"/mnt", "/mnt/user"}:
        raise ValueError("Removing downloads needs the storage scan path to be /mnt or /mnt/user")
    if captured is None or datetime.now(UTC) - captured > MAX_COMMAND_SCAN_AGE:
        raise ValueError("The last scan is more than two days old. Run Scan now first")
    stored = {
        item["id"]: item
        for item in (data.get("downloads") or {}).get("items", [])
        if item["safe"] or item.get("leftover")
    }
    chosen = [stored[identity] for identity in dict.fromkeys(ids) if identity in stored]
    if not chosen or len(chosen) != len(set(ids)):
        raise ValueError("Some selected downloads can no longer be selected. Refresh the page")
    if any(item["hashes"] and not item.get("locations") for item in chosen):
        raise ValueError("ServerSense was updated since the last scan. Run Scan now first")
    return chosen


class LiveCheck:
    """qBittorrent as it is now, to confirm nothing about a download changed since the scan."""

    def __init__(
        self, clients: dict[int, Integration], disabled: bool, torrents: list[Torrent]
    ) -> None:
        self.clients = clients
        self.disabled = disabled
        self.minimum = {item.id: minimum_seed_days(item) for item in clients.values()}
        self.by_key = {torrent.key: torrent for torrent in torrents}
        self.index = _TorrentIndex(torrents)

    def owners(self, item: dict[str, Any]) -> list[Torrent] | None:
        """The download's torrents, none for one outside qBittorrent, or None if it changed."""
        keys = [(item["integration_id"], identity) for identity in item["hashes"]]
        owners = [self.by_key[key] for key in keys if key in self.by_key]
        # Any torrent added to, removed from or changed on this download needs a new scan.
        valid = (
            len(owners) == len(keys)
            and all(
                _location(self.clients.values(), owner) == item["locations"].get(owner.hash)
                for owner in owners
            )
            and not self.index.shared(item["path"], owners)
            and not _torrent_reasons(owners, self.minimum)
            and not self.disabled
        )
        return owners if valid else None


def live_check(db: Session) -> LiveCheck:
    clients = {item.id: item for item in _integrations(db, ("qbittorrent",))}
    disabled = _client_disabled(db)
    db.commit()
    if not clients:
        raise ValueError("qBittorrent is not connected")
    live: list[Torrent] = []
    for client in clients.values():
        live.extend(fetch_torrents(client))
    return LiveCheck(clients, disabled, live)


def build_commands(
    db: Session, data: dict[str, Any], captured: datetime | None, scan_path: str, ids: list[str]
) -> dict[str, Any]:
    """Write commands for selected safe or leftover downloads after checking qBittorrent again."""
    chosen = choose(data, captured, scan_path, ids)
    live = live_check(db)
    groups: dict[int | str | None, list[dict[str, Any]]] = defaultdict(list)
    skipped = 0
    for item in chosen:
        owners = live.owners(item)
        if owners is not None:
            unowned = "leftover" if item.get("leftover") else None
            groups[owners[0].integration_id if owners else unowned].append(item)
        else:
            skipped += 1
    commands = [
        {
            "kind": ("qbittorrent" if isinstance(key, int) else "leftovers" if key else "files"),
            "count": len(rows),
            "bytes": sum(int(row["reclaimable_bytes"]) for row in rows),
            "command": _script(
                rows,
                live.clients[key] if isinstance(key, int) else None,
                leftover=key == "leftover",
            ),
        }
        for key, chunk in groups.items()
        for rows in _batches(chunk)
    ]
    return {"commands": commands, "skipped": skipped}
