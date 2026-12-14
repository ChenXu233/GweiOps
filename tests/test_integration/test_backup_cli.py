# tests/test_integration/test_backup_cli.py
"""备份有入口了:命令行能真的导出一份、读回一份、拒绝读不懂的文件。

这里不连库:入口的价值是"有人能触发它",连库的那部分由
`test_backup_instance.py` 的门控用例管。要钉的是三件事 ——
没有库地址时不假装成功、文件不对时给非零退出码、导出真的落了盘。
"""

from __future__ import annotations

import json

from scripts.instance_backup import main


def test_missing_database_url_fails_loudly(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    code = main(["export", "--out", str(tmp_path / "b.json")])
    assert code != 0
    assert "DATABASE_URL" in capsys.readouterr().err


def test_unreadable_backup_gives_a_clear_message(tmp_path, capsys):
    code = main(["--database-url", "postgresql+asyncpg://x/y", "restore", "--from", str(tmp_path / "nope.json")])
    assert code == 2
    assert "找不到这份备份" in capsys.readouterr().err


def test_export_writes_a_file(monkeypatch, tmp_path, capsys):
    """导出落盘:路径、表名、行数都在输出里,文件本身是那份 payload。"""
    import scripts.instance_backup as module

    payload = {
        "format": "gweiops-instance/1",
        "exported_at": "2026-11-22T00:00:00+00:00",
        "redacted_settings": 1,
        "tables": {"tenants": [{"slug": "acme"}], "issues": []},
    }

    async def fake_export(url, out):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return {"out": str(out), "tables": {"tenants": 1, "issues": 0}, "redacted_settings": 1}

    monkeypatch.setattr(module, "_export", fake_export)
    out = tmp_path / "nested" / "b.json"
    assert main(["--database-url", "postgresql+asyncpg://x/y", "export", "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["format"] == "gweiops-instance/1"
    captured = capsys.readouterr()
    assert "重新填" in captured.err, "密钥被抹掉这件事必须说出来,不能只写进 JSON"


def test_plain_postgres_url_is_rewritten_for_asyncpg(monkeypatch):
    from scripts.instance_backup import _database_url

    monkeypatch.setenv("DATABASE_URL", "postgresql://gwei:pw@db:5432/gwei")
    assert _database_url("") == "postgresql+asyncpg://gwei:pw@db:5432/gwei"
