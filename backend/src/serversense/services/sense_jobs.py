import asyncio
import json
import logging
import re
import time
import uuid
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from serversense.db import SessionLocal
from serversense.models import (
    AIConversation,
    AIJob,
    AIMessage,
    AIToolCall,
    Alert,
    InAppNotification,
)
from serversense.services.ai import (
    _media_window_args,
    _required_tool,
    chat_stream,
    planning_context_window,
    scaled_cap,
)
from serversense.services.ai_config import read_ai_config
from serversense.services.model_fallback import FALLBACK_FIELDS, eligible_failure, fallback_config
from serversense.services.notifications import dispatch_notifications
from serversense.services.sense_router import Intent
from serversense.services.tools import execute_tool, model_view

TERMINAL_STATUSES = {"completed", "failed", "cancelled", "timed_out", "interrupted"}
RUNNING_STATUSES = {"gathering_context", "analyzing", "streaming"}
_active: dict[str, asyncio.Task[None]] = {}
_shutting_down = False
logger = logging.getLogger(__name__)
NOTIFICATION_SUMMARY_LIMIT = 200
VIEWER_LEASE_SECONDS = 15.0
JOB_LOOP_ERROR_BACKOFF_SECONDS = 2.0
_viewers: dict[tuple[str, str], float] = {}


def _expire_viewers() -> None:
    now = time.monotonic()
    for key, expires in list(_viewers.items()):
        if expires <= now:
            _viewers.pop(key, None)


def set_job_viewer(job_id: str, viewer_id: str, visible: bool) -> None:
    """Track bounded ephemeral browser presence; never change notification preferences."""
    _expire_viewers()
    key = (job_id, viewer_id)
    if not visible:
        _viewers.pop(key, None)
    elif key in _viewers or len(_viewers) < 1024:
        _viewers[key] = time.monotonic() + VIEWER_LEASE_SECONDS


def _job_is_viewed(job_id: str) -> bool:
    _expire_viewers()
    return any(key[0] == job_id for key in _viewers)


def public_job(job: AIJob, queue_position: int | None = None) -> dict[str, Any]:
    now = datetime.now(UTC)

    def elapsed(start: datetime | None, end: datetime | None) -> float | None:
        if start is None:
            return None
        aware_start = start.replace(tzinfo=UTC) if start.tzinfo is None else start
        value = end or now
        aware_end = value.replace(tzinfo=UTC) if value.tzinfo is None else value
        return max(0.0, (aware_end - aware_start).total_seconds())

    return {
        "id": job.id,
        "conversation_id": job.conversation_id,
        "user_message_id": job.user_message_id,
        "response_message_id": job.response_message_id,
        "status": job.status,
        "intent": job.intent,
        "provider": job.provider,
        "model": job.model,
        "active_provider": (job.tools_used or {}).get("active_provider", job.provider),
        "active_model": (job.tools_used or {}).get("active_model", job.model),
        "fallback_reason": (job.tools_used or {}).get("fallback_reason"),
        "partial_response": job.partial_response,
        "tools_used": list((job.tools_used or {}).get("names", [])),
        "error": job.error,
        "queue_position": queue_position,
        "backgrounded": job.backgrounded_at is not None,
        "notify_on_completion": job.notify_on_completion,
        "completion_notification_sent": job.completion_notification_sent,
        "created_at": job.created_at,
        "queued_at": job.queued_at,
        "started_at": job.started_at,
        "first_token_at": job.first_token_at,
        "backgrounded_at": job.backgrounded_at,
        "completed_at": job.completed_at,
        "cancelled_at": job.cancelled_at,
        "timed_out_at": job.timed_out_at,
        "interrupted_at": job.interrupted_at,
        "queue_wait_seconds": elapsed(job.queued_at, job.started_at),
        "time_to_first_token_seconds": elapsed(job.started_at, job.first_token_at)
        if job.first_token_at
        else None,
        "inference_seconds": elapsed(job.started_at, job.completed_at),
        "total_job_seconds": elapsed(job.created_at, job.completed_at),
        "generated_tokens": job.generated_tokens,
        "generated_tokens_estimated": job.generated_tokens is not None,
    }


def config_snapshot(config: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "provider",
        "model",
        "endpoint",
        "context_window",
        "temperature",
        "timeout_seconds",
        "max_tool_calls",
        "max_output_tokens",
        "tool_calling",
        "codex_reasoning_effort",
        "reasoning_effort",
        "background_threshold_seconds",
        "max_runtime_seconds",
        "max_context_chars",
        "max_telemetry_chars",
    }
    allowed.update(f"fallback_{key}" for key in FALLBACK_FIELDS)
    return {"fallback_provider": "disabled"} | {
        key: value for key, value in config.items() if key in allowed
    }


class JobSettingsChangedError(RuntimeError):
    """A queued job's provider endpoint no longer owns the saved credential."""


JOB_SETTINGS_CHANGED_MESSAGE = (
    "The AI connection settings changed after this job was queued, so ServerSense did not "
    "send the current saved credential to the provider endpoint captured with this job. "
    "Retry the request to use the current settings."
)


def _normalized_endpoint(value: Any) -> str:
    return str(value or "").strip().rstrip("/")


def job_config_with_live_credentials(
    live: dict[str, Any], snapshot: dict[str, Any]
) -> dict[str, Any]:
    """Overlay a job snapshot on live settings without misdirecting live credentials.

    A saved credential belongs to the provider and endpoint it was saved with. It is
    used only when the live provider and endpoint still match the snapshot, checked
    independently for the primary and fallback models. A mismatch that would send a
    saved credential elsewhere fails the job with an application-authored message.
    """
    config = dict(live)
    config.update(
        {
            "fallback_provider": "disabled",
            "codex_reasoning_effort": "low",
            "fallback_codex_reasoning_effort": "low",
            # Jobs queued before the unified reasoning setting use the model default.
            "reasoning_effort": "default",
            "fallback_reasoning_effort": "default",
        }
        | snapshot
    )
    for prefix, credential in (("", "api_key"), ("fallback_", "fallback_api_key")):
        provider_key, endpoint_key = f"{prefix}provider", f"{prefix}endpoint"
        if config.get(provider_key, "disabled") == "disabled":
            config[credential] = ""
            continue
        unchanged = live.get(provider_key) == config.get(provider_key) and _normalized_endpoint(
            live.get(endpoint_key)
        ) == _normalized_endpoint(config.get(endpoint_key))
        if unchanged:
            continue
        if live.get(credential):
            raise JobSettingsChangedError(JOB_SETTINGS_CHANGED_MESSAGE)
        config[credential] = ""
    return config


def create_job(
    db: Session,
    user_id: int,
    conversation: AIConversation,
    user_message: AIMessage,
    intent: Intent,
    config: dict[str, Any],
    history: list[dict[str, str]],
    references: dict[str, Any] | None = None,
) -> AIJob:
    now = datetime.now(UTC)
    job = AIJob(
        id=uuid.uuid4().hex,
        user_id=user_id,
        conversation_id=conversation.id,
        user_message_id=user_message.id,
        status="queued",
        intent=intent,
        provider=str(config.get("provider", "disabled")),
        model=str(config.get("model", "")),
        config_snapshot=config_snapshot(config),
        context_snapshot={
            "history": history,
            "summary": conversation.summary,
            "references": references or {},
        },
        tools_used={"names": []},
        notify_on_completion=bool(config.get("notify_long_running_jobs", True)),
        queued_at=now,
    )
    db.add(job)
    conversation.updated_at = datetime.now(UTC)
    db.commit()
    return job


def queue_position(db: Session, job: AIJob) -> int | None:
    if job.status != "queued":
        return None
    return int(
        db.scalar(
            select(func.count(AIJob.id)).where(
                AIJob.status == "queued", AIJob.created_at <= job.created_at
            )
        )
        or 0
    )


# Questions about what can be removed.
_CLEANUP_TERMS = (
    "delete",
    "remove",
    "clean up",
    "cleanup",
    "free up",
    "get rid of",
    "torrent",
    "seeding",
    "seeded",
    "wasted",
    "wasting",
)
# Questions about what occupies space, rather than how much space there is.
_SHARE_USAGE_TERMS = (
    "share",
    "folder",
    "hardlink",
    "hard link",
    "duplicate",
    "taking up",
    "using up",
    "filled",
    "so full",
    "no storage",
    "no space",
    "out of space",
    "add up",
    "adding up",
    "account for",
    "what is using",
    "what's using",
    "where did",
    "where is my",
)
HISTORY_MESSAGE_LIMIT = 6
HISTORY_CHARACTER_LIMIT = 10_000


def bounded_history(
    history: list[dict[str, str]], character_limit: int, message_limit: int
) -> list[dict[str, str]]:
    """Keep the newest messages within both limits, in chronological order.

    A newest message that alone exceeds the limit is kept truncated.
    """
    selected: list[dict[str, str]] = []
    remaining = character_limit
    for item in reversed(history[-message_limit:] if message_limit > 0 else []):
        content = str(item.get("content") or "")
        if len(content) > remaining:
            if not selected and remaining > 0:
                selected.append({"role": item.get("role", ""), "content": content[:remaining]})
            break
        selected.append({"role": item.get("role", ""), "content": content})
        remaining -= len(content)
    selected.reverse()
    return selected


async def _job_context_window(config: dict[str, Any]) -> int:
    """The smaller of the primary and fallback contexts, so either model fits."""
    window = await planning_context_window(config)
    backup = fallback_config(config)
    if backup is not None:
        window = min(window, await planning_context_window(backup))
    return window


def _curated_context(
    db: Session,
    question: str,
    intent: str,
    snapshot: dict[str, Any],
    max_context_chars: int,
    max_telemetry_chars: int,
) -> dict[str, Any]:
    text = question.lower()
    names: list[str] = []
    tool_arguments: dict[str, dict[str, Any]] = {}
    broad_change_summary = "changed" in text and any(
        term in text for term in ("server", "today", "since", "recent")
    )
    if broad_change_summary:
        names.extend(
            (
                "get_storage_history",
                "get_recent_alerts",
                "get_media_activity_summary",
                "get_media_inventory_changes",
                "get_media_library_contents",
                "get_container_status",
                "get_server_overview",
            )
        )
        if "today" in text:
            tool_arguments["get_storage_history"] = {"days": 1, "today": True}
            tool_arguments["get_recent_alerts"] = {"limit": 100, "today": True}
            tool_arguments["get_media_activity_summary"] = {"days": 1, "today": True}
            tool_arguments["get_media_inventory_changes"] = {"days": 1, "today": True, "limit": 10}
            tool_arguments["get_media_library_contents"] = {"days": 1, "today": True, "limit": 10}
        else:
            tool_arguments["get_storage_history"] = {"days": 7}
            tool_arguments["get_media_activity_summary"] = {"days": 7}
            tool_arguments["get_media_inventory_changes"] = {"days": 7, "limit": 10}
            tool_arguments["get_media_library_contents"] = {"days": 7, "limit": 10}
    if "trailer" in text or "subfolder" in text or "library folder" in text:
        names.append("get_media_library_contents")
    if any(term in text for term in ("storage", "space", "capacity", "full", "growth", "array")):
        if intent == "historical":
            names.append("get_storage_history")
        else:
            names.append("get_storage_forecast" if intent != "status" else "get_array_status")
    # "What was deleted?" asks about history, not about what may be removed.
    # A follow-up ("how did it end up on our list?") names nothing, so the previous exchange
    # says whether it is about the cleanup list. Without the results the model has nothing to
    # answer from.
    previous = " ".join(
        str(item.get("content") or "").lower() for item in snapshot.get("history", [])[-2:]
    )
    cleanup_text = f"{text} {previous}".replace("deleted", "").replace("removed", "")
    if any(term in cleanup_text for term in _CLEANUP_TERMS):
        names.append("get_download_cleanup")
        tool_arguments["get_download_cleanup"] = {"limit": 10}
    if any(term in text for term in _SHARE_USAGE_TERMS):
        names.append("get_share_usage")
        tool_arguments["get_share_usage"] = {"limit": 3}
    if any(term in text for term in ("disk", "drive", "smart", "hot", "temperature", "parity")):
        names.append("get_disk_smart_health")
    if any(term in text for term in ("container", "docker", "plex", "service")):
        names.append("get_container_status")
    if any(term in text for term in ("cpu", "memory", "ram", "load", "network")):
        names.append("get_system_resources")
    if any(term in text for term in ("alert", "changed", "today", "recent")):
        names.append("get_recent_alerts")
    if "changed" in text or "summar" in text:
        names.append("get_server_overview")
    if any(term in text for term in ("upcoming", "calendar", "release", "air date")):
        names.append("get_upcoming_media")
    history = snapshot.get("history", [])
    media_tool = _required_tool(question, history)
    if media_tool:
        names.insert(0, media_tool)
        tool_arguments[media_tool] = {"limit": 100} | _media_window_args(question, history)
        if media_tool == "get_upcoming_media":
            tool_arguments[media_tool].pop("today", None)
        if media_tool != "get_upcoming_media" and not _media_window_args(question, history):
            tool_arguments[media_tool].update({"days": 1, "today": True})
    if not names:
        names.append("get_server_overview")
    context: dict[str, Any] = {
        "context_kind": "broad_change_summary" if broad_change_summary else "request_context",
        "conversation_summary": str(snapshot.get("summary", ""))[: max_context_chars // 4],
        "prior_references": snapshot.get("references", {}),
        "telemetry": {},
    }
    remaining = max_telemetry_chars
    selected_names = list(dict.fromkeys(names))
    for index, name in enumerate(selected_names):
        result = execute_tool(db, name, tool_arguments.get(name, {}))
        if broad_change_summary and name == "get_storage_history":
            result = dict(result)
            samples = result.get("samples", [])
            if isinstance(samples, list) and len(samples) > 2:
                result["samples"] = [samples[0], samples[-1]]
                result["samples_compacted_for_summary"] = len(samples) - 2
        elif broad_change_summary and name == "get_media_activity_summary":
            result = dict(result)
            result.pop("measured_storage_change_bytes", None)
            result["storage_change_reference"] = (
                "Use get_storage_history.used_bytes_change_display as the only measured "
                "storage delta. Media bytes are event totals, not array growth."
            )
        result = model_view(result)
        encoded = json.dumps(result, default=str)
        allowance = (
            max(0, remaining // (len(selected_names) - index))
            if broad_change_summary
            else remaining
        )
        if name == "get_media_activity_summary" and len(encoded) > allowance:
            result = dict(result)
            titles = list(result.get("confirmed_upgrade_titles", []))
            while titles and len(encoded) > allowance:
                titles.pop()
                result["confirmed_upgrade_titles"] = titles
                result["upgrade_titles_truncated"] = True
                encoded = json.dumps(result, default=str)
        if (
            name in {"get_media_inventory_changes", "get_media_library_contents"}
            and len(encoded) > allowance
        ):
            result = dict(result)
            items = list(result.get("items", []))
            while items and len(encoded) > allowance:
                items.pop()
                result["items"] = items
                result["items_truncated"] = True
                encoded = json.dumps(result, default=str)
        if len(encoded) > allowance:
            context["telemetry"][name] = {
                "truncated": True,
                "json_excerpt": encoded[:allowance],
            }
            remaining -= allowance
            context["truncated"] = True
            if broad_change_summary:
                continue
            break
        context["telemetry"][name] = result
        remaining -= len(encoded)
    encoded_context = json.dumps(context, default=str)
    if len(encoded_context) > max_context_chars:
        context["prior_references"] = {}
        context["conversation_summary"] = str(context["conversation_summary"])[
            : max_context_chars // 8
        ]
        context["truncated"] = True
    return context


def _update_summary(conversation: AIConversation, question: str, answer: str) -> None:
    entry = f"User asked: {question[:240]} SENSE answered: {answer[:500]}"
    current = conversation.summary.strip()
    conversation.summary = (current + "\n" + entry).strip()[-4000:]
    conversation.summary_updated_at = datetime.now(UTC)


async def _mark_backgrounded(job_id: str, seconds: int) -> None:
    await asyncio.sleep(seconds)
    with SessionLocal() as db:
        job = db.get(AIJob, job_id)
        if job and job.status not in TERMINAL_STATUSES:
            job.backgrounded_at = datetime.now(UTC)
            db.commit()


def _safe_error(exc: Exception, config: dict[str, Any] | None = None) -> str:
    snapshot = config or {}
    provider_timeout = float(snapshot.get("timeout_seconds", 120))
    max_runtime = float(snapshot.get("max_runtime_seconds", 300))
    if isinstance(exc, httpx.ConnectTimeout):
        connect_timeout = min(10.0, provider_timeout)
        return (
            f"ServerSense could not connect to the model provider within "
            f"{connect_timeout:g} seconds. This connection limit is separate from the "
            f"{max_runtime:g}-second maximum runtime. You can retry this job."
        )
    if isinstance(exc, httpx.ReadTimeout):
        return (
            f"The model provider sent no response data for {provider_timeout:g} seconds. "
            f"This provider inactivity timeout is separate from the "
            f"{max_runtime:g}-second maximum runtime. You can retry this job."
        )
    if isinstance(exc, httpx.TimeoutException):
        return (
            f"The model request reached the {provider_timeout:g}-second "
            f"provider I/O timeout. This is separate from the "
            f"{max_runtime:g}-second maximum runtime. You can retry this job."
        )
    if isinstance(exc, httpx.HTTPStatusError):
        detail = getattr(exc, "provider_detail", "")
        if detail:
            return f"The model endpoint returned HTTP {exc.response.status_code}: {detail}"
        return f"The model endpoint returned HTTP {exc.response.status_code}."
    if isinstance(exc, httpx.HTTPError):
        return f"The model connection failed: {type(exc).__name__}."
    if isinstance(exc, (ValueError, RuntimeError, json.JSONDecodeError)):
        return str(exc)[:500]
    return f"SENSE failed: {type(exc).__name__}."


def _notification_summary(value: str) -> str:
    """Create a useful plain-text notification body without another model call."""
    text = re.sub(r"\[([^]]+)]\([^)]*\)", r"\1", value)
    text = re.sub(r"```(?:[^\n]*)\n?|```", " ", text)
    text = re.sub(r"(?m)^\s{0,3}(?:#{1,6}|[-*+]|\d+[.)])\s+", "", text)
    text = re.sub(r"[*_`~]", "", text)
    text = " ".join(text.split())
    if len(text) <= NOTIFICATION_SUMMARY_LIMIT:
        return text

    available = NOTIFICATION_SUMMARY_LIMIT - 1
    excerpt = text[:available]
    sentence_ends = [excerpt.rfind(mark) for mark in (". ", "! ", "? ")]
    sentence_end = max(sentence_ends)
    if sentence_end >= 80:
        return excerpt[: sentence_end + 1]
    word_end = excerpt.rfind(" ")
    if word_end >= 80:
        excerpt = excerpt[:word_end]
    return excerpt.rstrip(" ,;:-") + "…"


def _add_notification(
    db: Session,
    job: AIJob,
    conversation: AIConversation | None,
    kind: str,
    title: str,
    preview: str,
    message_id: int | None,
    now: datetime,
) -> Alert | None:
    if (
        not job.notify_on_completion
        or job.completion_notification_sent
        or job.backgrounded_at is None
        or _job_is_viewed(job.id)
    ):
        return None
    summary = _notification_summary(preview)
    notification = InAppNotification(
        user_id=job.user_id,
        job_id=job.id,
        conversation_id=job.conversation_id,
        message_id=message_id,
        kind=kind,
        title=title,
        preview=summary,
        created_at=now,
    )
    db.add(notification)
    db.flush()
    job.completion_notification_sent = True
    job.notification_id = notification.id
    external_notice = Alert(
        alert_type="sense_job",
        severity="info" if kind == "ai_job_complete" else "warning",
        title=title,
        message=summary,
        fingerprint=f"sense-job:{job.id}",
        data={
            "job_id": job.id,
            "conversation_id": job.conversation_id,
            "status": kind.removeprefix("ai_job_"),
        },
    )
    external_notice.created_at = now
    return external_notice


def _deliver_external_notification(notice: Alert | None) -> None:
    """Deliver synchronously with a dedicated session; call only off the event loop."""
    if notice is None:
        return
    try:
        with SessionLocal() as db:
            failures = dispatch_notifications(db, [notice])
        if failures:
            logger.warning(
                "SENSE completion notification delivery failed for %d provider(s)",
                len(failures),
            )
    except Exception as exc:
        # Notification delivery is isolated from durable job completion.
        logger.warning("SENSE completion notification delivery failed: %s", type(exc).__name__)


async def _deliver_external_notification_async(notice: Alert | None) -> None:
    """Keep blocking SMTP/HTTP delivery from freezing the API event loop."""
    if notice is None:
        return
    await asyncio.to_thread(_deliver_external_notification, notice)


def _persist_partial_terminal(
    db: Session,
    job: AIJob,
    status: str,
    reason: str,
    *,
    notify: bool,
) -> Alert | None:
    """Persist a terminal state and return any external notice for the caller to deliver."""
    now = datetime.now(UTC)
    conversation = db.get(AIConversation, job.conversation_id)
    partial = (job.partial_response or "").strip()
    if partial:
        job.generated_tokens = max(1, (len(partial) + 3) // 4)
    message_id: int | None = job.response_message_id
    if partial and not message_id and conversation:
        content = f"## Partial SENSE AI response\n\n{partial}\n\n_{reason}_"
        message = AIMessage(
            conversation_id=job.conversation_id,
            timestamp=now,
            role="assistant",
            content=content,
            source="sense_ai",
            provider=(job.tools_used or {}).get("active_provider", job.provider),
            model=(job.tools_used or {}).get("active_model", job.model),
            references={
                "incomplete": True,
                "job_status": status,
                "fallback_reason": (job.tools_used or {}).get("fallback_reason"),
            },
        )
        db.add(message)
        db.flush()
        message_id = message.id
        job.response_message_id = message.id
        if conversation:
            conversation.updated_at = now
    job.status = status
    job.error = reason
    job.completed_at = now
    if status == "cancelled":
        job.cancelled_at = now
    elif status == "timed_out":
        job.timed_out_at = now
    elif status == "interrupted":
        job.interrupted_at = now
    external_notice: Alert | None = None
    if notify:
        label = {
            "timed_out": "SENSE AI analysis timed out",
            "failed": "SENSE AI analysis failed",
            "interrupted": "SENSE AI analysis interrupted",
        }.get(status, "SENSE AI analysis stopped")
        title = conversation.title if conversation else "AI request"
        external_notice = _add_notification(
            db,
            job,
            conversation,
            f"ai_job_{status}",
            f"{label}: {title[:140]}",
            reason,
            message_id,
            now,
        )
    db.commit()
    return external_notice


async def _run_job(job_id: str) -> None:
    current_task = asyncio.current_task()
    if current_task is not None:
        _active.setdefault(job_id, current_task)
    marker: asyncio.Task[None] | None = None
    try:
        with SessionLocal() as db:
            job = db.get(AIJob, job_id)
            if not job or job.cancel_requested:
                if job:
                    _persist_partial_terminal(
                        db,
                        job,
                        "cancelled",
                        "Analysis cancelled before inference started.",
                        notify=False,
                    )
                return
            message = db.get(AIMessage, job.user_message_id)
            conversation = db.get(AIConversation, job.conversation_id)
            if not message or not conversation:
                raise RuntimeError("The conversation for this SENSE job no longer exists")
            job.status = "gathering_context"
            job.started_at = datetime.now(UTC)
            snapshot = dict(job.context_snapshot or {})
            # Model/provider/endpoint/options are immutable per job; the current credential is
            # read at execution time, never persisted, and only bound to its own endpoint.
            config = job_config_with_live_credentials(
                read_ai_config(db, include_secret=True), job.config_snapshot or {}
            )
            # Release the transaction before any model-context probe.
            db.commit()
            window = await _job_context_window(config)
            history = bounded_history(
                list(snapshot.get("history", [])),
                scaled_cap(HISTORY_CHARACTER_LIMIT, window),
                scaled_cap(HISTORY_MESSAGE_LIMIT, window),
            )
            snapshot["history"] = history
            curated = _curated_context(
                db,
                message.content,
                job.intent,
                snapshot,
                scaled_cap(int(config.get("max_context_chars", 30_000)), window),
                scaled_cap(int(config.get("max_telemetry_chars", 20_000)), window),
            )
            config["curated_context"] = curated
            if curated.get("context_kind") == "broad_change_summary":
                # Broad summaries already contain all required sources. Keep one
                # consistent snapshot instead of letting a long native tool loop
                # mix measurements collected minutes apart.
                config["tool_calling"] = "curated_context"
            threshold = int(config.get("background_threshold_seconds", 30))
            job.status = "analyzing"
            db.commit()
            marker = asyncio.create_task(_mark_backgrounded(job_id, threshold))

            answer = ""
            used: tuple[str, ...] = ()
            model = job.model
            partial_limit = int(config.get("max_output_tokens", 512)) * 8
            max_runtime = float(config.get("max_runtime_seconds", 300))
            config["_tool_budget"] = {"used": 0}
            backup = fallback_config(config)
            active_provider = job.provider
            attempted_curated_fallback = config.get("tool_calling", "auto") == "curated_context"
            async with asyncio.timeout(max_runtime):
                while True:
                    try:
                        async for event in chat_stream(db, message.content, config, history):
                            db.refresh(job)
                            if job.cancel_requested:
                                raise asyncio.CancelledError
                            if event.kind == "activity":
                                job.status = "analyzing"
                            elif event.kind == "reset":
                                answer = ""
                                job.partial_response = ""
                            elif event.kind == "delta":
                                job.status = "streaming"
                                if job.first_token_at is None:
                                    job.first_token_at = datetime.now(UTC)
                                answer += event.message
                                job.partial_response = answer[-partial_limit:]
                            elif event.kind == "complete":
                                answer = event.message
                                used = event.tools
                                model = event.model
                            db.commit()
                        break
                    except Exception as exc:
                        # Several OpenAI-compatible local providers implement chat streaming but
                        # reject the native tools fields. In auto mode, retry once with the same
                        # curated telemetry and no native tool schema.
                        if (
                            isinstance(exc, httpx.HTTPStatusError)
                            and not attempted_curated_fallback
                            and config.get("tool_calling", "auto") == "auto"
                            and exc.response.status_code in {400, 404, 405, 422, 501}
                        ):
                            attempted_curated_fallback = True
                            config["tool_calling"] = "curated_context"
                            answer = ""
                            job.partial_response = ""
                            job.first_token_at = None
                            job.status = "analyzing"
                            db.commit()
                            continue
                        if backup is not None and eligible_failure(exc):
                            reason = _safe_error(exc, config)
                            if answer.strip():
                                db.add(
                                    AIMessage(
                                        conversation_id=conversation.id,
                                        timestamp=datetime.now(UTC),
                                        role="assistant",
                                        content=f"## Partial SENSE AI response\n\n{answer}\n\n_{reason} Using the fallback model._",
                                        source="sense_ai",
                                        provider=active_provider,
                                        model=model,
                                        references={
                                            "incomplete": True,
                                            "job_status": "failed",
                                            "superseded_by_fallback": True,
                                        },
                                    )
                                )
                            config = backup
                            backup = None
                            active_provider = str(config["provider"])
                            model = str(config["model"])
                            attempted_curated_fallback = (
                                config.get("tool_calling", "auto") == "curated_context"
                            )
                            answer = ""
                            job.partial_response = ""
                            job.first_token_at = None
                            job.status = "analyzing"
                            job.tools_used = {
                                "names": [],
                                "active_provider": active_provider,
                                "active_model": model,
                                "fallback_reason": reason,
                            }
                            db.commit()
                            continue
                        raise
            if not answer.strip():
                raise RuntimeError("SENSE provider ended without a result")
            now = datetime.now(UTC)
            assistant = AIMessage(
                conversation_id=conversation.id,
                timestamp=now,
                role="assistant",
                content=answer,
                source="sense_ai",
                provider=active_provider,
                model=model,
                references={
                    "tools": list(used),
                    "fallback_reason": (job.tools_used or {}).get("fallback_reason"),
                },
            )
            db.add(assistant)
            db.flush()
            for name in used:
                db.add(
                    AIToolCall(
                        message_id=assistant.id,
                        timestamp=now,
                        tool_name=name,
                        arguments={},
                        result={"recorded": True},
                    )
                )
            _update_summary(conversation, message.content, answer)
            conversation.updated_at = now
            job.response_message_id = assistant.id
            job.partial_response = answer
            job.generated_tokens = max(1, (len(answer) + 3) // 4)
            job.tools_used = dict(job.tools_used or {}) | {
                "names": list(used),
                "active_provider": active_provider,
                "active_model": model,
            }
            job.status = "completed"
            job.completed_at = now
            external_notice: Alert | None = None
            if job.backgrounded_at is not None:
                external_notice = _add_notification(
                    db,
                    job,
                    conversation,
                    "ai_job_complete",
                    f"SENSE AI analysis complete: {conversation.title[:140]}",
                    answer,
                    assistant.id,
                    now,
                )
            db.commit()
        await _deliver_external_notification_async(external_notice)
    except TimeoutError:
        with SessionLocal() as db:
            job = db.get(AIJob, job_id)
            if job and job.status not in TERMINAL_STATUSES:
                runtime = float((job.config_snapshot or {}).get("max_runtime_seconds", 300))
                notice = _persist_partial_terminal(
                    db,
                    job,
                    "timed_out",
                    f"SENSE AI reached its {runtime:g}-second analysis limit. The partial response has been preserved.",
                    notify=True,
                )
                await _deliver_external_notification_async(notice)
    except asyncio.CancelledError:
        with SessionLocal() as db:
            job = db.get(AIJob, job_id)
            if job and job.status not in TERMINAL_STATUSES:
                user_cancelled = job.cancel_requested
                status = (
                    "cancelled"
                    if user_cancelled
                    else "interrupted"
                    if _shutting_down
                    else "cancelled"
                )
                reason = (
                    "This SENSE AI analysis was interrupted because ServerSense stopped or restarted."
                    if status == "interrupted"
                    else "Analysis cancelled. The model server may take up to a minute to stop. The partial response has been preserved."
                )
                notice = _persist_partial_terminal(
                    db, job, status, reason, notify=status == "interrupted"
                )
                await _deliver_external_notification_async(notice)
    except Exception as exc:
        with SessionLocal() as db:
            job = db.get(AIJob, job_id)
            if job and job.status not in TERMINAL_STATUSES:
                notice = _persist_partial_terminal(
                    db,
                    job,
                    "failed",
                    _safe_error(
                        exc,
                        fallback_config(job.config_snapshot)
                        if (job.tools_used or {}).get("fallback_reason")
                        else job.config_snapshot,
                    )
                    + " ServerSense monitoring and direct telemetry remain available.",
                    notify=True,
                )
                await _deliver_external_notification_async(notice)
    finally:
        if marker:
            marker.cancel()
            with suppress(asyncio.CancelledError):
                await marker
        _active.pop(job_id, None)


def cancel_job(db: Session, job: AIJob) -> bool:
    if job.status in TERMINAL_STATUSES:
        return False
    job.cancel_requested = True
    if job.status == "queued":
        job.status = "cancelled"
        now = datetime.now(UTC)
        job.cancelled_at = now
        job.completed_at = now
        job.error = "Analysis cancelled before inference started."
    db.commit()
    task = _active.get(job.id)
    if task:
        _cancel_task_threadsafe(task)
    return True


def _cancel_task_threadsafe(task: asyncio.Task[None]) -> None:
    """Cancel a job task from its own loop or from a sync route's threadpool."""
    owner = task.get_loop()
    try:
        current: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        current = None
    if current is owner:
        task.cancel()
        return
    with suppress(RuntimeError):
        # The owning loop may already be closed during shutdown.
        owner.call_soon_threadsafe(task.cancel)


def reconcile_interrupted_jobs() -> int:
    """Mark stale active jobs interrupted. Blocking: run off the event loop."""
    reconciled = 0
    notices: list[Alert] = []
    with SessionLocal() as db:
        # Provider streams cannot be resumed after a process restart. Reconcile stale active
        # rows explicitly and preserve whatever output was persisted before the interruption.
        jobs = list(db.scalars(select(AIJob).where(AIJob.status.in_(RUNNING_STATUSES))))
        for job in jobs:
            notice = _persist_partial_terminal(
                db,
                job,
                "interrupted",
                "This SENSE AI analysis was interrupted because ServerSense restarted. The partial response has been preserved.",
                notify=True,
            )
            if notice is not None:
                notices.append(notice)
            reconciled += 1
    for notice in notices:
        _deliver_external_notification(notice)
    return reconciled


async def sense_job_loop() -> None:
    global _shutting_down
    _shutting_down = False
    try:
        await asyncio.to_thread(reconcile_interrupted_jobs)
    except Exception as exc:
        # Never include exception contents; queued work must still be served.
        logger.warning("SENSE interrupted-job reconciliation failed: %s", type(exc).__name__)
    while True:
        try:
            with SessionLocal() as db:
                config = read_ai_config(db)
                limit = int(config.get("max_concurrent_jobs", 1))
                slots = max(0, limit - len(_active))
                if slots:
                    jobs = list(
                        db.scalars(
                            select(AIJob)
                            .where(AIJob.status == "queued", AIJob.cancel_requested.is_(False))
                            .order_by(AIJob.created_at)
                            .limit(slots)
                        )
                    )
                    for job in jobs:
                        task = asyncio.create_task(_run_job(job.id))
                        _active[job.id] = task
        except Exception as exc:
            # One failed scheduling pass must not stop the durable job worker.
            logger.warning("SENSE job scheduling failed: %s", type(exc).__name__)
            await asyncio.sleep(JOB_LOOP_ERROR_BACKOFF_SECONDS)
            continue
        await asyncio.sleep(0.25)


async def stop_sense_jobs() -> None:
    global _shutting_down
    _shutting_down = True
    tasks = list(_active.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
