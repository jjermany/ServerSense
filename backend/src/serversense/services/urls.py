from urllib.parse import urlsplit, urlunsplit


def validate_http_url(value: str) -> str:
    """Validate administrator-configured LAN or internet HTTP endpoints."""
    value = value.strip()
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("HTTP URL must not contain control characters")
    try:
        parsed = urlsplit(value)
        port = parsed.port
        valid = (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.fragment
            and (port is None or 1 <= port <= 65535)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(
            "URL must be HTTP(S), with a valid host/port and no embedded credentials or fragment"
        )
    return value


_OPENAI_ROUTE_SUFFIXES = ("/v1/chat/completions", "/v1/models")


def ai_base_url(value: str) -> str:
    """Return the AI origin ServerSense appends ``/v1/...`` routes onto.

    OpenAI-compatible providers, including Grok, document a base URL that already
    ends in ``/v1``. Strip that suffix, and a pasted models or chat-completions
    path, so discovery and inference do not request ``/v1/v1/...``.
    """
    parsed = urlsplit(validate_http_url(value))
    path = parsed.path.rstrip("/")
    lowered = path.lower()
    for suffix in _OPENAI_ROUTE_SUFFIXES:
        if lowered.endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            lowered = path.lower()
            break
    if lowered == "/v1" or lowered.endswith("/v1"):
        path = path[: -len("/v1")].rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))


def same_ai_connection(provider_a: str, endpoint_a: str, provider_b: str, endpoint_b: str) -> bool:
    """Return whether two saved AI connections address the same provider host."""
    if provider_a != provider_b:
        return False
    if provider_a in {"disabled", "codex"}:
        return True
    try:
        left = ai_base_url(endpoint_a) if endpoint_a.strip() else ""
        right = ai_base_url(endpoint_b) if endpoint_b.strip() else ""
    except ValueError:
        return endpoint_a.strip().rstrip("/") == endpoint_b.strip().rstrip("/")
    return left == right
