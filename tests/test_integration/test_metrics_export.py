# tests/test_integration/test_metrics_export.py
"""指标不留历史,且能被 Prometheus 抓到。

两条主张:

1. **长跑不涨**。同一个序列记一千次,内存里还是一条 —— 不是"慢点涨",是不涨。
2. **文本格式能被真解析**。转义写错(反斜杠、引号、换行)会让整份抓取失败,
   而那种失败在页面上一点征兆都没有。
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from engine.shared.metrics import MetricsCollector


def test_repeated_writes_do_not_grow_series_count():
    collector = MetricsCollector()
    for _ in range(1000):
        collector.increment("gwei_probe_total", {"status": "ok"})
        collector.observe("gwei_probe_seconds", 0.25, {"model": "m"})
    # 两条序列:一条计数器、一条观测。记多少次都是这两条。
    assert collector.series_count() == 2
    assert collector.get_counter("gwei_probe_total", {"status": "ok"}) == 1000
    assert collector.observed("gwei_probe_seconds", {"model": "m"}) == (1000, 250.0)


def test_snapshot_is_the_current_value_not_a_history():
    collector = MetricsCollector()
    collector.set_gauge("gwei_workers", 3)
    collector.set_gauge("gwei_workers", 7)
    rows = collector.snapshot(prefix="gwei_workers")
    assert len(rows) == 1
    assert rows[0].value == 7


def test_observation_reports_mean_to_people_and_count_sum_to_prometheus():
    collector = MetricsCollector()
    collector.observe("gwei_call_seconds", 1.0)
    collector.observe("gwei_call_seconds", 3.0)
    # 给人看的是平均值:只有总和会让人把"慢一次"和"慢一百次"读成同一个数
    assert collector.snapshot(prefix="gwei_call_seconds")[0].value == 2.0
    text = collector.render_prometheus()
    assert "gwei_call_seconds_count 2" in text
    assert "gwei_call_seconds_sum 4" in text


def test_prometheus_text_escapes_what_would_break_the_scrape():
    collector = MetricsCollector()
    collector.increment("gwei_odd_total", {"note": 'a"b\\c\nd'})
    line = next(
        row for row in collector.render_prometheus().splitlines() if row.startswith("gwei_odd_total{")
    )
    assert '\\"' in line and "\\\\" in line and "\\n" in line
    # 换行被转义成两个字符,不是真的换行:真的换行会把一行拆成两条非法样本
    assert "\n" not in line


def test_counter_values_print_as_integers():
    collector = MetricsCollector()
    collector.increment("gwei_int_total")
    assert "gwei_int_total 1\n" in collector.render_prometheus()


def _client() -> TestClient:
    from engine.api.routes.metrics import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_prometheus_endpoint_serves_the_text_format():
    from engine.shared.metrics import metrics

    metrics.increment("gwei_export_probe_total", {"k": "v"})
    resp = _client().get("/api/metrics/prometheus")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert "version=0.0.4" in resp.headers["content-type"]
    assert "gwei_export_probe_total{k=\"v\"} 1" in resp.text
    assert "gwei_instance_info{version=" in resp.text


def test_json_snapshot_still_answers_the_same_numbers():
    from engine.shared.metrics import metrics

    metrics.increment("gwei_both_probe_total", {"k": "v"})
    json_rows = _client().get("/api/metrics", params={"prefix": "gwei_both_probe_total"}).json()
    text = _client().get("/api/metrics/prometheus").text
    assert json_rows and json_rows[0]["value"] == 1
    assert 'gwei_both_probe_total{k="v"} 1' in text
