import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from serversense.db import Base, SessionLocal
from serversense.models import Setting, StorageSample
from serversense.services import share_usage
from serversense.services.share_usage import (
    SETTING_KEY,
    SNAPSHOT_KEY,
    ShareScanError,
    collect_share_usage,
    normalize_settings,
    save_settings,
    scan_due,
    scan_storage,
    validate_scan_path,
)
from serversense.services.tools import execute_tool, model_view


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


@pytest.fixture(autouse=True)
def small_large_file_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(share_usage, "LARGE_FILE_BYTES", 1000)
    share_usage.stop_requested.clear()


def _write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def _on_disk(path: Path) -> int:
    return share_usage._allocated(os.lstat(path))


def _share(result: dict, name: str) -> dict:
    return next(item for item in result["shares"] if item["name"] == name)


def _enable(db: Session, path: Path, **extra: object) -> None:
    """Store settings directly: temporary test folders are not container paths."""
    value = {
        "enabled": True,
        "path": str(path),
        "interval": "weekly",
        "excluded_shares": [],
        "scan_status": "pending",
        "scan_requested": True,
    } | extra
    db.add(Setting(key=SETTING_KEY, value=value, secret=False))
    db.commit()


@pytest.fixture
def scannable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(share_usage, "validate_scan_path", lambda value: value)


def test_hardlinks_count_once_and_copies_are_flagged(tmp_path: Path) -> None:
    movie = tmp_path / "Movies" / "Arrival (2016)" / "Arrival.mkv"
    _write(movie, 5000)
    _write(tmp_path / "Movies" / "Dune (2021)" / "Dune.mkv", 7000)
    seeding = tmp_path / "downloads" / "complete" / "Arrival.2016.mkv"
    seeding.parent.mkdir(parents=True)
    os.link(movie, seeding)
    # A copy, not a hardlink: the same size held twice.
    _write(tmp_path / "downloads" / "complete" / "Dune.2021.mkv", 7000)
    _write(tmp_path / "downloads" / "note.txt", 10)
    _write(tmp_path / "loose.bin", 20)

    result = scan_storage(tmp_path)

    assert result["layout"] == "user_shares"
    linked = _on_disk(movie)
    copied = _on_disk(tmp_path / "Movies" / "Dune (2021)" / "Dune.mkv")
    movies = _share(result, "Movies")
    downloads = _share(result, "downloads")
    # Download shares are scanned last, so the library is charged for the linked file.
    assert movies["bytes"] == linked + copied
    assert movies["hardlinked_bytes"] == linked
    assert movies["single_link_bytes"] == copied
    assert downloads["counted_elsewhere_bytes"] == linked
    assert downloads["bytes"] == copied + _on_disk(tmp_path / "downloads" / "note.txt")
    assert downloads["file_count"] == 2
    assert result["total_bytes"] == sum(item["bytes"] for item in result["shares"])
    assert result["hardlinks"]["extra_link_bytes"] == linked
    assert result["hardlinks"]["share_pairs"] == [
        {"shares": ["Movies", "downloads"], "file_count": 1, "shared_bytes": linked}
    ]
    duplicates = result["possible_duplicates"]
    assert duplicates["extra_bytes"] == 7000
    assert duplicates["share_pairs"][0]["shares"] == ["Movies", "downloads"]
    assert sorted(duplicates["examples"][0]["locations"]) == [
        "Movies/Dune (2021)",
        "downloads/complete",
    ]
    # The hardlinked file is one file, never a duplicate candidate.
    assert len(duplicates["examples"]) == 1
    assert _share(result, share_usage.LOOSE_SHARE)["file_count"] == 1
    assert {item["name"] for item in downloads["folders"]} == {
        "complete",
        share_usage.LOOSE_FOLDER,
    }
    assert movies["categories"] == [{"category": "video", "bytes": linked + copied}]
    # Only share and top-level folder names are stored, never file names.
    assert "Arrival.mkv" not in str(result)


def test_unraid_disk_layout_merges_shares_and_skips_user_views(tmp_path: Path) -> None:
    _write(tmp_path / "disk1" / "Movies" / "A" / "a.mkv", 4000)
    _write(tmp_path / "disk2" / "Movies" / "B" / "b.mkv", 6000)
    _write(tmp_path / "disk10" / "Backups" / "host" / "image.img", 3000)
    # /mnt/user repeats every disk and must never be counted again.
    _write(tmp_path / "user" / "Movies" / "A" / "a.mkv", 4000)
    # A plain folder on the root filesystem is not a pool.
    _write(tmp_path / "scratch" / "stuff" / "file.bin", 9000)

    result = scan_storage(tmp_path)

    assert result["layout"] == "unraid_disks"
    assert [volume["name"] for volume in result["volumes"]] == ["disk1", "disk2", "disk10"]
    assert all(volume["scope"] == "array" for volume in result["volumes"])
    movies = _share(result, "Movies")
    assert movies["file_count"] == 2
    assert movies["array_bytes"] == movies["bytes"]
    assert result["array_bytes"] == result["total_bytes"]
    assert result["pool_bytes"] == 0
    assert {item["name"] for item in result["shares"]} == {"Movies", "Backups"}
    assert _share(result, "Backups")["categories"][0]["category"] == "disk_image"


def test_excluded_shares_and_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path / "Movies" / "A" / "a.mkv", 100)
    for index in range(30):
        _write(tmp_path / "appdata" / "plex" / f"{index}.db", 10)
    result = scan_storage(tmp_path, ["APPDATA"])
    assert [item["name"] for item in result["shares"]] == ["Movies"]

    monkeypatch.setattr(share_usage, "MAX_ENTRIES", 10)
    with pytest.raises(ShareScanError) as failure:
        scan_storage(tmp_path)
    assert failure.value.reason == "scan_entry_limit"
    assert failure.value.share == "appdata"

    with pytest.raises(ShareScanError) as missing:
        scan_storage(tmp_path / "absent")
    assert missing.value.reason == "storage_unavailable"

    share_usage.stop_requested.set()
    with pytest.raises(ShareScanError) as stopped:
        scan_storage(tmp_path)
    assert stopped.value.reason == "interrupted"


def test_folder_list_is_bounded_with_a_remainder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(share_usage, "MAX_FOLDERS_PER_SHARE", 3)
    for index in range(6):
        _write(tmp_path / "Movies" / f"Title {index}" / "file.mkv", 8192 * (index + 1))
    movies = _share(scan_storage(tmp_path), "Movies")
    assert movies["folder_count"] == 6
    assert [item["name"] for item in movies["folders"]] == [
        "Title 5",
        "Title 4",
        "Title 3",
        share_usage.OTHER_FOLDERS,
    ]
    assert movies["folders"][-1]["file_count"] == 3
    assert sum(item["bytes"] for item in movies["folders"]) == movies["bytes"]


@pytest.mark.parametrize("path", ["/", "/config", "/config/x", "/proc", "relative", "/mnt/../etc"])
def test_scan_path_rejects_unsafe_locations(path: str) -> None:
    with pytest.raises(ValueError):
        validate_scan_path(path)


def test_settings_validation_and_schedule() -> None:
    assert validate_scan_path("/mnt/") == "/mnt"
    assert validate_scan_path("/mnt/user") == "/mnt/user"
    settings = normalize_settings(
        {"enabled": True, "path": "/mnt", "excluded_shares": [" appdata ", "APPDATA", "system"]}
    )
    assert settings == {
        "enabled": True,
        "path": "/mnt",
        "interval": "weekly",
        "excluded_shares": ["appdata", "system"],
    }
    with pytest.raises(ValueError):
        normalize_settings({"enabled": True, "path": ""})
    with pytest.raises(ValueError):
        normalize_settings({"enabled": True, "path": "/mnt", "excluded_shares": ["a/b"]})
    with pytest.raises(ValueError):
        normalize_settings({"enabled": True, "path": "/mnt", "interval": "hourly"})

    now = datetime.now(UTC)
    base = {"enabled": True, "path": "/mnt", "interval": "weekly"}
    recent = {"scan_attempted_at": (now - timedelta(days=2)).isoformat()}
    assert scan_due(base, now)
    assert not scan_due(base | recent, now)
    assert scan_due(base | recent | {"interval": "daily"}, now)
    assert scan_due(base | recent | {"scan_requested": True}, now)
    old = {"scan_attempted_at": (now - timedelta(days=400)).isoformat()}
    assert not scan_due(base | old | {"interval": "manual"}, now)
    assert not scan_due({"enabled": False, "path": "/mnt"}, now)


def test_collection_persists_a_snapshot_and_compares_with_the_array(
    db: Session, tmp_path: Path, scannable: None
) -> None:
    _write(tmp_path / "disk1" / "Movies" / "A" / "a.mkv", 4000)
    _write(tmp_path / "disk1" / "downloads" / "done" / "b.mkv", 2000)
    measured = _on_disk(tmp_path / "disk1" / "Movies" / "A" / "a.mkv") + _on_disk(
        tmp_path / "disk1" / "downloads" / "done" / "b.mkv"
    )
    db.add(
        StorageSample(
            timestamp=datetime.now(UTC),
            total_bytes=100_000,
            used_bytes=measured + 500,
            free_bytes=100_000 - measured - 500,
            source="unraid_array",
        )
    )
    _enable(db, tmp_path)

    assert collect_share_usage(db) is True
    assert collect_share_usage(db) is False  # Not due again until the schedule says so.

    result = share_usage.share_usage(db, {})
    assert result["status"] == "ready"
    assert result["layout"] == "unraid_disks"
    assert result["array_bytes"] == measured
    assert result["array_used_bytes"] == measured + 500
    assert result["array_unaccounted_bytes"] == 500
    assert result["captured_at_local_display"]
    only = share_usage.share_usage(db, {"share": "movies"})
    assert [item["name"] for item in only["shares"]] == ["Movies"]

    # A model sees ready-made size strings, never raw byte counts.
    view = model_view(execute_tool(db, "get_share_usage", {"limit": 1}))
    assert isinstance(view["array_unaccounted_bytes"], str)
    assert all(isinstance(item["bytes"], str) for item in view["shares"])
    assert isinstance(view["shares"][0]["categories"][0]["bytes"], str)


def test_failed_scan_keeps_the_previous_snapshot(
    db: Session, tmp_path: Path, scannable: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path / "Movies" / "A" / "a.mkv", 4000)
    _enable(db, tmp_path)
    collect_share_usage(db)
    before = dict(db.get(Setting, SNAPSHOT_KEY).value)

    monkeypatch.setattr(share_usage, "MAX_ENTRIES", 0)
    share_usage.request_scan(db)
    collect_share_usage(db)

    settings = share_usage.public_settings(db)
    assert settings["scan_status"] == "failed"
    assert settings["scan_failure"] == "scan_entry_limit"
    assert db.get(Setting, SNAPSHOT_KEY).value == before
    result = share_usage.share_usage(db, {})
    assert "file limit" in result["failure"]
    assert [item["name"] for item in result["shares"]] == ["Movies"]


def test_interrupted_scan_runs_again_and_changed_settings_discard_results(
    db: Session, tmp_path: Path, scannable: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path / "Movies" / "A" / "a.mkv", 4000)
    _enable(db, tmp_path)

    def interrupted(*_: object) -> dict:
        raise ShareScanError("interrupted")

    monkeypatch.setattr(share_usage, "scan_storage", interrupted)
    collect_share_usage(db)
    value = db.get(Setting, SETTING_KEY).value
    assert value["scan_status"] == "pending"
    assert value["scan_requested"] is True

    value = dict(value) | {"scan_status": "scanning", "scan_requested": False}
    db.get(Setting, SETTING_KEY).value = value
    db.commit()
    share_usage.recover_interrupted_scan(db)
    assert db.get(Setting, SETTING_KEY).value["scan_requested"] is True

    def changes_settings(*_: object) -> dict:
        with Session(db.get_bind()) as other:
            row = other.get(Setting, SETTING_KEY)
            row.value = dict(row.value) | {"excluded_shares": ["Movies"]}
            other.commit()
        return {"shares": []}

    monkeypatch.setattr(share_usage, "scan_storage", changes_settings)
    collect_share_usage(db)
    db.expire_all()
    assert db.get(Setting, SNAPSHOT_KEY) is None


def test_saving_changed_settings_clears_results_and_off_gives_guidance(db: Session) -> None:
    saved = save_settings(db, {"enabled": True, "path": "/mnt", "interval": "daily"})
    assert saved["scan_status"] == "pending"
    assert saved["scan_requested"] is True
    db.add(Setting(key=SNAPSHOT_KEY, value={"fingerprint": "stale", "data": {}}, secret=False))
    db.commit()
    assert share_usage.share_usage(db, {})["guidance"].startswith("No completed scan")

    # Changing only the schedule keeps existing results; changing the path does not.
    save_settings(db, {"enabled": True, "path": "/mnt", "interval": "manual"})
    assert db.get(Setting, SNAPSHOT_KEY) is not None
    save_settings(db, {"enabled": True, "path": "/mnt/user", "interval": "manual"})
    assert db.get(Setting, SNAPSHOT_KEY) is None

    off = save_settings(db, {"enabled": False, "path": "/mnt/user"})
    assert off["scan_status"] == "not_configured"
    result = share_usage.share_usage(db, {})
    assert result["status"] == "not_configured"
    assert "Storage usage scan" in result["guidance"]
    with pytest.raises(ValueError):
        share_usage.request_scan(db)


def test_share_usage_settings_api(authenticated_client: TestClient) -> None:
    try:
        rejected = authenticated_client.put(
            "/api/settings/share-usage", json={"enabled": True, "path": "/config"}
        )
        assert rejected.status_code == 422
        assert (
            authenticated_client.put(
                "/api/settings/share-usage", json={"enabled": True, "path": "/mnt", "extra": 1}
            ).status_code
            == 422
        )
        saved = authenticated_client.put(
            "/api/settings/share-usage",
            json={"enabled": True, "path": "/mnt", "interval": "manual", "excluded_shares": ["x"]},
        )
        assert saved.status_code == 200
        assert saved.json()["scan_status"] == "pending"
        assert authenticated_client.get("/api/settings/share-usage").json()["path"] == "/mnt"
        assert authenticated_client.post("/api/settings/share-usage/scan").status_code == 200
        usage = authenticated_client.get("/api/storage/usage")
        assert usage.status_code == 200
        assert usage.json()["status"] == "pending"
        off = authenticated_client.put("/api/settings/share-usage", json={"enabled": False})
        assert off.json()["scan_status"] == "not_configured"
        assert authenticated_client.post("/api/settings/share-usage/scan").status_code == 409
    finally:
        with SessionLocal() as db:
            for key in (SETTING_KEY, SNAPSHOT_KEY):
                row = db.get(Setting, key)
                if row:
                    db.delete(row)
            db.commit()


def test_storage_path_can_be_browsed(
    authenticated_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "/api/settings/share-usage/directories"
    monkeypatch.setattr(share_usage.os.path, "isdir", lambda path: path == "/mnt")
    start = authenticated_client.get(url).json()
    assert start["directories"] == [{"name": "/mnt", "path": "/mnt"}]
    assert start["selectable"] is False

    found = [{"name": "user", "path": "/mnt/user"}]
    monkeypatch.setattr(share_usage, "list_directories", lambda path, allowed: (found, False))
    assert authenticated_client.get(url, params={"path": "/mnt"}).json() == {
        "path": "/mnt",
        "parent": None,
        "selectable": True,
        "directories": found,
        "truncated": False,
    }
    assert authenticated_client.get(url, params={"path": "/mnt/user"}).json()["parent"] == "/mnt"
    for blocked in ("/", "/config", "/etc/ssl", "/mnt/../config"):
        assert authenticated_client.get(url, params={"path": blocked}).status_code == 422


def test_space_questions_gather_share_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    from serversense.services.sense_jobs import _curated_context

    calls: dict[str, dict] = {}

    def tool(db: Session, name: str, arguments: dict) -> dict:
        calls[name] = arguments
        return {"status": "ready"}

    monkeypatch.setattr("serversense.services.sense_jobs.execute_tool", tool)
    question = (
        "I am confused on why I have no storage. Radarr and sonarr only account for around "
        "30tb I think. I have 72tb of storage."
    )
    with SessionLocal() as db:
        context = _curated_context(db, question, "status", {}, 30000, 20000)
    assert calls["get_share_usage"] == {"limit": 3}
    assert "get_share_usage" in context["telemetry"]


def test_links_inside_one_share_charge_the_library_folder(tmp_path: Path) -> None:
    movie = tmp_path / "data" / "media" / "Arrival.mkv"
    _write(movie, 5000)
    seeding = tmp_path / "data" / "downloads" / "Arrival.2016.mkv"
    seeding.parent.mkdir(parents=True)
    os.link(movie, seeding)
    _write(tmp_path / "data" / "downloads" / "unlinked.mkv", 3000)

    result = scan_storage(tmp_path)

    data = _share(result, "data")
    folders = {item["name"]: item for item in data["folders"]}
    linked = _on_disk(movie)
    assert folders["media"]["bytes"] == linked
    assert folders["downloads"]["counted_elsewhere_bytes"] == linked
    assert folders["downloads"]["single_link_bytes"] == _on_disk(
        tmp_path / "data" / "downloads" / "unlinked.mkv"
    )
    assert result["hardlinks"]["share_pairs"] == [
        {"shares": ["data/downloads", "data/media"], "file_count": 1, "shared_bytes": linked}
    ]
    # Every name of the file was seen, so nothing is left tracked.
    assert result["hardlinks"]["linked_file_count"] == 1


def test_pool_only_unraid_root_never_counts_the_user_views(tmp_path: Path) -> None:
    _write(tmp_path / "user" / "Movies" / "A" / "a.mkv", 4000)
    _write(tmp_path / "user0" / "Movies" / "A" / "a.mkv", 4000)
    result = scan_storage(tmp_path)
    assert result["layout"] == "unraid_disks"
    assert result["total_bytes"] == 0


def test_unusual_names_paths_and_exports_stay_safe(db: Session) -> None:
    assert share_usage._clean_name("bad\udcffname") == "bad?name"
    for path in ("/./config", "/./proc", "/.", "/mnt/./../config"):
        with pytest.raises(ValueError):
            validate_scan_path(path)
    assert validate_scan_path("/mnt/./user") == "/mnt/user"

    from serversense.services.maintenance import _safe_settings

    save_settings(db, {"enabled": True, "path": "/mnt", "excluded_shares": ["Private"]})
    db.add(Setting(key=SNAPSHOT_KEY, value={"data": {"shares": ["Family"]}}, secret=False))
    db.commit()
    exported = str(_safe_settings(db))
    assert "Private" not in exported
    assert "Family" not in exported


def test_unexpected_scan_error_is_recorded_as_failed(
    db: Session, tmp_path: Path, scannable: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(db, tmp_path)

    def broken(*_: object) -> dict:
        raise RuntimeError("secret path")

    monkeypatch.setattr(share_usage, "scan_storage", broken)
    collect_share_usage(db)
    settings = share_usage.public_settings(db)
    assert settings["scan_status"] == "failed"
    assert settings["scan_failure"] == "scan_error"
    assert list(share_usage.share_usage(db, {}))[-1] != "shares"  # No snapshot yet.


def test_scan_progress_is_reported_only_while_a_scan_runs(
    db: Session, tmp_path: Path, scannable: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a.mkv", "b.mkv", "c.mkv"):
        _write(tmp_path / "Movies" / "A" / name, 4000)
    _enable(db, tmp_path)
    monkeypatch.setattr(share_usage, "_used_bytes", lambda _: 10**9)
    seen: list[dict] = []
    add_file = share_usage._Scan.add_file

    def recording(self: share_usage._Scan, *args: object) -> int:
        size = add_file(self, *args)
        seen.append(share_usage.public_settings(db)["scan_progress"])
        return size

    def finishing(*_: object) -> dict:
        seen.append(share_usage.share_usage(db, {})["scan_progress"])
        return {"status": "not_configured"}

    monkeypatch.setattr(share_usage._Scan, "add_file", recording)
    monkeypatch.setattr(share_usage, "_finish_downloads", finishing)
    assert share_usage.public_settings(db)["scan_progress"] is None
    collect_share_usage(db)

    # A first scan is measured against the space in use.
    assert [item["phase"] for item in seen] == ["measuring"] * 3 + ["checking"]
    assert seen[0]["current_share"] == "Movies"
    assert seen[0]["expected_items"] is None
    assert seen[0]["expected_bytes"] == 10**9
    assert seen[-1]["check_step"] == "history"
    assert share_usage.public_settings(db)["scan_progress"] is None
    assert "scan_progress" not in share_usage.share_usage(db, {})

    # The next one is measured against the last scan's item count, and never reports 100%.
    _write(tmp_path / "Movies" / "B" / "d.mkv", 4000)
    _write(tmp_path / "Movies" / "B" / "e.mkv", 4000)
    seen.clear()
    share_usage.request_scan(db)
    collect_share_usage(db)
    percents = [item["percent"] for item in seen]
    assert seen[0]["expected_items"] == 3
    assert percents == sorted(percents)
    assert percents[0] > 0
    assert percents[-2] == 99


def test_progress_and_time_left_follow_the_last_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]
    monkeypatch.setattr(share_usage.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(share_usage, "_used_bytes", lambda _: 0)
    progress = share_usage.ScanProgress(1000)
    progress.plan({"step_seconds": {"walk": 20, "history": 60, "files": 20}})
    scan = share_usage._Scan(set())
    progress.measure(scan, [])
    # Nothing has been measured yet, so the last scan is the best guess.
    assert (progress.public()["percent"], progress.public()["seconds_left"]) == (0, 100)
    seen = []

    def look() -> None:
        shown = progress.public()
        seen.append((shown["percent"], shown["seconds_left"]))

    # Half the walk took 20 seconds, twice as long as last time.
    clock[0], scan.entries = 20.0, 500
    look()
    clock[0], scan.entries = 40.0, 1200
    look()
    progress.start_checking()
    clock[0] = 70.0
    progress.checked("history", 0.5, 5, 10)
    look()
    clock[0] = 100.0
    progress.checked("judging", 0.0, 0, 0)
    look()
    clock[0] = 110.0
    progress.checked("files", 0.5, 1, 2)
    look()
    assert seen == [(9, 100), (19, 80), (49, 50), (79, 20), (89, 10)]
    clock[0] = 120.0
    assert progress.step_seconds() == {"walk": 40.0, "history": 60.0, "files": 20.0}


def test_first_scan_does_not_invent_a_time_left(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(share_usage, "_used_bytes", lambda _: 0)
    progress = share_usage.ScanProgress(100)
    progress.plan({})
    scan = share_usage._Scan(set())
    progress.measure(scan, [])
    scan.entries = 100
    assert progress.public()["percent"] == 59
    assert progress.public()["seconds_left"] is None


def test_a_scan_remembers_how_long_its_steps_took(
    db: Session, tmp_path: Path, scannable: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path / "Movies" / "A" / "a.mkv", 4000)
    _enable(db, tmp_path)
    context = type("Context", (), {"watch": None})()
    monkeypatch.setattr(share_usage, "_prepare_downloads", lambda _: (context, "ready"))
    clock = [0.0]
    monkeypatch.setattr(share_usage.time, "monotonic", lambda: clock[0])
    scan = share_usage.scan_storage
    known: list[dict[str, float]] = []

    def walking(*args: object) -> dict:
        known.append(args[-1].last_seconds)  # type: ignore[attr-defined]
        data = scan(*args)  # type: ignore[arg-type]
        clock[0] += 20
        return data

    def judging(_context: object, _status: str, report: Callable[..., None]) -> dict:
        clock[0] += 70
        report("judging", 0.0, 0, 0)
        clock[0] += 10
        return {"status": "ready"}

    monkeypatch.setattr(share_usage, "scan_storage", walking)
    monkeypatch.setattr(share_usage, "_finish_downloads", judging)
    collect_share_usage(db)
    share_usage.request_scan(db)
    collect_share_usage(db)
    assert known == [{}, {"walk": 20.0, "history": 70.0, "files": 10.0}]


def test_scan_progress_clears_when_a_scan_fails(
    db: Session, tmp_path: Path, scannable: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(db, tmp_path)

    def broken(*_: object) -> dict:
        progress = share_usage.public_settings(db)["scan_progress"]
        # The connected apps are read first, for an unknown time.
        assert progress["phase"] == "connecting"
        assert progress["percent"] is None
        raise ShareScanError("storage_unreadable")

    monkeypatch.setattr(share_usage, "scan_storage", broken)
    collect_share_usage(db)
    settings = share_usage.public_settings(db)
    assert settings["scan_failure"] == "storage_unreadable"
    assert settings["scan_progress"] is None
