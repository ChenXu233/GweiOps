# tests/test_integration/test_settings_empty_env.py
"""照模板留空的那几项不能把进程钉在启动上。

`deploy/docker-compose.deploy.yml` 把 `.env.prod.example` 里的整数组透成
`${GITHUB_APP_INSTALLATION_ID:-}`:模板里那行留空时,容器拿到的是空字符串。
`int` / `bool` 字段收 "" 会 ValidationError —— 按模板配一半的部署起不来。
空串对非文本字段应当等于"没填",让字段默认值说话。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy/docker-compose.deploy.yml"


def _engine_env_with_everything_empty() -> dict[str, str]:
    text = DEPLOY.read_text(encoding="utf-8")
    engine = text.split("\n  engine:")[1].split("\n  web:")[0]
    keys = re.findall(r"^\s{6}([A-Z][A-Z0-9_]*):", engine, re.M)
    assert "GITHUB_APP_INSTALLATION_ID" in keys, "编排里应该透传这个整数字段"
    return {key: "" for key in keys}


def test_empty_strings_in_the_deploy_environment_do_not_block_startup():
    env = _engine_env_with_everything_empty()
    env["PATH"] = os.environ["PATH"]
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "from engine.shared.config import Settings;"
            "s=Settings();print(s.github_app_installation_id, s.smtp_port, s.harness_timeout_s)",
        ],
        env=env,
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-800:]
    assert done.stdout.strip() == "0 587 1800", "空串应当落回各自的默认值"


def test_a_real_empty_string_still_wins_for_text_fields(monkeypatch):
    """文本字段的空串就是它本身,不是一个要丢掉的信号。"""
    from engine.shared.config import Settings

    monkeypatch.setenv("LLM_BASE_URL", "")
    assert Settings().llm_base_url == ""
