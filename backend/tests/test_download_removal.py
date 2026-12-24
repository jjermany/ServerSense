import copy
import os
import shutil
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from test_download_cleanup import World, _hash, _item, _torrent, _write

from serversense.db import Base
from serversense.models import Integration, Setting
from serversense.services import download_cleanup, download_removal, share_usage
from serversense.services.tools import TOOLS

FILM = "Film.2016.1080p"
SHOW = "Show.S08.1080p-GRP"


class Inline:
    """Runs the removal before ``start`` returns, so a test can look at the result."""

    def __init__(self, target: Callable[..., None], args: tuple[Any, ...], **_: Any) -> None:
        self.target, self.args = target, args

    def start(self) -> None:
        self.target(*self.args)


class Setup:
    """A scanned server with one torrent, one safe file and one leftover."""

    def __init__(self, tmp_path: Path, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp_path / "mnt" / "user"
        self.root.mkdir(parents=True)
        self.db = db
        self.world = World(self.root, db, monkeypatch)
        self.downloads = self.root / "data/complete/movies"
        self.library = self.root / "data/media/movies"
        self.requests: list[dict[str, str]] = []
        self.on_delete: Callable[[], None] = lambda: shutil.rmtree(self.downloads / "Anchor")
        monkeypatch.setattr(download_removal, "USER_SHARES", str(self.root))
        monkeypatch.setattr(download_removal, "WAIT_SECONDS", 0)
        monkeypatch.setattr(download_removal, "POLL_SECONDS", 0)
        monkeypatch.setattr(download_removal.threading, "Thread", Inline)
        monkeypatch.setattr(download_removal, "SessionLocal", lambda: Session(db.get_bind()))
        monkeypatch.setattr(share_usage, "can_delete_files", lambda: True)
        # The scanned path is a temporary folder; the real check has its own test.
        choose = download_cleanup.choose
        monkeypatch.setattr(
            download_cleanup,
            "choose",
            lambda data, captured, _path, ids: choose(data, captured, "/mnt", ids),
        )

        def post(url: str, data: dict[str, str], **_: Any) -> httpx.Response:
            assert url == "http://qb:1/api/v2/torrents/delete"
            self.requests.append(data)
            self.on_delete()
            return httpx.Response(200, request=httpx.Request("POST", url))

        monkeypatch.setattr(download_removal.http_requests, "post", post)
        self.world.movie(1, "Anchor", 9000, 20_000)
        self.world.movie(2, FILM, 9100, 20_100)
        self.world.torrents.pop()
        _write(self.downloads / SHOW / "e1.mkv", 9200)
        monkeypatch.setattr(download_cleanup, "ORPHAN_MIN_AGE_DAYS", -1)
        monkeypatch.setattr(download_cleanup, "LEFTOVER_MIN_AGE_DAYS", -1)
        self.result = self.world.scan()
        self.allow()

    def allow(self, access: str = "allow_delete") -> None:
        share_usage._write(self.db, share_usage.FILE_ACCESS_KEY, {"mode": access})
        self.db.commit()

    def ids(self, *names: str) -> list[str]:
        return [_item(self.result, name)["id"] for name in names]

    def delete(self, *names: str) -> dict[str, Any]:
        download_removal.start(self.db, self.ids(*names), "DELETE")
        self.db.expire_all()
        return download_removal.status(self.db)

    def reasons(self, *names: str) -> list[str]:
        """Delete, and return why each download was skipped."""
        return [item["reason"] for item in self.delete(*names)["skipped"]]


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Setup:
    engine = create_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield Setup(tmp_path, session, monkeypatch)
    engine.dispose()
    assert not share_usage.storage_work.locked()


def test_selected_downloads_are_removed_and_leave_the_list(setup: Setup) -> None:
    assert _item(setup.result, SHOW)["leftover"] is True
    result = setup.delete("Anchor", FILM, SHOW)
    assert result["state"] == "finished"
    assert (result["total"], result["removed"], result["skipped"]) == (3, 3, [])
    assert result["stopped"] is None
    assert result["finished_at_local_display"]
    # Only the torrent goes through qBittorrent; the library is untouched.
    assert setup.requests == [{"hashes": _hash(1), "deleteFiles": "true"}]
    assert list(setup.downloads.iterdir()) == []
    assert (setup.library / "Movie 1/new.mkv").stat().st_size == 20_000
    assert (setup.library / "Movie 2/new.mkv").stat().st_size == 20_100

    downloads = share_usage.download_results(setup.db, 10, 10)
    empty = {"count": 0, "bytes": 0}
    assert downloads["safe"] == downloads["leftover"] == downloads["not_in_qbittorrent"] == empty
    assert downloads["safe_items"] == downloads["leftover_items"] == []


def test_nothing_is_deleted_unless_allowed_and_confirmed(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = setup.ids(FILM)
    with pytest.raises(ValueError, match="Type DELETE"):
        download_removal.start(setup.db, ids, "delete")
    for access in ("read_only", "anything"):
        setup.allow(access)
        with pytest.raises(ValueError, match="turned off"):
            download_removal.start(setup.db, ids, "DELETE")
    setup.allow()
    with pytest.raises(ValueError, match="no longer be selected"):
        download_removal.start(setup.db, ["f" * 20], "DELETE")
    monkeypatch.setattr(share_usage, "can_delete_files", lambda: False)
    with pytest.raises(ValueError, match="Read/Write"):
        download_removal.start(setup.db, ids, "DELETE")
    # A download in qBittorrent needs no write access of our own.
    assert setup.delete("Anchor")["removed"] == 1
    assert (setup.downloads / FILM / f"{FILM}.mkv").exists()


def test_the_mapping_to_change_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    read_only = {"/mnt", "/mnt/user"}
    mounted = {"/mnt", "/mnt/user"}
    monkeypatch.setattr(share_usage, "_mounted_read_only", lambda path: path in read_only)
    monkeypatch.setattr(share_usage.os.path, "ismount", lambda path: path in mounted)
    assert "set the /mnt path mapping to Read/Write" in share_usage.read_only_help()
    # /mnt is Read/Write, but a second mapping covers the user shares.
    read_only.remove("/mnt")
    assert "remove it" in share_usage.read_only_help()
    mounted.remove("/mnt")
    assert "set the /mnt/user path mapping to Read/Write" in share_usage.read_only_help()


def test_only_safe_and_leftover_downloads_can_be_chosen(setup: Setup) -> None:
    setup.world.movie(3, "Young", 9300, 20_300, seeding_seconds=86400)
    setup.result = setup.world.scan()
    setup.allow()
    with pytest.raises(ValueError, match="no longer be selected"):
        download_removal.start(setup.db, setup.ids(FILM, "Young"), "DELETE")
    assert (setup.downloads / FILM).exists()


def test_a_scan_and_a_removal_never_overlap(setup: Setup) -> None:
    share_usage.request_scan(setup.db)
    with share_usage.storage_work:
        with pytest.raises(ValueError, match="Wait for the storage scan"):
            download_removal.start(setup.db, setup.ids(FILM), "DELETE")
        assert share_usage.collect_share_usage(setup.db) is False
    assert share_usage.public_settings(setup.db)["scan_requested"] is True
    assert (setup.downloads / FILM).exists()


@pytest.mark.parametrize(
    "change,reason",
    [
        (lambda s: _write(s.downloads / FILM / "new.srt", 5), "changed"),
        (lambda s: _write(s.downloads / FILM / f"{FILM}.mkv", 9101), "changed"),
        # The same size, but written after the scan.
        (lambda s: os.utime(s.downloads / FILM / f"{FILM}.mkv", (4e9, 4e9)), "changed"),
        (lambda s: shutil.rmtree(s.downloads / FILM), "gone"),
        (lambda s: (s.library / "Movie 2/new.mkv").unlink(), "library_copy"),
        (lambda s: _write(s.library / "Movie 2/new.mkv", 7), "library_copy"),
        # A torrent added since the scan may use the same files.
        (lambda s: s.world.torrents.append(_torrent(7, FILM)), "torrent_changed"),
    ],
)
def test_a_changed_download_is_skipped(
    setup: Setup, change: Callable[[Setup], None], reason: str
) -> None:
    change(setup)
    assert setup.reasons(FILM) == [download_removal.REASONS[reason]]
    assert (setup.downloads / FILM).exists() is (reason != "gone")
    # A download that was already gone leaves the list; any other stays.
    names = [item["name"] for item in share_usage.download_results(setup.db, 9, 9)["safe_items"]]
    assert (FILM in names) is (reason != "gone")


@pytest.mark.parametrize(
    "moved",
    [
        {"parent": "/data/media/movies"},
        {"name": "Movie 1"},
        {"integration_url": "http://other:1"},
    ],
)
def test_a_torrent_that_points_elsewhere_is_never_deleted(
    setup: Setup, moved: dict[str, str]
) -> None:
    # qBittorrent deletes wherever the torrent points now, which nothing has checked.
    if url := moved.pop("integration_url", None):
        setup.db.get(Integration, 1).config = {"url": url}
        setup.db.commit()
    setup.world.torrents[0] = replace(setup.world.torrents[0], **moved)
    assert setup.reasons("Anchor") == [download_removal.REASONS["torrent_changed"]]
    assert setup.requests == []


def test_a_scan_from_an_older_version_is_not_enough(setup: Setup) -> None:
    row = setup.db.get(Setting, share_usage.SNAPSHOT_KEY)
    value = copy.deepcopy(row.value)
    for item in value["data"]["downloads"]["items"]:
        item.pop("locations")
    row.value = value
    setup.db.commit()
    with pytest.raises(ValueError, match="updated since the last scan"):
        download_removal.start(setup.db, setup.ids("Anchor"), "DELETE")


def test_a_running_scan_never_restores_an_older_file_access(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan = share_usage.scan_storage

    def saved_meanwhile(*args: Any) -> dict[str, Any]:
        setup.allow("read_only")
        return scan(*args)

    monkeypatch.setattr(share_usage, "scan_storage", saved_meanwhile)
    setup.world.scan()
    assert share_usage.deleting_allowed(setup.db) is False


def test_missing_storage_is_not_mistaken_for_deleted_downloads(setup: Setup) -> None:
    shutil.move(setup.root / "data", setup.root / "elsewhere")
    assert setup.reasons(FILM) == [download_removal.REASONS["unreadable"]]
    assert share_usage.download_results(setup.db, 9, 9)["safe"]["count"] == 2


def test_an_interrupted_removal_says_so(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    setup.delete("Anchor")

    def broken(_: object) -> None:
        raise RuntimeError("stopped")

    monkeypatch.setattr(download_removal, "_finish", broken)
    result = setup.delete(FILM)
    assert result["interrupted"] is True
    assert "Run Scan now" in result["stopped"]


def test_partly_removed_downloads_still_count_as_there(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = setup.downloads / "Anchor"
    # A small share of the total, but too large to be an unlisted extra.
    assert download_removal._holds_download(str(folder), 10**9) is True

    def vanishing(*_: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(download_removal, "_measure", vanishing)
    assert download_removal._holds_download(str(folder), 9000) is True
    shutil.rmtree(folder)
    assert download_removal._holds_download(str(folder), 9000) is False


def test_a_torrent_is_never_deleted_from_disk_directly(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    # qBittorrent accepts the request, but the files stay.
    setup.on_delete = lambda: None
    assert setup.reasons("Anchor") == [download_removal.REASONS["files_remain"]]

    def broken() -> None:
        raise httpx.ConnectError("down")

    setup.on_delete = broken
    assert setup.reasons("Anchor") == [download_removal.REASONS["qbittorrent_failed"]]
    # It left qBittorrent after the scan, so nothing says who owns the files now.
    setup.world.torrents.clear()
    assert setup.reasons("Anchor") == [download_removal.REASONS["torrent_changed"]]
    assert (setup.downloads / "Anchor/Anchor.mkv").exists()


def test_small_files_the_torrent_never_listed_do_not_hold_up_removal(setup: Setup) -> None:
    _write(setup.downloads / "Anchor/notes.nfo", 10)
    setup.result = setup.world.scan()
    setup.allow()
    setup.on_delete = lambda: (setup.downloads / "Anchor/Anchor.mkv").unlink()
    assert setup.delete("Anchor")["removed"] == 1


def test_removal_stops_when_asked_or_turned_off(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup.on_delete = lambda: (shutil.rmtree(setup.downloads / "Anchor"), setup.allow("read_only"))
    result = setup.delete("Anchor", FILM)
    assert (result["done"], result["removed"]) == (1, 1)
    assert "turned off" in result["stopped"]

    setup.allow()
    check = download_removal.check

    def cancelling(*args: Any) -> str:
        assert download_removal.status(setup.db)["state"] == "running"
        assert download_removal.status(setup.db)["current"] == FILM
        download_removal.cancel()
        return check(*args)

    monkeypatch.setattr(download_removal, "check", cancelling)
    result = setup.delete(FILM, SHOW)
    assert (result["done"], result["removed"]) == (1, 1)
    assert "You stopped it" in result["stopped"]
    assert (setup.downloads / SHOW).exists()


def test_long_removal_rechecks_qbittorrent(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(download_removal, "REFRESH_SECONDS", -1)

    def unreachable(_: object) -> list[object]:
        raise httpx.ConnectError("down")

    def then_down() -> None:
        shutil.rmtree(setup.downloads / "Anchor")
        setup.world.torrents.clear()
        monkeypatch.setattr(download_cleanup, "fetch_torrents", unreachable)

    setup.on_delete = then_down
    result = setup.delete("Anchor", FILM)
    assert result["removed"] == 1
    assert "could not be reached" in result["stopped"]
    assert (setup.downloads / FILM).exists()


@pytest.mark.parametrize("path", ["data", "data/../data/x", "../x/y", "data//x", "/etc/passwd"])
def test_paths_outside_a_share_folder_are_refused(setup: Setup, path: str) -> None:
    item = _item(setup.result, FILM) | {"path": path}
    with pytest.raises(download_removal._Skip) as caught:
        download_removal.check(item, datetime.now(UTC))
    assert caught.value.reason == "unexpected_path"


def test_links_are_refused_except_an_exclusive_share(setup: Setup, tmp_path: Path) -> None:
    pool = tmp_path / "mnt/cache/data"
    pool.parent.mkdir()
    item = _item(setup.result, FILM)
    try:
        # Unraid shows an exclusive share as a link to the same share on its pool.
        shutil.move(setup.root / "data", pool)
        (setup.root / "data").symlink_to(pool, target_is_directory=True)
    except OSError:
        pytest.skip("links are unavailable")
    now = datetime.now(UTC)
    assert Path(download_removal.check(item, now)) == pool / "complete/movies" / FILM

    # A library folder that now leads to the download proves nothing.
    copies = pool / "media/movies/Movie 2"
    shutil.move(copies, tmp_path / "copies")
    copies.symlink_to(tmp_path / "copies", target_is_directory=True)
    with pytest.raises(download_removal._Skip) as caught:
        download_removal.check(item, now)
    assert caught.value.reason == "library_copy"

    shutil.move(pool / "complete", tmp_path / "elsewhere")
    (pool / "complete").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    with pytest.raises(download_removal._Skip) as caught:
        download_removal.check(item, now)
    assert caught.value.reason == "is_link"

    (setup.root / "data").unlink()
    (setup.root / "data").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    with pytest.raises(download_removal._Skip) as caught:
        download_removal.check(item, now)
    assert caught.value.reason == "is_link"


def test_removal_api_and_saved_choice(authenticated_client: TestClient) -> None:
    settings = "/api/settings/share-usage"
    saved = {"enabled": True, "path": "/mnt", "interval": "manual", "excluded_shares": []}
    try:
        body = authenticated_client.put(settings, json=saved).json()
        assert body["file_access"] == "read_only"
        assert body["storage_writable"] is None
        assert body["storage_help"] is None
        url = "/api/storage/downloads/delete"
        request = {"ids": ["a" * 20], "confirmation": "DELETE"}
        refused = authenticated_client.post(url, json=request)
        assert refused.status_code == 409
        assert "turned off" in refused.json()["detail"]
        assert authenticated_client.get(url).json() == {"state": "none"}
        assert authenticated_client.post(f"{url}/stop").json() == {"state": "none"}

        body = authenticated_client.put(settings, json=saved | {"file_access": "allow_delete"})
        assert body.json()["file_access"] == "allow_delete"
        # Leaving it out keeps the choice.
        assert authenticated_client.put(settings, json=saved).json()["file_access"] == (
            "allow_delete"
        )
        assert authenticated_client.get("/api/storage/downloads").json()["delete_allowed"] is True
        bad = authenticated_client.put(settings, json=saved | {"file_access": "root"})
        assert bad.status_code == 422
        # Without the custom header, a request from another site is refused.
        authenticated_client.headers.pop("X-ServerSense-Request")
        assert authenticated_client.post(url, json=request).status_code == 403
    finally:
        authenticated_client.headers["X-ServerSense-Request"] = "1"
        authenticated_client.put(settings, json={"enabled": False, "file_access": "read_only"})


def test_sense_has_no_way_to_delete() -> None:
    assert not [name for name in TOOLS if "delete" in name or "remov" in name]
