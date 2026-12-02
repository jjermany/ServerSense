from typing import Any

import httpx
import pytest

from serversense.api import settings as settings_api


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"id": "qwen3.5:4b"}, None),
        ({"id": "plain", "capabilities": ["completion"]}, False),
        ({"id": "tooly", "capabilities": ["completion", "tools"]}, True),
        ({"id": "explicit", "supports_tools": True}, True),
    ],
)
def test_discovery_reports_unknown_tool_support_when_capabilities_are_absent(
    monkeypatch: pytest.MonkeyPatch, record: dict[str, Any], expected: bool | None
) -> None:
    def fake_get(url: str, **_: Any) -> httpx.Response:
        return httpx.Response(200, json={"data": [record]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(settings_api.http_requests, "get", fake_get)
    result = settings_api._discover_models(
        {"provider": "ollama", "endpoint": "http://ollama.test:11434", "model": record["id"]}
    )
    assert result["models"][0]["supports_tools"] is expected
