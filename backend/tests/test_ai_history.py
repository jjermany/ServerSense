import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from serversense.api.ai import _active_requests, _history, cancel_request
from serversense.db import SessionLocal
from serversense.models import AIConversation, AIMessage, User


def test_ai_history_is_recent_and_bounded() -> None:
    with SessionLocal() as db:
        conversation = AIConversation(title="Bounded history")
        db.add(conversation)
        db.flush()
        for index in range(8):
            db.add(
                AIMessage(
                    conversation_id=conversation.id,
                    timestamp=datetime.now(UTC) + timedelta(seconds=index),
                    role="user" if index % 2 == 0 else "assistant",
                    content=f"message-{index}",
                )
            )
        db.flush()

        history = _history(db, conversation)
        assert [item["content"] for item in history] == [
            "message-2",
            "message-3",
            "message-4",
            "message-5",
            "message-6",
            "message-7",
        ]

        conversation.updated_at = datetime.now(UTC) - timedelta(minutes=31)
        assert _history(db, conversation) == []
        db.rollback()


def test_ai_history_keeps_a_truncated_newest_turn() -> None:
    with SessionLocal() as db:
        conversation = AIConversation(title="Long answer")
        db.add(conversation)
        db.flush()
        db.add(
            AIMessage(
                conversation_id=conversation.id,
                timestamp=datetime.now(UTC),
                role="user",
                content=" earlier question",
            )
        )
        db.add(
            AIMessage(
                conversation_id=conversation.id,
                timestamp=datetime.now(UTC) + timedelta(seconds=1),
                role="assistant",
                content="x" * 12_000,
            )
        )
        db.flush()
        history = _history(db, conversation)
        assert history[-1]["role"] == "assistant"
        assert history[-1]["content"] == "x" * 10_000
        db.rollback()


async def test_ai_cancellation_is_scoped_to_the_authenticated_user() -> None:
    async def pending() -> None:
        await asyncio.Event().wait()

    owner = User(
        id=98401,
        username="cancellation-owner",
        password_hash="not-used",
        is_admin=True,
    )
    other = User(
        id=98402,
        username="different-user",
        password_hash="not-used",
        is_admin=True,
    )
    task = asyncio.create_task(pending())
    _active_requests["owned-request"] = (owner.id, task)
    try:
        assert await cancel_request("owned-request", other) == {"cancelled": False}
        assert not task.cancelled()
        assert await cancel_request("owned-request", owner) == {"cancelled": True}
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        _active_requests.pop("owned-request", None)


def test_job_history_scales_with_the_model_context() -> None:
    from serversense.services.ai import scaled_cap
    from serversense.services.sense_jobs import (
        HISTORY_CHARACTER_LIMIT,
        HISTORY_MESSAGE_LIMIT,
        bounded_history,
    )

    stored = [
        {"role": "user" if index % 2 == 0 else "assistant", "content": f"{index:02d}" + "h" * 1998}
        for index in range(24)
    ]

    def fit(window: int) -> list[dict[str, str]]:
        return bounded_history(
            stored,
            scaled_cap(HISTORY_CHARACTER_LIMIT, window),
            scaled_cap(HISTORY_MESSAGE_LIMIT, window),
        )

    # An undetected or small context keeps the fixed six-message, 10,000-character limit.
    assert [item["content"][:2] for item in fit(0)] == ["19", "20", "21", "22", "23"]
    assert fit(32_768) == fit(0)
    # A 131K context keeps 16 of these messages (32,768 characters, up to 19 messages).
    large = fit(131_072)
    assert [item["content"][:2] for item in large] == [f"{index:02d}" for index in range(8, 24)]
    assert len(fit(262_144)) == 20
    # A single oversized newest message is kept, truncated.
    assert bounded_history([{"role": "assistant", "content": "x" * 50}], 20, 6) == [
        {"role": "assistant", "content": "x" * 20}
    ]


async def test_planning_context_is_known_for_codex_and_never_probes_ollama() -> None:
    from serversense.services.ai import planning_context_window
    from serversense.services.sense_jobs import _job_context_window

    codex_config = {"provider": "codex", "model": "m", "context_window": 131_072}
    assert await planning_context_window(codex_config) == 131_072
    assert await planning_context_window({"provider": "ollama", "model": "m"}) == 0
    # A fallback with a smaller context bounds what is gathered for both models.
    mixed = codex_config | {"fallback_provider": "ollama", "fallback_model": "small"}
    assert await _job_context_window(mixed) == 0
