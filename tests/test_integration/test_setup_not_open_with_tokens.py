# tests/test_integration/test_setup_not_open_with_tokens.py
"""首启初始化在配了令牌的部署里不能对任何人开放。

`/api/auth/` 整段是豁免前缀,`POST /api/auth/setup` 在库里还没用户时对任何人
开放 —— 配了 API_TOKENS 也挡不住(它只挡非豁免路径)。部署起来到管理员初始化
之间,谁先到谁是 owner。配了令牌就要求令牌:令牌是部署者手里那把。
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from engine.api.auth import load_tokens, make_middleware

OPERATOR = "t-operate:*:说明:operate"


def _client():
    app = FastAPI()

    @app.post("/api/auth/setup")
    async def setup() -> dict:  # 真接口要写库;这里只判"这道门开不开"
        return {"ok": True}

    app.middleware("http")(make_middleware(load_tokens(OPERATOR)))
    return TestClient(app)


def test_setup_without_a_token_is_refused_when_tokens_are_configured():
    response = _client().post("/api/auth/setup", json={"email": "a@b.c", "password": "12345678"})
    assert response.status_code == 401, "配了令牌却让任何人调 setup:谁先到谁是 owner"


def test_setup_with_the_operator_token_goes_through():
    response = _client().post(
        "/api/auth/setup",
        json={"email": "a@b.c", "password": "12345678"},
        headers={"X-Gwei-Token": "t-operate"},
    )
    assert response.status_code == 200


def test_setup_stays_open_when_no_token_is_configured_at_all():
    """没配令牌 = 单机自用:照旧开(还有「库里已经有人就 409」那道闸门)。"""
    app = FastAPI()

    @app.post("/api/auth/setup")
    async def setup() -> dict:
        return {"ok": True}

    app.middleware("http")(make_middleware({}))
    assert TestClient(app).post("/api/auth/setup", json={}).status_code == 200
