# tests/test_integration/test_remote_deploy_rollback.py
"""部署脚本:健康检查不过必须真的回滚,而不是打印一句话就走。

`deploy/ci/remote-deploy.sh` 靠 `trap rollback ERR` 兜底,但 bash 的 ERR trap
不接 `exit` —— 健康检查那条如果写的是 `exit 1`,验不过的坏镜像就留在生产上,
回滚与上报都不会发生。这份用例用替身 docker / curl 把脚本整个跑一遍,
判的是"回滚到底有没有发生",不是脚本里长什么样。
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy/ci/remote-deploy.sh"

DOCKER_STUB = """#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_LOG"
case "$1" in
  login) exit 0 ;;
  manifest) echo '[{"Descriptor":{"digest":"sha256:abc"}}]' ;;
  inspect) echo "registry.example/org/repo:old" ;;
  compose)
    shift
    while [ "$1" = "-f" ]; do shift 2; done
    case "$1" in
      ps) echo "container-1" ;;
      pull|up) exit 0 ;;
      exec) echo "-- dump" ;;
      logs) echo "engine log" ;;
    esac
    ;;
esac
"""


def _curl_stub(healthy: bool) -> str:
    health_exit = 0 if healthy else 22
    return f"""#!/usr/bin/env bash
echo "curl $*" >> "$FAKE_LOG"
case "$*" in
  *" -X POST"*) exit 0 ;;
  *"/api/health"*) exit {health_exit} ;;
  *) exit 0 ;;
esac
"""


def _run(tmp_path: Path, *, healthy: bool) -> tuple[int, str, str, str]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for name, body in (("docker", DOCKER_STUB), ("curl", _curl_stub(healthy))):
        path = fake_bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    project = tmp_path / "project"
    project.mkdir()
    (project / ".env.prod").write_text(
        "CNB_REGISTRY=registry.example\n"
        "CNB_REGISTRY_USER=ci\n"
        "CNB_REGISTRY_TOKEN=token\n"
        "ALERTMANAGER_WEBHOOK_TOKEN=alert-token\n",
        encoding="utf-8",
    )
    (project / "docker-compose.deploy.yml").write_text("services: {}\n", encoding="utf-8")
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")

    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "FAKE_LOG": str(log),
        "DEPLOY_PROJECT_DIR": str(project),
        "TAG": "v1.2.3",
        "REPO_SLUG": "org/repo",
        "DEPLOY_HEALTH_ATTEMPTS": "1",
        "DEPLOY_HEALTH_INTERVAL": "0",
    }
    done = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=120
    )
    return done.returncode, done.stdout, done.stderr, log.read_text(encoding="utf-8")


def test_a_failed_health_check_really_rolls_back_and_reports(tmp_path):
    rc, _out, err, calls = _run(tmp_path, healthy=False)

    assert rc != 0, "健康检查没过就不能以 0 退出"
    assert "开始回滚" in err, "健康检查不过必须走进 rollback(),不能只是打印一句就 exit"
    assert "up -d --pull never --no-build" in calls, "回滚要把上一版镜像起回来"
    assert "/webhook/alertmanager" in calls, "失败要上报成议题,不能悄悄留在生产上"


def test_a_healthy_deploy_does_not_roll_back(tmp_path):
    rc, out, err, _calls = _run(tmp_path, healthy=True)

    assert rc == 0, f"健康检查通过时脚本应当成功:{err}"
    assert "部署成功" in out
    assert "开始回滚" not in err


def test_upsert_keeps_the_file_readable_when_it_lacks_a_trailing_newline(tmp_path):
    """手写的 .env.prod 末尾没换行时,追加的新键不能粘在上一行尾巴上。

    粘上去以后读回来是一个谁都认不出的变量名,`GWEI_ENGINE_IMAGE` 就悄悄
    没写进去 —— 下一次 compose 用的是旧镜像。
    """
    import re

    script = SCRIPT.read_text(encoding="utf-8")
    match = re.search(r"upsert\(\) \{.*?\n\}\n", script, re.S)
    assert match, "没找到 upsert()"

    env_file = tmp_path / ".env.prod"
    env_file.write_text("A=1\nB=2", encoding="utf-8")  # 无尾换行
    runner = tmp_path / "run.sh"
    runner.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        f"ENV_FILE={str(env_file)!r}\n"
        + match.group(0)
        + '\nupsert GWEI_ENGINE_IMAGE "registry.example/o/r:sha256:abc"\n',
        encoding="utf-8",
    )
    done = subprocess.run(["bash", str(runner)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr

    lines = env_file.read_text(encoding="utf-8").splitlines()
    assert "B=2" in lines, f"新键粘在上一行上了:{lines}"
    assert "GWEI_ENGINE_IMAGE=registry.example/o/r:sha256:abc" in lines
