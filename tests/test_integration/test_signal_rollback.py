# tests/test_integration/test_signal_rollback.py
"""信号反查候选与回滚自身的窗口、验证、账本。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from engine.change_unit import (
    ChangeUnit,
    Effect,
    JsonlLedger,
    Policy,
    Window,
    apply,
    rollback,
    rollback_candidate_for_signal,
)

NOW = datetime.now(timezone.utc)


def _unit(unit_id="original", created_at=NOW):
    return ChangeUnit(
        id=unit_id,
        created_at=created_at.isoformat(),
        intent={"summary": "调整服务", "subject": "api"},
        effect=Effect(
            task="scale",
            args={"service": "api", "replicas": 2},
            undo_task="undo_scale",
            capability="compose.scale",
        ),
        tenant="acme",
        binding="local",
        handle="handle-1",
        window=Window(seconds=300),
        verdict="kept",
    )


def _signal(**changes):
    value = {
        "source": "alertmanager",
        "tenant": "acme",
        "subject": "api",
        "title": "api 错误率过高",
        "occurrence": (NOW + timedelta(seconds=60)).isoformat(),
        "ref": "alert-1",
        "labels": {"binding": "local"},
    }
    value.update(changes)
    return value


class Provider:
    binding = "local"
    tenant = ""

    def __init__(self):
        self.active = True
        self.window_reads = 0
        self.verify_calls = 0
        self.undo_calls = 0

    async def window(self, effect, handle):
        self.window_reads += 1
        return Window(seconds=300)

    async def execute(self, task, args):
        self.active = True
        return {"handle": "handle-1"}

    async def undo(self, task, args, handle):
        self.undo_calls += 1
        self.active = False
        return {}

    async def verify(self, effect, handle):
        self.verify_calls += 1
        return self.active, {"active": self.active}


def test_signal_finds_one_unit_and_rollback_rereads_verifies_and_records(tmp_path):
    async def run():
        ledger = JsonlLedger(tmp_path / "ledger.jsonl")
        provider = Provider()
        original = _unit()
        kept = await apply(original, provider, ledger, policy=Policy(autonomous_capabilities=("compose.scale",)))
        assert kept.verdict == "kept"

        candidate = rollback_candidate_for_signal(await ledger.latest(), _signal())
        assert candidate is not None
        assert candidate.id != original.id
        assert candidate.created_at == original.created_at
        assert candidate.intent["rollback_of"] == original.id
        assert candidate.idempotency_key.startswith("signal.rollback:")

        result = await rollback(candidate, provider, ledger, reason="告警关联回滚")
        assert result.verdict == "rolled_back"
        assert provider.undo_calls == 1
        # apply 的两次窗口读取之外,撤销前必须再读一次;撤销后还要验证原效果已消失。
        assert provider.window_reads == 3
        assert provider.verify_calls == 2
        history = await ledger.read()
        assert [row["verdict"] for row in history] == ["kept", "rolled_back"]
        assert history[-1]["id"] == candidate.id
        assert history[-1]["reason"] == "告警关联回滚"

        repeated = rollback_candidate_for_signal(await ledger.latest(), _signal())
        assert repeated is not None and repeated.idempotency_key == candidate.idempotency_key
        replayed = await rollback(repeated, provider, ledger)
        assert replayed.reason.startswith("重放:")
        assert provider.undo_calls == 1
        assert len(await ledger.read()) == 2

    asyncio.run(run())


def test_missing_mismatched_stale_or_ambiguous_evidence_never_rolls_back():
    rows = [_unit().to_dict()]
    assert rollback_candidate_for_signal(rows, _signal(labels={"binding": "other"})) is None
    assert rollback_candidate_for_signal(rows, _signal(tenant="beta")) is None
    assert rollback_candidate_for_signal(rows, _signal(subject="web")) is None
    assert rollback_candidate_for_signal(rows, _signal(occurrence="not-a-time")) is None
    assert rollback_candidate_for_signal(
        rows, _signal(occurrence=(NOW + timedelta(seconds=301)).isoformat())
    ) is None
    assert rollback_candidate_for_signal(rows + [_unit("second").to_dict()], _signal()) is None
    assert rollback_candidate_for_signal(rows, _signal(labels={})) is None


def test_rollback_window_failure_is_unknown_without_undo(tmp_path):
    class BrokenWindow(Provider):
        async def window(self, effect, handle):
            raise RuntimeError("cannot read")

    async def run():
        ledger = JsonlLedger(tmp_path / "ledger.jsonl")
        provider = BrokenWindow()
        result = await rollback(_unit("candidate"), provider, ledger)
        assert result.verdict == "unknown"
        assert provider.undo_calls == 0
        assert (await ledger.read())[0]["verdict"] == "unknown"

    asyncio.run(run())


def test_rollback_verify_failure_does_not_claim_rolled_back(tmp_path):
    class BrokenVerify(Provider):
        async def verify(self, effect, handle):
            raise RuntimeError("cannot verify")

    async def run():
        ledger = JsonlLedger(tmp_path / "ledger.jsonl")
        provider = BrokenVerify()
        result = await rollback(_unit("candidate"), provider, ledger)
        assert result.verdict == "unknown"
        assert provider.undo_calls == 1
        assert (await ledger.read())[0]["verdict"] == "unknown"

    asyncio.run(run())
