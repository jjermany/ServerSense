import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pytest import MonkeyPatch
from sqlalchemy import delete

from serversense.db import SessionLocal
from serversense.models import Alert, Event, StorageSample
from serversense.services import http_requests, model_context
from serversense.services.dashboard_insights import (
    DASHBOARD_FAILURE_EVENT,
    latest_dashboard_summary,
    record_dashboard_summary_failure,
    refresh_dashboard_summary,
)
from serversense.services.storage import latest_storage_sample


@pytest.fixture(autouse=True)
def v1_only_ollama(request: pytest.FixtureRequest) -> None:
    # Most tests here cover the /v1 path used by v1-only "Ollama-compatible" servers.
    if request.node.name != "test_dashboard_summary_is_opt_in_bounded_and_cached":
        model_context.mark_v1_only("http://ollama.test:11434")


def _config(enabled: bool = True, max_runtime_seconds: int = 300) -> dict[str, object]:
    return {
        "provider": "ollama",
        "model": "small-local-model",
        "endpoint": "http://ollama.test:11434",
        "temperature": 0.8,
        "timeout_seconds": 120,
        "max_runtime_seconds": max_runtime_seconds,
        "max_output_tokens": 512,
        "dashboard_summaries": enabled,
    }


def test_dashboard_summary_is_opt_in_bounded_and_cached(monkeypatch: MonkeyPatch) -> None:
    calls: list[dict] = []
    read_timeouts: list[float | None] = []

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        assert not db.in_transaction()
        payload = kwargs["json"]
        assert isinstance(payload, dict)
        calls.append(payload)
        request_timeout = kwargs["timeout"]
        assert isinstance(request_timeout, httpx.Timeout)
        read_timeouts.append(request_timeout.read)
        # Ollama uses its native chat API so num_ctx is sized for the facts.
        assert url == "http://ollama.test:11434/api/chat"
        assert "tools" not in payload
        assert payload["stream"] is False
        assert payload["think"] is False
        assert payload["options"]["num_predict"] == 512
        assert payload["options"]["temperature"] == 0.3
        assert payload["options"]["num_ctx"] in model_context.OLLAMA_CONTEXT_STEPS
        assert "untrusted JSON data" in payload["messages"][0]["content"]
        assert "combined_array_data_disks" in payload["messages"][0]["content"]
        assert "12-hour format with AM or PM" in payload["messages"][0]["content"]
        assert "never call them scheduled imports" in payload["messages"][0]["content"]
        facts = json.loads(payload["messages"][1]["content"].split("\n", 1)[1])
        assert "media_inventory_changes_7_days" in facts
        assert "evidence_note" in facts["media_inventory_changes_7_days"]
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "message": {
                    "role": "assistant",
                    "content": "  Storage remains healthy.  Recent activity is measured and no active issue needs attention. ",
                },
                "done": True,
            },
        )

    monkeypatch.setattr(http_requests, "post", fake_post)
    now = datetime.now(UTC)
    with SessionLocal() as db:
        db.execute(delete(Event).where(Event.event_type == "sense_dashboard_summary"))
        db.add(
            StorageSample(
                timestamp=now,
                total_bytes=10_000,
                used_bytes=4_000,
                free_bytes=6_000,
                source="test",
            )
        )
        db.commit()

        assert refresh_dashboard_summary(db, _config(False), now) is None
        assert calls == []

        event = refresh_dashboard_summary(db, _config(max_runtime_seconds=600), now)
        assert event is not None
        assert event.message == (
            "Storage remains healthy. Recent activity is measured and no active issue needs attention."
        )
        assert event.data["model"] == "small-local-model"
        assert event.data["storage_source"] == "test"
        assert read_timeouts == [600.0]
        assert refresh_dashboard_summary(db, _config(), now + timedelta(minutes=1)) is None
        assert len(calls) == 1

        alert = Alert(
            alert_type="test_dashboard_refresh",
            severity="warning",
            title="A new measured warning",
            message="A normalized warning appeared.",
            fingerprint=f"dashboard-summary-{now.timestamp()}",
            created_at=now + timedelta(minutes=16),
            updated_at=now + timedelta(minutes=16),
            data={},
        )
        db.add(alert)
        db.commit()
        refreshed = refresh_dashboard_summary(db, _config(), now + timedelta(minutes=16))
        assert refreshed is not None
        assert refreshed.severity == "warning"
        assert len(calls) == 2
        assert read_timeouts == [600.0, 300.0]

        replacement = StorageSample(
            timestamp=now + timedelta(minutes=17),
            total_bytes=20_000,
            used_bytes=8_000,
            free_bytes=12_000,
            source="unraid_array",
        )
        db.add(replacement)
        db.commit()
        assert latest_dashboard_summary(db, now + timedelta(minutes=17)) is None

        db.delete(alert)
        db.delete(replacement)
        db.execute(delete(Event).where(Event.event_type == "sense_dashboard_summary"))
        db.commit()


def test_failed_refresh_preserves_recent_cached_summary(monkeypatch: MonkeyPatch) -> None:
    now = datetime.now(UTC)

    def fail_post(url: str, **kwargs: object) -> httpx.Response:
        raise httpx.ConnectError("offline", request=httpx.Request("POST", url))

    monkeypatch.setattr(http_requests, "post", fail_post)
    with SessionLocal() as db:
        db.execute(delete(Event).where(Event.event_type == "sense_dashboard_summary"))
        storage = latest_storage_sample(db)
        cached = Event(
            timestamp=now - timedelta(hours=7),
            event_type="sense_dashboard_summary",
            severity="info",
            title="Current server summary",
            message="The last successful cached summary.",
            data={
                "source": "model",
                "model": "small-local-model",
                "storage_source": storage.source if storage else None,
            },
        )
        db.add(cached)
        db.commit()

        try:
            refresh_dashboard_summary(db, _config(), now)
        except httpx.ConnectError:
            pass
        else:
            raise AssertionError("failed model request did not raise")

        assert latest_dashboard_summary(db, now) is not None
        assert latest_dashboard_summary(db, now).message == "The last successful cached summary."
        assert latest_dashboard_summary(db, now + timedelta(hours=6)) is None
        db.delete(cached)
        db.commit()


def test_dashboard_summary_converts_military_time(
    monkeypatch: MonkeyPatch,
) -> None:
    now = datetime.now(UTC) + timedelta(days=1)

    def military_time_post(url: str, **_: object) -> httpx.Response:
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "choices": [
                    {"message": {"content": "Activity ran at 00:05, 12:30, and 19:00 local time."}}
                ]
            },
        )

    monkeypatch.setattr(http_requests, "post", military_time_post)
    with SessionLocal() as db:
        db.execute(delete(Event).where(Event.event_type == "sense_dashboard_summary"))
        sample = StorageSample(
            timestamp=now,
            total_bytes=10_000,
            used_bytes=4_000,
            free_bytes=6_000,
            source="summary-time-conversion-test",
        )
        db.add(sample)
        db.commit()
        event = refresh_dashboard_summary(db, _config(), now)
        assert event is not None
        assert event.message == ("Activity ran at 12:05 AM, 12:30 PM, and 7:00 PM local time.")
        db.delete(sample)
        db.delete(event)
        db.commit()


def test_dashboard_summary_rejects_guaranteed_import_claims(
    monkeypatch: MonkeyPatch,
) -> None:
    now = datetime.now(UTC) + timedelta(days=2)

    def invalid_post(url: str, **_: object) -> httpx.Response:
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "choices": [
                    {
                        "message": {
                            "content": (
                                "Mayday is scheduled for import at 19:00 local time, "
                                "with no immediate risk of exhaustion."
                            )
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(http_requests, "post", invalid_post)
    with SessionLocal() as db:
        db.execute(delete(Event).where(Event.event_type == "sense_dashboard_summary"))
        sample = StorageSample(
            timestamp=now,
            total_bytes=10_000,
            used_bytes=9_760,
            free_bytes=240,
            source="summary-policy-test",
        )
        db.add(sample)
        db.commit()
        try:
            with pytest.raises(ValueError, match="presentation policy: guaranteed_media"):
                refresh_dashboard_summary(db, _config(), now)

            cached = Event(
                timestamp=now,
                event_type="sense_dashboard_summary",
                severity="info",
                title="Current server summary",
                message="Mayday is scheduled for import at 19:00 local time.",
                data={
                    "source": "model",
                    "model": "small-local-model",
                    "storage_source": "summary-policy-test",
                    "storage_forecast_days": None,
                },
            )
            db.add(cached)
            db.commit()
            assert latest_dashboard_summary(db, now) is None
            db.delete(cached)
        finally:
            db.delete(sample)
            db.commit()


def test_failed_dashboard_summaries_back_off_and_model_change_resets(
    monkeypatch: MonkeyPatch,
) -> None:
    calls: list[str] = []
    now = datetime.now(UTC) + timedelta(days=3)

    def fake_post(url: str, **_: object) -> httpx.Response:
        calls.append(url)
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": "Storage conditions are measured."}}]},
        )

    monkeypatch.setattr(http_requests, "post", fake_post)
    with SessionLocal() as db:
        db.execute(
            delete(Event).where(
                Event.event_type.in_(("sense_dashboard_summary", DASHBOARD_FAILURE_EVENT))
            )
        )
        sample = StorageSample(
            timestamp=now,
            total_bytes=10_000,
            used_bytes=4_000,
            free_bytes=6_000,
            source="summary-backoff-test",
        )
        db.add(sample)
        first = record_dashboard_summary_failure(
            db,
            _config(),
            httpx.ReadTimeout("slow", request=httpx.Request("POST", "http://ollama.test")),
            now,
        )
        db.commit()
        assert first.data["reason"] == "timeout"
        assert first.message == "Dashboard summary provider failure category: timeout"

        assert refresh_dashboard_summary(db, _config(), now + timedelta(minutes=14)) is None
        assert calls == []

        changed = _config()
        changed["model"] = "replacement-model"
        event = refresh_dashboard_summary(db, changed, now + timedelta(minutes=1))
        assert event is not None
        assert len(calls) == 1

        db.delete(sample)
        db.execute(
            delete(Event).where(
                Event.event_type.in_(("sense_dashboard_summary", DASHBOARD_FAILURE_EVENT))
            )
        )
        db.commit()


def test_dashboard_summary_yields_to_interactive_jobs(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(
        "serversense.services.dashboard_insights._interactive_ai_busy", lambda _: True
    )
    monkeypatch.setattr(
        http_requests,
        "post",
        lambda *_args, **_kwargs: pytest.fail("background summary competed with an AI job"),
    )
    now = datetime.now(UTC) + timedelta(days=4)
    with SessionLocal() as db:
        db.execute(delete(Event).where(Event.event_type == "sense_dashboard_summary"))
        sample = StorageSample(
            timestamp=now,
            total_bytes=10_000,
            used_bytes=4_000,
            free_bytes=6_000,
            source="summary-busy-test",
        )
        db.add(sample)
        db.commit()
        assert refresh_dashboard_summary(db, _config(), now) is None
        db.delete(sample)
        db.commit()
