# tests/test_integration/test_batch.py
"""批量变更:默认一台一台、逐批验证、失败暂停而不是回退。"""

from __future__ import annotations

import asyncio

from engine.change_unit import (
    BatchItem,
    Effect,
    JsonlLedger,
    Policy,
    VERDICT_KEPT,
    VERDICT_ROLLED_BACK,
    Window,
    run_batch,
)


class _Provider:
    binding = "prod"
    tenant = ""

    def __init__(self, failing: set[str] | None = None):
        self.failing = failing or set()
        self.executed: list[int] = []
        self.undone: list[int] = []

    async def execute(self, task, args):
        self.executed.append(args["host"])
        return {"handle": f"h-{args['host']}"}

    async def undo(self, task, args, handle):
        self.undone.append(args["host"])
        return {}

    async def window(self, effect, handle):
        return Window(unbounded=True, source="fake")

    async def verify(self, effect, handle):
        return effect.args["host"] not in self.failing, {"host": effect.args["host"]}

    async def verify_undo(self, effect, handle):
        return True, {"undone": True}


def _items(count: int) -> list[BatchItem]:
    return [
        BatchItem(
            effect=Effect(
                task="deploy",
                args={"host": f"web-{index}"},
                undo_task="undeploy",
                capability="compose.release",
                verify=({"query": "healthy", "expect": "true"},),
            ),
            binding="prod",
            tenant="acme",
        )
        for index in range(count)
    ]


def _run(tmp_path, provider, items, batch_size=1):
    return asyncio.run(
        run_batch(
            batch_id="batch-1",
            idempotency_prefix="wf-batch",
            incident_id="incident-1",
            intent={"summary": "roll out"},
            items=items,
            target=provider,
            ledger=JsonlLedger(tmp_path / "ledger.jsonl"),
            batch_size=batch_size,
            policy=Policy(autonomous_capabilities=("*",)),
        )
    )


def test_default_batch_size_is_one_host_at_a_time(tmp_path):
    provider = _Provider()
    result = _run(tmp_path, provider, _items(3))
    assert result.completed is True
    assert [len(batch) for batch in result.batches] == [1, 1, 1]
    assert provider.executed == ["web-0", "web-1", "web-2"]


def test_a_failed_host_pauses_the_rest_and_keeps_what_worked(tmp_path):
    provider = _Provider(failing={"web-1"})
    result = _run(tmp_path, provider, _items(3))
    assert result.completed is False
    assert result.status == "paused"
    # 第三台根本没碰:失败停在第二台
    assert provider.executed == ["web-0", "web-1"]
    assert [unit.verdict for unit in result.units] == [VERDICT_KEPT, VERDICT_ROLLED_BACK]
    # 失败的那台由 runner 自己撤;已经成功的那台不回退 —— 这是与金丝雀不同的地方
    assert provider.undone == ["web-1"]


def test_batches_run_group_by_group(tmp_path):
    provider = _Provider()
    result = _run(tmp_path, provider, _items(4), batch_size=2)
    assert [len(batch) for batch in result.batches] == [2, 2]
    assert result.completed is True


def test_batch_size_must_be_positive(tmp_path):
    provider = _Provider()
    try:
        _run(tmp_path, provider, _items(1), batch_size=0)
    except ValueError as exc:
        assert "batch_size" in str(exc)
    else:
        raise AssertionError("batch_size=0 应当被拒绝")


def test_every_item_must_declare_its_own_verify(tmp_path):
    provider = _Provider()
    items = [
        BatchItem(
            effect=Effect(
                task="deploy",
                args={"host": "web-0"},
                undo_task="undeploy",
                capability="compose.release",
            ),
            binding="prod",
        )
    ]
    try:
        _run(tmp_path, provider, items)
    except ValueError as exc:
        assert "verify" in str(exc)
    else:
        raise AssertionError("没有 verify 的目标应当被拒绝")


def test_empty_batch_is_rejected(tmp_path):
    try:
        _run(tmp_path, _Provider(), [])
    except ValueError as exc:
        assert "至少" in str(exc)
    else:
        raise AssertionError("空批量应当被拒绝")
