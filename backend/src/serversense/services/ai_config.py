"""SENSE AI configuration: a few user choices plus ServerSense-managed bounds.

Users choose the provider, model, endpoint, credential, reasoning preference and response
timeout. Every other tuning value (output reserve, tool loop, prompt caps, queue
limits) is chosen by ServerSense and applied on every read, so previously saved values
from older versions are ignored. Old keys stay in the JSON settings row harmlessly; no
migration is needed because AI settings are stored as one JSON value.
"""

from typing import Any

from sqlalchemy.orm import Session

from serversense.models import Setting
from serversense.services.model_context import REASONING_LEVELS, REASONING_VOCABULARY
from serversense.services.secrets import decrypt_secret

USER_AI_DEFAULTS: dict[str, Any] = {
    "provider": "disabled",
    "model": "",
    "endpoint": "",
    "reasoning_effort": "default",
    "fallback_provider": "disabled",
    "fallback_model": "",
    "fallback_endpoint": "",
    "fallback_reasoning_effort": "default",
    "conversation_retention_days": 30,
    "response_timeout_seconds": 300,
    "notify_long_running_jobs": True,
    "browser_notifications": False,
    "proactive_insights": False,
    "dashboard_summaries": False,
}

RESPONSE_TIMEOUT_MIN_SECONDS = 30
RESPONSE_TIMEOUT_MAX_SECONDS = 3600

# The upper bound ServerSense will ever budget a prompt for. Each job detects the
# selected model's real context and uses the smaller of the two.
MANAGED_CONTEXT_CEILING = 131_072

MANAGED_AI_SETTINGS: dict[str, Any] = {
    "context_window": MANAGED_CONTEXT_CEILING,
    "temperature": 0.2,
    "max_tool_calls": 6,
    # Visible-answer reserve; reasoning models get extra reserve, capped per model.
    "max_output_tokens": 1024,
    "tool_calling": "auto",
    "fallback_context_window": MANAGED_CONTEXT_CEILING,
    "fallback_temperature": 0.2,
    "fallback_tool_calling": "auto",
    "background_threshold_seconds": 30,
    "max_concurrent_jobs": 1,
    "max_queued_jobs": 10,
    "max_context_chars": 30_000,
    "max_telemetry_chars": 20_000,
}

AI_DEFAULTS: dict[str, Any] = (
    USER_AI_DEFAULTS
    | MANAGED_AI_SETTINGS
    | {"codex_reasoning_effort": "medium", "fallback_codex_reasoning_effort": "medium"}
    # read_ai_config derives these from response_timeout_seconds.
    | {"timeout_seconds": 300, "fallback_timeout_seconds": 300, "max_runtime_seconds": 300}
)

PUBLIC_AI_FIELDS = (
    "provider",
    "model",
    "endpoint",
    "api_key_configured",
    "reasoning_effort",
    "fallback_provider",
    "fallback_model",
    "fallback_endpoint",
    "fallback_api_key_configured",
    "fallback_reasoning_effort",
    "conversation_retention_days",
    "response_timeout_seconds",
    "notify_long_running_jobs",
    "browser_notifications",
    "proactive_insights",
    "dashboard_summaries",
)


def _reasoning(stored: dict[str, Any], prefix: str) -> tuple[str, str]:
    """Return (reasoning_effort, codex_reasoning_effort), migrating older settings."""
    provider = str(stored.get(f"{prefix}provider", "disabled"))
    legacy_codex = str(stored.get(f"{prefix}codex_reasoning_effort", "medium"))
    if legacy_codex not in REASONING_LEVELS:
        legacy_codex = "medium"
    value = stored.get(f"{prefix}reasoning_effort")
    if value not in REASONING_VOCABULARY:
        value = legacy_codex if provider == "codex" else "default"
    codex_effort = str(value) if value in REASONING_LEVELS else "medium"
    return str(value), codex_effort


def read_ai_config(db: Session, include_secret: bool = False) -> dict[str, Any]:
    row = db.get(Setting, "ai")
    stored = dict(row.value) if row else {}
    value = USER_AI_DEFAULTS | {key: stored[key] for key in USER_AI_DEFAULTS if key in stored}
    value["reasoning_effort"], value["codex_reasoning_effort"] = _reasoning(stored, "")
    (
        value["fallback_reasoning_effort"],
        value["fallback_codex_reasoning_effort"],
    ) = _reasoning(stored, "fallback_")
    # Managed bounds always win over anything saved by an older version.
    value |= MANAGED_AI_SETTINGS
    runtime = min(
        max(int(value["response_timeout_seconds"]), RESPONSE_TIMEOUT_MIN_SECONDS),
        RESPONSE_TIMEOUT_MAX_SECONDS,
    )
    # A slow local model can be silent for its whole prompt evaluation. Wait out the full
    # timeout, or half of it when a fallback model needs some of the shared runtime.
    has_fallback = value["fallback_provider"] != "disabled" and bool(value["fallback_model"])
    inactivity = max(min(120, runtime), runtime // 2) if has_fallback else runtime
    value |= {
        "response_timeout_seconds": runtime,
        "max_runtime_seconds": runtime,
        "timeout_seconds": inactivity,
        "fallback_timeout_seconds": inactivity,
    }
    encrypted = str(stored.get("api_key_encrypted", ""))
    fallback_encrypted = str(stored.get("fallback_api_key_encrypted", ""))
    if include_secret:
        value["api_key"] = decrypt_secret(encrypted) if encrypted else ""
        value["fallback_api_key"] = decrypt_secret(fallback_encrypted) if fallback_encrypted else ""
    else:
        value["api_key_configured"] = bool(encrypted)
        value["fallback_api_key_configured"] = bool(fallback_encrypted)
    return value


def public_ai_settings(config: dict[str, Any]) -> dict[str, Any]:
    """The browser-facing view: user choices only, never secrets or managed tuning."""
    return {key: config[key] for key in PUBLIC_AI_FIELDS if key in config}
