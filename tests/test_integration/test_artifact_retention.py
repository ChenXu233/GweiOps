# tests/test_integration/test_artifact_retention.py
"""构建链接与报告在保留期内可用,过期后明确失效。"""

from __future__ import annotations

import asyncio

def _cnb_module():
    """`sandbox-cnb` 的目录名带连字符,`from … import` 写不出来,只能 import_module。"""
    import importlib

    return importlib.import_module("plugins.builtin.actions.sandbox-cnb.cnb")


class _Storage:
    async def get(self, key):
        return b"stale"


def test_fresh_entry_keeps_a_clickable_url_and_expiry(monkeypatch):
    module = _cnb_module()
    provider = module.CnbSandbox(token="t", repo="o/r")
    handle = module.CnbHandles(sn="sn-1", created_at=100, retention_s=100)
    monkeypatch.setattr("plugins.builtin.actions.sandbox-cnb.cnb.time.time", lambda: 120)
    entry = asyncio.run(provider.entries(handle))
    assert entry.expired is False
    assert entry.url.endswith("/sn-1")
    assert entry.expires_at


def test_expired_entry_is_explicit_and_old_artifacts_are_not_served(monkeypatch):
    module = _cnb_module()
    provider = module.CnbSandbox(token="t", repo="o/r", object_storage=_Storage())
    handle = module.CnbHandles(
        sn="sn-1", artifact_id="old", created_at=100, retention_s=10
    )
    monkeypatch.setattr("plugins.builtin.actions.sandbox-cnb.cnb.time.time", lambda: 200)
    entry = asyncio.run(provider.entries(handle))
    assert entry.expired is True
    assert entry.url == ""
    assert entry.to_dict()["expired"] is True
    assert entry.to_dict()["expires_at"]
    assert asyncio.run(provider.fetch(handle, ["report.json", "changes.tar.gz"])) == {}
