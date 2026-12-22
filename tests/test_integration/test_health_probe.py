# tests/test_integration/test_health_probe.py
"""`/api/health` 是真探针,不是常量。

docker healthcheck、`depends_on: service_healthy`、部署脚本的健康判据与控制台
顶栏「在线」都挂在它上面。它若只回一个常量,库挂了、连不上也照旧 healthy。
"""

from __future__ import annotations

import asyncio
import importlib

from engine.api.routes import health as health_module
from engine.plugin_manager.bundle import CORE_VERSION


class _Session:
    def __init__(self, fail: Exception | None = None):
        self.fail = fail

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, _stmt):
        if self.fail is not None:
            raise self.fail
        return None


def _factory(fail: Exception | None = None):
    def make():
        return _Session(fail)

    return make


def test_a_reachable_database_is_healthy_and_the_version_is_the_real_one(monkeypatch):
    db_engine = importlib.import_module("engine.db.engine")
    monkeypatch.setattr(db_engine, "async_session_factory", _factory())
    result = asyncio.run(health_module.health_check())

    assert result.status == "healthy"
    assert result.database == "ok"
    assert result.version == CORE_VERSION
    # 版本号不再是手写的 0.1.0:它必须与核心版本那一处同源
    assert result.version != "0.1.0" or CORE_VERSION == "0.1.0"


def test_an_unreachable_database_is_unhealthy_with_a_reason(monkeypatch):
    db_engine = importlib.import_module("engine.db.engine")
    monkeypatch.setattr(
        db_engine, "async_session_factory", _factory(OSError("connection refused"))
    )
    result = asyncio.run(health_module.health_check())

    assert result.status == "unhealthy"
    assert result.database == "unreachable"
    assert "OSError" in result.detail


def test_a_hanging_database_does_not_hang_the_probe(monkeypatch):
    db_engine = importlib.import_module("engine.db.engine")

    class Hang:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, _stmt):
            await asyncio.sleep(10)

    monkeypatch.setattr(db_engine, "async_session_factory", lambda: Hang())
    monkeypatch.setattr(health_module, "PROBE_TIMEOUT_S", 0.01)
    result = asyncio.run(health_module.health_check())

    assert result.status == "unhealthy"
    assert "时限" in result.detail


def test_an_unhealthy_probe_answers_503_so_curl_and_docker_see_it(monkeypatch):
    """结论要落在状态码上:docker healthcheck 与 `curl -sf` 只看退出码。

    响应体写 unhealthy、状态码写 200,在它们眼里永远是好的 —— 部署脚本的
    健康判据也就跟着放行一个库不通的实例。
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(health_module.router)

    db_engine = importlib.import_module("engine.db.engine")
    monkeypatch.setattr(db_engine, "async_session_factory", _factory(OSError("refused")))
    response = TestClient(app).get("/api/health")

    assert response.status_code == 503
    assert response.json()["status"] == "unhealthy"

    monkeypatch.setattr(db_engine, "async_session_factory", _factory())
    assert TestClient(app).get("/api/health").status_code == 200
