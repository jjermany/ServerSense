import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from serversense.db import Base
from serversense.models import StorageSample
from serversense.services import dashboard_insights as insights
from serversense.services import http_requests
from serversense.services.forecasting import summarize_cleanups

CONFIG = {
    "provider": "ollama",
    "model": "m",
    "endpoint": "http://ollama.test",
    "dashboard_summaries": True,
}


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        session.add(
            StorageSample(
                timestamp=datetime.now(UTC),
                total_bytes=10,
                used_bytes=4,
                free_bytes=6,
                source="unraid_array",
            )
        )
        session.commit()
        yield session
    engine.dispose()


@pytest.fixture
def failing_server() -> Iterator[tuple[str, dict[str, Any]]]:
    reply: dict[str, Any] = {"status": 500, "body": b"{}"}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(reply["status"])
            self.send_header("Content-Length", str(len(reply["body"])))
            self.end_headers()
            self.wfile.write(reply["body"])

        def log_message(self, *_: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", reply
    server.shutdown()
    server.server_close()


def _fail(db: Session, url: str) -> tuple[dict[str, Any], str]:
    with pytest.raises(httpx.HTTPStatusError) as caught:
        insights.refresh_dashboard_summary(db, CONFIG | {"endpoint": url}, force=True)
    failure = insights.record_dashboard_summary_failure(db, CONFIG, caught.value)
    insights.set_dashboard_refresh_state(db, "failed")
    db.commit()
    return failure.data, insights.dashboard_summary_status(db, CONFIG)["failure_guidance"]


def test_dashboard_shows_the_model_servers_status_and_reason(
    db: Session, failing_server: tuple[str, dict[str, Any]]
) -> None:
    url, reply = failing_server
    reply["body"] = json.dumps({"error": "parser\n failed sk-secret123 " + "x" * 500}).encode()
    data, guidance = _fail(db, url)
    assert data["http_status"] == 500
    assert guidance.startswith("The model server returned HTTP 500: parser failed [redacted] x")
    assert "Check its log" in guidance
    assert "secret123" not in str(data)
    assert len(data["http_detail"]) <= 200


@pytest.mark.parametrize("body", [b"", b"<html>oops</html>", b"x" * 100_000])
def test_unreadable_error_body_still_reports_the_status(
    db: Session, failing_server: tuple[str, dict[str, Any]], body: bytes
) -> None:
    url, reply = failing_server
    reply["body"] = body
    data, guidance = _fail(db, url)
    assert "http_detail" not in data
    assert guidance.startswith("The model server returned HTTP 500. ")


def test_authentication_error_text_is_never_kept(
    db: Session, failing_server: tuple[str, dict[str, Any]]
) -> None:
    url, reply = failing_server
    reply.update(status=401, body=b'{"error": "Incorrect key abc123"}')
    data, guidance = _fail(db, url)
    assert data["reason"] == "authentication"
    assert "abc123" not in str(data) + guidance
    assert "HTTP 401" in guidance


def _busy_facts(size: int) -> dict[str, Any]:
    long = "Very long name " * 20
    change = {"count": 900, "known_logical_net_display": "-1.2 TB"}
    return {
        "current_local_time": "January 1, 2030 at 1:00 PM CST",
        "storage": {
            "current": {"scope": "combined_array_data_disks"},
            "forecasts": [
                {
                    "window_days": d,
                    "bytes_per_day": 1e9,
                    "days_remaining": 50.4,
                    "confidence": "high",
                }
                for d in (7, 30, 90)
            ],
        },
        "resources": {"cpu_percent": 1.0, "memory_percent": 2.0, "load_1m": 3.0},
        "disks": [
            {"name": f"disk{i}", "temperature_c": 30.0 + i, "smart_status": "healthy"}
            for i in range(32)
        ],
        "containers": [
            {"name": long, "status": "exited", "health": "unhealthy"} for _ in range(64)
        ],
        "active_alerts": [
            {"severity": "critical", "title": long, "message": long * 4} for _ in range(5)
        ],
        "media_activity_7_days": {
            "measured_storage_change_bytes": -5_000_000_000,
            "instances": {
                f"{long}{i}": {
                    "events": {"imported": 5},
                    "confirmed_quality_upgrades": 4,
                    "known_upgrade_net_display": "+1.0 GB",
                    "upgrade_unknown_size_count": 2,
                }
                for i in range(size)
            },
            "confirmed_upgrade_titles": [{"title": long, "series": long}] * 10,
            "upgrade_evidence_truncated": True,
        },
        "media_inventory_changes_7_days": {
            "instances": [
                {
                    "instance": long,
                    "status": "failed",
                    "baseline_covers_requested_start": False,
                    "baseline_at_local_display": "December 30, 2029 at 1:00 PM CST",
                    "known_logical_net_display": "-1.2 TB",
                    "unknown_size_count": 3,
                    "boundary_crossing_changes_excluded_from_totals": 2,
                    "changes": {"added": change, "removed": change, "replaced": change},
                }
            ]
            * size,
            "items": [
                {
                    "instance": long,
                    "change_type": "removed",
                    "before": {"title": f"Title {n}"},
                    "after": None,
                    "logical_net_bytes": -n,
                    "logical_net_display": f"-{n}.0 B",
                }
                for n in range(10)
            ],
        },
        "upcoming_media_24_hours": {
            "items": [{"title": long, "scheduled_at_local_display": "1:00 PM"}] * 30
        },
    }


@pytest.mark.parametrize("size", [1, 20])
def test_model_prompt_stays_small_and_keeps_essential_facts(size: int) -> None:
    text = insights._model_facts(_busy_facts(size))
    facts = json.loads(text)
    assert len(text) <= insights.MAX_MODEL_FACT_CHARS
    assert len(facts["alerts"]) == 5
    assert facts["array"]["measured_change_7_days"] == "-5 GB"
    assert [item["window_days"] for item in facts["array"]["forecasts"]] == [7, 30, 90]
    # Ollama's smallest context step must fit the prompt plus the 1,024-token answer.
    prompt_tokens = (len(insights.SYSTEM_PROMPT) + len(text) + 200) // 3
    assert prompt_tokens + 1_024 + 64 < 8_192


def test_model_prompt_keeps_inventory_coverage_and_largest_changes() -> None:
    inventory = insights._compact_inventory(_busy_facts(1)["media_inventory_changes_7_days"])
    instance = inventory["instances"][0]
    assert instance["scan"] == "failed"
    assert instance["tracking_since"].startswith("December 30")
    assert instance["note"] == "3 of 2700 file changes have no recorded file size"
    assert instance["changes"]["removed"] == "900 (-1.2 TB)"
    assert [item["title"] for item in inventory["largest_changes"]][:2] == ["Title 9", "Title 8"]
    assert len(inventory["largest_changes"]) == 9


@pytest.mark.parametrize(
    ("changed", "note"),
    [
        ({}, "no file changes in the past 7 days"),
        ({"baseline_covers_requested_start": False}, "no file changes since tracking began"),
        # Neither a failed scan nor an uncounted change proves that nothing changed.
        ({"status": "collection_failed"}, None),
        ({"boundary_crossing_changes_excluded_from_totals": 2}, None),
        ({"baseline_covers_requested_start": False, "baseline_at_local_display": None}, None),
    ],
)
def test_quiet_instance_is_not_reported_as_missing_sizes(
    changed: dict[str, Any], note: str | None
) -> None:
    row = {
        "instance": "Anime",
        "status": "ready",
        "baseline_covers_requested_start": True,
        "baseline_at_local_display": "December 1, 2029 at 1:00 PM CST",
        "known_logical_net_display": "+0 B",
        "unknown_size_count": 0,
        "boundary_crossing_changes_excluded_from_totals": 0,
        "changes": {},
    }
    instance = insights._compact_inventory({"instances": [row | changed]})["instances"][0]
    assert instance.get("note") == note
    assert "net_size" not in instance


@pytest.mark.parametrize(
    ("upgrades", "missing", "net", "note"),
    [
        (4, 0, "+1.0 GB", None),
        (4, 1, "+1.0 GB", "1 of 4 confirmed upgrades has no recorded file size"),
        (3, 3, None, "3 of 3 confirmed upgrades have no recorded file size"),
        (1, 1, None, "1 of 1 confirmed upgrade has no recorded file size"),
    ],
)
def test_upgrades_without_sizes_are_counted_and_never_shown_as_zero(
    upgrades: int, missing: int, net: str | None, note: str | None
) -> None:
    group = {
        "confirmed_quality_upgrades": upgrades,
        "upgrade_unknown_size_count": missing,
        "known_upgrade_net_display": "+1.0 GB",
    }
    instance = insights._compact_history({"instances": {"Anime": group}})["instances"][0]
    assert instance.get("note") == note
    assert instance.get("upgrade_net_size") == net


def test_prompt_never_calls_a_cleaned_up_array_change_unexplained() -> None:
    assert "never call the array change unexplained" in insights.SYSTEM_PROMPT
    assert "an absent size is not a gap" in insights.SYSTEM_PROMPT


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("+231.0 GB", "+231 GB"),
        ("-1.30 TB", "-1.3 TB"),
        ("13.0 TB", "13 TB"),
        ("grew 271.9 gigabytes", "grew 272 gigabytes"),
        ("99.7% used", "99% used"),
        ("v1.2.3 at 10:00 AM", "v1.2.3 at 10:00 AM"),
    ],
)
def test_summary_amounts_are_whole_numbers(text: str, expected: str) -> None:
    assert insights._whole_numbers(text) == expected


def test_cleanup_is_explained_without_changing_the_forecast(db: Session) -> None:
    db.query(StorageSample).delete()
    gb, start = 10**9, datetime.now(UTC) - timedelta(days=6)
    for hour in range(145):
        # 10 GB an hour, with 1.2 TB deleted over two consecutive samples.
        used = 20_000 * gb + hour * 10 * gb
        used -= 600 * gb * ((hour >= 72) + (hour >= 73))
        db.add(
            StorageSample(
                timestamp=start + timedelta(hours=hour),
                total_bytes=40_000 * gb,
                used_bytes=used,
                free_bytes=40_000 * gb - used,
                source="unraid_array",
            )
        )
    db.commit()
    facts = insights._facts(db)
    assert facts is not None
    array = json.loads(insights._model_facts(facts))["array"]
    assert array["measured_change_7_days"] == "+240 GB"
    assert array["cleanup"].startswith("1 cleanup freed about 1.2 TB in the past 7 days")
    assert array["cleanup"].endswith("change without cleanups: +1.4 TB")
    assert array["projection"].startswith("Without more cleanups, the array fills in about ")
    assert "C" not in "".join(
        json.loads(insights._model_facts(facts)).get("disks", {}).get("readings", [])
    )
    assert array["forecasts"][0]["change_per_day_excluding_cleanups"] == "+240 GB"


def test_transient_reading_is_not_called_a_cleanup() -> None:
    now = datetime.now(UTC)
    samples = [
        StorageSample(
            timestamp=now + timedelta(hours=hour),
            total_bytes=1_000_000,
            used_bytes=100_000 if hour == 5 else 500_000 + hour,
            free_bytes=1,
            source="unraid_array",
        )
        for hour in range(10)
    ]
    assert summarize_cleanups(samples) is None


def test_successful_response_body_is_still_returned(
    failing_server: tuple[str, dict[str, Any]],
) -> None:
    url, reply = failing_server
    reply.update(status=200, body=b'{"ok": true}')
    assert http_requests.post(url, json={}).json() == {"ok": True}


def test_model_prompt_is_thorough_for_a_typical_server() -> None:
    facts = _busy_facts(1)
    for alert in facts["active_alerts"]:
        alert.update(title="Disk hot", message="Disk is hot.")
    for row in facts["containers"]:
        row.update(name="plex", status="running", health="healthy")
    facts["containers"][0]["status"] = "exited"
    for item in facts["upcoming_media_24_hours"]["items"]:
        item["title"] = "A film"
    compact = json.loads(insights._model_facts(facts))
    assert "shortened" not in compact and "omitted" not in compact
    assert len(compact["disks"]["readings"]) == 32
    assert compact["containers"]["not_running"] == ["plex: exited"]
    assert len(compact["upcoming_24_hours"]["next"]) == 30
    assert len(compact["media_history_7_days"]["upgrade_examples"]) == 10


def test_oversized_facts_are_shortened_before_sections_are_dropped() -> None:
    compact = json.loads(insights._model_facts(_busy_facts(20)))
    assert compact["shortened"] is True
    assert "media_inventory_7_days" in compact
