from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from serversense.config import Settings
from serversense.db import Base, SessionLocal
from serversense.models import Alert, Setting, StorageSample
from serversense.services import proactive
from serversense.services.ai_config import read_ai_config
from serversense.services.collectors import Snapshot, UnraidCollector, persist_snapshot
from serversense.services.dashboard_insights import _facts
from serversense.services.storage import LIVE_STORAGE_KEY, current_storage_reading
from serversense.services.tools import array_capacity, storage_forecast

NOW = datetime(2030, 1, 1, 12, tzinfo=UTC)


def _capacity(free: int, source: str = "unraid_array") -> dict[str, object]:
    return {
        "total_bytes": 1000,
        "used_bytes": 1000 - free,
        "free_bytes": free,
        "source": source,
    }


def _snapshot(when: datetime, live: dict[str, object] | None) -> Snapshot:
    return Snapshot(timestamp=when, metric={}, storage=None, live_storage=live)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(StorageSample(timestamp=NOW, **_capacity(500)))
        session.commit()
        yield session
    engine.dispose()


def test_live_reading_updates_current_space_without_growing_history(db: Session) -> None:
    for seconds, free in ((5, 400), (10, 300)):
        persist_snapshot(
            db, _snapshot(NOW + timedelta(seconds=seconds), _capacity(free)), include_storage=False
        )
    reading = current_storage_reading(db)
    assert reading is not None and reading.free_bytes == 300
    assert reading.timestamp == NOW + timedelta(seconds=10)
    assert array_capacity(db, {})["storage"]["free_bytes"] == 300
    assert storage_forecast(db, {})["current"]["free_bytes"] == 300
    db.commit()
    assert db.scalar(select(func.count(StorageSample.id))) == 1


@pytest.mark.parametrize(
    "value",
    [
        {"timestamp": (NOW + timedelta(seconds=5)).isoformat(), **_capacity(1, "demo")},
        {"timestamp": (NOW - timedelta(seconds=5)).isoformat(), **_capacity(1)},
        {"timestamp": "invalid", **_capacity(1)},
        {"source": "unraid_array"},
    ],
)
def test_unusable_live_reading_falls_back_to_history(db: Session, value: dict[str, object]) -> None:
    db.add(Setting(key=LIVE_STORAGE_KEY, value=value))
    db.commit()
    reading = current_storage_reading(db)
    assert reading is not None and reading.free_bytes == 500


def test_live_reading_alone_never_replaces_missing_history() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        persist_snapshot(session, _snapshot(NOW, _capacity(1)))
        assert current_storage_reading(session) is None
    engine.dispose()


def test_unraid_reads_live_capacity_on_every_cycle(
    monkeypatch: MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    collector = UnraidCollector(Settings(config_dir=tmp_path, secret_key="live-storage-test-key"))
    disk = {"name": "disk1", "device": "sdb", "size": "1000", "fsSize": "900", "fsFree": "300"}
    monkeypatch.setattr(collector, "_unraid_disk_sections", lambda: [disk])
    snapshot = collector.collect(False, False, False, False)
    assert snapshot.storage is None
    assert snapshot.live_storage is not None
    assert snapshot.live_storage["free_bytes"] == 300 * 1024

    disk["fsSize"] = "0"
    assert collector.collect(False, False, False, False).live_storage is None
    assert "capacity metadata is incomplete" not in caplog.text


def test_dashboard_summary_facts_omit_current_space(db: Session) -> None:
    facts = _facts(db)
    assert facts is not None
    assert facts["storage"]["current"]["measurement_source"] == "unraid_array"
    assert not {"free_bytes", "used_bytes", "total_bytes"} & set(facts["storage"]["current"])


def test_response_timeout_is_validated_and_sets_runtime(authenticated_client: TestClient) -> None:
    for seconds in (29, 3601):
        response = authenticated_client.put(
            "/api/settings/ai", json={"response_timeout_seconds": seconds}
        )
        assert response.status_code == 422
    body = {
        "provider": "ollama",
        "model": "slow",
        "endpoint": "http://ollama.test",
        "response_timeout_seconds": 900,
    }
    saved = authenticated_client.put("/api/settings/ai", json=body)
    assert saved.json()["response_timeout_seconds"] == 900
    with SessionLocal() as session:
        config = read_ai_config(session)
        assert config["max_runtime_seconds"] == config["timeout_seconds"] == 900
    authenticated_client.put(
        "/api/settings/ai",
        json=body | {"fallback_provider": "codex", "fallback_model": "backup"},
    )
    with SessionLocal() as session:
        config = read_ai_config(session)
        assert config["max_runtime_seconds"] == 900
        assert config["timeout_seconds"] == config["fallback_timeout_seconds"] == 450
    authenticated_client.put("/api/settings/ai", json={"provider": "disabled"})


def test_long_response_timeout_does_not_extend_monitoring_explanations(
    db: Session, monkeypatch: MonkeyPatch
) -> None:
    seen: dict[str, float] = {}

    def complete(config: dict[str, object], _: object) -> tuple[str, dict[str, object]]:
        seen.update({k: float(str(v)) for k, v in config.items() if k.endswith("_seconds")})
        return "Explained.", config

    monkeypatch.setattr(proactive, "complete_with_fallback", complete)
    alert = Alert(
        alert_type="disk_smart",
        severity="warning",
        title="Disk",
        message="Warning",
        fingerprint="live-storage-timeout",
        data={},
    )
    db.add(alert)
    db.commit()
    proactive.explain_alerts(
        db,
        [alert],
        {
            "provider": "ollama",
            "model": "slow",
            "endpoint": "http://ollama.test",
            "proactive_insights": True,
            "timeout_seconds": 3600,
            "fallback_timeout_seconds": 3600,
            "max_runtime_seconds": 3600,
        },
    )
    assert seen["timeout_seconds"] == seen["fallback_timeout_seconds"] == 120
    assert seen["max_runtime_seconds"] == 300
