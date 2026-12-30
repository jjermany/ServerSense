from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import CursorResult, desc, select, update
from sqlalchemy.orm import Session

from serversense.config import get_settings
from serversense.db import get_db
from serversense.models import (
    Alert,
    DiskSample,
    DockerSample,
    Event,
    MetricSample,
    Setting,
    User,
)
from serversense.schemas import (
    DashboardResponse,
    DownloadCommandRequest,
    DownloadDeleteRequest,
    ForecastResponse,
    ForecastWindow,
    StoragePoint,
)
from serversense.security import current_user
from serversense.services import download_removal
from serversense.services.activity import active_viewers
from serversense.services.ai_config import read_ai_config
from serversense.services.collectors import build_collector
from serversense.services.dashboard_insights import (
    dashboard_summary_status,
    latest_dashboard_summary,
    request_dashboard_summary,
)
from serversense.services.jobs import wake_dashboard_summary
from serversense.services.maintenance import create_backup, diagnostic_bundle
from serversense.services.metrics import calculate_network_rates
from serversense.services.share_usage import download_commands, download_results, share_usage
from serversense.services.snapshots import latest_inventory
from serversense.services.storage import (
    current_storage_forecasts,
    current_storage_reading,
    downsampled_storage_samples,
    storage_scope,
)
from serversense.services.timezones import time_zone_details

# Chart responses stay bounded at the minimum storage sampling interval; larger
# windows keep the latest measured sample per equal time bucket.
STORAGE_HISTORY_MAX_POINTS = 1000

router = APIRouter(prefix="/api", tags=["monitoring"], dependencies=[Depends(current_user)])


@router.post("/activity", status_code=204)
def renew_active_viewer() -> Response:
    active_viewers.renew()
    return Response(status_code=204)


@router.get("/system/detect")
def detect_system() -> dict[str, Any]:
    return build_collector(get_settings()).detect()


@router.get("/system/diagnostics")
def download_diagnostics(db: Session = Depends(get_db)) -> Response:
    return Response(
        diagnostic_bundle(db),
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=serversense-diagnostics.zip"},
    )


@router.post("/system/backup")
def backup_database() -> dict[str, str]:
    path = create_backup()
    return {"ok": "true", "filename": path.name}


def latest_snapshot(db: Session, model: type[DiskSample] | type[DockerSample]) -> list[Any]:
    return latest_inventory(db, model)


def elapsed_since(value: datetime | None) -> int | None:
    if value is None:
        return None
    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value
    return max(0, int((datetime.now(UTC) - aware).total_seconds()))


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def get_storage_forecast(db: Session) -> ForecastResponse:
    _, forecasts = current_storage_forecasts(db)
    latest = current_storage_reading(db)
    if latest is None:
        raise HTTPException(404, "No storage samples are available")
    valid = [item for item in forecasts if item.days_remaining is not None]
    preferred = next(
        (item for item in valid if item.window_days == 30), valid[0] if valid else None
    )
    return ForecastResponse(
        sampled_at=latest.timestamp,
        scope=str(storage_scope(latest)["scope"]),
        current_total_bytes=latest.total_bytes,
        current_used_bytes=latest.used_bytes,
        current_free_bytes=latest.free_bytes,
        forecasts=[ForecastWindow(**item.__dict__) for item in forecasts],
        recommended_window_days=preferred.window_days if preferred else None,
    )


@router.post("/dashboard/summary/refresh", status_code=202)
def refresh_summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    config = read_ai_config(db)
    status = request_dashboard_summary(db, config)
    if status["status"] in {"disabled", "unconfigured", "no_data"}:
        raise HTTPException(409, status["message"])
    wake_dashboard_summary()
    return status


@router.get("/dashboard", response_model=DashboardResponse)
def dashboard(db: Session = Depends(get_db)) -> DashboardResponse:
    storage = current_storage_reading(db)
    metrics = list(db.scalars(select(MetricSample).order_by(desc(MetricSample.timestamp)).limit(2)))
    metric = metrics[0] if metrics else None
    network = calculate_network_rates(metrics[1] if len(metrics) > 1 else None, metric)
    disks = latest_snapshot(db, DiskSample)
    containers = latest_snapshot(db, DockerSample)
    observed_at = [
        _as_utc(value)
        for value in (
            storage.timestamp if storage else None,
            metric.timestamp if metric else None,
            *(item.timestamp for item in disks),
            *(item.timestamp for item in containers),
        )
        if value is not None
    ]
    alerts = list(
        db.scalars(
            select(Alert)
            .where(Alert.active.is_(True), Alert.dismissed_at.is_(None))
            .order_by(desc(Alert.created_at))
            .limit(10)
        )
    )
    general = db.get(Setting, "general")
    general_value = general.value if general else {}
    monitoring = db.get(Setting, "monitoring_state")
    monitoring_value = monitoring.value if monitoring else {}
    forecast = get_storage_forecast(db) if storage else None
    selected = next(
        (item for item in (forecast.forecasts if forecast else []) if item.window_days == 30), None
    )
    insights: list[dict] = []
    ai_config = read_ai_config(db)
    summary_status = dashboard_summary_status(db, ai_config)
    dashboard_summary = (
        latest_dashboard_summary(db)
        if ai_config.get("dashboard_summaries", False)
        and ai_config.get("provider") != "disabled"
        and ai_config.get("model")
        else None
    )
    if dashboard_summary:
        insights.append(
            {
                "severity": dashboard_summary.severity,
                "title": dashboard_summary.title,
                "message": dashboard_summary.message,
                "source": "sense",
                "kind": "dashboard_summary",
                "model": dashboard_summary.data.get("model"),
                "generated_at": dashboard_summary.timestamp.isoformat(),
            }
        )
    active_alert_ids = {alert.id for alert in alerts}
    explanation = next(
        (
            event
            for event in db.scalars(
                select(Event)
                .where(Event.event_type == "sense_alert_explanation")
                .order_by(desc(Event.timestamp))
                .limit(20)
            )
            if active_alert_ids.intersection(event.data.get("alert_ids", []))
        ),
        None,
    )
    if explanation:
        insights.append(
            {
                "severity": explanation.severity,
                "title": explanation.title,
                "message": explanation.message,
                "source": "sense",
                "model": explanation.data.get("model"),
                "generated_at": explanation.timestamp.isoformat(),
            }
        )
    if selected and selected.days_remaining is not None:
        insights.append(
            {
                "severity": "warning" if selected.days_remaining < 180 else "info",
                "title": "Storage trajectory",
                "message": f"At the measured 30-day growth rate, capacity is projected to last approximately {selected.days_remaining:.0f} days.",
                "source": "deterministic",
                "generated_at": storage.timestamp.isoformat() if storage else None,
            }
        )
    hot = max(
        (item for item in disks if item.temperature_c is not None),
        key=lambda item: item.temperature_c or -1,
        default=None,
    )
    if hot:
        insights.append(
            {
                "severity": "warning" if (hot.temperature_c or 0) >= 45 else "info",
                "title": "Disk temperatures",
                "message": f"{hot.name} is currently the hottest drive at {hot.temperature_c:.0f}°C.",
                "source": "deterministic",
                "generated_at": hot.timestamp.isoformat(),
            }
        )
    return DashboardResponse(
        updated_at=max(observed_at) if observed_at else None,
        timezone=time_zone_details(db).name,
        server={
            "name": general_value.get("server_name", "ServerSense Host"),
            "array_status": monitoring_value.get(
                "array_status", "started" if storage else "unknown"
            ),
            "uptime_seconds": metric.uptime_seconds if metric else None,
            "parity": {
                key: monitoring_value.get(key)
                for key in (
                    "parity_action",
                    "parity_position",
                    "parity_size",
                    "parity_errors",
                    "disabled_disks",
                )
            },
            "ups": monitoring_value.get("ups"),
            "pools": monitoring_value.get("pools", []),
        },
        storage={
            "sampled_at": storage.timestamp.isoformat() if storage else None,
            "total_bytes": storage.total_bytes if storage else 0,
            "used_bytes": storage.used_bytes if storage else 0,
            "free_bytes": storage.free_bytes if storage else 0,
            **(storage_scope(storage) if storage else {}),
            "days_remaining": selected.days_remaining if selected else None,
            "growth_bytes_per_day": selected.bytes_per_day if selected else None,
        },
        system={
            "sampled_at": metric.timestamp.isoformat() if metric else None,
            "cpu_percent": metric.cpu_percent if metric else None,
            "memory_percent": metric.memory_percent if metric else None,
            "load_1m": metric.load_1m if metric else None,
            "network_rx_bytes_per_second": network["rx_bytes_per_second"],
            "network_tx_bytes_per_second": network["tx_bytes_per_second"],
            "network_sample_interval_seconds": network["sample_interval_seconds"],
        },
        disks=[
            {
                "id": x.disk_id,
                "sampled_at": x.timestamp.isoformat(),
                "name": x.name,
                "role": x.role,
                "manufacturer": x.manufacturer,
                "model": x.model,
                "serial": x.serial,
                "interface": x.interface,
                "total_bytes": x.total_bytes,
                "used_bytes": x.used_bytes,
                "temperature_c": x.temperature_c,
                "smart_status": x.smart_status,
                "smart_attributes": x.smart_attributes,
            }
            for x in disks
        ],
        containers=[
            {
                "id": x.container_id,
                "sampled_at": x.timestamp.isoformat(),
                "name": x.name,
                "image": x.image,
                "status": x.status,
                "health": x.health,
                "started_at": x.started_at,
                "uptime_seconds": elapsed_since(x.started_at),
                "last_state_change": x.state_changed_at,
                "cpu_percent": x.cpu_percent,
                "memory_bytes": x.memory_bytes,
                "restart_count": x.restart_count,
            }
            for x in containers
        ],
        alerts=[
            {
                "id": x.id,
                "severity": x.severity,
                "type": x.alert_type,
                "title": x.title,
                "message": x.message,
                "created_at": x.created_at,
            }
            for x in alerts
        ],
        insights=insights,
        summary_status=summary_status,
        demo_mode=bool(general_value.get("demo_mode", False)),
    )


@router.get("/storage/history", response_model=list[StoragePoint])
def storage_history(
    range: str = Query(default="30d", pattern="^(24h|7d|30d|90d|1y|all)$"),
    db: Session = Depends(get_db),
) -> list[StoragePoint]:
    durations = {
        "24h": timedelta(hours=24),
        "7d": timedelta(days=7),
        "30d": timedelta(days=30),
        "90d": timedelta(days=90),
        "1y": timedelta(days=365),
    }
    since = datetime.now(UTC) - durations[range] if range != "all" else None
    return [
        StoragePoint(
            timestamp=x.timestamp,
            total_bytes=x.total_bytes,
            used_bytes=x.used_bytes,
            free_bytes=x.free_bytes,
        )
        for x in downsampled_storage_samples(db, since=since, max_points=STORAGE_HISTORY_MAX_POINTS)
    ]


@router.get("/storage/forecast", response_model=ForecastResponse)
def storage_forecast(db: Session = Depends(get_db)) -> ForecastResponse:
    return get_storage_forecast(db)


@router.get("/storage/usage")
def storage_usage(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Share and folder usage from the opt-in scan, for the Storage page."""
    return share_usage(db, {"limit": 10})


@router.get("/storage/downloads")
def storage_downloads(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Completed downloads that can be removed, for the Storage page."""
    return download_results(db, safe_limit=3000, review_limit=100)


@router.post("/storage/downloads/command")
def storage_download_command(
    payload: DownloadCommandRequest, db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Write, never run, a delete command for downloads the last scan marked safe."""
    try:
        return download_commands(db, payload.ids)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "qBittorrent could not be reached to check again") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/storage/downloads/delete")
def storage_download_removal(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Progress of the running removal, or the result of the last one."""
    return download_removal.status(db)


@router.post("/storage/downloads/delete")
def storage_download_delete(
    payload: DownloadDeleteRequest, db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Delete selected downloads, when Settings allows it and DELETE was typed."""
    try:
        return download_removal.start(db, payload.ids, payload.confirmation)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "qBittorrent could not be reached to check again") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/storage/downloads/delete/stop")
def storage_download_delete_stop(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Stop after the download being removed now."""
    download_removal.cancel()
    return download_removal.status(db)


@router.get("/storage/pools")
def storage_pools(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    state = db.get(Setting, "monitoring_state")
    pools = state.value.get("pools", []) if state else []
    return pools if isinstance(pools, list) else []


@router.get("/disks")
def disk_list(db: Session = Depends(get_db)) -> list[dict]:
    rows = latest_snapshot(db, DiskSample)
    return [
        {
            "id": x.disk_id,
            "sampled_at": x.timestamp.isoformat(),
            "name": x.name,
            "role": x.role,
            "manufacturer": x.manufacturer,
            "model": x.model,
            "serial": x.serial,
            "interface": x.interface,
            "total_bytes": x.total_bytes,
            "used_bytes": x.used_bytes,
            "temperature_c": x.temperature_c,
            "smart_status": x.smart_status,
            "smart_attributes": x.smart_attributes,
        }
        for x in rows
    ]


@router.get("/disks/{disk_id}")
def disk_details(disk_id: str, db: Session = Depends(get_db)) -> dict:
    row = db.scalar(
        select(DiskSample)
        .where(DiskSample.disk_id == disk_id)
        .order_by(desc(DiskSample.timestamp))
        .limit(1)
    )
    if not row:
        raise HTTPException(404, "Disk not found")
    history = list(
        db.scalars(
            select(DiskSample)
            .where(DiskSample.disk_id == disk_id)
            .order_by(desc(DiskSample.timestamp))
            .limit(500)
        )
    )
    return {
        "id": row.disk_id,
        "sampled_at": row.timestamp.isoformat(),
        "name": row.name,
        "role": row.role,
        "manufacturer": row.manufacturer,
        "model": row.model,
        "serial": row.serial,
        "interface": row.interface,
        "total_bytes": row.total_bytes,
        "used_bytes": row.used_bytes,
        "temperature_c": row.temperature_c,
        "smart_status": row.smart_status,
        "smart_attributes": row.smart_attributes,
        "temperature_history": [
            {"timestamp": x.timestamp, "temperature_c": x.temperature_c} for x in reversed(history)
        ],
    }


@router.get("/docker")
def docker_list(db: Session = Depends(get_db)) -> list[dict]:
    rows = latest_snapshot(db, DockerSample)
    return [
        {
            "id": x.container_id,
            "sampled_at": x.timestamp.isoformat(),
            "name": x.name,
            "image": x.image,
            "status": x.status,
            "health": x.health,
            "started_at": x.started_at,
            "uptime_seconds": elapsed_since(x.started_at),
            "last_state_change": x.state_changed_at,
            "cpu_percent": x.cpu_percent,
            "memory_bytes": x.memory_bytes,
            "restart_count": x.restart_count,
        }
        for x in rows
    ]


ALERT_LIST_LIMIT = 200


def _alert_payload(alert: Alert) -> dict[str, Any]:
    return {
        "id": alert.id,
        "type": alert.alert_type,
        "severity": alert.severity,
        "title": alert.title,
        "message": alert.message,
        "active": alert.active,
        "acknowledged_at": alert.acknowledged_at,
        "dismissed_at": alert.dismissed_at,
        "resolved_at": alert.resolved_at,
        "created_at": alert.created_at,
        "data": alert.data,
    }


@router.get("/alerts")
def alert_list(active: bool | None = None, db: Session = Depends(get_db)) -> list[dict]:
    statement = (
        select(Alert)
        .where(Alert.dismissed_at.is_(None))
        .order_by(desc(Alert.created_at))
        .limit(ALERT_LIST_LIMIT)
    )
    if active is not None:
        statement = statement.where(Alert.active == active)
    return [_alert_payload(x) for x in db.scalars(statement)]


@router.post("/alerts/acknowledge-all")
def acknowledge_all_alerts(
    db: Session = Depends(get_db), user: User = Depends(current_user)
) -> dict[str, Any]:
    result = db.execute(
        update(Alert)
        .where(
            Alert.active.is_(True),
            Alert.acknowledged_at.is_(None),
            Alert.dismissed_at.is_(None),
        )
        .values(acknowledged_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    acknowledged = cast(CursorResult[Any], result).rowcount
    db.commit()
    return {"ok": True, "acknowledged": int(acknowledged or 0)}


@router.post("/alerts/{alert_id}/acknowledge")
def acknowledge_alert(
    alert_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)
) -> dict:
    alert = db.get(Alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    alert.acknowledged_at = datetime.now(UTC)
    db.commit()
    return {"ok": True}


@router.post("/alerts/{alert_id}/dismiss")
def dismiss_alert(
    alert_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)
) -> dict:
    alert = db.get(Alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    alert.dismissed_at = datetime.now(UTC)
    db.commit()
    return {"ok": True}


@router.post("/alerts/{alert_id}/restore")
def restore_alert(
    alert_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)
) -> dict[str, Any]:
    alert = db.get(Alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    alert.dismissed_at = None
    db.commit()
    return _alert_payload(alert)
