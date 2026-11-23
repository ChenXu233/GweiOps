# tests/test_integration/test_history_recommendation.py
"""履历推荐换下游、换形态或阻断,不直接执行。"""

from __future__ import annotations

from engine.change_unit import (
    BLOCK,
    SWITCH_BINDING,
    SWITCH_FORM,
    ChangeUnit,
    Effect,
    VERDICT_KEPT,
    VERDICT_ROLLED_BACK,
    recommend_from_history,
)


def _rows(verdict, *, binding="prod", capability="compose.scale", tenant="acme", count=3):
    return [
        {
            "verdict": verdict,
            "binding": binding,
            "tenant": tenant,
            "effect": {"capability": capability},
            "reason": "test",
        }
        for _ in range(count)
    ]


def _unit():
    return ChangeUnit(
        intent={"summary": "scale"},
        effect=Effect(task="scale", args={}, undo_task="undo", capability="compose.scale"),
        tenant="acme",
        binding="prod",
    )


def test_bad_history_recommends_a_proven_alternate_binding():
    rows = _rows(VERDICT_ROLLED_BACK) + _rows(VERDICT_KEPT, binding="canary")
    recommendation = recommend_from_history(rows, _unit(), form_capabilities=("diagnostic.read",))
    assert recommendation.action == SWITCH_BINDING
    assert recommendation.binding == "canary"
    assert recommendation.capability == "compose.scale"


def test_bad_history_recommends_an_allowed_proven_form_without_leaving_binding():
    rows = _rows(VERDICT_ROLLED_BACK) + _rows(VERDICT_KEPT, capability="diagnostic.read")
    recommendation = recommend_from_history(
        rows, _unit(), form_capabilities=("diagnostic.read",)
    )
    assert recommendation.action == SWITCH_FORM
    assert recommendation.binding == "prod"
    assert recommendation.capability == "diagnostic.read"


def test_bad_history_without_proven_alternative_blocks():
    recommendation = recommend_from_history(_rows(VERDICT_ROLLED_BACK), _unit())
    assert recommendation.action == BLOCK
    assert recommendation.record.attempts == 3


def test_good_or_insufficient_history_does_not_recommend_a_change():
    assert recommend_from_history(_rows(VERDICT_KEPT), _unit()) is None
    assert recommend_from_history(_rows(VERDICT_ROLLED_BACK, count=2), _unit()) is None
