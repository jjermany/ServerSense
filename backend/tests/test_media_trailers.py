from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from serversense.db import Base
from serversense.models import MediaTrailerChange, MediaTrailerSnapshot, Setting
from serversense.services.ai import _required_tool
from serversense.services.media_trailers import (
    collect_media_trailers,
    is_trailer,
    save_library_roots,
    scan_library_roots,
    trailer_title,
    validate_library_path,
)
from serversense.services.tools import TOOLS, execute_tool, model_view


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


def test_trailer_names_are_classified_without_treating_movies_as_trailers() -> None:
    assert is_trailer(Path("Dune (2021)/Dune (2021)-trailer.mkv"))
    assert is_trailer(Path("Dune (2021)/trailer.mp4"))
    assert is_trailer(Path("Dune (2021)/trailers/official.mp4"))
    assert not is_trailer(Path("Dune (2021)/Dune (2021).mkv"))
    assert not is_trailer(Path("Dune (2021)/Dune (2021)-trailer.nfo"))
    assert trailer_title(Path("Dune (2021)/trailers/official.mp4"), "Movies") == "Dune (2021)"
    assert trailer_title(Path("Show Name/Show Name-trailer.mkv"), "TV") == "Show Name"


@pytest.mark.parametrize(
    "path",
    ["relative/movies", "/mnt/user", "/", "/config/library", "/tmp/../etc"],
)
def test_library_paths_reject_unsafe_locations(path: str) -> None:
    with pytest.raises(ValueError):
        validate_library_path(path)


def test_scan_counts_trailer_sizes_and_ignores_escaped_symlinks(tmp_path: Path) -> None:
    library = tmp_path / "movies"
    outside = tmp_path / "outside"
    _write(library / "Arrival (2016)" / "Arrival (2016).mkv", 50)
    _write(library / "Arrival (2016)" / "Arrival (2016)-trailer.mp4", 12)
    _write(library / "Arrival (2016)" / "trailers" / "teaser.mkv", 8)
    _write(outside / "secret-trailer.mp4", 99)
    (library / "Arrival (2016)" / "link-trailer.mp4").symlink_to(outside / "secret-trailer.mp4")

    with pytest.raises(ValueError, match="library_escape"):
        scan_library_roots(
            [{"id": "movies1", "name": "Movies", "path": str(library), "kind": "movie"}]
        )


def test_first_scan_is_a_baseline_and_later_scans_record_size_changes(
    db: Session, tmp_path: Path
) -> None:
    library = tmp_path / "movies"
    trailer = library / "Dune (2021)" / "Dune (2021)-trailer.mkv"
    _write(trailer, 20)
    save_library_roots(
        db,
        [{"name": "Movies", "path": str(library), "kind": "movie"}],
    )
    start = datetime.now(UTC) - timedelta(hours=3)
    collect_media_trailers(db, start)
    assert db.scalar(select(func.count()).select_from(MediaTrailerChange)) == 0
    snapshot = db.get(MediaTrailerSnapshot, 1)
    assert snapshot is not None
    assert len(snapshot.files) == 1
    stored = next(iter(snapshot.files.values()))
    assert stored == {
        "library": "Movies",
        "kind": "movie",
        "title": "Dune (2021)",
        "bytes": 20,
    }
    assert "path" not in stored

    _write(trailer, 35)
    _write(library / "Arrival (2016)" / "Arrival (2016)-trailer.mp4", 10)
    collect_media_trailers(db, datetime.now(UTC))
    changes = list(db.scalars(select(MediaTrailerChange).order_by(MediaTrailerChange.id)))
    assert {row.change_type for row in changes} == {"added", "file_changed"}
    result = execute_tool(db, "get_media_trailer_changes", {"days": 7, "limit": 10})
    assert result["trailer_count"] == 2
    assert result["current_bytes"] == 45
    assert result["known_logical_net_bytes"] == 25
    assert result["current_display"] == "45.0 B"
    assert result["known_logical_net_display"] == "+25.0 B"
    assert all("path" not in item for item in result["items"])
    viewed = model_view(result)
    assert viewed["current_display"] == "45.0 B"
    assert "current_bytes" not in viewed
    assert "logical_net_bytes" not in viewed["items"][0]


def test_failed_scan_preserves_the_previous_snapshot(db: Session, tmp_path: Path) -> None:
    library = tmp_path / "movies"
    _write(library / "Dune (2021)" / "Dune (2021)-trailer.mkv", 20)
    save_library_roots(db, [{"name": "Movies", "path": str(library), "kind": "movie"}])
    collect_media_trailers(db, datetime(2026, 12, 1, tzinfo=UTC))
    library.rename(tmp_path / "moved")
    collect_media_trailers(db, datetime(2026, 12, 1, 2, tzinfo=UTC))
    setting = db.get(Setting, "media_libraries")
    assert setting is not None
    assert setting.value["scan_status"] == "collection_failed"
    assert db.get(MediaTrailerSnapshot, 1) is not None
    assert execute_tool(db, "get_media_trailer_changes", {})["trailer_count"] == 1


def test_changing_library_paths_starts_a_fresh_baseline(db: Session, tmp_path: Path) -> None:
    first = tmp_path / "movies"
    second = tmp_path / "films"
    _write(first / "Dune (2021)" / "Dune (2021)-trailer.mkv", 20)
    _write(second / "Dune (2021)" / "Dune (2021)-trailer.mkv", 40)
    saved = save_library_roots(db, [{"name": "Movies", "path": str(first), "kind": "movie"}])
    collect_media_trailers(db, datetime(2026, 12, 1, tzinfo=UTC))
    save_library_roots(
        db,
        [{"id": saved["roots"][0]["id"], "name": "Movies", "path": str(second), "kind": "movie"}],
    )
    assert db.get(MediaTrailerSnapshot, 1) is None
    collect_media_trailers(db, datetime(2026, 12, 2, tzinfo=UTC))
    assert db.scalar(select(func.count()).select_from(MediaTrailerChange)) == 0
    assert execute_tool(db, "get_media_trailer_changes", {})["current_bytes"] == 40


def test_trailer_questions_require_the_trailer_tool() -> None:
    assert _required_tool("Are trailers contributing to storage growth?", []) == (
        "get_media_trailer_changes"
    )
    assert "get_media_trailer_changes" in TOOLS
    assert "path" not in TOOLS["get_media_trailer_changes"][1]["properties"]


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
