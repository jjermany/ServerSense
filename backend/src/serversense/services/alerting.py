from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from serversense.models import Alert, DiskSample, DockerSample, Setting
from serversense.services.snapshots import DOCKER_INVENTORY_KEY, latest_inventory
from serversense.services.storage import current_storage_forecasts

CONTAINER_STOPPED_GRACE_PERIOD = timedelta(minutes=10)
AI_ERROR_ALERT_TYPE = "ai_error"
_AI_ERROR_FINGERPRINT = "ai-error-dashboard-summary"
RUNNING_CONTAINER_STATES = {"running", "created"}


def _container_grace_states(db: Session) -> tuple[list[DockerSample], set[str]]:
    """Classify current containers without loading retained history.

    Returns containers stopped beyond the grace period and the IDs of current
    containers with running evidence inside or at the grace boundary.
    """
    stopped: list[DockerSample] = []
    recovered: set[str] = set()
    for latest in latest_inventory(db, DockerSample):
        if latest.status.lower() in RUNNING_CONTAINER_STATES:
            recovered.add(latest.container_id)
            continue
        cutoff = latest.timestamp - CONTAINER_STOPPED_GRACE_PERIOD
        boundary_status = db.scalar(
            select(DockerSample.status)
            .where(
                DockerSample.container_id == latest.container_id,
                DockerSample.timestamp <= cutoff,
            )
            .order_by(DockerSample.timestamp.desc())
            .limit(1)
        )
        if boundary_status is None:
            continue
        if boundary_status.lower() in RUNNING_CONTAINER_STATES:
            recovered.add(latest.container_id)
            continue
        resumed = db.scalar(
            select(DockerSample.id)
            .where(
                DockerSample.container_id == latest.container_id,
                DockerSample.timestamp > cutoff,
                DockerSample.timestamp <= latest.timestamp,
                func.lower(DockerSample.status).in_(RUNNING_CONTAINER_STATES),
            )
            .limit(1)
        )
        if resumed is None:
            stopped.append(latest)
        else:
            recovered.add(latest.container_id)
    return stopped, recovered


def _containers_stopped_beyond_grace_period(
    db: Session,
) -> list[DockerSample]:
    """Check the grace boundary and recent running evidence without loading history."""
    return _container_grace_states(db)[0]


def _upsert(
    db: Session,
    alert_type: str,
    severity: str,
    title: str,
    message: str,
    fingerprint: str,
    data: dict[str, Any],
) -> Alert | None:
    existing = db.scalar(
        select(Alert).where(Alert.fingerprint == fingerprint, Alert.active.is_(True))
    )
    if existing:
        existing.message = message
        existing.severity = severity
        existing.data = data
        return None
    alert = Alert(
        alert_type=alert_type,
        severity=severity,
        title=title,
        message=message,
        fingerprint=fingerprint,
        data=data,
    )
    db.add(alert)
    return alert


def _resolve(db: Session, fingerprint: str, now: datetime) -> None:
    """Close active alerts (dismissed or visible) whose measured condition has cleared.

    Resolved and dismissed records stay persisted for history; a later recurrence of
    the same condition creates a new alert and notification.
    """
    for alert in db.scalars(
        select(Alert).where(Alert.fingerprint == fingerprint, Alert.active.is_(True))
    ):
        alert.active = False
        alert.resolved_at = now


def raise_ai_error(db: Session, message: str, data: dict[str, Any]) -> Alert | None:
    """Record a failed dashboard summary; return an alert only for a new failure streak."""
    return _upsert(
        db,
        AI_ERROR_ALERT_TYPE,
        "warning",
        "AI dashboard summary failed",
        message,
        _AI_ERROR_FINGERPRINT,
        data,
    )


def resolve_ai_error(db: Session) -> None:
    _resolve(db, _AI_ERROR_FINGERPRINT, datetime.now(UTC))


def evaluate_alerts(
    db: Session,
    free_percent_threshold: float = 10,
    temperature_threshold: float = 50,
    forecast_days_threshold: int = 90,
) -> list[Alert]:
    """Create new deterministic alerts and resolve evaluated conditions that cleared.

    Only conditions measured in this evaluation are resolved: missing storage, disk,
    temperature or container telemetry never closes an alert.
    """
    created: list[Alert] = []
    now = datetime.now(UTC)
    # Reuse the shared forecast cache: the 30-day forecast trims its input to its
    # own window, so it is identical to one computed from 30 days of samples, and
    # an unchanged newest sample needs no sample reload at all.
    latest, forecasts = current_storage_forecasts(db)
    if latest is not None:
        # A sample without positive capacity is not a usable free-space measurement.
        if latest.total_bytes > 0:
            free_percent = latest.free_bytes / latest.total_bytes * 100
            if free_percent < free_percent_threshold:
                alert = _upsert(
                    db,
                    "storage_low",
                    "warning",
                    "Array free space is low",
                    f"Only {free_percent:.1f}% of array capacity remains free.",
                    "storage-low",
                    {"free_percent": free_percent},
                )
                if alert:
                    created.append(alert)
            else:
                _resolve(db, "storage-low", now)
        forecast = next(item for item in forecasts if item.window_days == 30)
        if (
            forecast.days_remaining is not None
            and forecast.days_remaining < forecast_days_threshold
        ):
            alert = _upsert(
                db,
                "forecast_low",
                "warning",
                "Storage exhaustion approaching",
                f"The measured 30-day trend projects {forecast.days_remaining:.0f} days remaining.",
                "forecast-low",
                {"days_remaining": forecast.days_remaining},
            )
            if alert:
                created.append(alert)
        elif forecast.confidence != "Insufficient data":
            _resolve(db, "forecast-low", now)
    for disk in latest_inventory(db, DiskSample):
        if disk.smart_status in ("warning", "critical"):
            alert = _upsert(
                db,
                "disk_smart",
                disk.smart_status,
                f"{disk.name} SMART {disk.smart_status}",
                "SMART reports a condition that needs attention.",
                f"smart-{disk.disk_id}",
                {"disk_id": disk.disk_id},
            )
            if alert:
                created.append(alert)
        elif disk.smart_status == "healthy":
            _resolve(db, f"smart-{disk.disk_id}", now)
        if disk.temperature_c is not None and disk.temperature_c >= temperature_threshold:
            alert = _upsert(
                db,
                "disk_temperature",
                "warning",
                f"{disk.name} is hot",
                f"Disk temperature is {disk.temperature_c:.0f}°C.",
                f"temperature-{disk.disk_id}",
                {"temperature_c": disk.temperature_c},
            )
            if alert:
                created.append(alert)
        elif disk.temperature_c is not None:
            _resolve(db, f"temperature-{disk.disk_id}", now)
    current_containers = latest_inventory(db, DockerSample)
    stopped_containers, recovered_containers = _container_grace_states(db)
    # A running sample resets the grace period and resolves the stopped alert; a
    # later stop must again last the full grace period before a new alert.
    for container_id in recovered_containers:
        _resolve(db, f"container-{container_id}", now)
    inventory_known = db.get(Setting, DOCKER_INVENTORY_KEY) is not None or bool(current_containers)
    if inventory_known:
        current_ids = {container.container_id for container in current_containers}
        for alert in db.scalars(
            select(Alert).where(
                Alert.alert_type == "container_stopped",
                Alert.active.is_(True),
            )
        ):
            container_id = str((alert.data or {}).get("container_id") or "")
            if container_id and container_id not in current_ids:
                _resolve(db, alert.fingerprint, now)
    for container in stopped_containers:
        alert = _upsert(
            db,
            "container_stopped",
            "warning",
            f"{container.name} is stopped",
            f"Container state has been {container.status} for at least 10 minutes.",
            f"container-{container.container_id}",
            {"container_id": container.container_id},
        )
        if alert:
            created.append(alert)
    db.commit()
    return created
