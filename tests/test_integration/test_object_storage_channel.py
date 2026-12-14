# tests/test_integration/test_object_storage_channel.py
"""大载荷的签名对象通道与 CNB 产物回路。"""

from __future__ import annotations

import asyncio
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from engine.harness import blobs
def _cnb_module():
    """`sandbox-cnb` 的目录名带连字符,`from … import` 写不出来,只能 import_module。"""
    import importlib

    return importlib.import_module("plugins.builtin.actions.sandbox-cnb.cnb")


class _MemoryStorage:
    def __init__(self):
        self.objects = {}

    async def put(self, key, data):
        self.objects[key] = data
        return f"https://memory.example/{key}"

    def download_url(self, key):
        return f"https://memory.example/{key}"

    def upload_url(self, key):
        return f"https://memory.example/put/{key}"

    async def get(self, key):
        return self.objects.get(key)


def test_s3_urls_are_single_key_signed_and_expiring():
    storage = _cnb_module().CnbObjectStorage(
        endpoint="https://objects.example/base",
        bucket="gwei",
        access_key="ak",
        secret_key="sk",
        expires_s=60,
    )
    signed = storage.download_url("build one/changes.tar.gz")
    parsed = urlsplit(signed)
    query = parse_qs(parsed.query)
    assert "build%20one/changes.tar.gz" in parsed.path
    assert query["X-Amz-Expires"] == ["60"]
    assert len(query["X-Amz-Signature"][0]) == 64
    assert storage.upload_url("build one/changes.tar.gz") != signed
    with pytest.raises(ValueError):
        storage.url_for("key", "DELETE")


def test_oversized_stage_uses_object_urls_and_fetches_the_change_archive(tmp_path, monkeypatch):
    module = _cnb_module()
    storage = _MemoryStorage()
    provider = module.CnbSandbox(token="t", repo="o/r", object_storage=storage)
    monkeypatch.setattr(module, "MAX_INLINE_BYTES", 1)
    (tmp_path / "big.txt").write_text("x" * 10000, encoding="utf-8")
    captured = {}

    async def fake_request(method, path, **kwargs):
        captured.update(kwargs.get("json") or {})
        return {"sn": "cnb-1"}

    monkeypatch.setattr(provider, "_request", fake_request)
    handle = asyncio.run(provider.prepare(workspace=tmp_path, files={"task.md": b"task"}))
    assert handle.artifact_id
    stage_key = f"{handle.artifact_id}/stage0.json"
    assert stage_key in storage.objects
    assert captured["env"]["STAGE0"] == f"https://memory.example/{stage_key}"
    assert "big.txt" not in json.dumps(captured["env"])
    assert "GWEI_CHANGES_PUT_URL" in captured["env"]
    assert "GWEI_CHANGES" in captured["config"]
    assert "GWEI_CHANGES_PUT_URL: $GWEI_CHANGES_PUT_URL" in captured["config"]
    assert "baseline.tar.gz" in captured["config"]
    assert "curl -fsS -X PUT" in captured["config"]

    archive = blobs.pack(tmp_path)
    storage.objects[f"{handle.artifact_id}/.gwei/{module.CHANGES_ARCHIVE}"] = archive
    fetched = asyncio.run(provider.fetch(handle, [module.CHANGES_ARCHIVE]))
    assert fetched[module.CHANGES_ARCHIVE] == archive


def test_partial_storage_configuration_names_every_missing_setting(monkeypatch):
    """对象存储只填一半:报错要点名每一个缺的变量,而不是一句"配置不完整"。"""
    import importlib

    plugin_mod = importlib.import_module("plugins.builtin.actions.sandbox-cnb.plugin")
    plugin = plugin_mod.SandboxCnbPlugin()
    plugin.configure(
        "sandbox-cnb",
        {
            "cnb_token": "t",
            "cnb_repo": "o/r",
            "object_storage_endpoint": "https://objects.example",
        },
        [],
    )
    with pytest.raises(Exception) as caught:
        plugin.provider()
    message = str(caught.value)
    assert "GWEI_SANDBOX_OBJECT_STORAGE_BUCKET" in message
    assert "GWEI_SANDBOX_OBJECT_STORAGE_ACCESS_KEY" in message
    assert "GWEI_SANDBOX_OBJECT_STORAGE_SECRET_KEY" in message


def test_script_runs_the_command_before_uploading():
    text = _cnb_module().script(
        command="echo done",
        home="/tmp/gwei",
        files={},
        env_names=[],
        upload=True,
    )
    assert "echo done" + chr(10) + "status=$?" in text
    assert text.index("echo done") < text.index("GWEI_CHANGES")
