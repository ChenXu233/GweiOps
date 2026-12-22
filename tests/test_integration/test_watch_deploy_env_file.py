# tests/test_integration/test_watch_deploy_env_file.py
"""测试那一套部署不许读生产的 .env.prod。

`gwei-watch-deploy` 只把 TAG / REPO_SLUG / COMPOSE_PROJECT_NAME 传给
`remote-deploy.sh`,后者的缺省是 `/opt/gwei` + `/opt/gwei/.env.prod`。
测试通道(watcher 的环境是 /opt/gwei/test)不显式传项目目录与 env 文件时,
它就会 cd 进生产目录、读生产的 env,把测试通道的 digest 写进生产的
`.env.prod`,拿生产的镜像地址起测试的 compose project。
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WATCH = ROOT / "deploy/ci/gwei-watch-deploy"
HOOK = ROOT / "deploy/ci/gwei-deploy-hook"
HOOK_UNIT = ROOT / "deploy/ci/gwei-deploy-hook.service"


def test_the_watcher_passes_project_dir_and_env_file_to_the_deploy_script(tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker = fake_bin / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        'case "$1" in\n'
        "  manifest) echo '[{\"Descriptor\":{\"digest\":\"sha256:new\"}}]' ;;\n"
        "  inspect) echo '' ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)

    project = tmp_path / "test"
    project.mkdir()
    deploy = project / "deploy.sh"
    deploy.write_text(
        '#!/usr/bin/env bash\n'
        'printf "%s\\n" "$DEPLOY_PROJECT_DIR" "$DEPLOY_ENV_FILE" > "$OUT"\n',
        encoding="utf-8",
    )
    out = tmp_path / "seen.txt"
    state = tmp_path / "state"
    state.mkdir()
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "GWEI_PATH": str(fake_bin / "x"),
        "GWEI_PROJECT_DIR": str(project),
        "GWEI_DEPLOY_SCRIPT": str(deploy),
        "GWEI_STATE_DIR": str(state),
        "GWEI_CHANNEL": "test-stable",
        "GWEI_COMPOSE_PROJECT": "gwei-test",
        "OUT": str(out),
    }
    done = subprocess.run(["bash", str(WATCH)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 or done.returncode == 1, done.stderr
    seen = out.read_text(encoding="utf-8").splitlines()
    assert seen[0] == str(project), "watcher 没把项目目录传下去:remote-deploy.sh 会落回 /opt/gwei"
    assert seen[1] == str(project / ".env.prod") or seen[1].endswith(".env.test"), (
        f"watcher 没把 env 文件传下去:{seen}"
    )


def test_the_hook_maps_a_per_channel_env_file():
    hook = HOOK.read_text(encoding="utf-8")
    assert "GWEI_ENV_FILE" in hook
    unit = HOOK_UNIT.read_text(encoding="utf-8")
    assert "GWEI_CHANNEL_STABLE_ENV_FILE=/opt/gwei/prod/.env.prod" in unit
    assert "GWEI_CHANNEL_TEST_STABLE_ENV_FILE=/opt/gwei/test/.env.test" in unit
