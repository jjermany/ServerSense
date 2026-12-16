"""Managed SENSE tuning, automatic context detection and the native Ollama path."""

import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from serversense.db import SessionLocal
from serversense.models import Setting
from serversense.services import http_requests, model_context
from serversense.services.ai import ProviderContextLimitError, _ollama_turn, chat, chat_stream
from serversense.services.ai_config import (
    MANAGED_AI_SETTINGS,
    PUBLIC_AI_FIELDS,
    read_ai_config,
)
from serversense.services.model_context import (
    ModelProfile,
    codex_profile,
    native_think,
    ollama_reasoning,
    request_reasoning,
    select_num_ctx,
)
from serversense.services.secrets import encrypt_secret
from serversense.services.sense_jobs import _safe_error, config_snapshot

OLLAMA = "http://ollama.test:11434"
THINKING_SHOW = {
    "capabilities": ["completion", "tools", "thinking"],
    "details": {"family": "qwen3"},
    "model_info": {"general.architecture": "qwen3", "qwen3.context_length": 262144},
}


@pytest.fixture(autouse=True)
def restore_ai_settings() -> Iterator[None]:
    with SessionLocal() as db:
        row = db.get(Setting, "ai")
        original = dict(row.value) if row else None
    yield
    with SessionLocal() as db:
        row = db.get(Setting, "ai")
        if original is None and row:
            db.delete(row)
        elif original is not None:
            if row:
                row.value = original
            else:
                db.add(Setting(key="ai", value=original, secret=True))
        db.commit()


_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _real_async(transport: httpx.MockTransport, kwargs: dict[str, Any]) -> httpx.AsyncClient:
    return _REAL_ASYNC_CLIENT(transport=transport, **kwargs)


def _ndjson(*chunks: dict[str, Any]) -> bytes:
    return "".join(json.dumps(chunk) + "\n" for chunk in chunks).encode()


def _answer(text: str, done_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        stream=httpx.ByteStream(
            _ndjson(
                {"message": {"role": "assistant", "content": text}, "done": False},
                {
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                    "done_reason": done_reason,
                },
            )
        ),
    )


def _install(
    monkeypatch: MonkeyPatch,
    chat_handler: Callable[[dict[str, Any]], httpx.Response],
    *,
    show: dict[str, Any] | None = None,
    loaded: int | None = None,
    model: str = "qwen3.5:4b",
) -> list[tuple[str, dict[str, Any]]]:
    """Route an Ollama-like mock server; return the recorded chat requests."""
    chats: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/ps":
            models = [{"name": model, "context_length": loaded}] if loaded else []
            return httpx.Response(200, json={"models": models})
        if path == "/api/show":
            if show is None:
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(200, json=show)
        payload = json.loads(request.content)
        chats.append((path, payload))
        return chat_handler(payload | {"_path": path})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _real_async(transport, kwargs))
    return chats


def _ollama_config(**extra: Any) -> dict[str, Any]:
    return {"provider": "ollama", "endpoint": OLLAMA, "model": "qwen3.5:4b", **extra}


# --- Managed settings and API contract -------------------------------------------------


def test_managed_values_override_saved_legacy_tuning() -> None:
    with SessionLocal() as db:
        row = db.get(Setting, "ai") or Setting(key="ai", value={}, secret=True)
        row.value = {
            "provider": "codex",
            "model": "gpt-test",
            "context_window": 1024,
            "max_output_tokens": 64,
            "timeout_seconds": 5,
            "max_tool_calls": 1,
            "max_runtime_seconds": 30,
            "background_threshold_seconds": 5,
            "max_queued_jobs": 1,
            "tool_calling": "curated_context",
            "temperature": 1.5,
            "fallback_timeout_seconds": 5,
            "codex_reasoning_effort": "high",
        }
        db.merge(row)
        db.commit()
        config = read_ai_config(db)
    assert config["max_runtime_seconds"] == config["timeout_seconds"] == 300
    for key, value in MANAGED_AI_SETTINGS.items():
        assert config[key] == value
    # Older Codex settings migrate into the unified reasoning field.
    assert config["reasoning_effort"] == "high"
    assert config["codex_reasoning_effort"] == "high"
    assert config["fallback_reasoning_effort"] == "default"


def test_ai_settings_api_returns_only_user_fields_and_ignores_legacy_tuning(
    authenticated_client: TestClient,
) -> None:
    saved = authenticated_client.put(
        "/api/settings/ai",
        json={
            "provider": "ollama",
            "model": "qwen3.5:4b",
            "endpoint": OLLAMA,
            "api_key": "first-secret",
            "reasoning_effort": "off",
            "fallback_provider": "openai_compatible",
            "fallback_model": "backup",
            "fallback_endpoint": "http://backup.test",
            "fallback_api_key": "fallback-secret",
            "fallback_reasoning_effort": "high",
            "context_window": 999999,
            "max_output_tokens": 1,
            "timeout_seconds": 1,
            "codex_reasoning_effort": "low",
        },
    )
    assert saved.status_code == 200
    body = saved.json()
    assert set(body) == set(PUBLIC_AI_FIELDS)
    assert body["reasoning_effort"] == "off"
    assert body["fallback_reasoning_effort"] == "high"
    assert body["api_key_configured"] and body["fallback_api_key_configured"]
    assert "first-secret" not in saved.text and "fallback-secret" not in saved.text

    # Blank credentials preserve the saved secrets.
    again = authenticated_client.put(
        "/api/settings/ai",
        json={k: v for k, v in body.items() if not k.endswith("_configured")}
        | {"api_key": "", "fallback_api_key": None},
    )
    assert again.status_code == 200
    assert again.json()["api_key_configured"] and again.json()["fallback_api_key_configured"]
    with SessionLocal() as db:
        config = read_ai_config(db, include_secret=True)
        assert config["api_key"] == "first-secret"
        assert config["fallback_api_key"] == "fallback-secret"
        assert config["max_runtime_seconds"] == 300

    fetched = authenticated_client.get("/api/settings/ai").json()
    assert set(fetched) == set(PUBLIC_AI_FIELDS)
    assert "context_window" not in fetched and "max_runtime_seconds" not in fetched

    invalid = authenticated_client.put(
        "/api/settings/ai", json={"provider": "ollama", "reasoning_effort": "maximum"}
    )
    assert invalid.status_code == 422
    authenticated_client.put("/api/settings/ai", json={"provider": "disabled"})


def test_job_snapshot_contains_effective_reasoning_and_no_credentials() -> None:
    with SessionLocal() as db:
        row = db.get(Setting, "ai") or Setting(key="ai", value={}, secret=True)
        row.value = {
            "provider": "ollama",
            "model": "qwen3.5:4b",
            "endpoint": OLLAMA,
            "reasoning_effort": "off",
            "api_key_encrypted": encrypt_secret("never-snapshotted"),
            "fallback_provider": "codex",
            "fallback_model": "gpt-test",
            "fallback_reasoning_effort": "high",
        }
        db.merge(row)
        db.commit()
        snapshot = config_snapshot(read_ai_config(db, include_secret=True))
    assert snapshot["reasoning_effort"] == "off"
    assert snapshot["fallback_reasoning_effort"] == "high"
    assert snapshot["fallback_codex_reasoning_effort"] == "high"
    assert snapshot["max_runtime_seconds"] == 300
    assert "never-snapshotted" not in json.dumps(snapshot)
    assert not any("api_key" in key for key in snapshot)


def test_model_info_endpoint_reports_capabilities_for_saved_connection(
    authenticated_client: TestClient, monkeypatch: MonkeyPatch
) -> None:
    authenticated_client.put(
        "/api/settings/ai",
        json={"provider": "ollama", "model": "qwen3.5:4b", "endpoint": OLLAMA},
    )
    _install(monkeypatch, lambda payload: _answer("OK"), show=THINKING_SHOW)
    response = authenticated_client.get("/api/settings/ai/model-info?target=primary")
    assert response.status_code == 200
    assert response.json() == {
        "model": "qwen3.5:4b",
        "reasoning_options": ["off", "on"],
        "default_reasoning": "on",
        "context_length": 32768,
        "context_source": "dynamic",
        "supports_tools": True,
    }
    gpt_oss = authenticated_client.get(
        "/api/settings/ai/model-info", params={"model": "gpt-oss:20b"}
    ).json()
    assert gpt_oss["model"] == "gpt-oss:20b"

    authenticated_client.put(
        "/api/settings/ai",
        json={"provider": "codex", "model": "gpt-test"},
    )
    codex_info = authenticated_client.get("/api/settings/ai/model-info").json()
    assert codex_info["reasoning_options"] == ["low", "medium", "high"]
    assert codex_info["default_reasoning"] == "medium"
    assert codex_info["context_source"] == "provider"

    assert (
        authenticated_client.get("/api/settings/ai/model-info?target=fallback").status_code == 422
    )
    authenticated_client.put(
        "/api/settings/ai",
        json={"provider": "openai_compatible", "model": "m", "endpoint": "http://down.test"},
    )

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    transport = httpx.MockTransport(offline)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _real_async(transport, kwargs))
    failed = authenticated_client.get("/api/settings/ai/model-info")
    assert failed.status_code == 502
    assert "offline" not in failed.text
    authenticated_client.post("/api/auth/logout")
    assert authenticated_client.get("/api/settings/ai/model-info").status_code == 401


def test_connection_test_reports_dynamic_context(
    authenticated_client: TestClient, monkeypatch: MonkeyPatch
) -> None:
    authenticated_client.put(
        "/api/settings/ai",
        json={"provider": "ollama", "model": "qwen3.5:4b", "endpoint": OLLAMA},
    )
    _install(monkeypatch, lambda payload: _answer("OK"), show=THINKING_SHOW)
    posted: list[tuple[str, dict[str, Any]]] = []

    def fake_post(url: str, **kwargs: Any) -> httpx.Response:
        posted.append((url, kwargs["json"]))
        return httpx.Response(
            200, request=httpx.Request("POST", url), json={"message": {"content": "OK"}}
        )

    monkeypatch.setattr(http_requests, "post", fake_post)
    response = authenticated_client.post("/api/settings/ai/test")
    assert response.status_code == 200
    assert response.json()["detail"] == (
        "Connected to qwen3.5:4b · context sized automatically up to 32,768 tokens"
    )
    assert posted[0][0] == f"{OLLAMA}/api/chat"
    assert posted[0][1]["think"] is False
    assert posted[0][1]["options"]["num_ctx"] == 8192
    authenticated_client.put("/api/settings/ai", json={"provider": "disabled"})


# --- Detection ---------------------------------------------------------------------------


async def test_ollama_detection_prefers_loaded_then_modelfile_then_default(
    monkeypatch: MonkeyPatch,
) -> None:
    _install(monkeypatch, lambda payload: _answer("x"), show=THINKING_SHOW, loaded=12288)
    loaded = await model_context.model_profile(_ollama_config())
    assert (loaded.context_length, loaded.context_source) == (12288, "loaded")
    assert loaded.model_max == 262144 and loaded.thinking is True

    model_context.clear_cache()
    show = THINKING_SHOW | {"parameters": "stop <end>\nnum_ctx 16384"}
    _install(monkeypatch, lambda payload: _answer("x"), show=show)
    modelfile = await model_context.model_profile(_ollama_config())
    assert (modelfile.context_length, modelfile.context_source) == (16384, "modelfile")

    model_context.clear_cache()
    tiny = {
        "capabilities": ["completion"],
        "model_info": {"general.architecture": "x", "x.context_length": 2048},
    }
    _install(monkeypatch, lambda payload: _answer("x"), show=tiny)
    capped = await model_context.model_profile(_ollama_config())
    assert (capped.context_length, capped.context_source) == (2048, "model_max")
    assert capped.reasoning_options == () and capped.thinking is False

    model_context.clear_cache()
    _install(monkeypatch, lambda payload: _answer("x"), show={"capabilities": ["completion"]})
    default = await model_context.model_profile(_ollama_config())
    assert (default.context_length, default.context_source) == (4096, "default")


async def test_detection_is_cached_briefly_per_endpoint_and_model(monkeypatch: MonkeyPatch) -> None:
    probes: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        probes.append(request.url.path)
        if request.url.path == "/api/ps":
            return httpx.Response(
                200, json={"models": [{"model": "llama3", "context_length": 8192}]}
            )
        return httpx.Response(200, json=THINKING_SHOW)

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: _real_async(httpx.MockTransport(handler), kwargs)
    )
    first = await model_context.model_profile(_ollama_config(model="llama3"))
    second = await model_context.model_profile(_ollama_config(model="llama3"))
    assert first == second and first.context_source == "loaded"  # untagged → :latest
    assert probes == ["/api/ps", "/api/show"]
    await model_context.model_profile(_ollama_config(model="other"))
    assert len(probes) == 4


async def test_openai_compatible_context_metadata_or_default(monkeypatch: MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": [{"id": "big", "max_model_len": 65536}, {"id": "plain"}]},
        )

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: _real_async(httpx.MockTransport(handler), kwargs)
    )
    config = {"provider": "openai_compatible", "endpoint": "http://vllm.test"}
    big = await model_context.model_profile(config | {"model": "big"})
    plain = await model_context.model_profile(config | {"model": "plain"})
    assert (big.context_length, big.context_source) == (65536, "provider")
    assert (plain.context_length, plain.context_source) == (8192, "default")
    assert big.reasoning_options == ("default", "low", "medium", "high")
    assert big.default_reasoning == "default"


async def test_grok_model_metadata_uses_normalized_v1_base_and_reasoning_levels(
    monkeypatch: MonkeyPatch,
) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "grok-4.7",
                        "aliases": ["grok-4"],
                        "context_length": 256000,
                        "capabilities": {
                            "reasoning_effort": ["low", "medium", "high", "xhigh"],
                            "default_reasoning_effort": "high",
                        },
                    }
                ]
            },
        )

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: _real_async(httpx.MockTransport(handler), kwargs)
    )
    profile = await model_context.model_profile(
        {
            "provider": "openai_compatible",
            "endpoint": "https://api.x.ai/v1",
            "model": "grok-4.7",
            "api_key": "xai-test-key",
        }
    )
    assert requested == ["https://api.x.ai/v1/models"]
    assert (profile.context_length, profile.context_source) == (256000, "provider")
    assert profile.reasoning_options == ("default", "low", "medium", "high")
    assert profile.thinking is True


def test_reasoning_capability_mapping() -> None:
    assert ollama_reasoning(["completion", "thinking"], "qwen3", "qwen3.5:4b") == (
        ("off", "on"),
        "on",
        True,
    )
    assert ollama_reasoning(["thinking"], "gptoss", "custom") == (
        ("low", "medium", "high"),
        "low",
        True,
    )
    assert ollama_reasoning(["thinking"], None, "gpt-oss:20b")[0] == ("low", "medium", "high")
    assert ollama_reasoning(["completion", "tools"], "llama", "llama3") == ((), None, False)
    assert ollama_reasoning(None, None, "x") == ((), None, None)
    codex = codex_profile("gpt-test")
    assert (
        codex.reasoning_options == ("low", "medium", "high") and codex.default_reasoning == "medium"
    )


def _profile(options: tuple[str, ...], default: str | None, thinking: bool | None) -> ModelProfile:
    return ModelProfile("m", 8192, "loaded", options, default, True, thinking)


def test_request_reasoning_mapping() -> None:
    toggle = _profile(("off", "on"), "on", True)
    levels = _profile(("low", "medium", "high"), "low", True)
    plain = _profile((), None, False)
    openai = _profile(("default", "low", "medium", "high"), "default", None)
    # /v1 mapping: on → omitted, off → "none", level → level, invalid → model default.
    assert request_reasoning("ollama", "on", toggle).field is None
    assert request_reasoning("ollama", "off", toggle).field == "none"
    assert request_reasoning("ollama", "high", levels).field == "high"
    assert request_reasoning("ollama", "on", levels).field == "low"
    assert request_reasoning("ollama", "high", toggle).field is None
    assert request_reasoning("ollama", "high", plain).field is None
    assert request_reasoning("openai_compatible", "default", openai).field is None
    assert request_reasoning("openai_compatible", "medium", openai).field == "medium"
    assert request_reasoning("openai_compatible", "off", openai).field is None
    # Native think mapping.
    assert native_think("on", toggle) == (True, "on")
    assert native_think("off", toggle) == (False, None)
    assert native_think("default", toggle) == (True, "on")
    assert native_think("medium", levels) == ("medium", "medium")
    assert native_think("off", levels) == ("low", "low")
    assert native_think("on", plain) == (None, None)


def test_num_ctx_steps_caps_and_loaded_reuse() -> None:
    assert select_num_ctx(5000, ceiling=32768) == 8192
    assert select_num_ctx(9000, ceiling=32768) == 16384
    assert select_num_ctx(20000, ceiling=32768) == 32768
    assert select_num_ctx(90000, ceiling=32768) == 32768
    assert select_num_ctx(9000, ceiling=12000) == 12000
    assert select_num_ctx(5000, ceiling=32768, loaded=65536) == 65536
    assert select_num_ctx(5000, ceiling=32768, loaded=4096) == 8192
    assert select_num_ctx(5000, ceiling=32768, floor=16384) == 16384
    assert model_context.next_context_step(8192, 32768) == 16384
    assert model_context.next_context_step(32768, 32768) is None
    assert model_context.ollama_dynamic_ceiling(_profile((), None, False)) == 32768


# --- Native Ollama chat ------------------------------------------------------------------


async def test_native_ollama_request_shape_and_think_mapping(monkeypatch: MonkeyPatch) -> None:
    chats = _install(monkeypatch, lambda payload: _answer("Visible answer."), show=THINKING_SHOW)
    with SessionLocal() as db:
        answer, _, model = await chat(db, "Why is my server slow?", _ollama_config())
        await chat(db, "Why is my server slow?", _ollama_config(reasoning_effort="off"))
    assert answer == "Visible answer." and model == "qwen3.5:4b"
    path, payload = chats[0]
    assert path == "/api/chat"
    assert payload["stream"] is True
    assert payload["think"] is True
    assert payload["options"]["num_ctx"] in model_context.OLLAMA_CONTEXT_STEPS
    assert payload["options"]["num_predict"] == 1024 + 3072
    assert payload["options"]["temperature"] == 0.2
    assert payload["tools"] and "tool_choice" not in payload
    assert "max_tokens" not in payload and "reasoning_effort" not in payload
    assert chats[1][1]["think"] is False
    assert chats[1][1]["options"]["num_predict"] == 1024


async def test_native_ollama_reuses_a_loaded_context(monkeypatch: MonkeyPatch) -> None:
    chats = _install(monkeypatch, lambda payload: _answer("ok"), show=THINKING_SHOW, loaded=16384)
    with SessionLocal() as db:
        await chat(db, "Why is my server slow?", _ollama_config())
    assert chats[0][1]["options"]["num_ctx"] == 16384


async def test_native_ollama_tool_calls_use_object_arguments(monkeypatch: MonkeyPatch) -> None:
    def handler(payload: dict[str, Any]) -> httpx.Response:
        if not any(message["role"] == "tool" for message in payload["messages"]):
            return httpx.Response(
                200,
                stream=httpx.ByteStream(
                    _ndjson(
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "thinking": "hidden reasoning",
                                "tool_calls": [
                                    {"function": {"name": "get_storage_forecast", "arguments": {}}}
                                ],
                            },
                            "done": False,
                        },
                        {"message": {"role": "assistant", "content": ""}, "done": True},
                    )
                ),
            )
        return _answer("The forecast is measured.")

    chats = _install(monkeypatch, handler, show=THINKING_SHOW)
    with SessionLocal() as db:
        answer, tools, _ = await chat(db, "Why is my server slow?", _ollama_config())
    assert answer == "The forecast is measured."
    assert tools == ["get_storage_forecast"]
    second = chats[1][1]["messages"]
    assistant = next(m for m in second if m["role"] == "assistant")
    assert assistant["tool_calls"] == [
        {"function": {"name": "get_storage_forecast", "arguments": {}}}
    ]
    tool = next(m for m in second if m["role"] == "tool")
    assert tool["tool_name"] == "get_storage_forecast"
    assert "tool_call_id" not in tool
    assert "hidden reasoning" not in answer
    # The context size stays monotonic across tool turns to avoid model reloads.
    assert chats[1][1]["options"]["num_ctx"] >= chats[0][1]["options"]["num_ctx"]


async def test_native_ollama_retries_empty_thinking_answer_without_think(
    monkeypatch: MonkeyPatch,
) -> None:
    def handler(payload: dict[str, Any]) -> httpx.Response:
        if payload.get("think") is True:
            return httpx.Response(
                200,
                stream=httpx.ByteStream(
                    _ndjson(
                        {
                            "message": {"role": "assistant", "content": "", "thinking": "..."},
                            "done": False,
                        },
                        {
                            "message": {"role": "assistant", "content": ""},
                            "done": True,
                            "done_reason": "length",
                        },
                    )
                ),
            )
        return _answer("Recovered answer.")

    chats = _install(monkeypatch, handler, show=THINKING_SHOW)
    with SessionLocal() as db:
        answer, _, _ = await chat(db, "Why is my server slow?", _ollama_config())
    assert answer == "Recovered answer."
    assert [payload["think"] for _, payload in chats] == [True, False]


async def test_native_ollama_length_without_visible_answer_fails(monkeypatch: MonkeyPatch) -> None:
    _install(monkeypatch, lambda payload: _answer("", done_reason="length"), show=THINKING_SHOW)
    with SessionLocal() as db, pytest.raises(RuntimeError, match="response-token limit"):
        await chat(db, "Why is my server slow?", _ollama_config())


async def test_native_ollama_retries_rejected_think_level_once(monkeypatch: MonkeyPatch) -> None:
    def handler(payload: dict[str, Any]) -> httpx.Response:
        if "think" in payload:
            return httpx.Response(400, json={"error": 'think value "high" is not supported'})
        return _answer("Answer without levels.")

    show = THINKING_SHOW | {"details": {"family": "gptoss"}}
    chats = _install(monkeypatch, handler, show=show, model="gpt-oss:20b")
    with SessionLocal() as db:
        answer, _, _ = await chat(
            db,
            "Why is my server slow?",
            _ollama_config(model="gpt-oss:20b", reasoning_effort="high"),
        )
    assert answer == "Answer without levels."
    assert [payload.get("think") for _, payload in chats] == ["high", None]


async def test_ollama_without_native_routes_falls_back_to_v1(monkeypatch: MonkeyPatch) -> None:
    v1 = (
        "data: "
        + json.dumps({"choices": [{"delta": {"content": "From v1."}}]})
        + "\n\ndata: [DONE]\n\n"
    ).encode()

    def handler(payload: dict[str, Any]) -> httpx.Response:
        if payload["_path"] == "/api/chat":
            return httpx.Response(404, text="404 page not found")
        return httpx.Response(200, stream=httpx.ByteStream(v1))

    chats = _install(monkeypatch, handler, show=THINKING_SHOW)
    with SessionLocal() as db:
        answer, _, _ = await chat(db, "Why is my server slow?", _ollama_config())
        await chat(db, "Why is my server slow?", _ollama_config(reasoning_effort="off"))
    assert answer == "From v1."
    assert [path for path, _ in chats] == [
        "/api/chat",
        "/v1/chat/completions",
        "/v1/chat/completions",
    ]
    assert "reasoning_effort" not in chats[1][1]  # toggle "on" → model default
    assert chats[2][1]["reasoning_effort"] == "none"
    assert model_context.is_v1_only(OLLAMA)


async def test_native_ollama_missing_model_404_is_not_a_v1_fallback(
    monkeypatch: MonkeyPatch,
) -> None:
    chats = _install(
        monkeypatch,
        lambda payload: httpx.Response(404, json={"error": "model 'qwen3.5:4b' not found"}),
        show=THINKING_SHOW,
    )
    with SessionLocal() as db, pytest.raises(httpx.HTTPStatusError):
        await chat(db, "Why is my server slow?", _ollama_config())
    assert [path for path, _ in chats] == ["/api/chat"]
    assert not model_context.is_v1_only(OLLAMA)


async def test_native_context_overflow_grows_then_fails_at_the_model_maximum(
    monkeypatch: MonkeyPatch,
) -> None:
    overflow = {"error": "the prompt is longer than the context length currently available"}
    show = THINKING_SHOW | {
        "model_info": {"general.architecture": "qwen3", "qwen3.context_length": 8192}
    }
    chats = _install(monkeypatch, lambda payload: httpx.Response(400, json=overflow), show=show)
    with SessionLocal() as db, pytest.raises(ProviderContextLimitError) as caught:
        await chat(db, "Why is my server slow?", _ollama_config())
    assert caught.value.loaded_context == 8192
    message = _safe_error(caught.value)
    assert "8,192-token context" in message
    assert len(chats) == 2  # one bounded retry (without tool schemas), then a safe failure
    assert all(payload["options"]["num_ctx"] <= 8192 for _, payload in chats)
    assert "tools" in chats[0][1] and "tools" not in chats[1][1]


async def test_native_context_overflow_retries_once_at_a_larger_step(
    monkeypatch: MonkeyPatch,
) -> None:
    overflow = {"error": "the prompt is longer than the context length currently available"}

    def handler(payload: dict[str, Any]) -> httpx.Response:
        if payload["options"]["num_ctx"] == 8192:
            return httpx.Response(400, json=overflow)
        return _answer("Fits now.")

    chats = _install(monkeypatch, handler, show=THINKING_SHOW)
    with SessionLocal() as db:
        answer, _, _ = await chat(
            db, "Why is my server slow?", _ollama_config(reasoning_effort="off")
        )
    assert answer == "Fits now."
    assert [payload["options"]["num_ctx"] for _, payload in chats] == [8192, 16384]


async def test_context_overflow_after_a_blank_thinking_answer_still_resizes(
    monkeypatch: MonkeyPatch,
) -> None:
    overflow = {"error": "the prompt is longer than the context length currently available"}

    def handler(payload: dict[str, Any]) -> httpx.Response:
        if payload["options"]["num_ctx"] > 8192:
            return _answer("Fits now.")
        if payload.get("think") is True:
            return _answer("\n\n", done_reason="length")
        return httpx.Response(400, json=overflow)

    chats = _install(monkeypatch, handler, show=THINKING_SHOW)
    with SessionLocal() as db:
        answer, _, _ = await chat(db, "Why is my server slow?", _ollama_config())
    assert answer == "Fits now."
    assert [payload["options"]["num_ctx"] for _, payload in chats] == [8192, 8192, 16384]


@pytest.mark.parametrize("field", ["content", "thinking"])
async def test_garbled_output_is_discarded_and_retried_with_safe_settings(
    monkeypatch: MonkeyPatch, field: str
) -> None:
    garbage = [
        {"message": {"role": "assistant", "content": "", field: "!#"}, "done": False}
        for _ in range(200)
    ]

    def handler(payload: dict[str, Any]) -> httpx.Response:
        if payload["options"]["num_ctx"] > 8192:
            return httpx.Response(200, stream=httpx.ByteStream(_ndjson(*garbage)))
        return _answer("A readable answer.")

    chats = _install(monkeypatch, handler, show=THINKING_SHOW, loaded=16384)
    history = [
        {"role": "assistant", "content": "!#" * 100},
        {"role": "user", "content": "Earlier question"},
    ]
    with SessionLocal() as db:
        answer, _, _ = await chat(db, "Why is my server slow?", _ollama_config(), history)
        await chat(db, "Why is my server slow?", _ollama_config())
    assert answer == "A readable answer."
    # The next question starts with the safe settings instead of failing first.
    assert [payload["options"]["num_ctx"] for _, payload in chats] == [16384, 8192, 8192]
    assert [payload["think"] for _, payload in chats] == [True, False, False]
    assert "!#!#" not in json.dumps(chats)
    assert "Earlier question" in json.dumps(chats[0])


async def test_repeated_garbled_output_fails_clearly_and_is_not_kept(
    monkeypatch: MonkeyPatch,
) -> None:
    chats = _install(monkeypatch, lambda payload: _answer("!#" * 100), show=THINKING_SHOW)
    events: list[str] = []
    with SessionLocal() as db, pytest.raises(model_context.GarbledOutputError) as caught:
        async for event in chat_stream(db, "Why is my server slow?", _ollama_config()):
            events.append(event.kind)
    assert len(chats) == 2
    assert events[-1] == "reset" and "delta" not in events
    assert "unreadable text" in _safe_error(caught.value)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("!# " * 60, True),
        ("!" * 60, True),
        ("@" * 60, True),
        ("| --- | --- |\n" * 20, False),
        ("-" * 200, False),
        ('Disk 1: 35 C (healthy); "ok"!! ' * 20, False),
    ],
)
def test_garbled_text_detection(text: str, expected: bool) -> None:
    assert model_context.is_garbled(text) is expected


async def test_openai_compatible_context_rejection_retries_once_at_half_budget(
    monkeypatch: MonkeyPatch,
) -> None:
    budgets: list[int] = []
    stream = (
        "data: " + json.dumps({"choices": [{"delta": {"content": "Smaller fits."}}]}) + "\n\n"
    ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "m", "context_length": 32768}]})
        payload = json.loads(request.content)
        budgets.append(len(json.dumps(payload["messages"])))
        if len(budgets) == 1:
            return httpx.Response(
                400, json={"error": {"message": "This model's maximum context length is 32768"}}
            )
        return httpx.Response(200, stream=httpx.ByteStream(stream))

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: _real_async(httpx.MockTransport(handler), kwargs)
    )
    with SessionLocal() as db:
        answer, _, _ = await chat(
            db,
            "Why is my server slow?",
            {
                "provider": "openai_compatible",
                "endpoint": "http://vllm.test",
                "model": "m",
                "curated_context": {"telemetry": {"x": "y" * 40_000}},
            },
        )
    assert answer == "Smaller fits."
    assert len(budgets) == 2 and budgets[1] <= budgets[0]


@pytest.mark.parametrize(
    "event",
    [
        {"message": {"content": "x" * 65_537}},
        {"message": {"tool_calls": [{"function": {"name": "t", "arguments": {}}}] * 13}},
        {
            "message": {
                "tool_calls": [{"function": {"name": "t", "arguments": {"a": "x" * 16_384}}}]
            }
        },
    ],
    ids=["oversized-content", "too-many-tools", "oversized-arguments"],
)
async def test_native_stream_keeps_response_bounds(event: dict[str, Any]) -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, stream=httpx.ByteStream(_ndjson(event)))
    )
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(ValueError, match="exceeded"):
            async for _ in _ollama_turn(client, OLLAMA, {}, {}):
                pass
