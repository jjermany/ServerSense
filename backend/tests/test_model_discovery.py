from typing import Any

import httpx
import pytest

from serversense.api import settings as settings_api
from serversense.services.http_requests import ProviderHTTPError


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"id": "qwen3.5:4b"}, None),
        ({"id": "plain", "capabilities": ["completion"]}, False),
        ({"id": "tooly", "capabilities": ["completion", "tools"]}, True),
        ({"id": "explicit", "supports_tools": True}, True),
        (
            {
                "id": "grok-4.7",
                "capabilities": {
                    "reasoning_effort": ["low", "medium", "high", "xhigh"],
                    "default_reasoning_effort": "high",
                },
            },
            None,
        ),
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


def test_discovery_accepts_a_grok_base_url_that_already_includes_v1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> httpx.Response:
        requested.append(url)
        assert kwargs["headers"]["Authorization"] == "Bearer xai-test-key"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "grok-4.7",
                        "owned_by": "xai",
                        "context_length": 256000,
                        "capabilities": {
                            "reasoning_effort": ["low", "medium", "high"],
                            "default_reasoning_effort": "high",
                        },
                    },
                    {
                        "id": "grok-imagine-video",
                        "output_modalities": ["video"],
                    },
                ]
            },
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(settings_api.http_requests, "get", fake_get)
    result = settings_api._discover_models(
        {
            "provider": "openai_compatible",
            "endpoint": "https://api.x.ai/v1",
            "api_key": "xai-test-key",
            "model": "grok-4.7",
        }
    )
    assert requested == ["https://api.x.ai/v1/models"]
    assert [row["id"] for row in result["models"]] == ["grok-4.7"]
    assert result["selected_exists"] is True


def test_discovery_explains_rejected_api_keys_and_missing_model_lists() -> None:
    unauthorized = ProviderHTTPError(
        "unauthorized",
        request=httpx.Request("GET", "https://api.x.ai/v1/models"),
        response=httpx.Response(401, request=httpx.Request("GET", "https://api.x.ai/v1/models")),
        detail="No credentials presented.",
    )
    missing = ProviderHTTPError(
        "missing",
        request=httpx.Request("GET", "https://api.x.ai/v1/v1/models"),
        response=httpx.Response(404, request=httpx.Request("GET", "https://api.x.ai/v1/v1/models")),
        detail="The requested resource was not found.",
    )
    assert "API key" in settings_api._discovery_error(unauthorized)
    assert "No credentials presented." not in settings_api._discovery_error(unauthorized)
    assert "model list" in settings_api._discovery_error(missing)
    assert "The requested resource was not found." in settings_api._discovery_error(missing)
