# tests/test_integration/test_autonomy_scope.py
"""L1 授权:页面上配置的 autonomy scope 决定哪些能力可以不经过人。"""

from __future__ import annotations

from engine.change_unit.runner import _default_policy
from engine.shared import system_scopes
from engine.shared.config import config


system_scopes.register_system_scopes()


def _clear(monkeypatch):
    monkeypatch.setattr(config, "_stored", {}, raising=False)
    monkeypatch.setattr(config.settings, "autonomous_capabilities", "", raising=False)


def test_scope_value_wins_over_deployment_env(monkeypatch):
    _clear(monkeypatch)
    config.apply_stored({"": {"autonomy": {"capabilities": "comment.create,pr.open"}}})
    policy = _default_policy()
    assert policy.autonomous_capabilities == ("comment.create", "pr.open")
    assert policy.allows_without_human("comment.create") is True
    assert policy.allows_without_human("compose.scale") is False


def test_empty_scope_falls_back_to_settings(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setattr(config.settings, "autonomous_capabilities", "scan.todos", raising=False)
    policy = _default_policy()
    assert policy.autonomous_capabilities == ("scan.todos",)


def test_nothing_configured_means_wait_for_a_human(monkeypatch):
    _clear(monkeypatch)
    policy = _default_policy()
    assert policy.autonomous_capabilities == ()
    assert policy.allows_without_human("comment.create") is False


def test_scope_is_registered_for_the_settings_page():
    scope = config.get_scope("autonomy")
    assert scope is not None
    assert "capabilities" in scope.required_keys or "capabilities" in scope.optional_keys
