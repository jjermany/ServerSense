import asyncio
import json
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from serversense.db import get_db
from serversense.models import AIJob, Alert, Setting
from serversense.schemas import (
    AISettings,
    AlertSettings,
    GeneralSettingsUpdate,
    MediaLibrarySettings,
    ShareUsageSettings,
)
from serversense.security import current_user
from serversense.services import codex, http_requests, model_context, share_usage
from serversense.services.ai_config import public_ai_settings, read_ai_config
from serversense.services.media_libraries import (
    browse_library_directories,
    public_library_settings,
    save_library_roots,
)
from serversense.services.model_fallback import fallback_config
from serversense.services.notifications import DELIVERY_ERRORS, provider_from_config
from serversense.services.secrets import decrypt_secret, encrypt_secret
from serversense.services.timezones import time_zone_details, validate_time_zone
from serversense.services.tools import _signed_bytes_display
from serversense.services.urls import ai_base_url, same_ai_connection, validate_http_url

router = APIRouter(prefix="/api/settings", tags=["settings"], dependencies=[Depends(current_user)])


def _ai_headers(config: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {config['api_key']}"} if config.get("api_key") else {}


_DISCOVERY_TIMEOUT = 30.0
_TEST_TIMEOUT = 60.0


def _model_records(payload: Any) -> list[Any]:
    if not isinstance(payload, dict):
        return []
    records = payload.get("data")
    if isinstance(records, list):
        return records
    # xAI language-model listings use ``models`` instead of OpenAI's ``data``.
    records = payload.get("models")
    return records if isinstance(records, list) else []


def _supports_tools(record: dict[str, Any]) -> bool | None:
    supports_tools = record.get("supports_tools")
    if isinstance(supports_tools, bool):
        return supports_tools
    capabilities = record.get("capabilities")
    # An absent capability list means unknown, not "no tool support". xAI reports
    # capabilities as an object, which is also unknown rather than a tool list.
    if isinstance(capabilities, list) and capabilities:
        return any(
            str(item).lower() in {"tools", "tool_use", "function_calling"} for item in capabilities
        )
    return None


def _chat_model(record: dict[str, Any]) -> bool:
    modalities = record.get("output_modalities")
    if isinstance(modalities, list) and modalities:
        return any(str(item).lower() == "text" for item in modalities)
    return True


def _discover_models(config: dict[str, Any]) -> dict[str, Any]:
    if config.get("provider") == "disabled":
        return {"models": [], "selected_exists": False, "provider": "disabled"}
    endpoint = ai_base_url(str(config.get("endpoint", "")))
    if not endpoint.startswith(("http://", "https://")):
        raise ValueError("AI endpoint must use HTTP or HTTPS")
    response = http_requests.get(
        f"{endpoint}/v1/models",
        headers=_ai_headers(config),
        timeout=_DISCOVERY_TIMEOUT,
    )
    response.raise_for_status()
    models = []
    for record in _model_records(response.json())[:500]:
        if not isinstance(record, dict) or not record.get("id") or not _chat_model(record):
            continue
        models.append(
            {
                "id": str(record["id"]),
                "owned_by": record.get("owned_by"),
                "supports_tools": _supports_tools(record),
            }
        )
    selected = str(config.get("model", ""))
    return {
        "models": models,
        "selected_exists": any(row["id"] == selected for row in models),
        "provider": config.get("provider"),
        "selected": selected,
    }


@router.get("/ai")
def get_ai_settings(db: Session = Depends(get_db)) -> dict[str, Any]:
    return public_ai_settings(read_ai_config(db))


@router.put("/ai")
def update_ai_settings(payload: AISettings, db: Session = Depends(get_db)) -> dict[str, Any]:
    if payload.endpoint:
        try:
            payload.endpoint = validate_http_url(payload.endpoint)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    if payload.fallback_endpoint:
        try:
            payload.fallback_endpoint = validate_http_url(payload.fallback_endpoint)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    if payload.fallback_provider not in {"disabled", "codex"} and not payload.fallback_endpoint:
        raise HTTPException(422, "A fallback endpoint is required.")
    current = db.get(Setting, "ai")
    stored = dict(current.value) if current else {}
    value = payload.model_dump(exclude={"api_key", "fallback_api_key"})
    if payload.fallback_provider == "codex":
        value["fallback_endpoint"] = ""
    if payload.provider == "codex":
        value["endpoint"] = ""
    if payload.fallback_api_key:
        value["fallback_api_key_encrypted"] = encrypt_secret(payload.fallback_api_key)
    elif (
        current
        and stored.get("fallback_api_key_encrypted")
        and same_ai_connection(
            str(stored.get("fallback_provider", "disabled")),
            str(stored.get("fallback_endpoint", "")),
            payload.fallback_provider,
            str(value.get("fallback_endpoint", "")),
        )
    ):
        value["fallback_api_key_encrypted"] = stored["fallback_api_key_encrypted"]
    if payload.api_key:
        value["api_key_encrypted"] = encrypt_secret(payload.api_key)
    elif (
        current
        and stored.get("api_key_encrypted")
        and same_ai_connection(
            str(stored.get("provider", "disabled")),
            str(stored.get("endpoint", "")),
            payload.provider,
            str(value.get("endpoint", "")),
        )
    ):
        value["api_key_encrypted"] = stored["api_key_encrypted"]
    if current:
        current.value = value
    else:
        db.add(Setting(key="ai", value=value, secret=True))
    db.commit()
    return public_ai_settings(read_ai_config(db))


@router.delete("/ai/api-key")
def clear_ai_api_key(db: Session = Depends(get_db)) -> dict[str, Any]:
    current = db.get(Setting, "ai")
    if current and current.value.get("api_key_encrypted"):
        value = dict(current.value)
        value.pop("api_key_encrypted", None)
        current.value = value
        db.commit()
    return public_ai_settings(read_ai_config(db))


@router.delete("/ai/fallback/api-key")
def clear_fallback_api_key(db: Session = Depends(get_db)) -> dict[str, Any]:
    current = db.get(Setting, "ai")
    if current:
        value = dict(current.value)
        value.pop("fallback_api_key_encrypted", None)
        current.value = value
        db.commit()
    return public_ai_settings(read_ai_config(db))


def _target_config(db: Session, target: str) -> dict[str, Any]:
    config = read_ai_config(db, include_secret=True)
    if target == "fallback":
        selected = fallback_config(
            config
            | {
                "provider": config["provider"]
                if config.get("provider") != "disabled"
                else "configured"
            },
            require_model=False,
        )
        if selected is None:
            raise HTTPException(422, "Save the fallback provider and endpoint first.")
        return selected
    return config


@router.post("/ai/test")
async def test_ai_settings(
    target: Literal["primary", "fallback"] = "primary", db: Session = Depends(get_db)
) -> dict[str, Any]:
    config = _target_config(db, target)
    db.commit()
    if config.get("provider") == "disabled":
        return {"healthy": True, "detail": "SENSE is using built-in deterministic mode"}
    if not str(config.get("model", "")).strip():
        raise HTTPException(422, "Select and save a model before testing the connection.")
    if config.get("provider") == "codex":
        if not config.get("model"):
            raise HTTPException(422, "Select and save a Codex model before testing the connection.")
        try:
            answer = ""
            async with asyncio.timeout(10):
                async for item in codex.provider_turn(
                    {
                        "model": config["model"],
                        "messages": [{"role": "user", "content": "Reply with OK."}],
                    },
                    config | {"max_output_tokens": 64, "timeout_seconds": 10},
                ):
                    if isinstance(item, str):
                        answer += item
            if not answer.strip():
                raise codex.CodexError(
                    "Codex returned no visible test response. Retry or select another model."
                )
        except (codex.CodexError, httpx.HTTPError, TimeoutError, ValueError) as exc:
            detail = (
                str(exc)
                if isinstance(exc, codex.CodexError)
                else "Codex test failed or timed out. Check sign-in and the selected model, then retry."
            )
            raise HTTPException(502, detail) from exc
        return {"healthy": True, "detail": f"Connected to {config.get('model')} through Codex"}
    try:
        profile = await model_context.model_profile(config, use_cache=False)
    except ValueError as exc:
        raise HTTPException(502, f"Model endpoint is unavailable: {type(exc).__name__}") from exc
    endpoint = ai_base_url(str(config.get("endpoint", "")))
    if (
        config.get("provider") == "ollama"
        and profile.native_chat is not False
        and not model_context.is_v1_only(endpoint)
    ):
        result = await asyncio.to_thread(_test_ollama_native, config, profile)
        if result is not None:
            return result
        model_context.mark_v1_only(endpoint)
    return await asyncio.to_thread(_test_compatible_ai, config, profile)


def _context_detail(profile: model_context.ModelProfile) -> str:
    if profile.context_length is None:
        return ""
    if profile.context_source in {"default", "unknown"}:
        return f" · using a conservative {profile.context_length:,}-token context"
    return f" · {profile.context_length:,}-token context detected"


def _test_ollama_native(
    config: dict[str, Any], profile: model_context.ModelProfile
) -> dict[str, Any] | None:
    """Test native /api/chat; return None when the endpoint lacks native routes."""
    endpoint = ai_base_url(str(config.get("endpoint", "")))
    ceiling = model_context.ollama_dynamic_ceiling(profile)
    loaded = profile.context_length if profile.context_source == "loaded" else None
    payload: dict[str, Any] = {
        "model": config.get("model"),
        "messages": [{"role": "user", "content": "Reply with OK."}],
        "stream": False,
        "options": {
            "num_ctx": model_context.select_num_ctx(0, ceiling=ceiling, loaded=loaded),
            "num_predict": 16,
            "temperature": 0,
        },
    }
    if profile.thinking is not False:
        payload["think"] = False
    try:
        response = http_requests.post(
            f"{endpoint}/api/chat",
            headers=_ai_headers(config),
            json=payload,
            timeout=_TEST_TIMEOUT,
        )
        body = response.json()
        message = body.get("message") if isinstance(body, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("The model returned no visible test response")
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 405 or (status == 404 and profile.native_chat is not True):
            return None
        raise HTTPException(502, f"Model endpoint is unavailable: HTTP {status}") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, f"Model endpoint is unavailable: {type(exc).__name__}") from exc
    return {
        "healthy": True,
        "detail": (
            f"Connected to {config.get('model')} · context sized automatically up to "
            f"{ceiling:,} tokens"
        ),
    }


def _test_compatible_ai(
    config: dict[str, Any], profile: model_context.ModelProfile
) -> dict[str, Any]:
    endpoint = ai_base_url(str(config.get("endpoint", "")))
    try:
        discovery = _discover_models(config)
        if discovery["models"] and not discovery["selected_exists"]:
            raise ValueError("The selected model was not returned by the provider")
        payload: dict[str, Any] = {
            "model": config.get("model"),
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "temperature": 0,
            # Reasoning models can spend a tiny max_tokens budget before any
            # visible text. Keep the probe small but large enough for "OK".
            "max_tokens": 64,
            "stream": False,
        }
        if config.get("provider") == "ollama":
            payload["reasoning_effort"] = "none"
        response = http_requests.post(
            f"{endpoint}/v1/chat/completions",
            headers=_ai_headers(config),
            json=payload,
            timeout=_TEST_TIMEOUT,
        )
        response.raise_for_status()
        body = response.json()
        choices = body.get("choices") if isinstance(body, dict) else None
        if not choices:
            raise ValueError("The model returned no completion choices")
        content = choices[0].get("message", {}).get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("The model returned no visible test response")
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, _connection_error(exc)) from exc
    return {
        "healthy": True,
        "detail": f"Connected to {config.get('model')}{_context_detail(profile)}",
    }


@router.get("/ai/model-info")
async def ai_model_info(
    target: Literal["primary", "fallback"] = "primary",
    model: str | None = Query(default=None, max_length=200),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Reasoning options and context for a model on the saved provider connection."""
    config = _target_config(db, target)
    db.commit()
    provider = config.get("provider")
    if provider == "disabled":
        raise HTTPException(422, "Select and save an AI provider first.")
    name = (model or "").strip() or str(config.get("model", "")).strip()
    if not name:
        raise HTTPException(422, "Select a model first.")
    selected = config | {"model": name}
    if provider == "codex":
        return model_context.codex_profile(name).as_api()
    try:
        profile = await model_context.model_profile(selected, strict=True)
    except (model_context.ModelProbeError, ValueError, httpx.HTTPError) as exc:
        raise HTTPException(
            502,
            "Could not load model details from the provider. Check the saved endpoint and retry.",
        ) from exc
    if provider == "ollama":
        profile = model_context.ollama_api_profile(
            profile, ai_base_url(str(selected.get("endpoint", "")))
        )
    return profile.as_api()


@router.get("/ai/models")
async def discover_ai_models(
    target: Literal["primary", "fallback"] = "primary", db: Session = Depends(get_db)
) -> dict[str, Any]:
    config = _target_config(db, target)
    db.commit()
    if config.get("provider") == "codex":
        return await _codex_models(str(config.get("model", "")))
    try:
        return await asyncio.to_thread(_discover_models, config)
    except (httpx.HTTPError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(502, _discovery_error(exc)) from exc


def _connection_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in {401, 403}:
            return "Model endpoint is unavailable: the provider rejected the API key."
        return f"Model endpoint is unavailable: HTTP {status}"
    if isinstance(exc, ValueError):
        return f"Model endpoint is unavailable: {exc}"
    return f"Model endpoint is unavailable: {type(exc).__name__}"


def _discovery_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        detail = exc.provider_detail if isinstance(exc, http_requests.ProviderHTTPError) else ""
        if status in {401, 403}:
            message = "Could not discover models: the provider rejected the API key."
        elif status == 404:
            message = (
                "Could not discover models: the provider did not return a model list. "
                "Check the saved endpoint."
            )
        else:
            message = f"Could not discover models: the provider returned HTTP {status}."
        if detail and status not in {401, 403}:
            return f"{message} {detail}"
        return message
    if isinstance(exc, ValueError):
        return f"Could not discover models: {exc}"
    return f"Could not discover models: {type(exc).__name__}"


async def _codex_models(selected: str = "") -> dict[str, Any]:
    client = codex.CodexClient(timeout=5)
    try:
        await client.start()
        result = await client.rpc("model/list", {"limit": 100, "includeHidden": False})
        models = [
            {"id": str(item.get("model") or item["id"])[:200], "supports_tools": True}
            for item in result.get("data", [])[:100]
            if isinstance(item, dict) and (item.get("model") or item.get("id"))
        ]
        return {
            "models": models,
            "provider": "codex",
            "selected_exists": any(item["id"] == selected for item in models),
        }
    except (codex.CodexError, TimeoutError, httpx.HTTPError) as exc:
        raise HTTPException(
            502,
            "Could not load the Codex model catalog. Check the runtime and sign-in, then retry.",
        ) from exc
    finally:
        await client.close()


@router.get("/ai/codex/models")
async def discover_codex_models(db: Session = Depends(get_db)) -> dict[str, Any]:
    # Catalog discovery is independent of saved provider/model selection.
    db.commit()
    return await _codex_models()


@router.get("/ai/codex/account")
async def codex_account_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    db.commit()
    try:
        async with asyncio.timeout(10):
            return await codex.account.status()
    except (codex.CodexError, TimeoutError, httpx.HTTPError) as exc:
        await codex.account.close()
        raise HTTPException(
            502, "Codex account is unavailable. Check the packaged runtime and retry."
        ) from exc


@router.post("/ai/codex/login")
async def codex_device_login(db: Session = Depends(get_db)) -> dict[str, Any]:
    _require_codex_idle(db)
    try:
        async with asyncio.timeout(10):
            return await codex.account.start_login()
    except (codex.CodexError, TimeoutError, httpx.HTTPError) as exc:
        await codex.account.close()
        raise HTTPException(
            502,
            "Could not start Codex device login. Enable device-code login in ChatGPT security or workspace settings, then retry.",
        ) from exc


@router.delete("/ai/codex/login")
async def cancel_codex_login(db: Session = Depends(get_db)) -> dict[str, bool]:
    db.commit()
    try:
        async with asyncio.timeout(10):
            await codex.account.cancel_login()
    except (codex.CodexError, TimeoutError, httpx.HTTPError) as exc:
        await codex.account.close()
        raise HTTPException(502, "Could not cancel Codex login. Retry.") from exc
    return {"ok": True}


@router.delete("/ai/codex/account")
async def logout_codex_account(db: Session = Depends(get_db)) -> dict[str, bool]:
    _require_codex_idle(db)
    try:
        async with asyncio.timeout(10):
            await codex.account.logout()
    except (codex.CodexError, TimeoutError, httpx.HTTPError) as exc:
        await codex.account.close()
        raise HTTPException(502, "Could not sign out of Codex. Retry.") from exc
    return {"ok": True}


def _require_codex_idle(db: Session) -> None:
    active = db.scalar(
        select(AIJob.id)
        .where(
            or_(
                AIJob.provider == "codex",
                AIJob.config_snapshot["fallback_provider"].as_string() == "codex",
            ),
            AIJob.status.not_in(("completed", "failed", "cancelled", "timed_out", "interrupted")),
        )
        .limit(1)
    )
    db.commit()
    if active is not None:
        raise HTTPException(
            409,
            "Wait for queued or active Codex jobs to finish, or cancel them, before changing the ChatGPT account.",
        )


def _library_response(db: Session) -> dict[str, Any]:
    payload = public_library_settings(db)
    size = payload.get("library_bytes")
    payload["library_display"] = (
        _signed_bytes_display(int(size)).lstrip("+") if isinstance(size, int) else None
    )
    return payload


@router.get("/media-libraries")
def get_media_libraries(db: Session = Depends(get_db)) -> dict[str, Any]:
    return _library_response(db)


@router.get("/media-libraries/directories")
def get_media_library_directories(
    path: str | None = Query(default=None, max_length=240),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return browse_library_directories(db, path)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.put("/media-libraries")
def update_media_libraries(
    payload: MediaLibrarySettings, db: Session = Depends(get_db)
) -> dict[str, Any]:
    try:
        save_library_roots(db, [root.model_dump() for root in payload.roots])
        return _library_response(db)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/share-usage")
def get_share_usage_settings(db: Session = Depends(get_db)) -> dict[str, Any]:
    return share_usage.public_settings(db)


@router.get("/share-usage/directories")
def get_share_usage_directories(
    path: str | None = Query(default=None, max_length=240),
) -> dict[str, Any]:
    try:
        return share_usage.browse_directories(path)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.put("/share-usage")
def update_share_usage_settings(
    payload: ShareUsageSettings, db: Session = Depends(get_db)
) -> dict[str, Any]:
    try:
        return share_usage.save_settings(db, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/share-usage/scan")
def request_share_usage_scan(db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return share_usage.request_scan(db)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/general")
def get_general_settings(db: Session = Depends(get_db)) -> dict[str, Any]:
    row = db.get(Setting, "general")
    value = dict(row.value) if row else {}
    timezone = time_zone_details(db)
    return value | {
        "timezone": timezone.name,
        "timezone_source": timezone.source,
        "timezone_configurable": timezone.configurable,
        "timezone_warning": timezone.warning,
    }


@router.put("/general")
def update_general_settings(
    payload: GeneralSettingsUpdate, db: Session = Depends(get_db)
) -> dict[str, Any]:
    timezone = time_zone_details(db)
    if not timezone.configurable:
        raise HTTPException(409, "Timezone is controlled by the container TZ variable")
    try:
        name = validate_time_zone(payload.timezone)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    row = db.get(Setting, "general")
    if row:
        row.value = dict(row.value) | {"timezone": name}
    else:
        db.add(Setting(key="general", value={"timezone": name}, secret=False))
    db.commit()
    return get_general_settings(db)


ALERT_DEFAULTS: dict[str, Any] = {
    "free_percent_threshold": 10,
    "forecast_days_threshold": 90,
    "temperature_c_threshold": 50,
    "notify_storage_low": True,
    "notify_forecast_low": True,
    "notify_disk_smart": True,
    "notify_disk_temperature": True,
    "notify_container_stopped": True,
    "notify_sense_jobs": True,
    "notify_ai_errors": True,
    "webhook_enabled": False,
    "discord_enabled": False,
    "pushover_enabled": False,
    "email_enabled": False,
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_security": "starttls",
    "email_from": "",
    "email_to": "",
}
ALERT_SECRET_FIELDS = (
    "webhook_url",
    "discord_webhook_url",
    "pushover_user_key",
    "pushover_app_token",
    "smtp_username",
    "smtp_password",
)


def read_alert_config(db: Session, include_secret: bool = False) -> dict[str, Any]:
    row = db.get(Setting, "alerts")
    value = {**ALERT_DEFAULTS, **(row.value if row else {})}
    for field in ALERT_SECRET_FIELDS:
        encrypted = str(value.pop(f"{field}_encrypted", ""))
        if include_secret:
            value[field] = decrypt_secret(encrypted) if encrypted else ""
        else:
            configured_key = (
                "webhook_configured" if field == "webhook_url" else f"{field}_configured"
            )
            value[configured_key] = bool(encrypted)
    return value


@router.get("/alerts")
def get_alert_settings(db: Session = Depends(get_db)) -> dict[str, Any]:
    return read_alert_config(db)


@router.put("/alerts")
def update_alert_settings(payload: AlertSettings, db: Session = Depends(get_db)) -> dict[str, Any]:
    current = db.get(Setting, "alerts")
    value = payload.model_dump(exclude=set(ALERT_SECRET_FIELDS))
    for field in ALERT_SECRET_FIELDS:
        supplied = getattr(payload, field)
        if supplied:
            if field.endswith("webhook_url") and not supplied.startswith(("http://", "https://")):
                raise HTTPException(
                    422, f"{field.replace('_', ' ').title()} must use HTTP or HTTPS"
                )
            value[f"{field}_encrypted"] = encrypt_secret(supplied)
        elif current and current.value.get(f"{field}_encrypted"):
            value[f"{field}_encrypted"] = current.value[f"{field}_encrypted"]
    for provider_key in ("webhook", "discord", "pushover", "email"):
        if value.get(f"{provider_key}_enabled"):
            try:
                provider_from_config(provider_key, value)
            except (TypeError, ValueError) as exc:
                raise HTTPException(422, str(exc)) from exc
    if current:
        current.value = value
    else:
        db.add(Setting(key="alerts", value=value, secret=True))
    db.commit()
    return read_alert_config(db)


@router.post("/alerts/test")
def test_alert_webhook(db: Session = Depends(get_db)) -> dict[str, Any]:
    return _test_notification_provider("webhook", db)


@router.post("/alerts/test/{provider_key}")
def test_alert_provider(provider_key: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    if provider_key not in {"webhook", "discord", "pushover", "email"}:
        raise HTTPException(404, "Notification provider was not found")
    return _test_notification_provider(provider_key, db)


def _test_notification_provider(provider_key: str, db: Session) -> dict[str, Any]:
    row = db.get(Setting, "alerts")
    value = row.value if row else {}
    if not value.get(f"{provider_key}_enabled"):
        raise HTTPException(422, f"Enable and save {provider_key} before testing")
    alert = Alert(
        alert_type="test",
        severity="info",
        title="ServerSense test notification",
        message="Your generic webhook integration is working.",
        fingerprint="test",
        data={},
    )
    alert.created_at = datetime.now(UTC)
    try:
        provider = provider_from_config(provider_key, value)
        db.commit()
        provider.send(alert)
    except DELIVERY_ERRORS as exc:
        raise HTTPException(
            502, f"{provider_key.title()} delivery failed: {type(exc).__name__}"
        ) from exc
    return {"ok": True, "detail": "Test notification delivered"}
