# tests/test_integration/test_canary.py
"""金丝雀逐阶段账本、失败回退与重放。"""

from __future__ import annotations

import asyncio

from engine.change_unit import (
    CanaryStage,
    Effect,
    JsonlLedger,
    Policy,
    VERDICT_KEPT,
    VERDICT_ROLLED_BACK,
    Window,
    run_canary,
)


class _Provider:
    binding = "prod"
    tenant = ""

    def __init__(self, fail_stage=None):
        self.fail_stage = fail_stage
        self.executed = 0
        self.undone = 0

    async def execute(self, task, args):
        self.executed += 1
        return {"handle": f"h-{args['stage']}"}

    async def undo(self, task, args, handle):
        self.undone += 1
        return {}

    async def window(self, effect, handle):
        return Window(unbounded=True, source="fake")

    async def verify(self, effect, handle):
        stage = effect.args["stage"]
        return stage != self.fail_stage, {"stage": stage}

    async def verify_undo(self, effect, handle):
        return True, {"stage": effect.args["stage"], "undone": True}


def _stages():
    return [
        CanaryStage(
            effect=Effect(
                task="deploy",
                args={"stage": index},
                undo_task="undeploy",
                capability="compose.release",
                verify=({"query": "healthy", "expect": "true"},),
            ),
            binding="prod",
            tenant="acme",
        )
        for index in range(2)
    ]


def _run(ledger, provider):
    return asyncio.run(
        run_canary(
            canary_id="release-42",
            idempotency_prefix="wf-release",
            incident_id="incident-1",
            intent={"summary": "canary release"},
            stages=_stages(),
            target=provider,
            ledger=ledger,
            policy=Policy(autonomous_capabilities=("*",)),
        )
    )


def test_successful_canary_records_each_stage_and_replays_without_effects(tmp_path, monkeypatch):
    ledger = JsonlLedger(tmp_path / "canary.jsonl")
    provider = _Provider()
    result = _run(ledger, provider)
    assert result.completed
    assert [unit.verdict for unit in result.units] == [VERDICT_KEPT, VERDICT_KEPT]
    assert provider.executed == 2
    assert provider.undone == 0

    replayed = _run(ledger, provider)
    assert replayed.completed
    assert provider.executed == 2

    from engine.api.routes import changes as routes

    monkeypatch.setattr(routes, "require", lambda *args: None)
    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(routes, "_ledger", lambda: ledger)
    chain = asyncio.run(routes.list_changes(object(), incident="incident-1"))
    assert chain.total == 2
    assert {row.facts["canary"]["stage"] for row in chain.items} == {0, 1}


def test_second_stage_failure_rolls_back_current_and_previous_stage(tmp_path):
    ledger = JsonlLedger(tmp_path / "canary.jsonl")
    provider = _Provider(fail_stage=1)
    result = _run(ledger, provider)
    assert result.status == VERDICT_ROLLED_BACK
    assert result.stopped_at == 1
    assert provider.executed == 2
    assert provider.undone == 2
    assert [unit.verdict for unit in result.units] == [VERDICT_ROLLED_BACK, VERDICT_ROLLED_BACK]

    rows = asyncio.run(ledger.read())
    assert [row["verdict"] for row in rows] == [
        VERDICT_KEPT,
        VERDICT_ROLLED_BACK,
        VERDICT_ROLLED_BACK,
    ]
    assert {row["incident_id"] for row in rows} == {"incident-1"}


def test_stage_without_independent_verify_is_rejected_before_execution(tmp_path):
    ledger = JsonlLedger(tmp_path / "canary.jsonl")
    provider = _Provider()
    stages = _stages()
    stages[1] = CanaryStage(
        effect=Effect(
            task="deploy",
            args={"stage": 1},
            undo_task="undeploy",
            capability="compose.release",
        ),
        binding="prod",
        tenant="acme",
    )
    try:
        asyncio.run(
            run_canary(
                canary_id="bad",
                idempotency_prefix="wf",
                incident_id="incident-1",
                intent={},
                stages=stages,
                target=provider,
                ledger=ledger,
            )
        )
        raise AssertionError("missing verify must fail")
    except ValueError as exc:
        assert "verify" in str(exc)
    assert provider.executed == 0
    assert asyncio.run(ledger.read()) == []
