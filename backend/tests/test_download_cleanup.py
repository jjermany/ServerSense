import os
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from serversense.db import Base, SessionLocal
from serversense.models import Integration, Setting
from serversense.services import download_cleanup, share_usage
from serversense.services.download_cleanup import (
    DownloadWatch,
    Torrent,
    build_commands,
    fetch_torrents,
)
from serversense.services.secrets import encrypt_secret
from serversense.services.sense_router import classify_intent

KB = 1024
OLD = time.time() - 90 * 86400


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _hash(number: int) -> str:
    return f"{number:040x}"


def _write(path: Path, size: int, modified: float = OLD) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (modified, modified))


def _torrent(number: int, name: str, **changes: Any) -> Torrent:
    values: dict[str, Any] = {
        "integration_id": 1,
        "hash": _hash(number),
        "name": name,
        "parent": "/downloads/complete/movies",
        "loose": False,
        "save_path": "/downloads/complete/movies",
        "complete": True,
        "state": "stalledUP",
        "ratio": 1.5,
        "seeding_seconds": 60 * 86400,
    }
    return Torrent(**(values | changes))


class World:
    """A disk, a client, a movie manager and optionally Plex that agree unless changed."""

    def __init__(self, root: Path, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.db = db
        self.torrents: list[Torrent] = []
        self.library: dict[int, dict[str, Any]] = {}
        self.history: list[dict[str, Any]] = []
        self.plex_files: list[tuple[tuple[str, ...], int]] = []
        # What each torrent holds; anything not listed holds what is on disk.
        self.files: dict[str, list[tuple[str, int, bool]]] = {}
        self.plex_error = False
        db.add(Integration(id=1, provider="qbittorrent", name="qb", config={"url": "http://qb:1"}))
        db.add(Integration(id=2, provider="radarr", name="Radarr", config={"url": "http://r:1"}))
        db.commit()
        monkeypatch.setattr(download_cleanup, "MIN_ITEM_BYTES", KB)
        monkeypatch.setattr(download_cleanup, "UNEXPLAINED_FILE_BYTES", KB)
        monkeypatch.setattr(share_usage, "validate_scan_path", lambda value: value)
        monkeypatch.setattr(
            download_cleanup,
            "fetch_torrents",
            lambda client: [item for item in self.torrents if item.integration_id == client.id],
        )
        monkeypatch.setattr(
            download_cleanup,
            "fetch_torrent_files",
            lambda _, hashes: {identity: self.contents(identity) for identity in hashes},
        )
        monkeypatch.setattr(
            download_cleanup,
            "fetch_inventory",
            lambda _: {
                str(key): {"media_ids": [key], "title": f"Movie {key}", **value}
                for key, value in self.library.items()
            },
        )
        monkeypatch.setattr(
            "serversense.services.integrations._request",
            lambda _manager, _path, params: {
                "records": self.history if params["page"] == 1 else []
            },
        )

        def plex(_: Integration) -> list[tuple[tuple[str, ...], int]]:
            if self.plex_error:
                raise ValueError("unavailable")
            return self.plex_files

        monkeypatch.setattr(download_cleanup, "fetch_plex_files", plex)
        share_usage.stop_requested.clear()

    def contents(self, identity: str) -> list[tuple[str, int, bool]]:
        if identity in self.files:
            return self.files[identity]
        name = next(item.name for item in self.torrents if item.hash == identity)
        top = self.root / "data/complete/movies"
        found = [top / name] if (top / name).is_file() else (top / name).rglob("*")
        return [
            (path.relative_to(top).as_posix(), path.stat().st_size, True)
            for path in found
            if path.is_file()
        ]

    def add(self, number: int, provider: str, **values: Any) -> None:
        config = {"url": f"http://{provider}{number}:1"}
        self.db.add(
            Integration(
                id=number, provider=provider, name=f"extra{number}", config=config, **values
            )
        )
        self.db.commit()

    def movie(self, number: int, name: str, size: int, library_size: int, **changes: Any) -> None:
        """An upgraded movie: the download is one file, the library a different one."""
        _write(self.root / "data/complete/movies" / name / f"{name}.mkv", size)
        _write(self.root / f"data/media/movies/Movie {number}/new.mkv", library_size)
        self.torrents.append(_torrent(number, name, **changes))
        self.library[number] = {"bytes": library_size}
        self.imported(number, name)

    def imported(self, number: int, name: str, media: int | None = None) -> None:
        self.history.append(
            {
                "eventType": "downloadFolderImported",
                "movieId": media or number,
                "downloadId": _hash(number).upper(),
                "sourceTitle": name,
                "data": {"droppedPath": f"/downloads/complete/movies/{name}/{name}.mkv"},
            }
        )

    def scan(self) -> dict[str, Any]:
        value = {
            "enabled": True,
            "path": str(self.root),
            "interval": "manual",
            "excluded_shares": [],
            "scan_requested": True,
        }
        row = self.db.get(Setting, share_usage.SETTING_KEY)
        if row:
            row.value = value
        else:
            self.db.add(Setting(key=share_usage.SETTING_KEY, value=value, secret=False))
        self.db.commit()
        assert share_usage.collect_share_usage(self.db)
        snapshot = self.db.get(Setting, share_usage.SNAPSHOT_KEY)
        return snapshot.value["data"]["downloads"]


@pytest.fixture
def world(tmp_path: Path, db: Session, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, db, monkeypatch)


def _item(result: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in result["items"] if item["name"] == name)


def test_replaced_download_with_verified_library_copy_is_safe(world: World) -> None:
    world.movie(1, "Arrival.2016.720p", 9000, 20_000)
    result = world.scan()
    item = _item(result, "Arrival.2016.720p")
    assert item["safe"] is True
    assert item["path"] == "data/complete/movies/Arrival.2016.720p"
    assert item["library"] == [["data/media/movies/Movie 1/new.mkv", 20_000]]
    assert item["seeding_days"] == 60
    assert result["safe"]["count"] == 1

    # The browser and SENSE see names and sizes, never paths, hashes or client details.
    view = share_usage.download_results(world.db, 10, 10)
    assert view["safe_items"][0]["name"] == "Arrival.2016.720p"
    text = str(view)
    assert "data/" not in text
    assert _hash(1) not in text


def test_hardlinked_download_is_not_listed(world: World) -> None:
    world.movie(1, "Upgraded.720p", 9000, 20_000)
    source = world.root / "data/media/movies/Linked/movie.mkv"
    _write(source, 7000)
    target = world.root / "data/complete/movies/Linked.2020/movie.mkv"
    target.parent.mkdir(parents=True)
    os.link(source, target)
    world.torrents.append(_torrent(2, "Linked.2020"))
    assert [item["name"] for item in world.scan()["items"]] == ["Upgraded.720p"]


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"seeding_seconds": 5 * 86400}, "not_seeded_long_enough"),
        ({"complete": False, "state": "downloading"}, "not_complete"),
        ({"state": "stalledDL"}, "not_complete"),
        ({"state": "missingFiles"}, "not_complete"),
        ({"state": "checkingUP"}, "not_complete"),
    ],
)
def test_torrent_state_and_seed_time_are_required(
    world: World, changes: dict[str, Any], reason: str
) -> None:
    world.movie(1, "Film", 9000, 20_000, **changes)
    item = _item(world.scan(), "Film")
    assert item["safe"] is False
    assert reason in item["reasons"]


def test_seed_time_minimum_comes_from_settings(world: World) -> None:
    world.movie(1, "Film", 9000, 20_000, seeding_seconds=5 * 86400)
    world.db.get(Integration, 1).config = {"url": "http://qb:1", "min_seed_days": 3}
    world.db.commit()
    assert _item(world.scan(), "Film")["safe"] is True


def test_missing_evidence_always_means_review(world: World) -> None:
    for number in range(1, 6):
        world.movie(number, f"Film.{number}", 9000 + number, 20_000 + number)
    # 1: never imported. 2: gone from the library. 3: library file missing on disk.
    world.history = [row for row in world.history if row["movieId"] != 1]
    del world.library[2]
    shutil.rmtree(world.root / "data/media/movies/Movie 3")
    # 4: a second video that was never imported. 5: two library files of one size.
    _write(world.root / "data/complete/movies/Film.4/bonus.mkv", 9500)
    _write(world.root / "data/media/movies/Other/same-size.mkv", 20_005)
    result = world.scan()
    expected = {
        1: "no_import_record",
        2: "not_in_library",
        3: "library_file_not_seen",
        4: "unimported_files",
        5: "library_file_not_seen",
    }
    for number, reason in expected.items():
        item = _item(result, f"Film.{number}")
        assert item["safe"] is False
        assert reason in item["reasons"]


def test_library_file_inside_downloads_is_not_proof(world: World) -> None:
    world.movie(1, "Film", 9000, 20_000)
    shutil.rmtree(world.root / "data/media/movies/Movie 1")
    _write(world.root / "data/complete/movies/Library.Lives.Here/new.mkv", 20_000)
    assert "library_file_not_seen" in _item(world.scan(), "Film")["reasons"]


def test_files_used_by_plex_are_never_safe(world: World) -> None:
    world.db.add(Integration(id=3, provider="plex", name="Plex", config={"url": "http://p:1"}))
    world.db.commit()
    world.movie(1, "Played", 9000, 20_000)
    world.movie(2, "Unused", 9100, 21_000)
    world.plex_files = [
        (("downloads", "movies", "played", "played.mkv"), 9000),
        (("media", "movies", "movie 2", "new.mkv"), 21_000),
    ]
    result = world.scan()
    assert _item(result, "Played")["reasons"] == ["used_by_plex"]
    assert _item(result, "Unused")["safe"] is True

    # If Plex cannot be asked, nothing may be called safe.
    world.plex_error = True
    result = world.scan()
    assert result["safe"]["count"] == 0
    assert "plex_unavailable" in _item(result, "Unused")["reasons"]


def test_configured_library_folder_blocks_its_contents(world: World) -> None:
    world.movie(1, "Film", 9000, 20_000)
    roots = [{"path": "/mnt/user/data/complete"}]
    world.db.add(Setting(key="media_libraries", value={"roots": roots}, secret=False))
    world.db.commit()
    assert _item(world.scan(), "Film")["reasons"] == ["inside_library"]


def test_the_checks_report_their_progress(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for number in range(1, 4):
        world.movie(number, f"Film{number}", 9000 + number, 20_000 + number)
    context, _ = download_cleanup.prepare(world.db)
    assert context
    share_usage.scan_storage(world.root, [], context.watch)
    records = len(world.history)
    monkeypatch.setattr(download_cleanup, "HISTORY_PAGE", records)
    monkeypatch.setattr(
        "serversense.services.integrations._request",
        lambda _manager, _path, params: {
            "records": world.history if params["page"] == 1 else [],
            "totalRecords": records * 2,
        },
    )
    steps: list[tuple[str, float, int, int]] = []
    result = download_cleanup.finish(context, report=lambda *step: steps.append(step))
    assert result["safe"]["count"] == 3
    assert steps[0] == ("history", 0.5, records, records * 2)
    assert ("judging", 0.0, 0, 0) in steps
    assert [step[2:] for step in steps if step[0] == "files"] == [(0, 3), (1, 3), (2, 3)]


def test_symlinked_download_is_never_safe(world: World) -> None:
    world.movie(1, "Film", 9000, 20_000)
    context, _ = download_cleanup.prepare(world.db)
    assert context
    share_usage.scan_storage(world.root, [], context.watch)
    watch = context.watch
    for path, target in (
        ("/mnt/disk1/media/x", "/data/complete/movies/Film"),
        # Links to a folder above it: on the host, relative, and as a container sees it.
        ("/mnt/disk1/media/x", "/mnt/user/data/complete"),
        ("/mnt/disk1/data/media/x", "../complete/movies"),
        ("/mnt/disk1/media/x", "/data/complete/movies"),
    ):
        watch.link_names, watch.link_targets, watch.link_tails = set(), set(), set()
        watch.note_link(path, target)
        assert _item(download_cleanup.finish(context), "Film")["reasons"] == ["used_by_link"]
    watch.link_names, watch.link_targets, watch.link_tails = set(), set(), set()
    watch.note_link("/mnt/disk1/appdata/x", "/config/movies")
    assert _item(download_cleanup.finish(context), "Film")["safe"] is True


def test_downloads_unknown_to_qbittorrent(world: World) -> None:
    world.movie(1, "Active", 9000, 20_000)
    world.movie(2, "Left.Behind.2001", 9100, 21_000)
    world.movie(3, "Fresh", 9200, 22_000)
    _write(world.root / "data/complete/movies/Fresh/Fresh.mkv", 9200, time.time())
    world.torrents = world.torrents[:1]
    result = world.scan()
    left = _item(result, "Left.Behind.2001")
    # ctime cannot be set by a test, and it is recent: a moved file must wait as well.
    if os.name != "nt":
        assert left["reasons"] == ["recently_changed"]
    else:
        assert left["in_qbittorrent"] is False
    assert "recently_changed" in _item(result, "Fresh")["reasons"]

    # A torrent without a folder of its own may hold this very file.
    world.torrents.append(
        _torrent(
            9, "movies", loose=True, parent="/downloads/complete", files=("Left.Behind.2001/a",)
        )
    )
    assert "shared_with_torrent" in _item(world.scan(), "Left.Behind.2001")["reasons"]


def _later(monkeypatch: pytest.MonkeyPatch) -> None:
    """Judge as if 60 days had passed, because a test cannot set a file's change time."""
    finish = download_cleanup.finish
    later = datetime.now(UTC) + timedelta(days=60)
    monkeypatch.setattr(download_cleanup, "finish", lambda context, **_: finish(context, later))


def test_old_unknown_download_is_safe_only_with_its_own_import(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _later(monkeypatch)
    world.movie(1, "Anchor", 9000, 20_000)
    world.movie(2, "Film.2016.1080p", 9100, 21_000)
    # A generic name matches another show's import, which proves nothing.
    _write(world.root / "data/complete/movies/01.mkv", 7000)
    world.movie(3, "Other.Show.S01.720p", 9200, 22_000)
    world.history[-1]["data"]["droppedPath"] = "/downloads/tv/Other.Show.S01.720p/01.mkv"
    world.torrents = world.torrents[:1]
    result = world.scan()
    assert _item(result, "Film.2016.1080p")["safe"] is True
    assert _item(result, "01.mkv")["reasons"] == ["not_one_release", "no_import_record"]
    ids = [_item(result, "Film.2016.1080p")["id"]]
    built = build_commands(world.db, _data(result), datetime.now(UTC), "/mnt", ids)
    assert built["commands"][0]["kind"] == "files"

    # A client that is turned off may still be seeding it.
    world.add(4, "qbittorrent", enabled=False)
    again = build_commands(world.db, _data(result), datetime.now(UTC), "/mnt", ids)
    assert again == {"commands": [], "skipped": 1}
    result = world.scan()
    assert _item(result, "Film.2016.1080p")["reasons"] == ["other_client"]
    assert _item(result, "Anchor")["reasons"] == ["other_client"]


def test_plex_library_sharing_a_folder_name_still_protects_a_download(world: World) -> None:
    world.add(3, "plex")
    world.movie(1, "Film", 9000, 20_000)
    shutil.move(
        world.root / "data/media/movies/Movie 1/new.mkv", world.root / "data/media/movies/new.mkv"
    )
    # Plex sees the download folder itself as "movies", the library folder's name.
    world.plex_files = [(("movies", "new.mkv"), 20_000), (("movies", "film.mkv"), 9000)]
    assert _item(world.scan(), "Film")["reasons"] == ["used_by_plex"]


def test_removed_torrent_does_not_hide_other_file_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    def respond(url: str, params: dict[str, str], **_: Any) -> httpx.Response:
        request = httpx.Request("GET", url)
        if params["hash"] == _hash(2):
            response = httpx.Response(404, request=request)
            raise httpx.HTTPStatusError("gone", request=request, response=response)
        rows = [{"name": "Film/a.mkv", "size": 5, "priority": 1}]
        return httpx.Response(200, json=rows, request=request)

    monkeypatch.setattr(download_cleanup.http_requests, "get", respond)
    client = Integration(id=1, provider="qbittorrent", name="qb", config={"url": "http://qb:1"})
    lists = download_cleanup.fetch_torrent_files(client, [_hash(1), _hash(2), _hash(3)])
    assert set(lists) == {_hash(1), _hash(3)}


def test_leftovers_are_offered_separately_and_never_called_safe(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _later(monkeypatch)
    folder = world.root / "data/complete/movies"
    world.movie(1, "Anchor", 9000, 20_000)
    _write(folder / "Show.S08.1080p-GRP/e1.mkv", 9100)
    _write(folder / "Copied.2020.1080p/film.mkv", 20_000)
    # A folder that is not one release, and one holding the only copy the library uses.
    _write(folder / "tv-sonarr/Some.Show.S01/a.mkv", 9200)
    for number, release in enumerate(("One.2020.1080p", "Two.2021.1080p")):
        _write(folder / "tv-1080p" / release / "a.mkv", 9300 + number)
        _write(folder / "Movies 2024 1080p" / release / "a.mkv", 9400 + number)
    world.library[2] = {"bytes": 21_000}
    _write(folder / "Kept.2020.1080p/film.mkv", 21_000)
    result = world.scan()
    found = {item["name"] for item in result["items"] if item["leftover"]}
    assert found == {"Show.S08.1080p-GRP", "Copied.2020.1080p"}
    assert result["leftover"]["count"] == 2
    assert _item(result, "Show.S08.1080p-GRP")["safe"] is False
    categories = {"tv-sonarr", "tv-1080p", "Movies 2024 1080p"}
    for name in categories:
        assert "not_one_release" in _item(result, name)["reasons"]
    assert "holds_library_file" in _item(result, "Kept.2020.1080p")["reasons"]
    assert result["review"]["count"] == 4

    view = share_usage.download_results(world.db, 10, 10)
    assert len(view["leftover_items"]) == 2
    assert {item["name"] for item in view["review_items"]} == categories | {"Kept.2020.1080p"}

    now = datetime.now(UTC)
    ids = [_item(result, name)["id"] for name in ("Anchor", "Show.S08.1080p-GRP")]
    built = build_commands(world.db, _data(result), now, "/mnt", ids)["commands"]
    by_kind = {command["kind"]: command["command"] for command in built}
    assert set(by_kind) == {"qbittorrent", "leftovers"}
    assert "only copies" in by_kind["leftovers"]
    assert "Anchor" not in by_kind["leftovers"]
    assert "LEFTOVER'" not in by_kind["qbittorrent"]
    with pytest.raises(ValueError):
        build_commands(world.db, _data(result), now, "/mnt", [_item(result, "tv-sonarr")["id"]])
    # A torrent added since the scan that may use the files blocks it.
    world.torrents.append(_torrent(8, "Show.S08.1080p-GRP"))
    again = build_commands(world.db, _data(result), now, "/mnt", ids[1:])
    assert again == {"commands": [], "skipped": 1}


def test_leftovers_need_every_other_check_to_pass(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    name = "Show.S08.1080p-GRP"
    world.movie(1, "Anchor", 9000, 20_000)
    _write(world.root / "data/complete/movies" / name / "e1.mkv", 9100)

    def reasons(days: int = 5) -> list[str]:
        context, _ = download_cleanup.prepare(world.db)
        assert context
        share_usage.scan_storage(world.root, [], context.watch)
        now = datetime.now(UTC) + timedelta(days=days)
        item = _item(download_cleanup.finish(context, now), name)
        assert item["leftover"] is (item["reasons"] == ["recently_changed", "no_import_record"])
        return item["reasons"]

    # A few days old is allowed, with the reason still shown. Hours old is not.
    assert reasons() == ["recently_changed", "no_import_record"]
    assert "changed_today" in reasons(days=0)

    roots = [{"path": (tmp_path / "data/complete").as_posix()}]
    row = Setting(key="media_libraries", value={"roots": roots}, secret=False)
    world.db.add(row)
    world.db.commit()
    assert "inside_library" in reasons()
    world.db.delete(row)

    world.add(3, "plex")
    world.plex_files = [(("downloads", name.lower(), "e1.mkv"), 9100)]
    assert "used_by_plex" in reasons()
    world.plex_error = True
    assert "plex_unavailable" in reasons()
    world.plex_error = False
    world.plex_files = []
    assert reasons() == ["recently_changed", "no_import_record"]

    # Grabbed but waiting for import, such as a Usenet download with no torrent hash.
    world.history.append({"eventType": "grabbed", "movieId": 7, "sourceTitle": name})
    assert "grabbed_not_imported" in reasons()
    world.history.pop()

    # History that is cut short, or a manager that is off, may hide a record.
    with monkeypatch.context() as patch:
        patch.setattr(download_cleanup, "HISTORY_PAGE", 1)
        patch.setattr(download_cleanup, "MAX_HISTORY_PAGES", 1)
        assert "managers_not_checked" in reasons()
    world.add(6, "sonarr", enabled=False)
    assert "managers_not_checked" in reasons()
    world.db.delete(world.db.get(Integration, 6))
    world.db.commit()
    assert reasons() == ["recently_changed", "no_import_record"]

    def broken(_: Integration) -> dict[str, Any]:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(download_cleanup, "fetch_inventory", broken)
    assert "managers_not_checked" in reasons()


def test_every_file_needs_its_own_import(world: World) -> None:
    folder = world.root / "data/complete/movies"
    for number in range(1, 5):
        world.movie(number, f"Film.{number}", 9000 + number, 20_000 + number)
    # Two managers importing one film do not account for a second film.
    world.add(5, "radarr")
    _write(folder / "Film.1/other-film.mkv", 9500)
    # Files that are not videos count too, and a repeated name is not proof.
    _write(folder / "Film.2/Bonus.iso", 9500)
    _write(folder / "Film.3/Disc 2/Film.3.mkv", 9500)
    # A sample and subtitles may be ignored.
    _write(folder / "Film.4/Sample/film-sample.mkv", 1500)
    _write(folder / "Film.4/Film.4.sup", 5000)
    result = world.scan()
    for number in range(1, 4):
        assert "unimported_files" in _item(result, f"Film.{number}")["reasons"]
    assert "unimported_files" not in _item(result, "Film.4")["reasons"]


def test_disk_contents_must_match_the_torrent(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(1, 5):
        world.movie(number, f"Film.{number}", 9000 + number, 20_000 + number)
    # 1: a stale partial copy; the client's real folder also holds another film.
    world.files[_hash(1)] = [("Film.1/Film.1.mkv", 9001, True), ("Film.1/two.mkv", 9500, True)]
    # 2: another size. 3: the list could not be read. 4: a deselected file is absent.
    world.files[_hash(2)] = [("Film.2/Film.2.mkv", 9999, True)]
    world.files[_hash(3)] = []
    world.files[_hash(4)] = [("Film.4/Film.4.mkv", 9004, True), ("Film.4/x.mkv", 9500, False)]
    result = world.scan()
    assert _item(result, "Film.1")["reasons"] == ["contents_differ"]
    assert _item(result, "Film.2")["reasons"] == ["contents_differ"]
    assert _item(result, "Film.3")["reasons"] == ["contents_not_checked"]
    assert _item(result, "Film.4")["safe"] is True

    # An unreadable folder inside a download may hide the only copy of something.
    _write(world.root / "data/complete/movies/Film.4/Disc 2/hidden.mkv", 9500)
    listdir = os.listdir

    def failing(path: Any) -> list[str]:
        if str(path).endswith("Disc 2"):
            raise OSError(5, "I/O error")
        return listdir(path)

    monkeypatch.setattr(share_usage.os, "listdir", failing)
    assert "contents_not_checked" in _item(world.scan(), "Film.4")["reasons"]


def test_torrents_sharing_files_must_all_agree(world: World) -> None:
    world.movie(1, "Film", 9000, 20_000)
    # A cross-seed of the same folder counts as an owner, so its seed time matters.
    world.torrents.append(_torrent(2, "Film", seeding_seconds=86400))
    assert _item(world.scan(), "Film")["reasons"] == ["not_seeded_long_enough"]
    # One whose save folder is inside this download.
    for parent in ("/downloads/complete/movies/Film", "/elsewhere/movies/Film"):
        world.torrents[1] = _torrent(2, "Film.mkv", parent=parent, save_path=parent)
        assert _item(world.scan(), "Film")["reasons"] == ["shared_with_torrent"]


def test_two_clients_are_never_mixed_up(world: World) -> None:
    world.add(4, "qbittorrent")
    world.movie(1, "Film", 9000, 20_000)
    world.movie(2, "Other", 9100, 21_000)
    _write(world.root / "second/Series/a.mkv", 5000)
    _write(world.root / "second/Series.2/a.mkv", 5001)
    here = "/downloads/complete/movies"
    world.torrents += [
        _torrent(3, "Series", parent=here, integration_id=4),
        _torrent(5, "Series.2", parent=here, integration_id=4),
        _torrent(1, "Film", parent="/x", integration_id=4),
    ]
    result = world.scan()
    assert {item["name"] for item in result["items"]} == {"Film", "Other", "Series", "Series.2"}
    # The same torrent in both clients: a delete could reach the wrong one.
    assert "shared_with_torrent" in _item(result, "Film")["reasons"]
    assert _item(result, "Other")["safe"] is True


def test_library_mounted_elsewhere_is_recognized(world: World, tmp_path: Path) -> None:
    world.movie(1, "Film", 9000, 20_000)
    roots = [{"path": (tmp_path / "data/complete").as_posix()}]
    world.db.add(Setting(key="media_libraries", value={"roots": roots}, secret=False))
    world.db.commit()
    assert _item(world.scan(), "Film")["reasons"] == ["inside_library"]


def test_unreadable_manager_is_named(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_: Integration) -> dict[str, Any]:
        raise httpx.ConnectError("http://r:1 refused")

    world.movie(1, "Film", 9000, 20_000)
    monkeypatch.setattr(download_cleanup, "fetch_inventory", broken)
    assert world.scan()["safe"]["count"] == 0
    view = share_usage.download_results(world.db, 5, 5)
    assert view["unavailable_managers"] == ["Radarr"]


def test_save_folder_is_found_on_a_large_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download_cleanup, "MAX_LISTED_DIRECTORIES", 60)
    volumes = [tmp_path / f"disk{number}" for number in range(4)]
    for number in range(80):
        (volumes[number % 4] / "Movies" / f"Movie {number}").mkdir(parents=True)
    (volumes[0] / "zdata/torrents/tv/Show.S01").mkdir(parents=True)
    for parent in ("/zdata/torrents/tv", "/torrents/tv"):
        watch = DownloadWatch([_torrent(1, "Show.S01", parent=parent)], set())
        watch.locate([str(path) for path in volumes], set(), lambda: None)
        assert list(watch.directories.values()) == ["zdata/torrents/tv"]
        assert watch.search_incomplete is False
    watch = DownloadWatch([_torrent(1, "Show.S01", parent="/somewhere")], set())
    watch.locate([str(path) for path in volumes], set(), lambda: None)
    assert watch.search_incomplete is True


def test_category_folders_are_never_downloads(world: World) -> None:
    world.movie(1, "Film", 9000, 20_000)
    _write(world.root / "data/complete/show.mkv", 5000)
    world.torrents.append(_torrent(2, "show.mkv", parent="/downloads/complete"))
    names = {item["name"] for item in world.scan()["items"]}
    assert names == {"Film", "show.mkv"}


def test_scan_survives_a_client_failure(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_: Integration) -> list[Torrent]:
        raise httpx.ConnectError("http://qb:1 refused")

    monkeypatch.setattr(download_cleanup, "fetch_torrents", broken)
    _write(world.root / "data/file.bin", 5000)
    assert world.scan() == {"status": "qbittorrent_unavailable"}
    view = share_usage.download_results(world.db, 5, 5)
    assert "could not be read" in view["guidance"]
    assert share_usage.share_usage(world.db, {})["status"] == "ready"


# --- commands ---


def _data(result: dict[str, Any]) -> dict[str, Any]:
    return {"downloads": result}


def test_command_requires_fresh_safe_and_unchanged_downloads(world: World) -> None:
    world.movie(1, "Film", 9000, 20_000)
    world.movie(2, "Young", 9100, 21_000, seeding_seconds=0)
    result = world.scan()
    safe, unsafe = _item(result, "Film")["id"], _item(result, "Young")["id"]
    now = datetime.now(UTC)
    with pytest.raises(ValueError, match="no longer be selected"):
        build_commands(world.db, _data(result), now, "/mnt", [safe, unsafe])
    with pytest.raises(ValueError, match="two days old"):
        build_commands(world.db, _data(result), now - timedelta(days=3), "/mnt", [safe])
    with pytest.raises(ValueError, match="/mnt or /mnt/user"):
        build_commands(world.db, _data(result), now, "/storage", [safe])

    built = build_commands(world.db, _data(result), now, "/mnt", [safe])
    command = built["commands"][0]
    assert command["kind"] == "qbittorrent"
    assert "/mnt/user/data/complete/movies/Film" in command["command"]
    assert "rm -rf" not in command["command"]

    # A cross-seed added since the scan shares these files, so the download is left out.
    world.torrents.append(_torrent(7, "Film"))
    again = build_commands(world.db, _data(result), now, "/mnt", [safe])
    assert again == {"commands": [], "skipped": 1}


def test_large_selection_becomes_several_commands(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(1, 6):
        world.movie(number, f"Film.{number}", 9000 + number, 20_000 + number)
    result = world.scan()
    ids = [item["id"] for item in result["items"]]

    def commands() -> list[dict[str, Any]]:
        return build_commands(world.db, _data(result), datetime.now(UTC), "/mnt", ids)["commands"]

    assert [command["count"] for command in commands()] == [5]
    monkeypatch.setattr(download_cleanup, "MAX_COMMAND_ITEMS", 2)
    built = commands()
    assert [command["count"] for command in built] == [2, 2, 1]
    # Every download is in exactly one command, and each command stands alone.
    text = "".join(command["command"] for command in built)
    for number in range(1, 6):
        assert text.count(f"complete/movies/Film.{number}'") == 1
    assert all(command["command"].endswith("main\nSERVERSENSE_END\n") for command in built)
    monkeypatch.setattr(download_cleanup, "MAX_COMMAND_CHARS", 1)
    assert [command["count"] for command in commands()] == [1] * 5


def test_command_never_contains_the_password(world: World) -> None:
    config = {
        "url": "http://qb:1",
        "username": "admin",
        "api_key_encrypted": encrypt_secret("hunter22"),
    }
    world.db.get(Integration, 1).config = config
    world.db.commit()
    world.movie(1, "Film", 9000, 20_000)
    result = world.scan()
    ids = [_item(result, "Film")["id"]]
    text = build_commands(world.db, _data(result), datetime.now(UTC), "/mnt", ids)
    assert "hunter22" not in str(text)
    assert "'admin'" in text["commands"][0]["command"]


def test_quote_neutralizes_shell_syntax() -> None:
    assert download_cleanup._quote("a'b") == "'a'\\''b'"
    assert "!" not in download_cleanup._quote("Mamma Mia!!")
    for name in ("line\nbreak", "bad\udcff", "bell\x07"):
        with pytest.raises(ValueError):
            download_cleanup._quote(name)


BASH = shutil.which("bash") if os.name != "nt" else r"C:\Program Files\Git\bin\bash.exe"


def _run(tmp_path: Path, script: str, answers: str, curl_ok: bool = True) -> str:
    """Run a generated command against a temporary tree instead of /mnt/user."""
    if not BASH or not Path(BASH).exists():
        pytest.skip("bash is unavailable")
    root = tmp_path.as_posix()
    if os.name == "nt":
        root = "/" + root[0].lower() + root[2:]
    (tmp_path / "answers").write_text(answers, newline="\n")
    body = script.replace("/mnt/user", f"{root}/user").replace("/dev/tty", "&3")
    body = body.replace("< &3", "<&3").replace("set -u\n", f"set -u\nexec 3<'{root}/answers'\n")
    log = f"{root}/curl.log"
    fake = (
        f"curl() {{ printf '%s\\n' \"$*\" >>'{log}'; {'return 0' if curl_ok else 'return 22'}; }}\n"
    )
    body = body.replace("set -u\n", "set -u\n" + fake, 1)
    path = tmp_path / "command.sh"
    path.write_text(body, encoding="utf-8", newline="\n")
    done = subprocess.run(
        [BASH, path.as_posix()], capture_output=True, encoding="utf-8", timeout=60, check=False
    )
    return done.stdout + done.stderr


def _entry(path: str, library: list[list[Any]], hashes: list[str]) -> dict[str, Any]:
    return {
        "path": path,
        "library": library,
        "hashes": hashes,
        "file_count": 1,
        "apparent_bytes": 100,
    }


def test_script_deletes_only_what_still_passes(tmp_path: Path) -> None:
    user = tmp_path / "user"
    awkward = "It's $(touch pwned) `x` Mamma Mia!! [2008]"
    _write(user / "data/complete" / awkward / "a.mkv", 100)
    _write(user / "data/complete/Changed/a.mkv", 100)
    _write(user / "data/complete/NoCopy/a.mkv", 100)
    _write(user / "data/complete/Grown/a.mkv", 100)
    _write(user / "data/complete/Grown/added-later.mkv", 100)
    _write(user / "data/media/Grown/new.mkv", 300)
    _write(user / "data/media/Mamma Mia!/new.mkv", 300)
    _write(user / "data/media/Changed/new.mkv", 299)
    script = download_cleanup._script(
        [
            _entry(f"data/complete/{awkward}", [["data/media/Mamma Mia!/new.mkv", 300]], []),
            _entry("data/complete/Changed", [["data/media/Changed/new.mkv", 300]], []),
            _entry("data/complete/NoCopy", [["data/media/NoCopy/new.mkv", 300]], []),
            _entry("data/complete/Grown", [["data/media/Grown/new.mkv", 300]], []),
        ],
        None,
    )
    output = _run(tmp_path, script, "no\n")
    assert "1 of 4 downloads passed" in output
    assert "Nothing was deleted." in output
    assert (user / "data/complete" / awkward).exists()

    output = _run(tmp_path, script, "DELETE\n")
    assert "1 downloads removed" in output
    assert not (user / "data/complete" / awkward).exists()
    assert (user / "data/complete/Changed/a.mkv").exists()
    assert (user / "data/complete/NoCopy/a.mkv").exists()
    assert (user / "data/complete/Grown/a.mkv").exists()
    assert (user / "data/media/Mamma Mia!/new.mkv").exists()
    assert not list(tmp_path.rglob("pwned"))


def test_leftover_script_still_checks_and_asks(tmp_path: Path) -> None:
    user = tmp_path / "user"
    _write(user / "data/complete/Show.S08/a.mkv", 100)
    _write(user / "data/complete/Grown.S01/a.mkv", 101)
    items = [_entry(f"data/complete/{name}", [], []) for name in ("Show.S08", "Grown.S01")]
    script = download_cleanup._script(items, None, leftover=True)
    output = _run(tmp_path, script, "no\n")
    assert "1 of 2 downloads passed" in output
    assert "may be your only copies" in output
    assert (user / "data/complete/Show.S08/a.mkv").exists()
    _run(tmp_path, script, "DELETE\n")
    assert not (user / "data/complete/Show.S08").exists()
    assert (user / "data/complete/Grown.S01/a.mkv").exists()

    # Without the leftover marker, a missing library copy always stops it.
    output = _run(tmp_path, download_cleanup._script(items[1:], None), "DELETE\n")
    assert "no library copy listed" in output


def test_script_without_its_first_line_still_asks(tmp_path: Path) -> None:
    user = tmp_path / "user"
    _write(user / "data/complete/Film/a.mkv", 100)
    _write(user / "data/media/Film/new.mkv", 300)
    script = download_cleanup._script(
        [_entry("data/complete/Film", [["data/media/Film/new.mkv", 300]], [])], None
    )
    # Every prompt sits in one function, so a prompt cannot swallow the check after it.
    lines = script.splitlines()
    assert lines[2] == "main() {"
    assert lines[-3:] == ["}", "main", "SERVERSENSE_END"]
    assert "exit " not in script
    output = _run(tmp_path, "\n".join(lines[1:]) + "\n", "SERVERSENSE_END\n")
    assert "Nothing was deleted." in output
    assert (user / "data/complete/Film/a.mkv").exists()


def test_script_removes_through_qbittorrent(tmp_path: Path) -> None:
    user = tmp_path / "user"
    _write(user / "data/complete/Film/a.mkv", 100)
    _write(user / "data/media/Film/new.mkv", 300)
    client = Integration(
        id=1, provider="qbittorrent", name="qb", config={"url": "http://qb:1", "username": "admin"}
    )
    item = _entry("data/complete/Film", [["data/media/Film/new.mkv", 300]], [_hash(1), _hash(2)])
    script = download_cleanup._script([item], client)
    output = _run(tmp_path, script, "DELETE\nhttp://10.0.0.5:8080/\nsecretpw\n")
    log = (tmp_path / "curl.log").read_text()
    assert "1 downloads removed" in output
    assert f"hashes={_hash(1)}|{_hash(2)}" in log
    assert "http://10.0.0.5:8080/api/v2/torrents/delete" in log
    assert "deleteFiles=true" in log
    # The password is piped, never placed in a process argument.
    assert "secretpw" not in log
    # Files are only ever removed by qBittorrent here.
    assert (user / "data/complete/Film/a.mkv").exists()

    (tmp_path / "curl.log").unlink()
    output = _run(tmp_path, script, "DELETE\n\nsecretpw\n", curl_ok=False)
    assert "Nothing was deleted" in output
    assert "torrents/delete" not in (tmp_path / "curl.log").read_text()


# --- clients, API and routing ---


def test_qbittorrent_list_is_read_with_a_session(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def respond(url: str, **kwargs: Any) -> httpx.Response:
        calls.append((url, kwargs))
        if url.endswith("/files"):
            names = ["a/one.mkv", ".pad/12", "two.mkv"]
            return httpx.Response(
                200, json=[{"name": name} for name in names], request=httpx.Request("GET", url)
            )
        request = httpx.Request("GET", url)
        if url.endswith("/auth/login"):
            return httpx.Response(
                200, text="Ok.", headers={"set-cookie": "SID=abc; path=/"}, request=request
            )
        rows = [
            {"hash": _hash(1).upper(), "content_path": "/d/movies/Film/film.mkv", "save_path": "/d/movies",
             "progress": 1, "state": "stoppedUP", "ratio": 2.345, "seeding_time": 100},
            {"hash": _hash(2), "content_path": "/d/movies", "save_path": "/d/movies/",
             "progress": 0.5, "state": "downloading"},
        ]  # fmt: skip
        return httpx.Response(200, json=rows, request=request)

    monkeypatch.setattr(download_cleanup.http_requests, "get", respond)
    monkeypatch.setattr(download_cleanup.http_requests, "post", respond)
    client = Integration(
        id=1,
        provider="qbittorrent",
        name="qb",
        config={"url": "http://qb:1", "username": "u", "api_key_encrypted": encrypt_secret("p")},
    )
    first, second = fetch_torrents(client)
    assert (first.name, first.parent, first.hash, first.complete) == (
        "Film",
        "/d/movies",
        _hash(1),
        True,
    )
    assert second.loose is True
    assert second.files == ("a/one.mkv", "two.mkv")
    assert second.complete is False
    assert calls[1][1]["headers"]["Cookie"] == "SID=abc"

    def rejected(url: str, **_: Any) -> httpx.Response:
        return httpx.Response(200, text="Fails.", request=httpx.Request("POST", url))

    monkeypatch.setattr(download_cleanup.http_requests, "post", rejected)
    with pytest.raises(ValueError, match="rejected"):
        fetch_torrents(client)


def test_plex_files_are_paged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(download_cleanup, "PLEX_PAGE", 1)

    def respond(url: str, headers: dict[str, str], **_: Any) -> httpx.Response:
        if url.endswith("/sections"):
            body: dict[str, Any] = {
                "Directory": [{"key": "1", "type": "movie"}, {"key": "2", "type": "artist"}]
            }
        else:
            start = int(headers["X-Plex-Container-Start"])
            part = {"file": f"/media/Film {start}/f.mkv", "size": 10 + start}
            body = {"totalSize": 2, "Metadata": [{"Media": [{"Part": [part]}]}]}
        return httpx.Response(200, json={"MediaContainer": body}, request=httpx.Request("GET", url))

    monkeypatch.setattr(download_cleanup.http_requests, "get", respond)
    server = Integration(id=3, provider="plex", name="Plex", config={"url": "http://plex:1"})
    used = download_cleanup.fetch_plex_files(server)
    assert used == [(("media", "film 0", "f.mkv"), 10), (("media", "film 1", "f.mkv"), 11)]


def test_integration_and_download_api(authenticated_client: TestClient) -> None:
    base = {"provider": "qbittorrent", "name": "Cleanup client", "url": "http://qb:8080"}
    created = authenticated_client.post(
        "/api/integrations",
        json=base | {"username": "admin", "api_key": "pw-secret", "min_seed_days": 14},
    )
    assert created.status_code == 201
    body = created.json()
    try:
        assert body["username"] == "admin"
        assert body["min_seed_days"] == 14
        assert "pw-secret" not in created.text
        plex = authenticated_client.post(
            "/api/integrations", json=base | {"provider": "plex", "name": "No token"}
        )
        assert plex.status_code == 422
        assert authenticated_client.get("/api/storage/downloads").json()["status"] == "scan_off"
        url = "/api/storage/downloads/command"
        assert authenticated_client.post(url, json={"ids": ["a" * 20]}).status_code == 409
        assert authenticated_client.post(url, json={"ids": ["../x"]}).status_code == 422
    finally:
        authenticated_client.delete(f"/api/integrations/{body['id']}")
        with SessionLocal() as db:
            row = db.get(Setting, share_usage.SETTING_KEY)
            if row:
                db.delete(row)
                db.commit()


@pytest.mark.parametrize(
    "question,intent",
    [
        ("What can I delete safely to free up space?", "recommendation"),
        ("Give me the command to remove old torrents", "recommendation"),
        ("Delete the movie Arrival", "action"),
        ("Can I remove the plex container?", "action"),
        ("Restart plex", "action"),
    ],
)
def test_asking_what_to_delete_is_not_refused(question: str, intent: str) -> None:
    assert classify_intent(question) == intent


def _gathered(
    monkeypatch: pytest.MonkeyPatch, question: str, history: list[dict[str, str]]
) -> list[str]:
    from serversense.db import SessionLocal
    from serversense.services.sense_jobs import _curated_context

    monkeypatch.setattr(
        "serversense.services.sense_jobs.execute_tool", lambda *_: {"status": "ready"}
    )
    with SessionLocal() as db:
        context = _curated_context(db, question, "status", {"history": history}, 30000, 20000)
    return list(context["telemetry"])


def test_follow_ups_about_a_listed_download_gather_the_cleanup_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = {"role": "user", "content": "Where is Fjord.2026.2160p located?"}
    answer = {
        "role": "assistant",
        "content": "The cleanup scan lists Fjord.2026.2160p. It is marked safe to remove.",
    }
    # Neither follow-up names the topic, so only the conversation says what "it" is.
    for question in (
        "Okay well how did it end up on our list?",
        "Its odd because earlier scans today did not pick it up.",
    ):
        assert "get_download_cleanup" in _gathered(monkeypatch, question, [asked, answer])
        assert "get_download_cleanup" not in _gathered(monkeypatch, question, [])
    # Only the previous exchange counts, so the topic does not stick to later questions.
    later = [
        asked,
        answer,
        {"role": "user", "content": "How is the CPU?"},
        answer | {"content": "Idle."},
    ]
    assert "get_download_cleanup" not in _gathered(monkeypatch, "And memory?", later)
    # "What was deleted?" stays a question about history.
    deleted = [{"role": "user", "content": "What was deleted today?"}]
    assert "get_download_cleanup" not in _gathered(monkeypatch, "And yesterday?", deleted)


def test_sense_can_look_up_one_download_and_learn_why_it_is_listed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _later(monkeypatch)
    world.movie(1, "Anchor", 9000, 20_000)
    world.movie(2, "Film.2016.1080p", 9100, 21_000)
    world.movie(3, "Third.2019.1080p", 9200, 22_000)
    world.torrents = world.torrents[:1] + world.torrents[2:]
    world.scan()

    # A limit of one would otherwise hide the smaller download.
    view = share_usage.download_cleanup_tool(world.db, {"limit": 1, "name": "film.2016"})
    assert [item["name"] for item in view["safe_items"]] == ["Film.2016.1080p"]
    assert view["safe_items"][0]["in_qbittorrent"] is False
    assert view["name_matches"] == 1
    assert view["safe"]["count"] == 3
    assert share_usage.download_cleanup_tool(world.db, {"name": "Nothing"})["name_matches"] == 0
    assert "name_matches" not in share_usage.download_cleanup_tool(world.db, {})
    # Why a download nobody seeds is listed, why it appears when it does, and what is not kept.
    assert "unchanged for 30 days" in view["note"]
    assert "first scan after" in view["note"]
    assert "earlier scans" in view["note"]
