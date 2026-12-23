# tests/test_integration/test_deploy_hardening.py
"""部署编排的隔离与资源上限。

两件都是"没配就没人发现"的东西:

- 容器不限资源:长跑把宿主内存吃光,先死的是同机上的别人。
- 引擎容器拿着默认的 capability 集:它是非 root 的 gwei 用户,本来一个都不需要。
  `cap_drop: [ALL]` + `no-new-privileges` 才让"拿到了代码执行"提不了权。
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy/docker-compose.deploy.yml"


def _services() -> dict:
    return yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))["services"]


def test_every_service_has_a_cpu_and_memory_limit():
    for name, spec in _services().items():
        limits = ((spec.get("deploy") or {}).get("resources") or {}).get("limits") or {}
        assert limits.get("cpus"), f"{name} 没有 CPU 上限"
        assert limits.get("memory"), f"{name} 没有内存上限"


def test_the_engine_and_web_drop_every_capability():
    for name in ("engine", "web"):
        spec = _services()[name]
        assert spec.get("cap_drop") == ["ALL"], f"{name} 没有丢光 capability"
        opts = [str(item) for item in spec.get("security_opt") or []]
        assert any("no-new-privileges" in item for item in opts), f"{name} 缺 no-new-privileges"


def test_the_prod_compose_keeps_the_same_hardening():
    """`docker-compose.yml -f docker-compose.prod.yml` 那条路也丢 capability。"""
    services = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))["services"]
    for name in ("engine", "web"):
        spec = services[name]
        assert spec.get("cap_drop") == ["ALL"], f"prod 的 {name} 没有丢光 capability"
        opts = [str(item) for item in spec.get("security_opt") or []]
        assert any("no-new-privileges" in item for item in opts), f"prod 的 {name} 缺 no-new-privileges"
