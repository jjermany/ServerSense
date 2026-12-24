import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select

from serversense.config import get_settings
from serversense.db import SessionLocal
from serversense.models import (
    AIConversation,
    AIJob,
    AIMessage,
    AIToolCall,
    Alert,
    DiskSample,
    DockerSample,
    Event,
    InAppNotification,
    MediaActivity,
    MediaInventoryChange,
    MediaLibraryChange,
    MediaSchedule,
    MetricSample,
    Session,
    Setting,
    StorageSample,
)
from serversense.services.activity import active_viewers
from serversense.services.ai_config import read_ai_config
from serversense.services.alerting import evaluate_alerts, raise_ai_error, resolve_ai_error
from serversense.services.collectors import build_collector, persist_snapshot
from serversense.services.dashboard_insights import (
    DASHBOARD_FAILURE_EVENT,
    REFRESH_STATE_KEY,
    failure_guidance,
    record_dashboard_summary_failure,
    refresh_dashboard_summary,
    set_dashboard_refresh_state,
)
from serversense.services.integrations import collect_media_integrations
from serversense.services.media_libraries import collect_media_libraries
from serversense.services.notifications import dispatch_notifications
from serversense.services.proactive import explain_alerts
from serversense.services.share_usage import (
    collect_share_usage,
    recover_interrupted_scan,
    stop_requested,
)

logger = logging.getLogger(__name__)
# Stay well below SQLite's bound-parameter limit for large IN lists.
DELETE_CHUNK_SIZE = 500
CLEANUP_RETRY_SECONDS = 300
_dashboard_summary_wake: asyncio.Event | None = None
_dashboard_summary_event_loop: asyncio.AbstractEventLoop | None = None


def wake_dashboard_summary() -> None:
    if _dashboard_summary_wake is not None and _dashboard_summary_event_loop is not None:
        _dashboard_summary_event_loop.call_soon_threadsafe(_dashboard_summary_wake.set)


def collection_cycle(
    include_storage: bool = True,
    include_disks: bool = True,
    include_containers: bool = True,
    include_state: bool = True,
    include_integrations: bool = True,
) -> bool:
    settings = get_settings()
    with SessionLocal() as db:
        general = db.get(Setting, "general")
        if not general:
            return False
        if settings.demo_mode or general.value.get("demo_mode"):
            return True
        try:
            snapshot = build_collector(settings).collect(
                include_storage=include_storage,
                include_disks=include_disks,
                include_containers=include_containers,
                include_state=include_state,
            )
            persist_snapshot(db, snapshot, include_storage=include_storage)
            alert_setting = db.get(Setting, "alerts")
            values = alert_setting.value if alert_setting else {}
            created = evaluate_alerts(
                db,
                free_percent_threshold=float(values.get("free_percent_threshold", 10)),
                temperature_threshold=float(values.get("temperature_c_threshold", 50)),
                forecast_days_threshold=int(values.get("forecast_days_threshold", 90)),
            )
            # Deterministic alerts are already persisted. Deliver them before any
            # optional model explanation so a slow provider cannot delay notifications.
            try:
                failures = dispatch_notifications(db, created)
                if failures:
                    logger.warning("Notification delivery failed for %d alert(s)", len(failures))
            except Exception as exc:
                db.rollback()
                logger.warning("Notification delivery failed: %s", type(exc).__name__)
            try:
                explain_alerts(db, created, read_ai_config(db, include_secret=True))
            except Exception as exc:
                db.rollback()
                logger.warning("Proactive SENSE explanation failed: %s", type(exc).__name__)
            ai_config = read_ai_config(db)
            if (
                include_integrations
                and ai_config.get("provider") != "disabled"
                and ai_config.get("model")
            ):
                collect_media_integrations(db)
            if include_integrations:
                try:
                    collect_media_libraries(db)
                except Exception as exc:
                    db.rollback()
                    logger.warning("Media library collection failed: %s", type(exc).__name__)
        except Exception:
            logger.exception("Monitoring collection cycle failed")
        return True


def cleanup_cycle() -> None:
    now = datetime.now(UTC)
    cutoff = now - timedelta(days=get_settings().retention_days)
    downsample_cutoff = now - timedelta(days=90)
    with SessionLocal() as db:
        conversation_cutoff = now - timedelta(
            days=int(read_ai_config(db).get("conversation_retention_days", 30))
        )
        db.execute(delete(Session).where(Session.expires_at < now))
        db.execute(delete(MetricSample).where(MetricSample.timestamp < cutoff))
        db.execute(delete(DockerSample).where(DockerSample.timestamp < cutoff))
        db.execute(delete(DiskSample).where(DiskSample.timestamp < cutoff))
        db.execute(delete(StorageSample).where(StorageSample.timestamp < cutoff))
        db.execute(delete(MediaActivity).where(MediaActivity.occurred_at < cutoff))
        db.execute(delete(MediaInventoryChange).where(MediaInventoryChange.observed_at < cutoff))
        db.execute(delete(MediaLibraryChange).where(MediaLibraryChange.observed_at < cutoff))
        db.execute(
            delete(MediaSchedule).where(MediaSchedule.scheduled_at < now - timedelta(days=2))
        )
        db.execute(
            delete(Event).where(
                Event.event_type.in_(("sense_dashboard_summary", DASHBOARD_FAILURE_EVENT)),
                Event.timestamp < conversation_cutoff,
            )
        )
        older = list(
            db.scalars(
                select(StorageSample)
                .where(StorageSample.timestamp < downsample_cutoff)
                .order_by(StorageSample.timestamp.desc())
            )
        )
        seen_days: set[str] = set()
        duplicate_ids: list[int] = []
        for sample in older:
            day = sample.timestamp.date().isoformat()
            if day in seen_days:
                duplicate_ids.append(sample.id)
            else:
                seen_days.add(day)
        for start in range(0, len(duplicate_ids), DELETE_CHUNK_SIZE):
            chunk = duplicate_ids[start : start + DELETE_CHUNK_SIZE]
            db.execute(delete(StorageSample).where(StorageSample.id.in_(chunk)))
        old_conversations = select(AIConversation.id).where(
            AIConversation.updated_at < conversation_cutoff
        )
        old_messages = select(AIMessage.id).where(AIMessage.conversation_id.in_(old_conversations))
        old_jobs = select(AIJob.id).where(AIJob.conversation_id.in_(old_conversations))
        db.execute(delete(InAppNotification).where(InAppNotification.job_id.in_(old_jobs)))
        db.execute(delete(AIJob).where(AIJob.conversation_id.in_(old_conversations)))
        db.execute(delete(AIToolCall).where(AIToolCall.message_id.in_(old_messages)))
        db.execute(delete(AIMessage).where(AIMessage.conversation_id.in_(old_conversations)))
        db.execute(delete(AIConversation).where(AIConversation.id.in_(old_conversations)))
        db.commit()


async def monitoring_loop() -> None:
    settings = get_settings()
    tick_seconds = min(
        settings.active_metrics_interval_seconds,
        settings.active_docker_interval_seconds,
    )
    metrics_elapsed = settings.metrics_interval_seconds
    docker_elapsed = settings.docker_interval_seconds
    state_elapsed = settings.metrics_interval_seconds
    storage_elapsed = settings.storage_interval_seconds
    disk_elapsed = settings.disk_interval_seconds
    integration_elapsed = 300
    cleanup_elapsed = 86400
    # Give first-run setup ownership of selecting demo versus live collection.
    await asyncio.sleep(2)
    while True:
        active = active_viewers.is_active()
        metrics_interval = (
            settings.active_metrics_interval_seconds
            if active
            else settings.metrics_interval_seconds
        )
        docker_interval = (
            settings.active_docker_interval_seconds if active else settings.docker_interval_seconds
        )
        include_metrics = metrics_elapsed >= metrics_interval
        include_containers = docker_elapsed >= docker_interval
        include_state = state_elapsed >= settings.metrics_interval_seconds
        include_storage = storage_elapsed >= settings.storage_interval_seconds
        include_disks = disk_elapsed >= settings.disk_interval_seconds
        include_integrations = integration_elapsed >= 300
        collection_due = any(
            (
                include_metrics,
                include_containers,
                include_state,
                include_storage,
                include_disks,
                include_integrations,
            )
        )
        configured = True
        if collection_due:
            try:
                configured = await asyncio.to_thread(
                    collection_cycle,
                    include_storage,
                    include_disks,
                    include_containers,
                    include_state,
                    include_integrations,
                )
            except Exception as exc:
                # One failed cycle must never stop monitoring permanently. The
                # elapsed counters reset below, so the next attempt waits for its
                # normal cadence. Never include exception contents.
                logger.warning("Monitoring collection cycle failed: %s", type(exc).__name__)
        if not configured:
            await asyncio.sleep(2)
            continue
        if collection_due:
            metrics_elapsed = 0
        if include_containers:
            docker_elapsed = 0
        if include_state:
            state_elapsed = 0
        if include_storage:
            storage_elapsed = 0
        if include_disks:
            disk_elapsed = 0
        if include_integrations:
            integration_elapsed = 0
        if cleanup_elapsed >= 86400:
            try:
                await asyncio.to_thread(cleanup_cycle)
                cleanup_elapsed = 0
            except Exception as exc:
                logger.warning("Retention cleanup failed: %s", type(exc).__name__)
                cleanup_elapsed = 86400 - CLEANUP_RETRY_SECONDS
        await asyncio.sleep(tick_seconds)
        metrics_elapsed += tick_seconds
        docker_elapsed += tick_seconds
        state_elapsed += tick_seconds
        storage_elapsed += tick_seconds
        disk_elapsed += tick_seconds
        integration_elapsed += tick_seconds
        cleanup_elapsed += tick_seconds


def share_usage_cycle() -> None:
    with SessionLocal() as db:
        general = db.get(Setting, "general")
        if not general or get_settings().demo_mode or general.value.get("demo_mode"):
            return
        # This loop is the only scanner, so a status still "scanning" here is stale.
        recover_interrupted_scan(db)
        collect_share_usage(db)


async def share_usage_loop() -> None:
    """Slow share scans run apart from monitoring so they can never delay collection."""
    stop_requested.clear()
    try:
        await asyncio.sleep(5)
        while True:
            try:
                await asyncio.to_thread(share_usage_cycle)
            except Exception as exc:
                logger.warning("Share usage scan check failed: %s", type(exc).__name__)
            await asyncio.sleep(30)
    finally:
        # Let a scan in its worker thread stop promptly at shutdown.
        stop_requested.set()


def dashboard_summary_cycle() -> bool:
    with SessionLocal() as db:
        config = read_ai_config(db, include_secret=True)
        state = db.get(Setting, REFRESH_STATE_KEY)
        force = state is not None and state.value.get("state") == "queued"
        enabled = (
            bool(config.get("dashboard_summaries"))
            and config.get("provider") != "disabled"
            and bool(config.get("model"))
        )
        created: Alert | None = None
        try:
            summary = refresh_dashboard_summary(db, config, force=force)
            if summary is not None or not enabled:
                resolve_ai_error(db)
                db.commit()
        except Exception as exc:
            db.rollback()
            try:
                failure = record_dashboard_summary_failure(db, config, exc)
                set_dashboard_refresh_state(db, "failed")
                created = raise_ai_error(
                    db, failure_guidance(failure.data), {"reason": failure.data["reason"]}
                )
                db.commit()
                logger.warning("Cached SENSE dashboard summary failed: %s", failure.data["reason"])
            except Exception:
                db.rollback()
                created = None
                logger.warning("Could not persist dashboard summary failure state")
        if created is not None:
            try:
                failures = dispatch_notifications(db, [created])
                if failures:
                    logger.warning("AI error notification delivery failed")
            except Exception as exc:
                db.rollback()
                logger.warning("AI error notification failed: %s", type(exc).__name__)
        state = db.get(Setting, REFRESH_STATE_KEY)
        return state is not None and state.value.get("state") == "queued" and enabled


async def dashboard_summary_loop() -> None:
    global _dashboard_summary_wake, _dashboard_summary_event_loop
    wake = asyncio.Event()
    _dashboard_summary_wake = wake
    _dashboard_summary_event_loop = asyncio.get_running_loop()
    # Keep optional model work fully outside monitoring and dashboard request paths.
    with SessionLocal() as db:
        state = db.get(Setting, REFRESH_STATE_KEY)
        if state and state.value.get("state") == "running":
            config = read_ai_config(db)
            record_dashboard_summary_failure(db, config, RuntimeError("interrupted"))
            set_dashboard_refresh_state(db, "failed")
            db.commit()
        elif state and state.value.get("state") == "queued":
            wake.set()
    delay = 30
    try:
        while True:
            try:
                await asyncio.wait_for(wake.wait(), timeout=delay)
            except TimeoutError:
                pass
            wake.clear()
            try:
                queued = await asyncio.to_thread(dashboard_summary_cycle)
                delay = 5 if queued else 300
            except Exception as exc:
                # A temporary database/configuration failure must not permanently
                # stop optional summaries. Never include exception contents.
                logger.warning("Dashboard summary worker check failed: %s", type(exc).__name__)
                delay = 60
    finally:
        _dashboard_summary_wake = None
        _dashboard_summary_event_loop = None
