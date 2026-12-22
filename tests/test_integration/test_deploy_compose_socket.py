# tests/test_integration/test_deploy_compose_socket.py
"""部署编排默认不挂宿主 docker.sock —— 与运行时参考说的那件事一致。

挂上 /var/run/docker.sock 等于把宿主 root 交给引擎容器:插件、harness、
模型生成的命令共享同一个进程。所以它是 opt-in(叠加 override),不是缺省。
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy/docker-compose.deploy.yml"
OVERRIDE = ROOT / "deploy/docker-compose.deploy.docker.yml"
SCRIPT = ROOT / "deploy/ci/remote-deploy.sh"


def test_the_deploy_compose_does_not_mount_the_host_docker_socket_by_default():
    engine = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))["services"]["engine"]
    volumes = engine.get("volumes") or []
    assert not any("docker.sock" in str(volume) for volume in volumes)
    assert "group_add" not in engine


def test_the_docker_socket_is_a_separate_opt_in_override():
    services = yaml.safe_load(OVERRIDE.read_text(encoding="utf-8"))["services"]
    volumes = services["engine"]["volumes"]
    assert "/var/run/docker.sock:/var/run/docker.sock" in volumes
    # 一个 override 只加那两样,别顺手把镜像或环境改掉
    assert set(services["engine"]) <= {"volumes", "group_add"}


def test_the_deploy_script_only_stacks_it_when_asked():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "DEPLOY_DOCKER_SOCKET" in text
    assert "docker-compose.deploy.docker.yml" in text
    # 默认不叠:条件必须是"显式等于 1"
    assert 'if [ "${DEPLOY_DOCKER_SOCKET:-0}" = "1" ]' in text


def test_every_deploy_service_logs_with_rotation():
    """json-file 默认不限:长跑会把宿主盘填满。每个服务都要有轮转。"""
    services = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))["services"]
    for name, spec in services.items():
        logging_cfg = spec.get("logging") or {}
        assert logging_cfg.get("driver") == "json-file", f"{name} 没有日志轮转"
        options = logging_cfg.get("options") or {}
        assert options.get("max-size"), f"{name} 的日志没有上限"
        assert options.get("max-file"), f"{name} 的日志没有份数上限"
