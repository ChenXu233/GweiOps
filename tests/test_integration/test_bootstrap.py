# tests/test_integration/test_bootstrap.py
"""Bootstrap 的权限、工作区与推荐动作读模型。"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager

from engine.api.auth import Actor
from engine.api.routes import bootstrap as bootstrap_module
from engine.api.schemas import WorkspaceDTO, WorkspaceListDTO
from engine.auth import Identity


class _Session:
    async def scalar(self, _statement):
        return uuid.uuid4()


def _run(monkeypatch, permissions, *, deployment_mode="selfhost", setup_done=False):
    person_id = str(uuid.uuid4())
    scoped = {"changes.approve": frozenset({"acme"})}
    actor = Actor(
        token_id="session",
        name="Owner",
        tenant="acme",
        scope="operate",
        permissions=frozenset(permissions),
        person_id=person_id,
        scoped_permissions=scoped,
    )
    identity = Identity(
        user_id="membership",
        name="Owner",
        tenant="acme",
        permissions=actor.permissions,
        person_id=person_id,
        scoped_permissions=scoped,
    )
    monkeypatch.setattr(bootstrap_module, "actor_of", lambda _request: actor)
    monkeypatch.setattr(bootstrap_module, "identity_of", lambda _request: identity)
    monkeypatch.setattr(bootstrap_module, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(bootstrap_module, "auth_required", lambda: True)
    monkeypatch.setattr(bootstrap_module, "_any_read", lambda _request: None)

    async def me(_person_id, _workspace):
        return {
            "display_name": "Owner",
            "person_id": person_id,
            "permissions": sorted(actor.permissions),
            "scoped_permissions": ["changes.approve@acme"],
            "roles": [{"id": "owner", "key": "owner", "name": "所有者"}],
            "workspaces": [],
        }

    async def workspaces(_request, **_kwargs):
        return WorkspaceListDTO(
            items=[
                WorkspaceDTO(slug="acme", name="Acme", repos=1),
                WorkspaceDTO(slug="beta", name="Beta", repos=0),
            ],
            current="acme",
        )

    monkeypatch.setattr(bootstrap_module, "me_dto", me)
    monkeypatch.setattr(bootstrap_module, "accessible_workspaces", workspaces)

    @asynccontextmanager
    async def session_scope(_tenant):
        yield _Session()

    import engine.db

    monkeypatch.setattr(engine.db, "connecting", session_scope)

    async def setup(_session, _tenant_id, *, settings):
        return {
            "workspace": "acme",
            "complete": setup_done,
            "steps": [
                {"key": "source", "title": "接入一个来源", "done": setup_done, "next": "配置来源"},
                {"key": "repo", "title": "接进一个仓库", "done": setup_done, "next": "接入仓库"},
                {
                    "key": "first-workflow",
                    "title": "跑通第一条工作流",
                    "done": setup_done,
                    "next": "去议题跑一次",
                },
            ],
        }

    import engine.projects.onboarding

    monkeypatch.setattr(engine.projects.onboarding, "onboarding_status", setup)
    monkeypatch.setattr(bootstrap_module.config.settings, "deployment_mode", deployment_mode)

    # 实例状态来自 /api/health 的真探针(库通不通);这份用例判的是读模型,
    # 库探针在这里换成"通"——探针本身另有 test_health_probe.py 判。
    async def db_ok():
        return True, ""

    from engine.api.routes import health as health_module

    monkeypatch.setattr(health_module, "check_database", db_ok)
    return asyncio.run(bootstrap_module.bootstrap(object()))


def test_bootstrap_is_complete_and_deployment_independent(monkeypatch):
    permissions = {"changes.read", "settings.read", "plugins.read", "keys.read", "users.read"}
    selfhost = _run(monkeypatch, permissions, deployment_mode="selfhost")
    saas = _run(monkeypatch, permissions, deployment_mode="saas")

    assert selfhost.actor["authenticated"] is True
    assert selfhost.actor["roles"][0]["key"] == "owner"
    assert [item.slug for item in selfhost.workspaces.items] == ["acme", "beta"]
    assert selfhost.instance.status == "healthy"
    assert selfhost.workspace.resource_scopes == ["changes.approve@acme"]
    assert selfhost.recommended_action.key == "source"
    assert selfhost.recommended_action.route == "/signals"
    assert [item.model_dump() for item in selfhost.features] == [
        item.model_dump() for item in saas.features
    ]


def test_bootstrap_filters_features_and_does_not_fake_setup(monkeypatch):
    result = _run(monkeypatch, {"changes.read"})

    # 服务器清单与「交给 AI」跟着台账一起可见(changes.read),终端不在功能表里。
    assert [item.key for item in result.features] == ["issues", "changes", "incidents", "runs", "servers", "workspaces"]
    assert result.workspace.setup is None
    assert result.workspace.setup_error == "缺少权限 settings.read"
    assert result.recommended_action.key == "issues"
    assert "settings.read" in result.recommended_action.reason


def test_bootstrap_recommends_issues_after_real_verification(monkeypatch):
    result = _run(
        monkeypatch,
        {"changes.read", "settings.read", "plugins.read", "keys.read", "users.read"},
        setup_done=True,
    )

    assert result.workspace.setup["complete"] is True
    assert result.recommended_action.key == "issues"
    assert result.recommended_action.reason == "首次工作流已验证"


def test_every_nav_route_is_a_visible_feature(monkeypatch):
    """侧边栏按 `/api/bootstrap` 的 features 过滤:表里缺一项,那一栏就永远看不见。

    前端导航表(`useNavigation.ts`)里有的页面,后端 `_FEATURES` 里就得有,
    权限项与页面接口自己要求的一致。
    """
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    nav = (root / "frontend/apps/selfhost/app/composables/useNavigation.ts").read_text(
        encoding="utf-8"
    )
    nav_routes = set(re.findall(r"to: '(/[^']+)'", nav))
    features = {
        route
        for _key, _label, route, _permission in bootstrap_module._FEATURES
    }
    missing = sorted(nav_routes - features)
    assert not missing, f"导航里有、features 没有:{missing}(侧边栏永远看不到它)"
