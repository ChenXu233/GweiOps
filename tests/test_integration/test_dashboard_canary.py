# tests/test_integration/test_dashboard_canary.py
"""仪表盘只显示真实、尚未结束的金丝雀阶段组。"""

from __future__ import annotations

import asyncio

from engine.change_unit import ChangeUnit, Effect, JsonlLedger


def _unit(canary_id, stage, total, verdict, incident="incident-1"):
    return ChangeUnit(
        intent={"summary": "release api"},
        effect=Effect(task="deploy", args={}, undo_task="undo", capability="compose.release"),
        tenant="acme",
        binding="prod",
        incident_id=incident,
        id=f"{canary_id}-{stage}",
        idempotency_key=f"wf:canary:{canary_id}:stage:{stage}",
        verdict=verdict,
        facts={"canary": {"id": canary_id, "stage": stage, "total": total}},
    )


def _read(monkeypatch, ledger):
    from engine.api import auth
    from engine.api.routes import console

    monkeypatch.setattr(auth, "require", lambda *args: None)
    monkeypatch.setattr(console, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(console, "_change_ledger", lambda: ledger)
    return asyncio.run(console.dashboard_canary(object()))


def test_active_canary_appears_then_disappears_when_all_stages_are_kept(tmp_path, monkeypatch):
    ledger = JsonlLedger(tmp_path / "changes.jsonl")
    asyncio.run(ledger.append(_unit("release-1", 0, 2, "kept")))
    result = _read(monkeypatch, ledger)
    assert result.total == 1
    assert result.items[0].id == "release-1"
    assert result.items[0].status == "running"
    assert result.items[0].completed_stages == 1

    asyncio.run(ledger.append(_unit("release-1", 1, 2, "pending")))
    result = _read(monkeypatch, ledger)
    assert result.total == 1
    assert result.items[0].stage == 1

    asyncio.run(ledger.append(_unit("release-1", 1, 2, "kept")))
    assert _read(monkeypatch, ledger).total == 0


def test_failed_or_rolled_back_canary_is_not_reported_as_active(tmp_path, monkeypatch):
    ledger = JsonlLedger(tmp_path / "changes.jsonl")
    asyncio.run(ledger.append(_unit("release-1", 0, 1, "rolled_back")))
    asyncio.run(ledger.append(_unit("release-2", 0, 1, "failed")))
    assert _read(monkeypatch, ledger).total == 0


def test_blocked_canary_remains_visible_for_human_action(tmp_path, monkeypatch):
    ledger = JsonlLedger(tmp_path / "changes.jsonl")
    asyncio.run(ledger.append(_unit("release-1", 0, 2, "blocked")))
    result = _read(monkeypatch, ledger)
    assert result.total == 1
    assert result.items[0].status == "blocked"
