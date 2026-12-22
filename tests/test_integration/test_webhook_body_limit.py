# tests/test_integration/test_webhook_body_limit.py
"""`/webhook/*` 读请求体要有上限。

它先读体、再验签(验签要看原始字节),鉴权也不在它前面 —— 不设上限时任何
人都能用一条超大请求把进程内存吃掉。上限给到 32 MB(GitHub 推送上限 25 MB),
超过就 413,且在验签之前拒掉。
"""

from __future__ import annotations

import importlib

import pytest
from fastapi import HTTPException

webhook_mod = importlib.import_module("engine.api.routes.webhook")


class _Request:
    def __init__(self, body: bytes, declared: str = ""):
        self.headers = {"content-length": declared} if declared else {}
        self._body = body

    async def body(self) -> bytes:
        return self._body


def test_a_declared_oversize_body_is_rejected_with_413():
    req = _Request(b"x", declared=str(webhook_mod.MAX_BODY_BYTES + 1))
    with pytest.raises(HTTPException) as caught:
        import asyncio

        asyncio.run(webhook_mod._read_body(req))
    assert caught.value.status_code == 413


def test_an_undeclared_oversize_body_is_rejected_too():
    """不给 Content-Length(分块传)也挡得住:读完看长度。"""
    import asyncio

    req = _Request(b"x" * 10, declared="")
    original = webhook_mod.MAX_BODY_BYTES
    webhook_mod.MAX_BODY_BYTES = 5
    try:
        with pytest.raises(HTTPException) as caught:
            asyncio.run(webhook_mod._read_body(req))
    finally:
        webhook_mod.MAX_BODY_BYTES = original
    assert caught.value.status_code == 413


def test_a_normal_body_goes_through_untouched():
    import asyncio

    req = _Request(b'{"hello": 1}', declared="12")
    assert asyncio.run(webhook_mod._read_body(req)) == b'{"hello": 1}'
