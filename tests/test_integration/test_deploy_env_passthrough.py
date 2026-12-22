# tests/test_integration/test_deploy_env_passthrough.py
"""部署编排要把模板里那些变量真透进引擎容器。

`.env.prod.example` 写了 `GITHUB_APP_*` 四项,compose 里一行都不透传 ——
照模板配 GitHub App 在这个编排里静默无效:env 文件里有,容器里读不到。
官方能力包(通知 / 风险策略)与 ssh 沙箱、资源发现那几组同理。
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy/docker-compose.deploy.yml"
TEMPLATE = ROOT / ".env.prod.example"


def _engine_env() -> dict:
    return yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))["services"]["engine"]["environment"]


def _template_keys() -> set[str]:
    keys = set()
    for line in TEMPLATE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        keys.add(line.split("=", 1)[0].strip())
    return keys


def test_every_template_variable_that_the_engine_reads_is_passed_through():
    """模板里给引擎的那几组变量,编排里必须都出现。

    不逐个点名:按前缀认。模板里写了、编排里没透传 = 照模板配了却静默无效。
    """
    env = _engine_env()
    template = _template_keys()
    for prefix in (
        "GITHUB_APP_",
        "NOTIFY_WEBHOOK_",
        "RISK_POLICY_",
        "GWEI_SANDBOX_",
        "INVENTORY_SSH_",
    ):
        wanted = {key for key in template if key.startswith(prefix)}
        assert wanted, f"模板里没有 {prefix}* 的变量?那这条判据没意义"
        missing = sorted(key for key in wanted if key not in env)
        assert not missing, f"模板里有、编排里没透传:{missing}"


def test_the_github_app_four_are_really_in_the_deploy_compose():
    env = _engine_env()
    for key in (
        "GITHUB_APP_APP_ID",
        "GITHUB_APP_PRIVATE_KEY",
        "GITHUB_APP_WEBHOOK_SECRET",
        "GITHUB_APP_INSTALLATION_ID",
    ):
        assert key in env, f"编排没透传 {key}:按模板配 GitHub App 会静默无效"
