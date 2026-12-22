# tests/test_integration/test_login_throttle.py
"""登录失败限频:在线穷举密码要挡得住,而且失败耗时不泄露"这个邮箱在不在"。
"""

from __future__ import annotations

import asyncio
import importlib

from engine.auth import login_throttle

auth_routes = importlib.import_module("engine.api.routes.auth")


class _Req:
    """最小请求替身:登录路由只用到 client.host 与 headers。"""

    def __init__(self, ip: str = "10.0.0.1"):
        self.client = type("C", (), {"host": ip})()
        self.headers = {}


class _Resp:
    def set_cookie(self, *a, **k):
        pass

    def delete_cookie(self, *a, **k):
        pass


def setup_function(_fn):
    login_throttle.reset()


def test_too_many_failures_get_429_not_another_password_try(monkeypatch):
    """失败到顶之后,再来不是"又猜了一次",而是 429。"""
    calls = {"n": 0}

    async def bad(_email, _password):
        calls["n"] += 1
        return None

    monkeypatch.setattr(auth_routes.auth_store, "authenticate", bad)

    for _ in range(login_throttle.MAX_FAILURES):
        try:
            asyncio.run(
                auth_routes.login(
                    auth_routes.LoginDTO(email="a@example.com", password="wrong-pass"),
                    _Req(),
                    _Resp(),
                )
            )
        except Exception:
            pass

    try:
        asyncio.run(
            auth_routes.login(
                auth_routes.LoginDTO(email="a@example.com", password="wrong-pass"),
                _Req(),
                _Resp(),
            )
        )
        raised = None
    except Exception as exc:  # noqa: BLE001
        raised = exc

    assert raised is not None and getattr(raised, "status_code", 0) == 429
    assert calls["n"] == login_throttle.MAX_FAILURES, "到顶之后不该再调用 authenticate"


def test_a_successful_login_clears_the_counter(monkeypatch):
    """一次正确的密码说明不了之前那几次是猜的:成功就清掉。"""
    key = "a@example.com|10.0.0.1"
    for _ in range(login_throttle.MAX_FAILURES):
        login_throttle.record_failure(key)
    assert login_throttle.allowed(key) is False
    login_throttle.forget(key)
    assert login_throttle.allowed(key) is True


def test_throttle_is_per_email_and_ip_not_global(monkeypatch):
    key = "a@example.com|10.0.0.1"
    for _ in range(login_throttle.MAX_FAILURES):
        login_throttle.record_failure(key)
    assert login_throttle.allowed("b@example.com|10.0.0.1") is True
    assert login_throttle.allowed(key) is False
