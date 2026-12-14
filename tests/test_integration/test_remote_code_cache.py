# tests/test_integration/test_remote_code_cache.py
"""远程代码缓存按内容与 TTL 失效,不凭仓库名复用。"""

from __future__ import annotations

import asyncio

import pytest

def _cnb_module():
    """`sandbox-cnb` 的目录名带连字符,`from … import` 写不出来,只能 import_module。"""
    import importlib

    return importlib.import_module("plugins.builtin.actions.sandbox-cnb.cnb")


class _Storage:
    def __init__(self):
        self.objects = {}
        self.puts = []

    async def put(self, key, data):
        self.puts.append(key)
        self.objects[key] = data
        return f"https://memory/{key}"

    async def get(self, key):
        return self.objects.get(key)

    def download_url(self, key):
        return f"https://memory/{key}"

    def upload_url(self, key):
        return f"https://memory/put/{key}"


def _provider(storage, ttl=60):
    provider = _cnb_module().CnbSandbox(
        token="t",
        repo="o/r",
        object_storage=storage,
        cache_enabled=True,
        cache_ttl_s=ttl,
    )

    async def request(method, path, **kwargs):
        return {"sn": f"cnb-{len(storage.puts)}"}

    provider._request = request
    return provider


def test_same_content_reuses_until_ttl_then_refreshes_and_content_changes_bypass(tmp_path, monkeypatch):
    storage = _Storage()
    provider = _provider(storage, ttl=60)
    (tmp_path / "app.txt").write_text("one", encoding="utf-8")
    now = [1000.0]
    monkeypatch.setattr("plugins.builtin.actions.sandbox-cnb.cnb.time.time", lambda: now[0])

    first = asyncio.run(provider.prepare(workspace=tmp_path, files={}))
    second = asyncio.run(provider.prepare(workspace=tmp_path, files={}))
    assert first.cache_hit is False
    assert second.cache_hit is True
    code_puts = [key for key in storage.puts if key.endswith("code.tar.gz")]
    assert len(code_puts) == 1

    now[0] += 61
    expired = asyncio.run(provider.prepare(workspace=tmp_path, files={}))
    assert expired.cache_hit is False
    assert len([key for key in storage.puts if key.endswith("code.tar.gz")]) == 2

    (tmp_path / "app.txt").write_text("two", encoding="utf-8")
    changed = asyncio.run(provider.prepare(workspace=tmp_path, files={}))
    assert changed.cache_hit is False
    assert len([key for key in storage.puts if key.endswith("code.tar.gz")]) == 3


def test_cache_without_object_storage_is_rejected_before_a_build(tmp_path):
    module = _cnb_module()
    provider = module.CnbSandbox(token="t", repo="o/r", cache_enabled=True)
    with pytest.raises(module.SandboxError, match="object_storage"):
        asyncio.run(provider.prepare(workspace=tmp_path, files={}))
