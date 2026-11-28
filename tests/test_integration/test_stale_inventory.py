# tests/test_integration/test_stale_inventory.py
"""过期清单不能当写入目标:断连后的服务器不接下一条变更。"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from engine.api.routes.resources import _ensure_fresh


class _Resource:
    def __init__(self, slug: str, attributes: dict | None):
        self.slug = slug
        self.attributes = attributes


def test_stale_resource_refuses_the_write_and_says_why():
    resource = _Resource(
        "server-abc",
        {"health": "stale", "stale": True, "stale_reason": "connection lost"},
    )
    with pytest.raises(HTTPException) as excinfo:
        _ensure_fresh(resource, "挂子资源")
    assert excinfo.value.status_code == 409
    assert "已过期" in excinfo.value.detail
    assert "connection lost" in excinfo.value.detail
    assert "重新采集" in excinfo.value.detail


def test_health_alone_is_enough_to_treat_it_as_stale():
    with pytest.raises(HTTPException):
        _ensure_fresh(_Resource("server-abc", {"health": "stale"}), "加关系")


def test_fresh_resource_passes():
    _ensure_fresh(_Resource("server-abc", {"health": "ok"}), "挂子资源")
    _ensure_fresh(_Resource("server-abc", {}), "挂子资源")
    _ensure_fresh(_Resource("server-abc", None), "挂子资源")
