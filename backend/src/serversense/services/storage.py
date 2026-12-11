from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Any

from sqlalchemy import Integer, cast, desc, func, select
from sqlalchemy.orm import Session

from serversense.models import Setting, StorageSample
from serversense.services.forecasting import Forecast, calculate_all, refresh_exhaustion

LIVE_STORAGE_KEY = "live_storage"
FORECAST_WINDOW_DAYS = 90
FORECAST_CACHE_SIZE = 8
_forecast_cache: OrderedDict[tuple[Any, ...], tuple[Forecast, ...]] = OrderedDict()
_forecast_cache_lock = Lock()


def latest_storage_sample(db: Session) -> StorageSample | None:
    return db.scalar(select(StorageSample).order_by(desc(StorageSample.timestamp)).limit(1))


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def current_storage_reading(db: Session) -> StorageSample | None:
    """Return the freshest capacity for display, separate from hourly history.

    The live reading is used only when it comes from the same measurement source as
    the newest history sample and is at least as new, so demo, live and older sources
    never mix. The result may be a detached object that was never persisted.
    """
    latest = latest_storage_sample(db)
    row = db.get(Setting, LIVE_STORAGE_KEY)
    if latest is None or row is None or row.value.get("source") != latest.source:
        return latest
    try:
        timestamp = _utc(datetime.fromisoformat(str(row.value["timestamp"])))
        if timestamp < _utc(latest.timestamp):
            return latest
        return StorageSample(
            timestamp=timestamp,
            total_bytes=int(row.value["total_bytes"]),
            used_bytes=int(row.value["used_bytes"]),
            free_bytes=int(row.value["free_bytes"]),
            source=latest.source,
        )
    except (KeyError, TypeError, ValueError):
        return latest


def current_storage_samples(
    db: Session, *, since: datetime | None = None, window_days: int | None = None
) -> list[StorageSample]:
    """Return only samples compatible with the newest measurement source."""
    latest = latest_storage_sample(db)
    if latest is None:
        return []
    if window_days is not None:
        since = latest.timestamp - timedelta(days=window_days)
    statement = select(StorageSample).where(StorageSample.source == latest.source)
    if since is not None:
        statement = statement.where(StorageSample.timestamp >= since)
    return list(db.scalars(statement.order_by(StorageSample.timestamp)))


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _current_source_conditions(db: Session, since: datetime | None) -> list[Any] | None:
    latest = latest_storage_sample(db)
    if latest is None:
        return None
    conditions: list[Any] = [StorageSample.source == latest.source]
    if since is not None:
        conditions.append(StorageSample.timestamp >= since)
    return conditions


def storage_window_summary(
    db: Session, *, since: datetime | None, limit: int
) -> tuple[int, StorageSample | None, list[StorageSample]]:
    """Return the full-window sample count, the oldest sample, and the newest
    ``limit`` samples in chronological order without loading the whole window."""
    conditions = _current_source_conditions(db, since)
    if conditions is None:
        return 0, None, []
    count = int(db.scalar(select(func.count(StorageSample.id)).where(*conditions)) or 0)
    first = db.scalar(
        select(StorageSample)
        .where(*conditions)
        .order_by(StorageSample.timestamp, StorageSample.id)
        .limit(1)
    )
    newest = list(
        db.scalars(
            select(StorageSample)
            .where(*conditions)
            .order_by(desc(StorageSample.timestamp), desc(StorageSample.id))
            .limit(limit)
        )
    )
    newest.reverse()
    return count, first, newest


def downsampled_storage_samples(
    db: Session, *, since: datetime | None, max_points: int
) -> list[StorageSample]:
    """Return at most ``max_points`` current-source samples in chronological order.

    Windows within the bound are returned unchanged. Larger windows are split
    into equal time buckets in SQL and only the latest measured sample of each
    bucket is materialized, so the newest sample is always included and no
    synthetic points are created.
    """
    if max_points < 2:
        raise ValueError("max_points must be at least 2")
    conditions = _current_source_conditions(db, since)
    if conditions is None:
        return []
    count, first_at, last_at = db.execute(
        select(
            func.count(StorageSample.id),
            func.min(StorageSample.timestamp),
            func.max(StorageSample.timestamp),
        ).where(*conditions)
    ).one()
    if not count:
        return []
    if count <= max_points or first_at is None or last_at is None:
        return list(
            db.scalars(
                select(StorageSample)
                .where(*conditions)
                .order_by(StorageSample.timestamp, StorageSample.id)
            )
        )
    start_epoch = int(_as_utc(first_at).timestamp())
    span = max(0, int(_as_utc(last_at).timestamp()) - start_epoch)
    # floor(span / width) + 1 <= max_points buckets.
    width = max(1, -(-span // (max_points - 1)))
    epoch = cast(func.strftime("%s", StorageSample.timestamp), Integer)
    bucket = (epoch - start_epoch) // width
    ranked = (
        select(
            StorageSample.id.label("id"),
            func.row_number()
            .over(
                partition_by=bucket,
                order_by=(StorageSample.timestamp.desc(), StorageSample.id.desc()),
            )
            .label("position"),
        )
        .where(*conditions)
        .subquery()
    )
    chosen = select(ranked.c.id).where(ranked.c.position == 1)
    rows = list(
        db.scalars(
            select(StorageSample)
            .where(StorageSample.id.in_(chosen))
            .order_by(desc(StorageSample.timestamp), desc(StorageSample.id))
            .limit(max_points)
        )
    )
    rows.reverse()
    return rows


def current_storage_forecasts(db: Session) -> tuple[StorageSample | None, list[Forecast]]:
    """Return the newest sample and its deterministic forecasts.

    Forecasts depend only on the current-source samples in the window anchored
    at the newest sample, so a cheap identity (source, newest sample, window
    count and oldest sample) selects a cached result without loading the
    window. Exhaustion dates are re-anchored to the current time on every call
    exactly as a fresh calculation would produce them.
    """
    latest = latest_storage_sample(db)
    if latest is None:
        return None, calculate_all([])
    since = latest.timestamp - timedelta(days=FORECAST_WINDOW_DAYS)
    count, first_id = db.execute(
        select(func.count(StorageSample.id), func.min(StorageSample.id)).where(
            StorageSample.source == latest.source, StorageSample.timestamp >= since
        )
    ).one()
    key = (
        latest.source,
        latest.id,
        latest.timestamp,
        latest.total_bytes,
        latest.used_bytes,
        latest.free_bytes,
        count,
        first_id,
    )
    with _forecast_cache_lock:
        cached = _forecast_cache.get(key)
        if cached is not None:
            _forecast_cache.move_to_end(key)
    if cached is None:
        cached = tuple(calculate_all(current_storage_samples(db, since=since)))
        with _forecast_cache_lock:
            _forecast_cache[key] = cached
            _forecast_cache.move_to_end(key)
            while len(_forecast_cache) > FORECAST_CACHE_SIZE:
                _forecast_cache.popitem(last=False)
    return latest, [refresh_exhaustion(item) for item in cached]


def clear_forecast_cache() -> None:
    with _forecast_cache_lock:
        _forecast_cache.clear()


def storage_scope(sample: StorageSample) -> dict[str, object]:
    if sample.source in {"unraid_array", "demo"}:
        return {
            "scope": "combined_array_data_disks",
            "includes_named_pools": False,
            "measurement_source": sample.source,
        }
    return {
        "scope": "configured_storage_filesystem",
        "includes_named_pools": None,
        "measurement_source": sample.source,
    }
