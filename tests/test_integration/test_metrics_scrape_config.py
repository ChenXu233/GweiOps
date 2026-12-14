# tests/test_integration/test_metrics_scrape_config.py
"""Prometheus 抓 `GET /api/metrics/prometheus` 的那份配置本身对不对。

真 Prometheus 2.55.1 验过一件事:`http_headers` 的 `values` **不展开环境变量**
(它只对 external_labels 展开)。写成 `values: ["${GWEI_METRICS_TOKEN}"]` 时发出去
的就是那串字符,引擎回了 401,抓取一直红而配置看起来完全正常。

所以两条判据:抓取作业的令牌从文件读;compose 里那个文件真的由同一个变量写出。
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PROMETHEUS = ROOT / "deploy/alertmanager/prometheus.yml"
COMPOSE = ROOT / "deploy/alertmanager/docker-compose.yml"


def _gwei_job() -> dict:
    config = yaml.safe_load(PROMETHEUS.read_text(encoding="utf-8"))
    job = next(item for item in config["scrape_configs"] if item.get("job_name") == "gwei")
    return job


def test_the_scrape_header_comes_from_a_file_not_an_unexpanded_variable():
    headers = _gwei_job()["http_headers"]
    token = headers["X-Gwei-Token"]
    assert token.get("files"), "令牌要从文件读:http_headers 的 values 不展开 $VAR"
    assert not token.get("values"), "values 里写 ${...} 只会把字面量发出去"
    assert "GWEI_METRICS_TOKEN" not in str(token["files"])


def test_the_prometheus_service_writes_that_file_from_the_same_variable():
    service = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]["prometheus"]
    path = _gwei_job()["http_headers"]["X-Gwei-Token"]["files"][0]
    script = service["entrypoint"][2].replace("$$", "$")
    assert "GWEI_METRICS_TOKEN" in service["environment"]
    assert f"> {path}" in script
    assert "GWEI_METRICS_TOKEN" in script
