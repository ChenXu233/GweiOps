# tests/test_integration/test_observation.py
"""观察窗:等完再看一次;失败交撤销,读不出来交人工。"""

from __future__ import annotations

import asyncio

from engine.change_unit import Effect, ObservationPlan, observe
from engine.change_unit.model import ChangeUnit, Window


class _Provider:
    binding = "prod"
    tenant = ""

    def __init__(self, ok: bool = True, window_error: Exception | None = None, verify_error: Exception | None = None):
        self.ok = ok
        self.window_error = window_error
        self.verify_error = verify_error
        self.verified = 0

    async def window(self, effect, handle):
        if self.window_error:
            raise self.window_error
        return Window(unbounded=True, source="fake")

    async def verify(self, effect, handle):
        self.verified += 1
        if self.verify_error:
            raise self.verify_error
        return self.ok, {"healthy": self.ok}


def _unit(handle: str = "h-1") -> ChangeUnit:
    return ChangeUnit(
        intent={"summary": "restart"},
        effect=Effect(
            task="restart",
            args={},
            undo_task="restart-back",
            capability="compose.release",
            verify=({"query": "healthy", "expect": "true"},),
        ),
        binding="prod",
        handle=handle,
    )


def _observe(provider, plan: ObservationPlan, unit=None):
    waited: list[float] = []

    async def fake_sleep(seconds):
        waited.append(seconds)

    result = asyncio.run(observe(unit or _unit(), provider, plan, sleep=fake_sleep))
    return result, waited


def test_zero_window_skips_without_waiting():
    provider = _Provider()
    result, waited = _observe(provider, ObservationPlan(seconds=0))
    assert result.status == "skipped"
    assert waited == []
    assert provider.verified == 0


def test_waits_then_verifies_and_passes():
    provider = _Provider(ok=True)
    result, waited = _observe(provider, ObservationPlan(seconds=300))
    assert waited == [300]
    assert result.status == "passed"
    assert result.ok is True
    assert provider.verified == 1


def test_failed_verification_is_reported_for_rollback():
    provider = _Provider(ok=False)
    result, _ = _observe(provider, ObservationPlan(seconds=60))
    assert result.status == "failed"
    assert "不通过" in result.reason


def test_unreadable_window_is_unknown_not_failed():
    provider = _Provider(window_error=RuntimeError("window gone"))
    result, _ = _observe(provider, ObservationPlan(seconds=60))
    assert result.status == "unknown"
    assert result.needs_human is True


def test_verify_error_is_unknown_not_a_pass():
    provider = _Provider(verify_error=RuntimeError("boom"))
    result, _ = _observe(provider, ObservationPlan(seconds=60))
    assert result.status == "unknown"
    assert result.ok is False


def test_unit_without_handle_cannot_be_observed():
    result, waited = _observe(_Provider(), ObservationPlan(seconds=60), unit=_unit(handle=""))
    assert result.status == "unknown"
    assert waited == []


def test_negative_window_is_rejected():
    try:
        ObservationPlan(seconds=-1)
    except ValueError as exc:
        assert "负数" in str(exc)
    else:
        raise AssertionError("负数观察窗应当被拒绝")
