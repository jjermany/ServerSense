from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from serversense.db import SessionLocal
from serversense.models import Integration, MediaActivity
from serversense.services.ai import _required_tool
from serversense.services.tools import execute_tool, model_view

QUESTION = (
    "How many upgrades have we had in the past 7 days and how much net storage was "
    "caused as a result?"
)


def test_upgrade_questions_gather_upgrade_evidence_without_a_media_word() -> None:
    assert _required_tool(QUESTION, []) == "get_quality_upgrades"
    assert _required_tool("How many Docker upgrades were there?", []) is None


def test_model_view_gives_readable_sizes_and_local_times_only() -> None:
    view = model_view(
        {
            "net_bytes_change": 8_700_000_000,
            "previous_bytes": 6_000_000_000,
            "free_bytes": 1_500_000_000_000,
            "used_bytes_change": -2_000_000_000,
            "used_bytes_change_display": "-2.0 GB",
            "bytes_per_day": 39_000_000_000.5,
            "rx_bytes_per_second": 1200,
            "timestamp": "2026-12-11T18:00:00+00:00",
            "timestamp_local_display": "December 11, 2026 at 12:00 PM CST",
            "items": [{"bytes": 5_000_000, "bytes_known": True}],
            "known_upgrade_net_bytes": 4,
            "known_upgrade_net_display": "+4 B",
            "count": 3,
        }
    )
    assert view == {
        "net_bytes_change": "+8.7 GB",
        "previous_bytes": "6.0 GB",
        "free_bytes": "1.5 TB",
        "used_bytes_change_display": "-2.0 GB",
        "bytes_per_day": "+39.0 GB",
        "rx_bytes_per_second": 1200,
        "timestamp_local_display": "December 11, 2026 at 12:00 PM CST",
        "items": [{"bytes": "5.0 MB", "bytes_known": True}],
        "known_upgrade_net_display": "+4 B",
        "count": 3,
    }


def test_upgrade_totals_cover_every_match_and_never_need_adding() -> None:
    now = datetime.now(UTC)
    with SessionLocal() as db:
        names = []
        for provider in ("radarr", "sonarr"):
            source = Integration(
                provider=provider, name=f"Totals {provider}", enabled=True, config={}
            )
            db.add(source)
            db.flush()
            names.append(source.name)
        movies = db.query(Integration).filter_by(name="Totals radarr").one()
        for index in range(3):
            common = {
                "integration_id": movies.id,
                "provider": "radarr",
                "instance_name": movies.name,
                "media_type": "movie",
                "title": f"Film {index}",
                "provider_media_id": 900 + index,
            }
            db.add_all(
                [
                    MediaActivity(
                        **common,
                        external_id=f"totals-del-{index}",
                        occurred_at=now - timedelta(hours=index + 1),
                        event_type="file_deleted",
                        is_upgrade=True,
                        bytes=1_000_000_000,
                        quality="WEBDL-1080p",
                    ),
                    MediaActivity(
                        **common,
                        external_id=f"totals-imp-{index}",
                        occurred_at=now - timedelta(hours=index + 1) + timedelta(seconds=5),
                        event_type="imported",
                        is_upgrade=False,
                        bytes=3_000_000_000,
                        quality="Bluray-2160p",
                    ),
                ]
            )
        db.commit()
        result = execute_tool(db, "get_quality_upgrades", {"days": 7, "limit": 1})
    totals = result["totals_by_instance"]
    assert totals["Totals radarr"]["confirmed_upgrades"] == 3
    assert totals["Totals radarr"]["known_net_bytes_change"] == 6_000_000_000
    assert totals["Totals sonarr"]["confirmed_upgrades"] == 0
    assert result["returned_count"] == 1
    assert model_view(totals)["Totals radarr"]["known_net_bytes_change"] == "+6.0 GB"
    assert list(result)[0] == "totals_by_instance"
    assert "not storage or array usage changes" in result["totals_note"]


def test_upgrade_size_wording_is_file_size_not_storage() -> None:
    from serversense.services.ai import GROUNDED_ANSWER_PROMPT, SYSTEM_PROMPT

    assert "net file-size change from replacements" in SYSTEM_PROMPT
    assert "never a storage, disk or array change" in SYSTEM_PROMPT
    assert "net file-size change from replacements" in GROUNDED_ANSWER_PROMPT


def test_configured_ai_answers_telemetry_questions(
    authenticated_client: TestClient,
) -> None:
    from serversense.models import Setting

    with SessionLocal() as db:
        row = db.get(Setting, "ai")
        original = dict(row.value) if row else None
        if row is None:
            row = Setting(key="ai", value={}, secret=True)
            db.add(row)
        row.value = (original or {}) | {
            "provider": "ollama",
            "model": "m",
            "endpoint": "http://o.test",
        }
        db.commit()
    try:
        stream = authenticated_client.post(
            "/api/ai/chat/stream", json={"message": "How much storage is free?"}
        )
        assert "Queued for SENSE AI" in stream.text.split("\n\n")[0]
        action = authenticated_client.post("/api/ai/chat", json={"message": "Restart Plex"})
        assert action.json()["source"] == "serversense"
        direct = authenticated_client.post(
            "/api/ai/direct", json={"message": "How much storage is free?"}
        )
        assert direct.json()["source"] == "serversense"
    finally:
        with SessionLocal() as db:
            row = db.get(Setting, "ai")
            assert row is not None
            if original is None:
                db.delete(row)
            else:
                row.value = original
            db.commit()
