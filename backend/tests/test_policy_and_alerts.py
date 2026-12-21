from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, insert
from sqlalchemy.orm import Session

from serversense.db import Base, SessionLocal
from serversense.models import Alert, DiskSample, DockerSample, StorageSample
from serversense.security import LoginRateLimiter
from serversense.services.alerting import (
    _containers_stopped_beyond_grace_period,
    evaluate_alerts,
)
from serversense.services.permissions import (
    ActionRequest,
    ActionRisk,
    PermissionDenied,
    policy,
)
from serversense.services.tools import TOOLS, containers, disks, execute_tool


def test_tool_registry_has_only_read_only_allowlisted_tools() -> None:
    forbidden = {"shell", "command", "delete", "stop", "restart", "write", "execute"}
    assert len(TOOLS) >= 10
    assert not any(word in name for name in TOOLS for word in forbidden)
    with SessionLocal() as db, pytest.raises(ValueError, match="not permitted"):
        execute_tool(db, "execute_shell", {"command": "whoami"})
    with SessionLocal() as db, pytest.raises(ValueError, match="Unexpected argument"):
        execute_tool(db, "get_server_overview", {"command": "whoami"})
    with SessionLocal() as db, pytest.raises(ValueError, match="too long"):
        execute_tool(db, "get_disk_details", {"disk_id": "x" * 121})
    with SessionLocal() as db:
        result = execute_tool(db, "get_pool_status", {})
        assert isinstance(result["pools"], list)


def test_login_rate_limiter_blocks_repeated_attempts() -> None:
    limiter = LoginRateLimiter(attempts=2, window_seconds=60)
    limiter.check("test-client")
    limiter.check("test-client")
    with pytest.raises(HTTPException) as error:
        limiter.check("test-client")
    assert error.value.status_code == 429
    limiter.reset("test-client")
    limiter.check("test-client")


def test_sense_cannot_escalate_to_future_state_changing_actions() -> None:
    with pytest.raises(PermissionDenied, match="read-only"):
        policy.authorize(
            ActionRequest(
                principal="sense",
                action="restart_container",
                risk=ActionRisk.STATE_CHANGE,
                confirmed_by_user=True,
            )
        )
    with pytest.raises(PermissionDenied, match="explicit user confirmation"):
        policy.authorize(
            ActionRequest(
                principal="administrator",
                action="restart_container",
                risk=ActionRisk.STATE_CHANGE,
                confirmed_by_user=False,
            )
        )


def test_alert_rules_trigger_from_metrics() -> None:
    with SessionLocal() as db:
        now = datetime.now(UTC)
        for days_ago in range(30, -1, -1):
            used = 7_000_000 + (30 - days_ago) * 90_000
            db.add(
                StorageSample(
                    timestamp=now - timedelta(days=days_ago),
                    total_bytes=10_000_000,
                    used_bytes=used,
                    free_bytes=10_000_000 - used,
                    source="test",
                )
            )
        db.add(
            DiskSample(
                timestamp=now,
                disk_id="hot-disk",
                name="Hot Disk",
                role="data",
                total_bytes=1_000_000,
                used_bytes=500_000,
                temperature_c=56,
                smart_status="warning",
                smart_attributes={},
            )
        )
        db.commit()
        evaluate_alerts(db)
        types = {alert.alert_type for alert in db.query(Alert).all()}
        assert "disk_temperature" in types
        assert "disk_smart" in types
        assert "storage_low" in types


def _docker_sample(timestamp: datetime, status: str) -> DockerSample:
    return DockerSample(
        timestamp=timestamp,
        container_id="appdata",
        name="Appdata",
        image="example/appdata:latest",
        status=status,
        health=None,
        started_at=None,
        cpu_percent=None,
        memory_bytes=None,
        restart_count=0,
    )


def _stopped(samples: list[DockerSample]) -> list[DockerSample]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine, expire_on_commit=False) as db:
            db.add_all(samples)
            db.commit()
            return _containers_stopped_beyond_grace_period(db)
    finally:
        engine.dispose()


def test_stopped_container_requires_ten_continuous_minutes() -> None:
    now = datetime.now(UTC)
    nine_minutes = [
        _docker_sample(now, "exited"),
        _docker_sample(now - timedelta(minutes=9), "exited"),
        _docker_sample(now - timedelta(minutes=10), "running"),
    ]
    assert _stopped(nine_minutes) == []

    ten_minutes = [
        _docker_sample(now, "exited"),
        _docker_sample(now - timedelta(minutes=5), "exited"),
        _docker_sample(now - timedelta(minutes=10), "exited"),
        _docker_sample(now - timedelta(minutes=11), "running"),
    ]
    assert _stopped(ten_minutes) == [ten_minutes[0]]


def test_container_restart_resets_stopped_grace_period() -> None:
    now = datetime.now(UTC)
    samples = [
        _docker_sample(now, "exited"),
        _docker_sample(now - timedelta(minutes=4), "exited"),
        _docker_sample(now - timedelta(minutes=5), "running"),
        _docker_sample(now - timedelta(minutes=20), "exited"),
    ]
    assert _stopped(samples) == []


@pytest.mark.parametrize("status", ["running", "created", "RUNNING"])
def test_running_sample_at_grace_boundary_resets_stopped_timer(status: str) -> None:
    now = datetime.now(UTC)
    assert (
        _stopped(
            [
                _docker_sample(now, "exited"),
                _docker_sample(now - timedelta(minutes=10), status),
                _docker_sample(now - timedelta(days=30), "exited"),
            ]
        )
        == []
    )


def test_recently_first_seen_and_removed_containers_do_not_alert() -> None:
    now = datetime.now(UTC)
    assert _stopped([_docker_sample(now, "exited")]) == []
    removed = _docker_sample(now - timedelta(days=2), "exited")
    removed.container_id = "removed"
    assert _stopped([_docker_sample(now, "running"), removed]) == []


def test_inventory_and_alert_checks_do_not_materialize_retained_history() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    now = datetime.now(UTC)
    loaded: list[type] = []
    try:
        with Session(engine) as db:
            # Retained rows include a removed hot disk and removed stopped container.
            db.execute(
                insert(DockerSample),
                [
                    {
                        "timestamp": now - timedelta(days=2, seconds=index),
                        "container_id": "removed",
                        "name": "Removed",
                        "image": "example/removed",
                        "status": "exited",
                    }
                    for index in range(5000)
                ],
            )
            db.execute(
                insert(DiskSample),
                [
                    {
                        "timestamp": now - timedelta(days=2, seconds=index),
                        "disk_id": "removed-disk",
                        "name": "Removed hot disk",
                        "role": "data",
                        "total_bytes": 1000,
                        "used_bytes": 500,
                        "temperature_c": 80,
                        "smart_status": "critical",
                    }
                    for index in range(5000)
                ],
            )
            db.add_all(
                [
                    _docker_sample(now, "exited"),
                    _docker_sample(now - timedelta(minutes=11), "exited"),
                    DiskSample(
                        timestamp=now,
                        disk_id="current-disk",
                        name="Current disk",
                        role="data",
                        total_bytes=1000,
                        used_bytes=500,
                        temperature_c=30,
                        smart_status="healthy",
                    ),
                ]
            )
            db.commit()
            db.expunge_all()

            def record_load(_: Session, instance: object) -> None:
                loaded.append(type(instance))

            event.listen(db, "loaded_as_persistent", record_load)
            assert len(disks(db, {})["disks"]) == 1
            assert len(containers(db, {})["containers"]) == 1
            created = evaluate_alerts(db)
            assert [(alert.alert_type, alert.data) for alert in created] == [
                ("container_stopped", {"container_id": "appdata"})
            ]
            # Only current inventory objects, never the 10,000 retained objects.
            assert loaded.count(DockerSample) <= 2
            assert loaded.count(DiskSample) <= 2
    finally:
        engine.dispose()


def _isolated_alert_db() -> tuple[object, Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine, Session(engine, expire_on_commit=False)


def _storage(timestamp: datetime, free_bytes: int, total_bytes: int = 1_000) -> StorageSample:
    return StorageSample(
        timestamp=timestamp,
        total_bytes=total_bytes,
        used_bytes=max(0, total_bytes - free_bytes),
        free_bytes=free_bytes,
        source="test",
    )


def _alerts(db: Session, fingerprint: str) -> list[Alert]:
    return list(db.query(Alert).filter(Alert.fingerprint == fingerprint).order_by(Alert.id).all())


def test_alert_resolves_when_condition_clears_and_recurrence_creates_new_alert() -> None:
    engine, db = _isolated_alert_db()
    now = datetime.now(UTC)
    try:
        db.add(_storage(now - timedelta(minutes=10), free_bytes=50))
        db.commit()
        first = evaluate_alerts(db)
        assert [alert.fingerprint for alert in first] == ["storage-low"]
        # Deduplicated while the condition remains active.
        assert evaluate_alerts(db) == []
        assert len(_alerts(db, "storage-low")) == 1

        db.add(_storage(now - timedelta(minutes=5), free_bytes=500))
        db.commit()
        assert evaluate_alerts(db) == []
        (resolved,) = _alerts(db, "storage-low")
        assert resolved.active is False
        assert resolved.resolved_at is not None

        db.add(_storage(now, free_bytes=40))
        db.commit()
        recurrence = evaluate_alerts(db)
        assert [alert.fingerprint for alert in recurrence] == ["storage-low"]
        history = _alerts(db, "storage-low")
        assert len(history) == 2
        assert history[0].active is False and history[1].active is True
    finally:
        db.close()
        engine.dispose()  # type: ignore[attr-defined]


def test_dismissed_active_alert_does_not_silence_a_later_recurrence() -> None:
    engine, db = _isolated_alert_db()
    now = datetime.now(UTC)
    try:
        db.add(_storage(now - timedelta(minutes=10), free_bytes=50))
        db.commit()
        (alert,) = evaluate_alerts(db)
        alert.dismissed_at = now
        db.commit()
        # Still active and dismissed: deduplicated, not re-created.
        assert evaluate_alerts(db) == []

        db.add(_storage(now - timedelta(minutes=5), free_bytes=500))
        db.commit()
        evaluate_alerts(db)
        db.add(_storage(now, free_bytes=50))
        db.commit()
        recurrence = evaluate_alerts(db)

        assert len(recurrence) == 1
        assert recurrence[0].dismissed_at is None
        dismissed = _alerts(db, "storage-low")[0]
        # The dismissed record remains for history and deduplication.
        assert dismissed.dismissed_at is not None
        assert dismissed.active is False
    finally:
        db.close()
        engine.dispose()  # type: ignore[attr-defined]


def test_zero_capacity_storage_sample_does_not_create_low_space_alert() -> None:
    engine, db = _isolated_alert_db()
    try:
        db.add(_storage(datetime.now(UTC), free_bytes=0, total_bytes=0))
        db.commit()
        assert [a for a in evaluate_alerts(db) if a.alert_type == "storage_low"] == []
    finally:
        db.close()
        engine.dispose()  # type: ignore[attr-defined]


def test_disk_alerts_resolve_only_from_current_disk_measurements() -> None:
    engine, db = _isolated_alert_db()
    now = datetime.now(UTC)

    def disk(timestamp: datetime, temperature: float | None, smart: str) -> DiskSample:
        return DiskSample(
            timestamp=timestamp,
            disk_id="disk1",
            name="Disk 1",
            role="data",
            total_bytes=1000,
            used_bytes=500,
            temperature_c=temperature,
            smart_status=smart,
            smart_attributes={},
        )

    try:
        db.add(disk(now - timedelta(minutes=10), 60, "warning"))
        db.commit()
        created = {alert.fingerprint for alert in evaluate_alerts(db)}
        assert created == {"smart-disk1", "temperature-disk1"}

        # A disk sample without a temperature reading cannot resolve the hot-disk alert.
        db.add(disk(now - timedelta(minutes=7), None, "unknown"))
        db.commit()
        evaluate_alerts(db)
        assert _alerts(db, "temperature-disk1")[0].active is True
        assert _alerts(db, "smart-disk1")[0].active is True

        db.add(disk(now - timedelta(minutes=5), None, "healthy"))
        db.commit()
        evaluate_alerts(db)
        assert _alerts(db, "temperature-disk1")[0].active is True
        assert _alerts(db, "smart-disk1")[0].active is False

        db.add(disk(now, 35, "healthy"))
        db.commit()
        evaluate_alerts(db)
        assert _alerts(db, "temperature-disk1")[0].active is False
    finally:
        db.close()
        engine.dispose()  # type: ignore[attr-defined]


def test_removed_container_resolves_stopped_alert_after_successful_inventory() -> None:
    engine, db = _isolated_alert_db()
    now = datetime.now(UTC)
    try:
        db.add_all(
            [
                _docker_sample(now - timedelta(minutes=11), "exited"),
                _docker_sample(now, "exited"),
            ]
        )
        db.commit()
        created = evaluate_alerts(db)
        assert [alert.fingerprint for alert in created] == ["container-appdata"]

        later = now + timedelta(minutes=1)
        db.add(
            DockerSample(
                timestamp=later,
                container_id="other",
                name="Other",
                image="example/other:latest",
                status="running",
                health=None,
                started_at=None,
                cpu_percent=None,
                memory_bytes=None,
                restart_count=0,
            )
        )
        db.commit()
        evaluate_alerts(db)
        assert _alerts(db, "container-appdata")[0].active is False
    finally:
        db.close()
        engine.dispose()  # type: ignore[attr-defined]


def test_disk_alerts_are_not_resolved_without_a_disk_snapshot() -> None:
    engine, db = _isolated_alert_db()
    try:
        db.add(
            Alert(
                alert_type="disk_temperature",
                severity="warning",
                title="Disk is hot",
                message="Hot",
                fingerprint="temperature-disk9",
                data={},
            )
        )
        db.commit()
        evaluate_alerts(db)
        assert _alerts(db, "temperature-disk9")[0].active is True
    finally:
        db.close()
        engine.dispose()  # type: ignore[attr-defined]


def test_stopped_container_alert_resolves_after_running_sample_and_can_recur() -> None:
    engine, db = _isolated_alert_db()
    now = datetime.now(UTC)
    try:
        db.add_all(
            [
                _docker_sample(now - timedelta(minutes=40), "exited"),
                _docker_sample(now - timedelta(minutes=30), "exited"),
            ]
        )
        db.commit()
        assert [a.fingerprint for a in evaluate_alerts(db)] == ["container-appdata"]

        db.add(_docker_sample(now - timedelta(minutes=25), "running"))
        db.commit()
        assert evaluate_alerts(db) == []
        assert _alerts(db, "container-appdata")[0].active is False

        # Stopped again, but still inside the 10-minute grace period.
        db.add(_docker_sample(now - timedelta(minutes=20), "exited"))
        db.commit()
        assert evaluate_alerts(db) == []

        db.add(_docker_sample(now - timedelta(minutes=5), "exited"))
        db.commit()
        assert [a.fingerprint for a in evaluate_alerts(db)] == ["container-appdata"]
        assert len(_alerts(db, "container-appdata")) == 2
    finally:
        db.close()
        engine.dispose()  # type: ignore[attr-defined]
