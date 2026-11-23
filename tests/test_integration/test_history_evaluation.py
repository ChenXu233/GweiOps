# tests/test_integration/test_history_evaluation.py
"""history 开/关对照的执行顺序、比率与样本门槛。"""

from __future__ import annotations

import asyncio

import pytest

from engine.change_unit import HistoryOutcome, compare_history


def test_same_signals_run_off_then_on_and_produce_both_rates():
    calls = []

    async def run_once(signal, history):
        calls.append((signal, history))
        if history:
            return HistoryOutcome(accepted=signal == "a", rolled_back=False)
        return HistoryOutcome(accepted=True, rolled_back=signal != "c")

    comparison = asyncio.run(compare_history(["a", "b", "c"], run_once))
    assert calls == [("a", False), ("a", True), ("b", False), ("b", True), ("c", False), ("c", True)]
    assert comparison.history_off.accepted_rate == 1.0
    assert comparison.history_off.rollback_rate == pytest.approx(2 / 3)
    assert comparison.history_on.accepted_rate == pytest.approx(1 / 3)
    assert comparison.history_on.rollback_rate == 0.0
    assert comparison.sufficient
    assert "样本 3 条" in comparison.conclusion


def test_insufficient_samples_are_explicit_and_have_no_conclusion():
    async def run_once(_signal, _history):
        return HistoryOutcome(accepted=True, rolled_back=False)

    comparison = asyncio.run(compare_history(["a", "b"], run_once))
    assert comparison.sufficient is False
    assert comparison.conclusion == ""
    assert "只有 2 条" in comparison.reason
    assert comparison.history_off.samples == comparison.history_on.samples == 2


def test_invalid_sample_threshold_is_rejected():
    async def run_once(_signal, _history):
        return HistoryOutcome(accepted=True, rolled_back=False)

    with pytest.raises(ValueError):
        asyncio.run(compare_history([], run_once, min_samples=0))
