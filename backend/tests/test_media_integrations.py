from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from serversense.db import SessionLocal
from serversense.models import Integration, MediaActivity, MediaSchedule, StorageSample
from serversense.services import http_requests
from serversense.services.integrations import _activity, collect_integration
from serversense.services.timezones import format_local_datetime
from serversense.services.tools import execute_tool


def test_multiple_named_radarr_instances_and_encrypted_keys(
    authenticated_client: TestClient,
) -> None:
    first = authenticated_client.post(
        "/api/integrations",
        json={
            "provider": "radarr",
            "name": "Movies",
            "url": "http://radarr:7878/",
            "api_key": "movies-secret",
            "enabled": True,
        },
    )
    second = authenticated_client.post(
        "/api/integrations",
        json={
            "provider": "radarr",
            "name": "Anime",
            "url": "http://radarr-anime:7878",
            "api_key": "anime-secret",
            "enabled": True,
        },
    )
    assert first.status_code == 201
    assert second.status_code == 201
    configured = authenticated_client.get("/api/integrations").json()["configured"]
    assert {item["name"] for item in configured} >= {"Movies", "Anime"}
    assert all("api_key" not in item for item in configured)
    with SessionLocal() as db:
        rows = list(
            db.scalars(select(Integration).where(Integration.name.in_(("Movies", "Anime"))))
        )
        assert len(rows) == 2
        assert all("secret" not in str(row.config.get("api_key_encrypted")) for row in rows)


def test_collects_normalized_history_and_deduplicates(
    monkeypatch: object,
) -> None:
    with SessionLocal() as db:
        db.execute(delete(MediaActivity))
        integration = Integration(
            provider="radarr",
            name="Anime",
            enabled=True,
            config={"url": "http://radarr-anime:7878", "api_key_encrypted": "unused"},
        )
        db.add(integration)
        db.commit()
        db.refresh(integration)
        now = datetime.now(UTC)
        imported_at = now - timedelta(hours=1)
        deleted_at = imported_at - timedelta(seconds=1)
        grabbed_at = imported_at - timedelta(minutes=9)

        def fake_request(item: Integration, path: str, params: dict | None = None) -> Any:
            assert not db.in_transaction()
            assert item.id == integration.id
            if path == "movie":
                return []
            if path == "calendar":
                return [
                    {
                        "id": 7,
                        "title": "Upcoming Movie",
                        "digitalRelease": (now + timedelta(days=1)).isoformat(),
                        "monitored": True,
                        "hasFile": False,
                    }
                ]
            assert path == "history"
            return {
                "records": [
                    {
                        "id": 42,
                        "movieId": 1001,
                        "downloadId": "replacement-download",
                        "date": imported_at.isoformat(),
                        "eventType": "downloadFolderImported",
                        "sourceTitle": "/private/download/path.mkv",
                        "quality": {"quality": {"name": "Bluray-2160p"}},
                        "data": {"importedPath": "/private/library/path.mkv"},
                        "movie": {"title": "Example Movie", "movieFile": {"size": 1234}},
                    },
                    {
                        "id": 41,
                        "movieId": 1001,
                        "date": deleted_at.isoformat(),
                        "eventType": "movieFileDeleted",
                        "sourceTitle": "/private/library/old-file.mkv",
                        "quality": {"quality": {"name": "WEBDL-1080p"}},
                        "data": {"reason": "Upgrade", "size": "800"},
                        "movie": {"title": "Example Movie"},
                    },
                    {
                        "id": 40,
                        "movieId": 1001,
                        "downloadId": "replacement-download",
                        "date": grabbed_at.isoformat(),
                        "eventType": "grabbed",
                        "quality": {"quality": {"name": "Bluray-2160p"}},
                        "data": {"size": "1234"},
                        "movie": {"title": "Example Movie"},
                    },
                ]
            }

        from serversense.services import integrations

        monkeypatch.setattr(integrations, "_request", fake_request)  # type: ignore[attr-defined]
        assert collect_integration(db, integration, now) == 3
        integration.config = dict(integration.config) | {"last_collected_at": ""}
        db.commit()
        assert collect_integration(db, integration, now) == 0
        row = db.scalar(
            select(MediaActivity).where(
                MediaActivity.integration_id == integration.id,
                MediaActivity.external_id == "42",
            )
        )
        assert row is not None
        assert row.instance_name == "Anime"
        assert row.title == "Example Movie"
        assert row.quality == "Bluray-2160p"
        assert row.bytes == 1234
        assert row.is_upgrade is False
        assert row.provider_media_id == 1001
        assert row.download_id_hash is not None
        assert "private" not in str(row.__dict__)
        upgrades = execute_tool(db, "get_quality_upgrades", {"days": 1, "instance": "Anime"})
        assert upgrades["activities"][0]["previous_quality"] == "WEBDL-1080p"
        assert upgrades["activities"][0]["quality"] == "Bluray-2160p"
        assert upgrades["activities"][0]["evidence_events"] == [
            "grabbed",
            "file_deleted",
            "imported",
        ]
        imports = execute_tool(
            db,
            "get_media_activity_items",
            {"days": 1, "instance": "Anime", "event_type": "imported"},
        )
        assert imports["activities"][0]["classification"] == "confirmed_quality_upgrade"
        assert imports["activities"][0]["upgrade_evidence_events"] == [
            "grabbed",
            "file_deleted",
            "imported",
        ]
        schedule = db.scalar(
            select(MediaSchedule).where(MediaSchedule.integration_id == integration.id)
        )
        assert schedule is not None
        assert schedule.title == "Upcoming Movie"
        assert schedule.release_type == "digital_release"


def test_media_tools_filter_by_instance_and_explain_storage_evidence() -> None:
    now = datetime.now(UTC)
    with SessionLocal() as db:
        integration = Integration(provider="radarr", name="Movies", enabled=True, config={})
        db.add(integration)
        db.flush()
        db.add(
            MediaActivity(
                integration_id=integration.id,
                external_id="summary-test",
                occurred_at=now,
                provider="radarr",
                instance_name="Movies",
                event_type="imported",
                media_type="movie",
                title="A Movie",
                parent_title=None,
                season_number=None,
                episode_number=None,
                quality="WEBDL-1080p",
                bytes=500,
                is_upgrade=False,
            )
        )
        db.add_all(
            [
                StorageSample(
                    timestamp=now.replace(hour=max(0, now.hour - 1)),
                    total_bytes=10_000,
                    used_bytes=1_000,
                    free_bytes=9_000,
                    source="test",
                ),
                StorageSample(
                    timestamp=now,
                    total_bytes=10_000,
                    used_bytes=1_750,
                    free_bytes=8_250,
                    source="test",
                ),
            ]
        )
        db.commit()
        summary = execute_tool(db, "get_media_activity_summary", {"days": 1, "instance": "Movies"})
        assert summary["instances"]["Movies"]["events"]["imported"] >= 1
        assert summary["measured_storage_change_bytes"] is not None
        assert "do not prove" in summary["evidence_note"]
        items = execute_tool(
            db,
            "get_media_activity_items",
            {"days": 1, "instance": "Movies", "event_type": "imported", "limit": 10},
        )
        assert any(row["title"] == "A Movie" for row in items["activities"])


def test_quality_upgrades_pair_provider_upgrade_deletion_with_import() -> None:
    now = datetime.now(UTC)
    with SessionLocal() as db:
        integration = Integration(provider="sonarr", name="TV upgrades", enabled=True, config={})
        db.add(integration)
        db.flush()
        episode = {"id": 204, "title": "The Episode", "seasonNumber": 2, "episodeNumber": 4}
        records = [
            {
                "id": "upgrade-grab",
                "episodeId": 204,
                "downloadId": "matching-download",
                "date": (now - timedelta(minutes=9)).isoformat(),
                "eventType": "grabbed",
                "quality": {"quality": {"name": "Bluray-2160p"}},
                "data": {"size": "2000"},
                "episode": episode,
                "series": {"title": "The Show"},
            },
            {
                "id": "upgrade-delete",
                "episodeId": 204,
                "date": now.isoformat(),
                "eventType": "episodeFileDeleted",
                "quality": {"quality": {"name": "WEBDL-1080p"}},
                "data": {"reason": "Upgrade", "size": "1000"},
                "episode": episode,
                "series": {"title": "The Show"},
            },
            {
                "id": "upgrade-import",
                "episodeId": 204,
                "downloadId": "matching-download",
                "date": (now + timedelta(seconds=3)).isoformat(),
                "eventType": "downloadFolderImported",
                "quality": {"quality": {"name": "Bluray-2160p"}},
                "data": {"size": "2000"},
                "episode": episode,
                "series": {"title": "The Show"},
            },
        ]
        activities = [_activity(integration, record) for record in records]
        assert all(activity is not None for activity in activities)
        db.add_all([activity for activity in activities if activity is not None])
        db.commit()

        summary = execute_tool(
            db, "get_media_activity_summary", {"days": 1, "instance": "TV upgrades"}
        )
        assert summary["instances"]["TV upgrades"]["confirmed_quality_upgrades"] == 1
        assert summary["confirmed_upgrade_titles"] == [
            {
                "provider": "sonarr",
                "instance": "TV upgrades",
                "media_type": "episode",
                "title": "The Episode",
                "series": "The Show",
                "season": 2,
                "episode": 4,
            }
        ]
        assert summary["upgrade_titles_truncated"] is False

        assert summary["instances"]["TV upgrades"]["explicit_upgrade_deletions"] == 1
        assert summary["instances"]["TV upgrades"]["upgrade_deletions_without_matching_import"] == 0
        assert "paired one-to-one" in summary["quality_upgrade_definition"]
        items = execute_tool(
            db,
            "get_quality_upgrades",
            {"days": 1, "instance": "TV upgrades"},
        )
        assert items["activities"] == [
            {
                "timestamp": (now + timedelta(seconds=3)).isoformat(),
                "timestamp_local_display": format_local_datetime(db, now + timedelta(seconds=3)),
                "provider": "sonarr",
                "instance": "TV upgrades",
                "event_type": "quality_upgraded",
                "media_type": "episode",
                "title": "The Episode",
                "series": "The Show",
                "season": 2,
                "episode": 4,
                "previous_quality": "WEBDL-1080p",
                "quality": "Bluray-2160p",
                "bytes": 2_000,
                "previous_bytes": 1_000,
                "replacement_bytes": 2_000,
                "net_bytes_change": 1_000,
                "evidence": "provider grab followed by deletion reason Upgrade and import",
                "evidence_events": ["grabbed", "file_deleted", "imported"],
            }
        ]
        assert items["known_net_bytes_change"] == 1_000
        assert items["net_change_known_count"] == 1
        assert items["net_change_unknown_count"] == 0
        all_items = execute_tool(
            db,
            "get_media_activity_items",
            {"days": 1, "instance": "TV upgrades", "event_type": "imported"},
        )
        assert len(all_items["activities"]) == 1
        assert all_items["activities"][0]["event_type"] == "quality_upgraded"
        assert all_items["activities"][0]["classification"] == "confirmed_quality_upgrade"
        assert all_items["activities"][0]["explicit_upgrade"] is True
        assert all_items["activities"][0]["previous_bytes"] == 1_000
        assert all_items["activities"][0]["replacement_bytes"] == 2_000
        assert all_items["activities"][0]["net_bytes_change"] == 1_000
        assert all_items["activities"][0]["upgrade_evidence"] == (
            "provider grab followed by deletion reason Upgrade and import"
        )
        assert all_items["activities"][0]["upgrade_evidence_events"] == [
            "grabbed",
            "file_deleted",
            "imported",
        ]


def test_quality_upgrade_net_change_stays_unknown_when_a_size_is_missing() -> None:
    now = datetime.now(UTC)
    with SessionLocal() as db:
        integration = Integration(provider="radarr", name="Movies", enabled=True, config={})
        db.add(integration)
        db.flush()
        common = {
            "integration_id": integration.id,
            "provider": "radarr",
            "instance_name": "Movies",
            "media_type": "movie",
            "title": "A Movie",
            "parent_title": None,
            "season_number": None,
            "episode_number": None,
        }
        db.add_all(
            [
                MediaActivity(
                    **common,
                    external_id="missing-size-delete",
                    occurred_at=now,
                    event_type="file_deleted",
                    quality="WEBDL-1080p",
                    bytes=None,
                    is_upgrade=True,
                ),
                MediaActivity(
                    **common,
                    external_id="missing-size-import",
                    occurred_at=now + timedelta(seconds=2),
                    event_type="imported",
                    quality="WEBDL-2160p",
                    bytes=2_000,
                    is_upgrade=False,
                ),
            ]
        )
        db.commit()

        items = execute_tool(db, "get_quality_upgrades", {"days": 1, "instance": "Movies"})
        assert items["activities"][0]["previous_bytes"] is None
        assert items["activities"][0]["replacement_bytes"] == 2_000
        assert items["activities"][0]["net_bytes_change"] is None
        assert items["known_net_bytes_change"] == 0
        assert items["net_change_known_count"] == 0
        assert items["net_change_unknown_count"] == 1


def test_grab_and_import_without_explicit_upgrade_deletion_stays_unclassified() -> None:
    now = datetime.now(UTC)
    with SessionLocal() as db:
        integration = Integration(
            provider="radarr", name="Unconfirmed movies", enabled=True, config={}
        )
        db.add(integration)
        db.flush()
        common = {
            "integration_id": integration.id,
            "provider": "radarr",
            "instance_name": "Unconfirmed movies",
            "media_type": "movie",
            "title": "Not Proven",
            "parent_title": None,
            "season_number": None,
            "episode_number": None,
            "provider_media_id": 909,
        }
        db.add_all(
            [
                MediaActivity(
                    **common,
                    external_id="ordinary-grab",
                    occurred_at=now - timedelta(minutes=9),
                    event_type="grabbed",
                    quality="WEBDL-2160p",
                    bytes=2_000,
                    is_upgrade=False,
                    download_id_hash="ordinary-download",
                ),
                MediaActivity(
                    **common,
                    external_id="ordinary-delete",
                    occurred_at=now - timedelta(seconds=1),
                    event_type="file_deleted",
                    quality="WEBDL-1080p",
                    bytes=1_000,
                    is_upgrade=False,
                    download_id_hash=None,
                ),
                MediaActivity(
                    **common,
                    external_id="ordinary-import",
                    occurred_at=now,
                    event_type="imported",
                    quality="WEBDL-2160p",
                    bytes=2_000,
                    is_upgrade=False,
                    download_id_hash="ordinary-download",
                ),
            ]
        )
        db.commit()

        imports = execute_tool(
            db,
            "get_media_activity_items",
            {"days": 1, "instance": "Unconfirmed movies", "event_type": "imported"},
        )
        assert imports["activities"][0]["classification"] == "unclassified_import"
        assert imports["activities"][0]["explicit_upgrade"] is False
        assert imports["activities"][0]["upgrade_evidence"] is None
        upgrades = execute_tool(
            db, "get_quality_upgrades", {"days": 1, "instance": "Unconfirmed movies"}
        )
        assert upgrades["activities"] == []


def test_upcoming_media_is_normalized_and_not_described_as_guaranteed() -> None:
    now = datetime.now(UTC)
    with SessionLocal() as db:
        integration = Integration(provider="sonarr", name="TV calendar", enabled=True, config={})
        db.add(integration)
        db.flush()
        db.add(
            MediaSchedule(
                integration_id=integration.id,
                external_id="episode:99",
                scheduled_at=now + timedelta(hours=2),
                provider="sonarr",
                instance_name="TV calendar",
                media_type="episode",
                title="Tonight's Episode",
                parent_title="The Show",
                season_number=1,
                episode_number=8,
                release_type="airing",
                monitored=True,
                has_file=False,
            )
        )
        db.commit()

        result = execute_tool(
            db, "get_upcoming_media", {"days": 1, "provider": "sonarr", "limit": 10}
        )
        assert any(item["title"] == "Tonight's Episode" for item in result["items"])
        assert any(
            " AM " in item["scheduled_at_local_display"]
            or " PM " in item["scheduled_at_local_display"]
            for item in result["items"]
        )
        assert "not guaranteed scheduled downloads" in result["terminology_note"]


def test_radarr_calendar_prefers_provider_selected_release_date(
    monkeypatch: object,
) -> None:
    now = datetime(2026, 9, 1, 12, tzinfo=UTC)
    with SessionLocal() as db:
        integration = Integration(
            provider="radarr",
            name="Movie calendar",
            enabled=True,
            config={"url": "http://radarr:7878", "api_key_encrypted": "unused"},
        )
        db.add(integration)
        db.commit()
        db.refresh(integration)

        def fake_request(item: Integration, path: str, params: dict | None = None) -> Any:
            if path == "history":
                return {"records": []}
            if path == "movie":
                return []
            assert path == "calendar"
            return [
                {
                    "id": 2026,
                    "title": "Provider-selected movie",
                    "inCinemas": "2026-09-02T00:00:00Z",
                    "digitalRelease": "2026-09-08T00:00:00Z",
                    "physicalRelease": "2026-09-15T00:00:00Z",
                    "releaseDate": "2026-09-08T00:00:00Z",
                    "monitored": True,
                    "hasFile": False,
                }
            ]

        from serversense.services import integrations

        monkeypatch.setattr(integrations, "_request", fake_request)  # type: ignore[attr-defined]
        collect_integration(db, integration, now)
        schedule = db.scalar(
            select(MediaSchedule).where(MediaSchedule.integration_id == integration.id)
        )

        assert schedule is not None
        assert schedule.scheduled_at.replace(tzinfo=UTC) == datetime(2026, 9, 8, tzinfo=UTC)
        assert schedule.release_type == "digital_release"


def test_integration_test_does_not_follow_redirects(
    authenticated_client: TestClient, monkeypatch: object
) -> None:
    created = authenticated_client.post(
        "/api/integrations",
        json={
            "provider": "sonarr",
            "name": "TV",
            "url": "http://sonarr:8989",
            "api_key": "secret",
        },
    ).json()

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        assert kwargs["follow_redirects"] is False
        assert kwargs["headers"] == {"X-Api-Key": "secret", "Accept": "application/json"}
        return httpx.Response(
            200,
            json={"appName": "Sonarr", "version": "4.0"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(http_requests, "get", fake_get)  # type: ignore[attr-defined]
    response = authenticated_client.post(f"/api/integrations/{created['id']}/test")
    assert response.status_code == 200
    assert response.json()["detail"] == "Connected to Sonarr 4.0."


def test_integration_url_change_discards_history_from_the_previous_server(
    authenticated_client: TestClient,
) -> None:
    created = authenticated_client.post(
        "/api/integrations",
        json={
            "provider": "sonarr",
            "name": "Moved Sonarr",
            "url": "http://sonarr-old:8989",
            "api_key": "moved-secret",
            "enabled": True,
        },
    )
    assert created.status_code == 201
    integration_id = created.json()["id"]
    now = datetime.now(UTC)
    with SessionLocal() as db:
        item = db.get(Integration, integration_id)
        assert item is not None
        item.config = dict(item.config) | {"last_collected_at": now.isoformat()}
        db.add(
            MediaActivity(
                integration_id=integration_id,
                external_id="1",
                occurred_at=now,
                provider="sonarr",
                instance_name="Moved Sonarr",
                event_type="imported",
                media_type="episode",
                title="Old server episode",
            )
        )
        db.add(
            MediaSchedule(
                integration_id=integration_id,
                external_id="1",
                scheduled_at=now + timedelta(days=1),
                provider="sonarr",
                instance_name="Moved Sonarr",
                media_type="episode",
                title="Old server upcoming",
                release_type="airing",
            )
        )
        db.commit()

    renamed_only = authenticated_client.put(
        f"/api/integrations/{integration_id}",
        json={
            "provider": "sonarr",
            "name": "Moved Sonarr TV",
            "url": "http://sonarr-old:8989",
            "enabled": True,
        },
    )
    assert renamed_only.status_code == 200
    with SessionLocal() as db:
        assert db.scalar(
            select(MediaActivity.id).where(MediaActivity.integration_id == integration_id)
        )

    moved = authenticated_client.put(
        f"/api/integrations/{integration_id}",
        json={
            "provider": "sonarr",
            "name": "Moved Sonarr TV",
            "url": "http://sonarr-new:8989",
            "enabled": True,
        },
    )
    assert moved.status_code == 200
    with SessionLocal() as db:
        item = db.get(Integration, integration_id)
        assert item is not None
        assert "last_collected_at" not in item.config
        assert (
            db.scalar(
                select(MediaActivity.id).where(MediaActivity.integration_id == integration_id)
            )
            is None
        )
        assert (
            db.scalar(
                select(MediaSchedule.id).where(MediaSchedule.integration_id == integration_id)
            )
            is None
        )
    authenticated_client.delete(f"/api/integrations/{integration_id}")


def _transient_activity(
    activity_id: int,
    occurred_at: datetime,
    event_type: str,
    *,
    is_upgrade: bool = False,
    download_id_hash: str | None = None,
    quality: str | None = None,
    size: int | None = None,
) -> MediaActivity:
    return MediaActivity(
        id=activity_id,
        integration_id=1,
        external_id=f"transient-{activity_id}",
        occurred_at=occurred_at,
        provider="radarr",
        instance_name="Transient",
        event_type=event_type,
        media_type="movie",
        title="Ordered Movie",
        provider_media_id=77,
        download_id_hash=download_id_hash,
        quality=quality,
        bytes=size,
        is_upgrade=is_upgrade,
    )


def test_upgrade_pairing_is_chronological_and_one_to_one() -> None:
    from serversense.services.tools import _upgrade_pairs

    now = datetime(2026, 11, 1, 12, tzinfo=UTC)
    deleted = _transient_activity(1, now, "file_deleted", is_upgrade=True)
    replacement = _transient_activity(2, now + timedelta(minutes=1), "imported")
    reimport = _transient_activity(3, now + timedelta(minutes=4), "imported")
    # Rows arrive newest-first from the database.
    pairs = _upgrade_pairs([reimport, replacement, deleted])
    assert set(pairs) == {2}
    assert pairs[2].deleted.id == 1

    # A deletion cannot pair past the next Upgrade deletion of the same item.
    first = _transient_activity(10, now, "file_deleted", is_upgrade=True)
    second = _transient_activity(11, now + timedelta(minutes=2), "file_deleted", is_upgrade=True)
    imported = _transient_activity(12, now + timedelta(minutes=3), "imported")
    pairs = _upgrade_pairs([imported, second, first])
    assert {key: chain.deleted.id for key, chain in pairs.items()} == {12: 11}

    # An import corroborated by the grab chain is preferred over an earlier plain import.
    grab = _transient_activity(
        20, now - timedelta(minutes=5), "grabbed", download_id_hash="hash", quality="2160p"
    )
    delete_row = _transient_activity(21, now, "file_deleted", is_upgrade=True)
    plain = _transient_activity(22, now + timedelta(seconds=30), "imported")
    chained = _transient_activity(
        23, now + timedelta(minutes=1), "imported", download_id_hash="hash", quality="2160p"
    )
    pairs = _upgrade_pairs([chained, plain, delete_row, grab])
    assert set(pairs) == {23}
    assert pairs[23].grabbed is not None and pairs[23].grabbed.id == 20

    # Same-instant evidence follows the causal deletion -> import order.
    tied_import = _transient_activity(30, now, "imported")
    tied_delete = _transient_activity(31, now, "file_deleted", is_upgrade=True)
    assert set(_upgrade_pairs([tied_delete, tied_import])) == {30}


def test_plain_reimport_after_replacement_does_not_take_the_upgrade_pair() -> None:
    now = datetime.now(UTC) - timedelta(minutes=30)
    with SessionLocal() as db:
        integration = Integration(provider="radarr", name="Reimports", enabled=True, config={})
        db.add(integration)
        db.flush()
        common = {
            "integration_id": integration.id,
            "provider": "radarr",
            "instance_name": "Reimports",
            "media_type": "movie",
            "title": "Reimported Movie",
            "provider_media_id": 4242,
        }
        db.add_all(
            [
                MediaActivity(
                    **common,
                    external_id="reimport-delete",
                    occurred_at=now,
                    event_type="file_deleted",
                    quality="WEBDL-1080p",
                    bytes=1_000,
                    is_upgrade=True,
                ),
                MediaActivity(
                    **common,
                    external_id="reimport-true-import",
                    occurred_at=now + timedelta(minutes=1),
                    event_type="imported",
                    quality="Bluray-2160p",
                    bytes=2_000,
                    is_upgrade=False,
                ),
                MediaActivity(
                    **common,
                    external_id="reimport-plain",
                    occurred_at=now + timedelta(minutes=4),
                    event_type="imported",
                    quality="Bluray-2160p",
                    bytes=2_500,
                    is_upgrade=False,
                ),
            ]
        )
        db.commit()

        upgrades = execute_tool(db, "get_quality_upgrades", {"days": 1, "instance": "Reimports"})
        assert len(upgrades["activities"]) == 1
        assert upgrades["activities"][0]["replacement_bytes"] == 2_000
        assert upgrades["activities"][0]["net_bytes_change"] == 1_000
        imports = execute_tool(
            db,
            "get_media_activity_items",
            {"days": 1, "instance": "Reimports", "event_type": "imported"},
        )
        classifications = {item["bytes"]: item["classification"] for item in imports["activities"]}
        assert classifications == {
            2_000: "confirmed_quality_upgrade",
            2_500: "unclassified_import",
        }


def test_media_evidence_is_bounded_with_exact_totals_and_labeled_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from serversense.services import tools

    now = datetime.now(UTC) - timedelta(hours=1)
    with SessionLocal() as db:
        integration = Integration(provider="radarr", name="Bounded", enabled=True, config={})
        db.add(integration)
        db.flush()
        db.add_all(
            [
                MediaActivity(
                    integration_id=integration.id,
                    external_id=f"bounded-{index}",
                    occurred_at=now - timedelta(minutes=index * 20),
                    provider="radarr",
                    instance_name="Bounded",
                    event_type="imported",
                    media_type="movie",
                    title=f"Bounded {index}",
                    bytes=100,
                    is_upgrade=False,
                )
                for index in range(6)
            ]
            + [
                MediaActivity(
                    integration_id=integration.id,
                    external_id="bounded-old-deletion",
                    occurred_at=now - timedelta(hours=5),
                    provider="radarr",
                    instance_name="Bounded",
                    event_type="file_deleted",
                    media_type="movie",
                    title="Old deletion",
                    bytes=50,
                    is_upgrade=True,
                )
            ]
        )
        db.commit()

        complete = execute_tool(
            db, "get_media_activity_summary", {"days": 1, "instance": "Bounded"}
        )
        assert complete["upgrade_evidence_truncated"] is False
        assert complete["upgrade_evidence_truncation_note"] is None

        monkeypatch.setattr(tools, "MEDIA_EVIDENCE_LIMIT", 3)
        summary = execute_tool(db, "get_media_activity_summary", {"days": 1, "instance": "Bounded"})
        group = summary["instances"]["Bounded"]
        assert summary["upgrade_evidence_truncated"] is True
        assert "lower bounds" in summary["upgrade_evidence_truncation_note"]
        assert group["events"] == complete["instances"]["Bounded"]["events"]
        assert group["events"] == {"imported": 6, "file_deleted": 1}
        assert group["known_import_bytes"] == 600
        assert group["explicit_upgrade_deletions"] == 1
        assert group["upgrade_deletions_without_matching_import"] == 1

        items = execute_tool(db, "get_media_activity_items", {"days": 1, "instance": "Bounded"})
        assert items["evidence_truncated"] is True
        assert items["matched_count"] == 3
        assert "lower bound" in items["evidence_truncation_note"]
