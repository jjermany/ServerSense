import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from serversense.db import Base
from serversense.models import MediaLibraryChange, MediaLibrarySnapshot, Setting
from serversense.services.ai import _required_tool
from serversense.services.media_libraries import (
    browse_library_directories,
    collect_media_libraries,
    file_category,
    save_library_roots,
    scan_library_roots,
    validate_library_path,
)
from serversense.services.tools import TOOLS, execute_tool, model_view

# A library is an absolute container path ("/media/movies"), which a Windows temporary folder
# never is, and these tests also need symbolic links and named pipes.
container_paths = pytest.mark.skipif(
    os.name != "posix", reason="library folders are POSIX container paths"
)


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def test_title_files_and_subfolders_are_classified() -> None:
    assert file_category(Path("Dune (2021).mkv")) == "video"
    assert file_category(Path("Dune (2021)-trailer.mkv")) == "trailer"
    assert file_category(Path("trailers/official.mp4")) == "trailer"
    assert file_category(Path("Extras/featurette.mkv")) == "extra"
    assert file_category(Path("Dune.en.srt")) == "subtitle"
    assert file_category(Path("poster.jpg")) == "artwork"
    assert file_category(Path("movie.nfo")) == "metadata"
    assert file_category(Path("Album/01 - Track.FLAC")) == "audio"
    assert file_category(Path("soundtrack.mp3")) == "audio"
    assert file_category(Path("notes.txt")) == "other"


@container_paths
def test_music_library_lists_artists_with_album_subfolders(db: Session, tmp_path: Path) -> None:
    library = tmp_path / "music"
    _write(library / "Artist" / "First Album" / "01 - One.flac", 30)
    _write(library / "Artist" / "First Album" / "cover.jpg", 2)
    _write(library / "Artist" / "Second Album" / "01 - Two.mp3", 5)
    save_library_roots(db, [{"name": "Music", "path": str(library), "kind": "music"}])
    collect_media_libraries(db, datetime.now(UTC))
    result = execute_tool(db, "get_media_library_contents", {"days": 7, "limit": 10})
    assert result["libraries"][0]["kind"] == "music"
    title = result["titles"][0]
    assert title["title"] == "Artist"
    assert title["kind"] == "music"
    assert title["categories"]["audio"]["count"] == 2
    assert title["categories"]["audio"]["bytes"] == 35
    assert [folder["name"] for folder in title["folders"]] == ["First Album", "Second Album"]


def test_library_type_must_be_known(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        save_library_roots(None, [{"name": "Books", "path": "/media/books", "kind": "book"}])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "path",
    ["relative/movies", "/mnt/user", "/", "/config/library", "/tmp/../etc"],
)
def test_library_paths_reject_unsafe_locations(path: str) -> None:
    with pytest.raises(ValueError):
        validate_library_path(path)


@container_paths
def test_scan_measures_title_folders_and_rejects_escaped_symlinks(tmp_path: Path) -> None:
    library = tmp_path / "movies"
    outside = tmp_path / "outside"
    _write(library / "Arrival (2016)" / "Arrival (2016).mkv", 50)
    _write(library / "Arrival (2016)" / "Arrival (2016)-trailer.mp4", 12)
    _write(library / "Arrival (2016)" / "Extras" / "featurette.mkv", 8)
    _write(library / "Arrival (2016)" / "Arrival.srt", 3)
    _write(outside / "secret.mkv", 99)
    (library / "Arrival (2016)" / "link.mkv").symlink_to(outside / "secret.mkv")

    with pytest.raises(ValueError, match="library_escape"):
        scan_library_roots(
            [{"id": "movies1", "name": "Movies", "path": str(library), "kind": "movie"}]
        )


@container_paths
def test_first_scan_is_a_baseline_and_later_scans_record_title_changes(
    db: Session, tmp_path: Path
) -> None:
    library = tmp_path / "movies"
    feature = library / "Dune (2021)" / "Dune (2021).mkv"
    _write(feature, 40)
    _write(library / "Dune (2021)" / "Extras" / "featurette.mkv", 10)
    _write(library / "Dune (2021)" / "Dune.nfo", 2)
    save_library_roots(
        db,
        [{"name": "Movies", "path": str(library), "kind": "movie"}],
    )
    start = datetime.now(UTC) - timedelta(hours=3)
    collect_media_libraries(db, start)
    assert db.scalar(select(func.count()).select_from(MediaLibraryChange)) == 0
    snapshot = db.get(MediaLibrarySnapshot, 1)
    assert snapshot is not None
    assert len(snapshot.titles) == 1
    stored = next(iter(snapshot.titles.values()))
    assert stored["title"] == "Dune (2021)"
    assert stored["bytes"] == 52
    assert stored["file_count"] == 3
    assert stored["folder_count"] == 1
    assert stored["categories"]["video"]["bytes"] == 40
    assert stored["categories"]["extra"]["bytes"] == 10
    assert {folder["name"] for folder in stored["folders"]} == {"Title folder", "Extras"}
    assert "path" not in stored

    _write(feature, 55)
    _write(library / "Arrival (2016)" / "Arrival (2016).mkv", 20)
    collect_media_libraries(db, datetime.now(UTC))
    changes = list(db.scalars(select(MediaLibraryChange).order_by(MediaLibraryChange.id)))
    assert {row.change_type for row in changes} == {"added", "title_changed"}
    result = execute_tool(db, "get_media_library_contents", {"days": 7, "limit": 10})
    assert result["title_count"] == 2
    assert result["current_bytes"] == 87
    assert result["known_logical_net_bytes"] == 35
    assert result["current_display"] == "87.0 B"
    assert result["known_logical_net_display"] == "+35.0 B"
    assert result["titles"][0]["folders"]
    assert all("path" not in item for item in result["items"])
    viewed = model_view(result)
    assert viewed["current_display"] == "87.0 B"
    assert "current_bytes" not in viewed
    assert viewed["titles"][0]["bytes"] == "67.0 B"
    assert "logical_net_bytes" not in viewed["items"][0]


@container_paths
def test_failed_scan_preserves_the_previous_snapshot(db: Session, tmp_path: Path) -> None:
    library = tmp_path / "movies"
    _write(library / "Dune (2021)" / "Dune (2021).mkv", 20)
    save_library_roots(db, [{"name": "Movies", "path": str(library), "kind": "movie"}])
    collect_media_libraries(db, datetime(2026, 12, 1, tzinfo=UTC))
    library.rename(tmp_path / "moved")
    collect_media_libraries(db, datetime(2026, 12, 1, 2, tzinfo=UTC))
    setting = db.get(Setting, "media_libraries")
    assert setting is not None
    assert setting.value["scan_status"] == "collection_failed"
    assert db.get(MediaLibrarySnapshot, 1) is not None
    assert execute_tool(db, "get_media_library_contents", {})["title_count"] == 1


@container_paths
def test_changing_library_paths_starts_a_fresh_baseline(db: Session, tmp_path: Path) -> None:
    first = tmp_path / "movies"
    second = tmp_path / "films"
    _write(first / "Dune (2021)" / "Dune (2021).mkv", 20)
    _write(second / "Dune (2021)" / "Dune (2021).mkv", 40)
    saved = save_library_roots(db, [{"name": "Movies", "path": str(first), "kind": "movie"}])
    collect_media_libraries(db, datetime(2026, 12, 1, tzinfo=UTC))
    save_library_roots(
        db,
        [{"id": saved["roots"][0]["id"], "name": "Movies", "path": str(second), "kind": "movie"}],
    )
    assert db.get(MediaLibrarySnapshot, 1) is None
    collect_media_libraries(db, datetime(2026, 12, 2, tzinfo=UTC))
    assert db.scalar(select(func.count()).select_from(MediaLibraryChange)) == 0
    assert execute_tool(db, "get_media_library_contents", {})["current_bytes"] == 40


def test_library_questions_require_the_library_tool() -> None:
    assert _required_tool("What is inside the movie library folders?", []) == (
        "get_media_library_contents"
    )
    assert "get_media_library_contents" in TOOLS
    assert "path" not in TOOLS["get_media_library_contents"][1]["properties"]


@container_paths
def test_scan_skips_non_regular_files_and_rejects_escaped_roots(tmp_path: Path) -> None:
    library = tmp_path / "movies"
    _write(library / "Dune (2021)" / "Dune (2021).mkv", 20)
    fifo = library / "Dune (2021)" / "notes.pipe"
    fifo.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(fifo)
    titles = scan_library_roots(
        [{"id": "movies1", "name": "Movies", "path": str(library), "kind": "movie"}]
    )
    stored = next(iter(titles.values()))
    assert stored["file_count"] == 1
    blocked = tmp_path / "blocked"
    blocked.symlink_to("/sys")
    with pytest.raises(ValueError, match="library_unavailable"):
        scan_library_roots(
            [{"id": "movies1", "name": "Movies", "path": str(blocked), "kind": "movie"}]
        )


@container_paths
def test_renaming_a_library_updates_the_stored_snapshot(db: Session, tmp_path: Path) -> None:
    library = tmp_path / "movies"
    _write(library / "Dune (2021)" / "Dune (2021).mkv", 20)
    saved = save_library_roots(db, [{"name": "Movies", "path": str(library), "kind": "movie"}])
    collect_media_libraries(db, datetime(2026, 12, 1, tzinfo=UTC))
    save_library_roots(
        db,
        [
            {
                "id": saved["roots"][0]["id"],
                "name": "Films",
                "path": str(library),
                "kind": "tv",
            }
        ],
    )
    result = execute_tool(db, "get_media_library_contents", {"library": "Films"})
    assert result["title_count"] == 1
    assert result["libraries"][0]["kind"] == "tv"
    snapshot = db.get(MediaLibrarySnapshot, 1)
    assert snapshot is not None
    stored = next(iter(snapshot.titles.values()))
    assert stored["library"] == "Films"
    assert stored["kind"] == "tv"


@container_paths
def test_directory_picker_lists_child_folders_and_rejects_blocked_paths(
    db: Session, tmp_path: Path
) -> None:
    library = tmp_path / "movies"
    (library / "Dune (2021)").mkdir(parents=True)
    (library / "notes.txt").write_text("ignore")
    listing = browse_library_directories(db, str(library))
    assert listing["selectable"] is True
    assert listing["directories"] == [{"name": "Dune (2021)", "path": str(library / "Dune (2021)")}]
    with pytest.raises(ValueError):
        browse_library_directories(db, "/config")


def test_library_settings_api_rejects_user_share_root(authenticated_client: TestClient) -> None:
    rejected = authenticated_client.put(
        "/api/settings/media-libraries",
        json={"roots": [{"name": "Media", "path": "/mnt/user", "kind": "movie"}]},
    )
    assert rejected.status_code == 422
    saved = authenticated_client.put(
        "/api/settings/media-libraries",
        json={"roots": [{"name": "Movies", "path": "/media/movies", "kind": "movie"}]},
    )
    assert saved.status_code == 200
    assert saved.json()["roots"][0]["path"] == "/media/movies"
    assert saved.json()["scan_status"] == "pending"
    blocked = authenticated_client.get("/api/settings/media-libraries/directories?path=/config")
    assert blocked.status_code == 422
