from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from serversense.api import monitoring
from serversense.db import SessionLocal
from serversense.models import StorageSample
from serversense.services import storage
from serversense.services.forecasting import calculate_all
from serversense.services.storage import (
    clear_forecast_cache,
    current_storage_forecasts,
    current_storage_samples,
    downsampled_storage_samples,
)
from serversense.services.tools import execute_tool

SOURCE = "bounds-test-source"


@pytest.fixture
def db() -> Iterator[Session]:
    clear_forecast_cache()
    with SessionLocal() as session:
        try:
            yield session
        finally:
            session.rollback()
            session.execute(delete(StorageSample).where(StorageSample.source == SOURCE))
            session.commit()
            clear_forecast_cache()


def _add_samples(db: Session, count: int, *, step: timedelta = timedelta(minutes=5)) -> datetime:
    # Far-future timestamps make this the newest measurement source.
    start = datetime(2100, 1, 1, tzinfo=UTC)
    db.add_all(
        [
            StorageSample(
                timestamp=start + step * index,
                total_bytes=10_000_000,
                used_bytes=1_000_000 + index * 100,
                free_bytes=9_000_000 - index * 100,
                source=SOURCE,
            )
            for index in range(count)
        ]
    )
    db.commit()
    return start


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def test_small_windows_are_returned_unchanged(db: Session) -> None:
    _add_samples(db, 12)
    assert [row.id for row in downsampled_storage_samples(db, since=None, max_points=12)] == [
        row.id for row in current_storage_samples(db)
    ]


def test_downsampling_keeps_latest_sample_per_time_bucket(db: Session) -> None:
    start = _add_samples(db, 103)
    all_rows = current_storage_samples(db)
    max_points = 10
    selected = downsampled_storage_samples(db, since=None, max_points=max_points)

    span = int((_utc(all_rows[-1].timestamp) - start).total_seconds())
    width = -(-span // (max_points - 1))
    expected: dict[int, int] = {}
    for row in all_rows:
        expected[int((_utc(row.timestamp) - start).total_seconds()) // width] = row.id
    assert [row.id for row in selected] == list(expected.values())
    assert len(selected) <= max_points
    assert selected[-1].id == all_rows[-1].id
    timestamps = [row.timestamp for row in selected]
    assert timestamps == sorted(timestamps)


def test_storage_history_response_is_bounded_for_long_ranges(
    authenticated_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(monitoring, "STORAGE_HISTORY_MAX_POINTS", 50)
    _add_samples(db, 400)
    newest = current_storage_samples(db)[-1]
    for history_range in ("all", "1y", "90d"):
        response = authenticated_client.get(f"/api/storage/history?range={history_range}")
        assert response.status_code == 200
        points = response.json()
        assert 2 <= len(points) <= 50
        assert {"timestamp", "total_bytes", "used_bytes", "free_bytes"} <= set(points[0])
        assert points[-1]["used_bytes"] == newest.used_bytes
        assert [point["timestamp"] for point in points] == sorted(
            point["timestamp"] for point in points
        )


def test_default_storage_history_bound_covers_minimum_sampling_interval() -> None:
    # 90 days at the five-minute minimum interval would otherwise be 25,920 points.
    assert monitoring.STORAGE_HISTORY_MAX_POINTS == 1000


def test_storage_history_tool_queries_only_latest_samples_and_keeps_full_counts(
    db: Session,
) -> None:
    _add_samples(db, 620)
    rows = current_storage_samples(db)
    history = execute_tool(db, "get_storage_history", {"days": 3650})
    assert history["sample_count"] == 620
    assert history["returned_sample_count"] == 500
    assert history["samples_truncated"] is True
    assert len(history["samples"]) == 500
    assert history["first_used_bytes"] == rows[0].used_bytes
    assert history["last_used_bytes"] == rows[-1].used_bytes
    assert history["used_bytes_change"] == rows[-1].used_bytes - rows[0].used_bytes
    assert [item["used_bytes"] for item in history["samples"]] == [
        row.used_bytes for row in rows[-500:]
    ]


def test_forecasts_are_cached_by_cheap_identity_and_match_fresh_results(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_samples(db, 40, step=timedelta(hours=6))
    calls = 0
    original = storage.calculate_all

    def counting(samples: list[StorageSample]) -> list:
        nonlocal calls
        calls += 1
        return original(samples)

    monkeypatch.setattr(storage, "calculate_all", counting)
    expected = calculate_all(current_storage_samples(db, window_days=90))
    latest, first = current_storage_forecasts(db)
    _, second = current_storage_forecasts(db)
    assert calls == 1
    assert latest is not None and latest.source == SOURCE
    for result in (first, second):
        assert len(result) == len(expected)
        for actual, fresh in zip(result, expected, strict=True):
            assert actual.window_days == fresh.window_days
            assert actual.bytes_per_day == fresh.bytes_per_day
            assert actual.days_remaining == fresh.days_remaining
            assert actual.confidence == fresh.confidence
            assert actual.sample_count == fresh.sample_count
            assert (actual.exhaustion_date is None) == (fresh.exhaustion_date is None)
            if actual.exhaustion_date and fresh.exhaustion_date:
                assert abs(actual.exhaustion_date - fresh.exhaustion_date) < timedelta(seconds=5)

    db.add(
        StorageSample(
            timestamp=_utc(latest.timestamp) + timedelta(hours=6),
            total_bytes=10_000_000,
            used_bytes=latest.used_bytes + 500,
            free_bytes=latest.free_bytes - 500,
            source=SOURCE,
        )
    )
    db.commit()
    current_storage_forecasts(db)
    assert calls == 2


def test_alert_evaluation_reuses_the_cached_forecast_and_matches_a_30_day_window(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from serversense.services import alerting
    from serversense.services.forecasting import calculate_forecast

    _add_samples(db, 60, step=timedelta(days=2))
    calls = 0
    original = storage.calculate_all

    def counting(samples: list[StorageSample]) -> list:
        nonlocal calls
        calls += 1
        return original(samples)

    monkeypatch.setattr(storage, "calculate_all", counting)
    _, forecasts = current_storage_forecasts(db)
    cached_30_day = next(item for item in forecasts if item.window_days == 30)
    fresh_30_day = calculate_forecast(current_storage_samples(db, window_days=30), 30)
    assert cached_30_day.days_remaining == fresh_30_day.days_remaining
    assert cached_30_day.sample_count == fresh_30_day.sample_count

    assert calls == 1

    loads = 0
    original_samples = storage.current_storage_samples

    def counting_samples(*args: object, **kwargs: object) -> list[StorageSample]:
        nonlocal loads
        loads += 1
        return original_samples(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(storage, "current_storage_samples", counting_samples)
    if hasattr(alerting, "current_storage_samples"):
        monkeypatch.setattr(alerting, "current_storage_samples", counting_samples)
    alerting.evaluate_alerts(db, forecast_days_threshold=1)
    alerting.evaluate_alerts(db, forecast_days_threshold=1)
    db.rollback()
    # With an unchanged newest sample, alert checks never reload the sample window.
    assert loads == 0
    assert calls == 1
