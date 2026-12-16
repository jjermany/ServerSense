"""Bounded, automatic model capability and context-length detection.

ServerSense manages model tuning itself. Rather than trusting a user-entered context
window, it asks the provider what the selected model can actually accept:

* Ollama: ``/api/ps`` reports the context of a loaded model; ``/api/show`` reports a
  Modelfile ``num_ctx``, the trained maximum and capabilities such as ``thinking``.
* OpenAI-compatible: ``/v1/models`` metadata, when the server exposes a context field.
* Codex: provider-managed.

Probes use short timeouts, bounded response bodies and no redirects. Results are cached
briefly per (provider, endpoint, model) in a small bounded cache that never holds
credentials. Callers must not hold a SQLite transaction open across these requests.
"""

import json
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import Any, Literal

import httpx

from serversense.services import http_requests
from serversense.services.http_requests import BoundedDecoder
from serversense.services.urls import ai_base_url

ContextSource = Literal[
    "loaded", "modelfile", "model_max", "default", "provider", "unknown", "dynamic"
]

REASONING_VOCABULARY = ("default", "off", "on", "low", "medium", "high")
REASONING_LEVELS = ("low", "medium", "high")
OLLAMA_TOGGLE_OPTIONS = ("off", "on")
OPENAI_REASONING_OPTIONS = ("default", "low", "medium", "high")

# Ollama commonly loads models with a 4,096-token context unless OLLAMA_CONTEXT_LENGTH
# or a Modelfile num_ctx raises it. Assume that until the server reports otherwise.
OLLAMA_DEFAULT_CONTEXT = 4096
OPENAI_DEFAULT_CONTEXT = 8192
# Native Ollama requests size num_ctx per request from these steps. The cap keeps
# KV-cache memory sane; a model's trained maximum lowers it further.
OLLAMA_CONTEXT_STEPS = (8192, 16384, 32768)
OLLAMA_DYNAMIC_CONTEXT_CAP = 32768
_MIN_CONTEXT = 256
_MAX_CONTEXT = 10_000_000

PROBE_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
_PROBE_BODY_LIMIT = 2 * 1024 * 1024
_CACHE_TTL_SECONDS = 60.0
_CACHE_SIZE = 32
_OPENAI_CONTEXT_KEYS = (
    "context_length",
    "max_context_length",
    "max_model_len",
    "context_window",
    "max_input_tokens",
)


class ModelProbeError(RuntimeError):
    """A safe, application-authored model discovery failure."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class ModelProfile:
    model: str
    context_length: int | None
    context_source: ContextSource
    reasoning_options: tuple[str, ...]
    default_reasoning: str | None
    supports_tools: bool | None
    # None means the provider did not say whether the model emits a reasoning trace.
    thinking: bool | None = None
    model_max: int | None = None
    # Ollama only: False when the endpoint lacks the native /api routes (v1-only).
    native_chat: bool | None = None

    def as_api(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "reasoning_options": list(self.reasoning_options),
            "default_reasoning": self.default_reasoning,
            "context_length": self.context_length,
            "context_source": self.context_source,
            "supports_tools": self.supports_tools,
        }


_cache: "OrderedDict[tuple[str, str, str], tuple[float, ModelProfile]]" = OrderedDict()
_v1_only: "OrderedDict[str, float]" = OrderedDict()
_V1_ONLY_TTL_SECONDS = 600.0


# A local model whose inference has broken numerically repeats the lowest vocabulary
# entries, which are punctuation. Markdown rules and table borders are not included.
_GARBLED = re.compile(r"""(?:[!"#$%&'(),/:;<>?@\[\]^`{}\\]\s*){40}""")
GARBLED_TAIL = 400
SAFE_OLLAMA_CONTEXT = OLLAMA_CONTEXT_STEPS[0]
_unstable: "OrderedDict[tuple[str, str], float]" = OrderedDict()
_UNSTABLE_TTL_SECONDS = 24 * 3600.0


class GarbledOutputError(RuntimeError):
    """The model produced meaningless punctuation; carries only a safe message."""

    def __init__(self) -> None:
        super().__init__(
            "The model returned unreadable text, so ServerSense stopped it. This usually "
            "means the model server had a GPU problem. Restart it, then retry."
        )


def is_garbled(text: str) -> bool:
    return _GARBLED.search(text) is not None


def _unstable_key(endpoint: str, model: str) -> tuple[str, str]:
    return endpoint.rstrip("/").lower(), model.strip()


def mark_unstable(endpoint: str, model: str) -> None:
    """Use conservative settings for a while after an Ollama model returned garbage."""
    key = _unstable_key(endpoint, model)
    _unstable[key] = time.monotonic() + _UNSTABLE_TTL_SECONDS
    _unstable.move_to_end(key)
    while len(_unstable) > _CACHE_SIZE:
        _unstable.popitem(last=False)


def is_unstable(endpoint: str, model: str) -> bool:
    key = _unstable_key(endpoint, model)
    expires = _unstable.get(key)
    if expires is None:
        return False
    if expires < time.monotonic():
        _unstable.pop(key, None)
        return False
    return True


def clear_cache() -> None:
    _cache.clear()
    _v1_only.clear()
    _unstable.clear()


def mark_v1_only(endpoint: str) -> None:
    """Remember briefly that an "Ollama" endpoint implements only /v1 routes."""
    key = endpoint.rstrip("/").lower()
    _v1_only[key] = time.monotonic() + _V1_ONLY_TTL_SECONDS
    _v1_only.move_to_end(key)
    while len(_v1_only) > _CACHE_SIZE:
        _v1_only.popitem(last=False)


def is_v1_only(endpoint: str) -> bool:
    key = endpoint.rstrip("/").lower()
    expires = _v1_only.get(key)
    if expires is None:
        return False
    if expires < time.monotonic():
        _v1_only.pop(key, None)
        return False
    return True


def ollama_dynamic_ceiling(profile: "ModelProfile") -> int:
    """The largest num_ctx ServerSense will request for this Ollama model."""
    ceiling = OLLAMA_DYNAMIC_CONTEXT_CAP
    if profile.model_max is not None:
        ceiling = min(ceiling, profile.model_max)
    return ceiling


def select_num_ctx(needed: int, *, ceiling: int, loaded: int | None = None, floor: int = 0) -> int:
    """Pick the smallest context step that fits, reusing a loaded context to avoid reloads.

    ``floor`` keeps the size monotonic within one job so tool turns do not reload the
    model at a smaller context.
    """
    target = max(needed, floor)
    if loaded is not None and loaded >= target:
        return loaded
    if floor and floor >= target:
        return floor
    for step in OLLAMA_CONTEXT_STEPS:
        if step >= target:
            return min(step, ceiling)
    return ceiling


def next_context_step(current: int, ceiling: int) -> int | None:
    for step in (*OLLAMA_CONTEXT_STEPS, ceiling):
        if current < step <= ceiling:
            return step
    return None


def _cache_get(key: tuple[str, str, str]) -> ModelProfile | None:
    entry = _cache.get(key)
    if entry is None:
        return None
    expires, profile = entry
    if expires < time.monotonic():
        _cache.pop(key, None)
        return None
    _cache.move_to_end(key)
    return profile


def _cache_put(key: tuple[str, str, str], profile: ModelProfile) -> None:
    _cache[key] = (time.monotonic() + _CACHE_TTL_SECONDS, profile)
    _cache.move_to_end(key)
    while len(_cache) > _CACHE_SIZE:
        _cache.popitem(last=False)


def _bounded_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if _MIN_CONTEXT <= number <= _MAX_CONTEXT else None


def normalize_ollama_name(name: str) -> str:
    """Ollama treats an untagged model name as ``:latest``."""
    value = name.strip().lower()
    if value and ":" not in value.rsplit("/", 1)[-1]:
        value += ":latest"
    return value


def parse_num_ctx(parameters: Any) -> int | None:
    if not isinstance(parameters, str):
        return None
    for line in parameters.splitlines()[:200]:
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "num_ctx":
            return _bounded_int(parts[1])
    return None


def model_max_context(model_info: Any) -> int | None:
    if not isinstance(model_info, dict):
        return None
    architecture = model_info.get("general.architecture")
    if isinstance(architecture, str):
        value = _bounded_int(model_info.get(f"{architecture}.context_length"))
        if value is not None:
            return value
    for key, value in list(model_info.items())[:500]:
        if isinstance(key, str) and key.endswith(".context_length"):
            parsed = _bounded_int(value)
            if parsed is not None:
                return parsed
    return None


def ollama_reasoning(
    capabilities: Any, family: Any, name: str
) -> tuple[tuple[str, ...], str | None, bool | None]:
    """Return (options, default, thinking) from Ollama ``/api/show`` metadata."""
    if not isinstance(capabilities, list):
        return (), None, None
    if "thinking" not in {str(item).lower() for item in capabilities[:50]}:
        return (), None, False
    normalized_family = str(family or "").lower().replace("-", "")
    if normalized_family == "gptoss" or name.strip().lower().startswith("gpt-oss"):
        return REASONING_LEVELS, "low", True
    return OLLAMA_TOGGLE_OPTIONS, "on", True


def codex_profile(model: str) -> ModelProfile:
    return ModelProfile(
        model=model,
        context_length=None,
        context_source="provider",
        reasoning_options=REASONING_LEVELS,
        default_reasoning="medium",
        supports_tools=True,
        thinking=True,
    )


def _supports_tools(record: dict[str, Any]) -> bool | None:
    supports = record.get("supports_tools")
    if isinstance(supports, bool):
        return supports
    capabilities = record.get("capabilities")
    if isinstance(capabilities, list):
        return any(
            str(item).lower() in {"tools", "tool_use", "function_calling"}
            for item in capabilities[:50]
        )
    return None


def openai_reasoning(
    record: dict[str, Any] | None,
) -> tuple[tuple[str, ...], str | None, bool | None]:
    """Map OpenAI-compatible model metadata onto ServerSense reasoning choices."""
    if not record:
        return OPENAI_REASONING_OPTIONS, "default", None
    capabilities = record.get("capabilities")
    efforts = capabilities.get("reasoning_effort") if isinstance(capabilities, dict) else None
    if not isinstance(efforts, list) or not efforts:
        return OPENAI_REASONING_OPTIONS, "default", None
    options = ["default"]
    for item in efforts[:20]:
        level = str(item).lower()
        if level in REASONING_LEVELS and level not in options:
            options.append(level)
    if len(options) == 1:
        return OPENAI_REASONING_OPTIONS, "default", True
    return tuple(options), "default", True


def openai_record_context(record: dict[str, Any]) -> int | None:
    for key in _OPENAI_CONTEXT_KEYS:
        value = _bounded_int(record.get(key))
        if value is not None:
            return value
    top_provider = record.get("top_provider")
    if isinstance(top_provider, dict):
        return _bounded_int(top_provider.get("context_length"))
    return None


def _headers(config: dict[str, Any]) -> dict[str, str]:
    headers = {"Accept-Encoding": "gzip, deflate"}
    if config.get("api_key"):
        headers["Authorization"] = f"Bearer {config['api_key']}"
    return headers


async def _get_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any] | None = None,
) -> Any:
    async with client.stream(
        method, url, headers=headers, json=payload, timeout=PROBE_TIMEOUT
    ) as response:
        if response.status_code != 200:
            raise ModelProbeError(
                f"Model discovery returned HTTP {response.status_code}", response.status_code
            )
        decoder = BoundedDecoder(response.headers.get("content-encoding", ""), _PROBE_BODY_LIMIT)
        body = bytearray()
        try:
            async for chunk in response.aiter_raw():
                body.extend(decoder.feed(chunk))
            decoder.finish()
        except httpx.StreamConsumed:
            # An already-buffered response (test transports); still enforce the bound.
            if len(response.content) > _PROBE_BODY_LIMIT:
                raise ValueError("Model discovery response exceeds the size limit") from None
            body = bytearray(response.content)
    return json.loads(bytes(body).decode("utf-8"))


_PROBE_ERRORS = (httpx.HTTPError, ModelProbeError, ValueError, TypeError, KeyError)


async def ollama_loaded_context(
    client: httpx.AsyncClient, endpoint: str, model: str, headers: dict[str, str]
) -> int | None:
    """Return the context of a currently loaded Ollama model, if any."""
    payload = await _get_json(client, "GET", f"{endpoint}/api/ps", headers)
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        return None
    wanted = normalize_ollama_name(model)
    for item in models[:100]:
        if not isinstance(item, dict):
            continue
        names = {normalize_ollama_name(str(item.get(key) or "")) for key in ("name", "model")}
        if wanted in names:
            return _bounded_int(item.get("context_length"))
    return None


async def _probe_ollama(
    client: httpx.AsyncClient,
    endpoint: str,
    model: str,
    headers: dict[str, str],
    strict: bool,
) -> ModelProfile:
    loaded: int | None = None
    reachable = False
    missing_routes = 0
    try:
        loaded = await ollama_loaded_context(client, endpoint, model, headers)
        reachable = True
    except _PROBE_ERRORS as exc:
        loaded = None
        missing_routes += int(getattr(exc, "status_code", None) in {404, 405})
    show: dict[str, Any] = {}
    try:
        response = await _get_json(
            client, "POST", f"{endpoint}/api/show", headers, {"model": model}
        )
        if isinstance(response, dict):
            show = response
            reachable = True
    except _PROBE_ERRORS as exc:
        show = {}
        status = getattr(exc, "status_code", None)
        # /api/show answers 404 for an unknown model as well; only both routes
        # missing indicates a v1-only server.
        missing_routes += int(status in {404, 405})
    native_chat: bool | None = False if missing_routes == 2 else (True if reachable else None)
    if native_chat is False:
        mark_v1_only(endpoint)
    if strict and not reachable and native_chat is not False:
        raise ModelProbeError("Ollama did not return model details")
    details = show.get("details") if isinstance(show.get("details"), dict) else {}
    options, default, thinking = ollama_reasoning(
        show.get("capabilities"), details.get("family") if details else None, model
    )
    capabilities = show.get("capabilities")
    supports_tools = (
        "tools" in {str(item).lower() for item in capabilities[:50]}
        if isinstance(capabilities, list)
        else None
    )
    model_max = model_max_context(show.get("model_info"))
    num_ctx = parse_num_ctx(show.get("parameters"))
    context: int
    source: ContextSource
    if loaded is not None:
        context, source = loaded, "loaded"
    elif num_ctx is not None:
        context, source = num_ctx, "modelfile"
    else:
        context, source = OLLAMA_DEFAULT_CONTEXT, "default"
    if model_max is not None and context > model_max and source != "loaded":
        context, source = model_max, "model_max"
    return ModelProfile(
        model=model,
        context_length=context,
        context_source=source,
        reasoning_options=options,
        default_reasoning=default,
        supports_tools=supports_tools,
        thinking=thinking,
        model_max=model_max,
        native_chat=native_chat,
    )


async def _probe_openai(
    client: httpx.AsyncClient,
    endpoint: str,
    model: str,
    headers: dict[str, str],
    strict: bool,
) -> ModelProfile:
    record: dict[str, Any] | None = None
    try:
        payload = await _get_json(client, "GET", f"{endpoint}/v1/models", headers)
        records = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(records, list) and isinstance(payload, dict):
            records = payload.get("models")
        if isinstance(records, list):
            record = next(
                (
                    item
                    for item in records[:500]
                    if isinstance(item, dict) and str(item.get("id", "")) == model
                ),
                None,
            )
            if record is None:
                record = next(
                    (
                        item
                        for item in records[:500]
                        if isinstance(item, dict)
                        and model in {str(alias) for alias in item.get("aliases") or []}
                    ),
                    None,
                )
    except _PROBE_ERRORS as exc:
        if strict:
            raise ModelProbeError("The model endpoint did not return its model list") from exc
    context = openai_record_context(record) if record else None
    options, default, thinking = openai_reasoning(record)
    return ModelProfile(
        model=model,
        context_length=context or OPENAI_DEFAULT_CONTEXT,
        context_source="provider" if context else "default",
        reasoning_options=options,
        default_reasoning=default,
        supports_tools=_supports_tools(record) if record else None,
        thinking=thinking,
    )


def _endpoint(config: dict[str, Any]) -> str:
    endpoint = ai_base_url(str(config.get("endpoint", "")))
    if not endpoint.startswith(("http://", "https://")):
        raise ValueError("AI endpoint must use HTTP or HTTPS")
    return endpoint


async def model_profile(
    config: dict[str, Any],
    *,
    client: httpx.AsyncClient | None = None,
    strict: bool = False,
    use_cache: bool = True,
) -> ModelProfile:
    """Detect a model's context and reasoning capabilities.

    Non-strict detection never raises for provider failures: it returns conservative
    defaults so interactive work can continue within a safe budget. Strict detection
    (Settings model details) raises ``ModelProbeError`` when the provider is unreachable.
    """
    provider = str(config.get("provider", "disabled"))
    model = str(config.get("model", "")).strip()
    if provider == "codex":
        return codex_profile(model)
    if provider not in {"ollama", "openai_compatible"} or not model:
        return ModelProfile(model, None, "unknown", (), None, None)
    endpoint = _endpoint(config)
    key = (provider, endpoint.lower(), model)
    if use_cache:
        cached = _cache_get(key)
        if cached is not None:
            return cached
    headers = _headers(config)
    owns_client = client is None
    active = client or httpx.AsyncClient(timeout=PROBE_TIMEOUT, follow_redirects=False)
    try:
        if provider == "ollama":
            profile = await _probe_ollama(active, endpoint, model, headers, strict)
            cacheable = profile.thinking is not None or profile.context_source == "loaded"
        else:
            profile = await _probe_openai(active, endpoint, model, headers, strict)
            cacheable = profile.supports_tools is not None or profile.context_source == "provider"
    finally:
        if owns_client:
            await active.aclose()
    if cacheable:
        _cache_put(key, profile)
    return profile


async def refresh_loaded_context(
    config: dict[str, Any], client: httpx.AsyncClient | None = None
) -> int | None:
    """Re-read the loaded Ollama context after a provider context-length rejection."""
    if config.get("provider") != "ollama":
        return None
    endpoint = _endpoint(config)
    model = str(config.get("model", "")).strip()
    owns_client = client is None
    active = client or httpx.AsyncClient(timeout=PROBE_TIMEOUT, follow_redirects=False)
    try:
        loaded = await ollama_loaded_context(active, endpoint, model, _headers(config))
    except _PROBE_ERRORS:
        loaded = None
    finally:
        if owns_client:
            await active.aclose()
    if loaded is not None:
        key = ("ollama", endpoint.lower(), model)
        cached = _cache_get(key)
        if cached is not None:
            _cache_put(key, replace(cached, context_length=loaded, context_source="loaded"))
    return loaded


def note_loaded_context(config: dict[str, Any], context: int) -> None:
    """Record the num_ctx a successful native request loaded, to reuse it next time."""
    if config.get("provider") != "ollama":
        return
    try:
        endpoint = _endpoint(config)
    except ValueError:
        return
    key = ("ollama", endpoint.lower(), str(config.get("model", "")).strip())
    cached = _cache_get(key)
    if cached is not None:
        _cache_put(key, replace(cached, context_length=context, context_source="loaded"))


def ollama_api_profile(profile: ModelProfile, endpoint: str) -> ModelProfile:
    """Settings view: native Ollama sizes context per request up to the dynamic ceiling."""
    if profile.native_chat is False or is_v1_only(endpoint):
        return profile
    return replace(
        profile, context_length=ollama_dynamic_ceiling(profile), context_source="dynamic"
    )


def native_think(stored: Any, profile: ModelProfile) -> tuple[bool | str | None, str | None]:
    """Map the unified setting to Ollama's native ``think`` value and an active level.

    Returns (think, active_level); ``think`` None omits the field.
    """
    value = str(stored or "default")
    if profile.thinking is False:
        return None, None
    if profile.thinking is None:
        if value == "off":
            return False, None
        if value == "on":
            return True, "on"
        if value in REASONING_LEVELS:
            return value, value
        return None, "default"
    selected = resolve_reasoning(value, profile)
    if selected == "off":
        return False, None
    if selected == "on" or selected is None:
        return True, "on"
    return selected, selected


def resolve_reasoning(stored: Any, profile: ModelProfile) -> str | None:
    """Map a stored reasoning value onto the model's options, else the model default."""
    value = str(stored or "default")
    if value in profile.reasoning_options:
        return value
    return profile.default_reasoning


@dataclass(frozen=True)
class RequestReasoning:
    # None omits the request field and lets the model use its default behavior.
    field: str | None
    # Effective reasoning label when a separate reasoning trace may consume output tokens.
    active_level: str | None


def request_reasoning(provider: str, stored: Any, profile: ModelProfile) -> RequestReasoning:
    """Translate the unified reasoning setting into an interactive request field."""
    value = str(stored or "default")
    if provider == "codex":
        # Codex receives its effort through codex_reasoning_effort, not the payload.
        return RequestReasoning(None, None)
    if provider == "ollama":
        if profile.thinking is False:
            return RequestReasoning(None, None)
        if profile.thinking is None:
            # Capabilities unknown: honor an explicit choice, otherwise use the default.
            if value == "off":
                return RequestReasoning("none", None)
            if value in REASONING_LEVELS:
                return RequestReasoning(value, value)
            return RequestReasoning(None, "default")
        selected = resolve_reasoning(value, profile)
        if selected == "off":
            return RequestReasoning("none", None)
        if selected == "on" or selected is None:
            return RequestReasoning(None, "on")
        return RequestReasoning(selected, selected)
    selected = resolve_reasoning(value, profile)
    if selected in REASONING_LEVELS:
        return RequestReasoning(selected, selected)
    return RequestReasoning(None, None)


def ollama_native_complete(
    endpoint: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    headers: dict[str, str],
    max_tokens: int,
    temperature: float,
    timeout: httpx.Timeout,
) -> tuple[bool, Any]:
    """One bounded, tool-free native Ollama completion for background explanations.

    Returns (handled, content). ``handled`` is False when the endpoint lacks the native
    /api routes, so the caller can use /v1/chat/completions instead. Reasoning stays off.
    Blocking: call only off the event loop.
    """
    endpoint = endpoint.rstrip("/")
    if is_v1_only(endpoint):
        return False, None
    cached = _cache_get(("ollama", endpoint.lower(), model))
    ceiling = ollama_dynamic_ceiling(cached) if cached else OLLAMA_DYNAMIC_CONTEXT_CAP
    loaded = cached.context_length if cached and cached.context_source == "loaded" else None
    if is_unstable(endpoint, model):
        ceiling = min(ceiling, SAFE_OLLAMA_CONTEXT)
        loaded = loaded if loaded is not None and loaded <= ceiling else None
    chars = len(json.dumps(messages, ensure_ascii=False))
    needed = -(-chars // 3) + max_tokens + 64
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {
            "num_ctx": select_num_ctx(needed, ceiling=ceiling, loaded=loaded),
            "num_predict": max_tokens,
            "temperature": temperature,
        },
    }
    if cached is None or cached.thinking is not False:
        payload["think"] = False
    try:
        response = http_requests.post(
            f"{endpoint}/api/chat", headers=headers, json=payload, timeout=timeout
        )
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 405 or (status == 404 and (cached is None or cached.native_chat is not True)):
            mark_v1_only(endpoint)
            return False, None
        raise
    body = response.json()
    message = body.get("message") if isinstance(body, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str) and is_garbled(content):
        mark_unstable(endpoint, model)
        raise ValueError("The model returned unreadable text")
    return True, content
