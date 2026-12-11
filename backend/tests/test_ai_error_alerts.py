from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from serversense.db import Base
from serversense.models import Alert, Event, Setting, StorageSample
from serversense.services import jobs, notifications
from serversense.services.alerting import evaluate_alerts
from serversense.services.dashboard_insights import _facts

CONFIG: dict[str, Any] = {"provider": "ollama", "model": "m", "dashboard_summaries": True}


class Harness:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.config = dict(CONFIG)
        self.outcome: Exception | Event | None = None
        self.sent: list[tuple[str, str]] = []
        self.delivery_error: Exception | None = None

    def send(self, alert: Alert) -> None:
        self.sent.append((alert.alert_type, alert.message))
        if self.delivery_error:
            raise self.delivery_error

    def run(self, outcome: Exception | Event | None) -> None:
        self.outcome = outcome
        jobs.dashboard_summary_cycle()
        self.db.expire_all()

    def alerts(self) -> list[Alert]:
        return list(self.db.scalars(select(Alert).order_by(Alert.id)))


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory() as db:
        item = Harness(db)

        def refresh(*_: object, **__: object) -> Event | None:
            if isinstance(item.outcome, Exception):
                raise item.outcome
            return item.outcome

        monkeypatch.setattr(jobs, "SessionLocal", factory)
        monkeypatch.setattr(jobs, "read_ai_config", lambda *_a, **_k: item.config)
        monkeypatch.setattr(jobs, "refresh_dashboard_summary", refresh)
        monkeypatch.setattr(notifications, "configured_providers", lambda _: [item])
        yield item
    engine.dispose()


def _http_500() -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://ollama.test")
    error = httpx.HTTPStatusError("x", request=request, response=httpx.Response(500))
    error.provider_detail = "model stopped"  # type: ignore[attr-defined]
    return error


SUCCESS = Event(event_type="x", severity="info", title="x", message="x", data={})


def test_ai_error_notifies_once_per_failure_streak_and_resolves(harness: Harness) -> None:
    harness.run(_http_500())
    assert len(harness.sent) == 1
    assert harness.sent[0][0] == "ai_error"
    assert "HTTP 500: model stopped" in harness.sent[0][1]

    harness.run(httpx.ReadTimeout("slow"))
    assert len(harness.sent) == 1
    assert "timed out" in harness.alerts()[0].message

    # A cycle that did not attempt a summary proves nothing either way.
    harness.run(None)
    assert harness.alerts()[0].active

    harness.run(SUCCESS)
    assert not harness.alerts()[0].active
    assert harness.alerts()[0].resolved_at is not None

    harness.run(_http_500())
    assert len(harness.sent) == 2


def test_turning_summaries_off_clears_the_alert(harness: Harness) -> None:
    harness.run(_http_500())
    harness.config["dashboard_summaries"] = False
    harness.run(None)
    assert not harness.alerts()[0].active


def test_disabled_category_keeps_the_alert_without_sending(harness: Harness) -> None:
    harness.db.add(Setting(key="alerts", value={"notify_ai_errors": False}))
    harness.db.commit()
    harness.run(_http_500())
    assert harness.sent == []
    assert harness.alerts()[0].active


@pytest.mark.parametrize("error", [httpx.ConnectError("offline"), RuntimeError("bug")])
def test_delivery_failure_never_breaks_the_worker(harness: Harness, error: Exception) -> None:
    harness.delivery_error = error
    harness.run(_http_500())
    assert len(harness.sent) == 1
    assert harness.alerts()[0].active


def test_ai_error_survives_monitoring_and_stays_out_of_the_summary(harness: Harness) -> None:
    harness.db.add(
        StorageSample(
            timestamp=datetime.now(UTC),
            total_bytes=10,
            used_bytes=4,
            free_bytes=6,
            source="unraid_array",
        )
    )
    harness.db.commit()
    harness.run(_http_500())
    evaluate_alerts(harness.db)
    assert harness.alerts()[0].active
    facts = _facts(harness.db)
    assert facts is not None and facts["active_alerts"] == []


def test_ai_error_category_defaults_to_on(authenticated_client: TestClient) -> None:
    assert authenticated_client.get("/api/settings/alerts").json()["notify_ai_errors"] is True


async def test_job_stream_sends_keepalives_during_silence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from collections.abc import AsyncIterator

    from serversense.api import ai as ai_api

    async def quiet() -> AsyncIterator[str]:
        await asyncio.sleep(0.05)
        yield "event: message\ndata: {}\n\n"

    monkeypatch.setattr(ai_api, "STREAM_KEEPALIVE_SECONDS", 0.01)
    events = [item async for item in ai_api._with_keepalive(quiet())]
    assert events[0] == ": keep-alive\n\n"
    assert events[-1].startswith("event: message")
