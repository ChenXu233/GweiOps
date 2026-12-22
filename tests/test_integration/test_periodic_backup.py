# tests/test_integration/test_periodic_backup.py
"""定期库快照:不部署也要有备份。

从前 `pg_dump` 只在 `remote-deploy.sh` 里"部署前"跑一次。不部署就没有备份,
而数据损坏不看部署日历。这份用例用替身 docker 把 `deploy/ci/gwei-backup`
整跑一遍,判三件:成功的快照落在项目的 backups/ 里、起不来时不写空文件、
保留份数按 GWEI_BACKUP_KEEP 清。
"""

from __future__ import annotations

import gzip
import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy/ci/gwei-backup"
SERVICE = ROOT / "deploy/ci/gwei-backup.service"
TIMER = ROOT / "deploy/ci/gwei-backup.timer"

DOCKER_OK = """#!/usr/bin/env bash
case "$*" in
  *" pg_dump "*) printf 'CREATE TABLE t (id int);\\n' ;;
esac
"""

DOCKER_DOWN = """#!/usr/bin/env bash
echo "no container" >&2
exit 1
"""


def _run(tmp_path: Path, docker_body: str, *, keep: int = 3) -> tuple[int, str, str]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker = fake_bin / "docker"
    docker.write_text(docker_body, encoding="utf-8")
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)

    project = tmp_path / "project"
    (project / "backups").mkdir(parents=True, exist_ok=True)
    (project / "docker-compose.deploy.yml").write_text("services: {}\n", encoding="utf-8")
    (project / ".env.prod").write_text("POSTGRES_PASSWORD=x\n", encoding="utf-8")
    state = tmp_path / "state"

    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "GWEI_PROJECT_DIR": str(project),
        "GWEI_COMPOSE_PROJECT": "gwei-test",
        "GWEI_STATE_DIR": str(state),
        "GWEI_BACKUP_KEEP": str(keep),
    }
    done = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    return done.returncode, done.stdout, done.stderr


def test_a_healthy_database_leaves_a_real_snapshot(tmp_path):
    rc, out, err = _run(tmp_path, DOCKER_OK)

    assert rc == 0, err
    snapshots = sorted((tmp_path / "project" / "backups").glob("gwei-*.sql.gz"))
    assert len(snapshots) == 1, f"没有落下快照:{out} {err}"
    # 真是一份 gzip 的 SQL,不是 0 字节的占位
    assert b"CREATE TABLE" in gzip.decompress(snapshots[0].read_bytes())
    assert not list((tmp_path / "project" / "backups").glob("*.part")), "临时文件没收干净"


def test_a_dead_database_is_an_error_and_leaves_nothing_behind(tmp_path):
    rc, _out, err = _run(tmp_path, DOCKER_DOWN)

    assert rc != 0
    assert "快照失败" in err
    backups = tmp_path / "project" / "backups"
    assert not list(backups.glob("gwei-*.sql.gz")), "起不来时不能留一份空文件冒充备份"
    assert not list(backups.glob("*.part"))


def test_the_keep_limit_prunes_old_snapshots(tmp_path):
    backups = tmp_path / "project" / "backups"
    backups.mkdir(parents=True)
    for day in range(1, 5):
        (backups / f"gwei-2026010{day}-000000.sql.gz").write_bytes(b"x")
    (backups / "other-file.txt").write_text("leave me", encoding="utf-8")

    rc, _out, err = _run(tmp_path, DOCKER_OK, keep=3)

    assert rc == 0, err
    kept = sorted(path.name for path in backups.glob("gwei-*.sql.gz"))
    assert len(kept) == 3, kept
    # 别的文件不归它管
    assert (backups / "other-file.txt").exists()


def test_the_unit_and_timer_are_a_pair_without_a_network_dependency():
    service = SERVICE.read_text(encoding="utf-8")
    timer = TIMER.read_text(encoding="utf-8")
    assert "ExecStart=/usr/local/bin/gwei-backup" in service
    assert "Unit=gwei-backup.service" in timer
    assert "OnUnitActiveSec=" in timer, "没有周期就不是定期快照"


def test_the_deploy_script_uses_the_same_keep_knob():
    """同一个 backups/ 目录两个写入方:份数由同一个变量决定,不各清各的。"""
    deploy = (ROOT / "deploy/ci/remote-deploy.sh").read_text(encoding="utf-8")
    assert "GWEI_BACKUP_KEEP" in deploy
    assert "tail -n +11" not in deploy, "部署那条还在写死 10 份,与定期快照的保留份数会打架"
