# engine/api/routes/metrics.py
"""指标的两个出口:给人看的 JSON 快照,给 Prometheus 抓的文本。

同一个收集器,两份口径不各写一遍数字(见 `engine/shared/metrics.py`)。

- `GET /api/metrics`  —— 前端与插件卡片读的快照,可按前缀过滤。
- `GET /api/metrics/prometheus` —— 文本格式(0.0.4),抓取端直接解析。
  没有这一条,这平台自己的数就只能靠人点开页面看,而那正是"运维平台自己
  不可观测"的样子:被它运维的系统都在 Prometheus 里,它自己不在。
"""

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse

from engine.api.schemas import MetricDTO
from engine.plugin_manager.bundle import CORE_VERSION
from engine.shared.metrics import metrics

router = APIRouter()


@router.get("/api/metrics")
async def list_metrics(prefix: str = Query("")) -> list[MetricDTO]:
    """指标快照(当前值),供插件页面经桥只读拉取。"""
    rows = metrics.snapshot(prefix=prefix or None)
    return [MetricDTO(name=m.name, labels=m.labels, value=m.value) for m in rows]


@router.get(
    "/api/metrics/prometheus",
    response_class=PlainTextResponse,
    responses={200: {"content": {"text/plain": {}}}},
)
async def prometheus_metrics() -> PlainTextResponse:
    """Prometheus 文本口径。`gwei_instance_info` 带上核心版本,便于分辨部署。"""
    body = metrics.render_prometheus({"version": CORE_VERSION})
    return PlainTextResponse(body, media_type="text/plain; version=0.0.4; charset=utf-8")
