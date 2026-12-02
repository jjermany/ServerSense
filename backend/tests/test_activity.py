import asyncio
from types import SimpleNamespace

import pytest
from pytest import MonkeyPatch

from serversense.services import jobs
from serversense.services.activity import ActiveViewerLease


def test_active_viewer_lease_expires_without_visible_ui_heartbeats() -> None:
    current = [100.0]
    lease = ActiveViewerLease(ttl_seconds=45, clock=lambda: current[0])

    assert lease.is_active() is False
    lease.renew()
    assert lease.is_active() is True

    current[0] = 144.9
    assert lease.is_active() is True
    current[0] = 145.0
    assert lease.is_active() is False


def test_active_viewer_renewal_never_shortens_an_existing_lease() -> None:
    current = [100.0]
    lease = ActiveViewerLease(ttl_seconds=45, clock=lambda: current[0])
    lease.renew()
    current[0] = 120.0
    lease.renew()
    current[0] = 164.9

    assert lease.is_active() is True


def test_active_viewer_enables_five_second_metric_only_cycles(
    monkeypatch: MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        active_metrics_interval_seconds=5,
        active_docker_interval_seconds=15,
        metrics_interval_seconds=30,
        docker_interval_seconds=30,
        storage_interval_seconds=3600,
        disk_interval_seconds=900,
    )
    calls: list[tuple[bool, bool, bool, bool, bool]] = []
    sleeps: list[float] = []

    def collect(*args: bool) -> bool:
        calls.append(args)  # type: ignore[arg-type]
        return True

    async def run_inline(function: object, *args: object) -> object:
        return function(*args)  # type: ignore[operator]

    class StopLoop(Exception):
        pass

    async def stop_after_three_cycles(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 4:
            raise StopLoop

    monkeypatch.setattr(jobs, "get_settings", lambda: settings)
    monkeypatch.setattr(jobs.active_viewers, "is_active", lambda: True)
    monkeypatch.setattr(jobs, "collection_cycle", collect)
    monkeypatch.setattr(jobs, "cleanup_cycle", lambda: None)
    monkeypatch.setattr(jobs.asyncio, "to_thread", run_inline)
    monkeypatch.setattr(jobs.asyncio, "sleep", stop_after_three_cycles)

    with pytest.raises(StopLoop):
        asyncio.run(jobs.monitoring_loop())

    assert sleeps == [2, 5, 5, 5]
    assert calls[0] == (True, True, True, True, True)
    assert calls[1:] == [
        (False, False, False, False, False),
        (False, False, False, False, False),
    ]


def test_monitoring_loop_survives_collection_and_cleanup_exceptions(
    monkeypatch: MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        active_metrics_interval_seconds=5,
        active_docker_interval_seconds=5,
        metrics_interval_seconds=5,
        docker_interval_seconds=5,
        storage_interval_seconds=5,
        disk_interval_seconds=5,
        retention_days=30,
    )
    collections: list[int] = []
    cleanups: list[int] = []
    sleeps: list[float] = []

    def collect(*_: bool) -> bool:
        collections.append(1)
        if len(collections) == 1:
            raise RuntimeError("database is locked")
        return True

    def cleanup() -> None:
        cleanups.append(1)
        raise RuntimeError("too many SQL variables")

    async def run_inline(function: object, *args: object) -> object:
        return function(*args)  # type: ignore[operator]

    class StopLoop(BaseException):
        pass

    async def stop_after_cycles(seconds: float) -> None:
        sleeps.append(seconds)
        if len(collections) >= 3:
            raise StopLoop

    monkeypatch.setattr(jobs, "get_settings", lambda: settings)
    monkeypatch.setattr(jobs.active_viewers, "is_active", lambda: False)
    monkeypatch.setattr(jobs, "collection_cycle", collect)
    monkeypatch.setattr(jobs, "cleanup_cycle", cleanup)
    monkeypatch.setattr(jobs.asyncio, "to_thread", run_inline)
    monkeypatch.setattr(jobs.asyncio, "sleep", stop_after_cycles)

    with pytest.raises(StopLoop):
        asyncio.run(jobs.monitoring_loop())

    assert len(collections) >= 3
    assert len(cleanups) == 1


def test_sense_job_loop_survives_an_iteration_exception(monkeypatch: MonkeyPatch) -> None:
    from serversense.services import sense_jobs

    attempts: list[int] = []

    class StopLoop(BaseException):
        pass

    def reconcile() -> int:
        raise RuntimeError("database is locked")

    def failing_config(db: object) -> dict[str, object]:
        attempts.append(1)
        if len(attempts) < 3:
            raise RuntimeError("database is locked")
        raise StopLoop

    async def no_wait(seconds: float) -> None:
        return None

    monkeypatch.setattr(sense_jobs, "reconcile_interrupted_jobs", reconcile)
    monkeypatch.setattr(sense_jobs, "read_ai_config", failing_config)
    monkeypatch.setattr(sense_jobs.asyncio, "sleep", no_wait)

    with pytest.raises(StopLoop):
        asyncio.run(sense_jobs.sense_job_loop())

    assert len(attempts) == 3


def test_deterministic_notifications_are_dispatched_before_model_explanations(
    monkeypatch: MonkeyPatch,
) -> None:
    order: list[str] = []
    alert = object()

    class FakeDB:
        def __enter__(self) -> "FakeDB":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def get(self, _: object, key: str) -> object | None:
            return SimpleNamespace(value={}) if key == "general" else None

        def rollback(self) -> None:
            return None

    def evaluate(*_: object, **__: object) -> list[object]:
        order.append("persist")
        return [alert]

    def dispatch(db: object, alerts: list[object]) -> list[str]:
        assert alerts == [alert]
        order.append("dispatch")
        return []

    def explain(db: object, alerts: list[object], config: object) -> None:
        order.append("explain")
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(jobs, "SessionLocal", FakeDB)
    monkeypatch.setattr(jobs, "get_settings", lambda: SimpleNamespace(demo_mode=False))
    monkeypatch.setattr(
        jobs,
        "build_collector",
        lambda settings: SimpleNamespace(collect=lambda **_: object()),
    )
    monkeypatch.setattr(jobs, "persist_snapshot", lambda *_, **__: None)
    monkeypatch.setattr(jobs, "evaluate_alerts", evaluate)
    monkeypatch.setattr(jobs, "dispatch_notifications", dispatch)
    monkeypatch.setattr(jobs, "explain_alerts", explain)
    monkeypatch.setattr(
        jobs, "read_ai_config", lambda db, include_secret=False: {"provider": "disabled"}
    )

    assert jobs.collection_cycle() is True
    assert order == ["persist", "dispatch", "explain"]
