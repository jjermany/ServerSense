from typing import Any

import pytest

from serversense.db import SessionLocal
from serversense.services import sense_router
from serversense.services.ai import _required_tool

QUESTION = (
    "How many upgrades have we had in the past 7 days and how much net storage was "
    "caused as a result?"
)


def _group(provider: str, count: int, net: int, unknown: int = 0, unmatched: int = 0) -> Any:
    return {
        "provider": provider,
        "confirmed_quality_upgrades": count,
        "known_upgrade_net_bytes": net,
        "upgrade_unknown_size_count": unknown,
        "upgrade_deletions_without_matching_import": unmatched,
    }


def _ask(
    monkeypatch: pytest.MonkeyPatch, instances: dict[str, Any], truncated: bool = False
) -> tuple[sense_router.RoutedRequest, list[Any]]:
    calls: list[Any] = []

    def tool(_db: Any, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        calls.append((name, arguments))
        return {"instances": instances, "upgrade_evidence_truncated": truncated}

    monkeypatch.setattr(sense_router, "execute_tool", tool)
    with SessionLocal() as db:
        return sense_router.route_request(db, QUESTION), calls


def test_upgrade_total_question_is_answered_without_a_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    routed, calls = _ask(
        monkeypatch,
        {
            "Movies": _group("radarr", 3, 5_000_000_000),
            "TV": _group("sonarr", 4, -1_000_000_000, unknown=1, unmatched=2),
        },
    )
    assert routed.direct
    assert calls == [("get_media_activity_summary", {"days": 7})]
    assert "**7 confirmed upgrades**, net file size change **+4.0 GB**" in routed.answer
    assert "(1 with unknown size not included) in the past 7 days" in routed.answer
    assert "- TV: **4 confirmed upgrades**, net file size change **-1.0 GB**" in routed.answer
    assert "2 more upgrade deletions" in routed.answer
    assert "actual array usage can differ" in routed.answer


def test_overlapping_instances_are_never_summed(monkeypatch: pytest.MonkeyPatch) -> None:
    routed, _ = _ask(
        monkeypatch,
        {"HD": _group("radarr", 1, 1_000), "UHD": _group("radarr", 2, 2_000)},
    )
    assert "3 confirmed" not in routed.answer
    assert "listed separately" in routed.answer


def test_missing_sizes_and_truncated_history_are_labeled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    routed, _ = _ask(monkeypatch, {"TV": _group("sonarr", 2, 0, unknown=2)}, truncated=True)
    assert "at least **2 confirmed upgrades**, with no file sizes reported" in routed.answer
    none, _ = _ask(monkeypatch, {"TV": _group("sonarr", 0, 0)})
    assert "found no confirmed media upgrades in the past 7 days" in none.answer
    empty, _ = _ask(monkeypatch, {})
    assert "no Sonarr or Radarr activity recorded" in empty.answer


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("how many quality upgrades today?", (1, True)),
        ("number of upgrades in the last 2 weeks", (14, False)),
        ("how many upgrades in the past 24 hours", (1, False)),
    ],
)
def test_upgrade_periods(question: str, expected: tuple[int, bool]) -> None:
    assert sense_router._upgrade_days(question) == expected


@pytest.mark.parametrize(
    "question",
    [
        "Why did we have so many upgrades in the past 7 days and how much space?",
        "Which upgrades happened in the past 7 days and how many?",
        "How many movie upgrades in the past 7 days?",
        "How many upgrades have we had?",
        "How many Docker container upgrades in the past 7 days?",
        "How many upgrades in the past 7 days versus the last month?",
        "How many upgrades in the last 5 hours?",
    ],
)
def test_other_upgrade_questions_still_reach_sense_ai(question: str) -> None:
    with SessionLocal() as db:
        assert sense_router._upgrade_totals(db, question) is None


def test_upgrade_questions_gather_upgrade_evidence_without_a_media_word() -> None:
    assert _required_tool(QUESTION, []) == "get_quality_upgrades"
    assert _required_tool("How many Docker upgrades were there?", []) is None


def test_real_media_summary_supplies_every_field() -> None:
    with SessionLocal() as db:
        assert sense_router.route_request(db, QUESTION).direct
