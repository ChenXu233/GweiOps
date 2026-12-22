# engine/api/routes/health.py
"""存活探针:库通不通要真去问一次,版本要说得出真实的那个。

`/api/health` 是 docker healthcheck、`depends_on: service_healthy`、部署脚本
的判据与控制台顶栏「在线」共同的依据。它若只回一个常量,库挂了、DBOS 没起
也是 healthy —— 探针不说实话,比没有探针更糟。

判据只有两条:

- **库**:`SELECT 1` 真的跑通才算。连不上就 `unhealthy` 并说明是哪一步,
  探针本身不抛。响应体说原因,HTTP 状态码说结论:库不通回 503 ——
  docker healthcheck、`curl -sf` 与部署脚本都只看退出码,只看响应体的
  探针在它们眼里永远是好的。
- **版本**:从 `CORE_VERSION` 读,不在这里再写一遍字面量。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Response

from engine.api.schemas import HealthDTO
from engine.plugin_manager.bundle import CORE_VERSION

router = APIRouter()
logger = logging.getLogger(__name__)

HEALTHY = "healthy"
UNHEALTHY = "unhealthy"


# 探针自己的耐心。部署脚本 curl 的 max-time 是 3 秒:探针比它更早收口,
# 才分得清"库不通"与"探针把请求挂住了"。
PROBE_TIMEOUT_S = 2.0


async def check_database() -> tuple[bool, str]:
    """库通不通。连不上返回 (False, 一句人话),不往下抛。"""
    import asyncio

    from sqlalchemy import text

    from engine.db.engine import async_session_factory

    async def probe() -> None:
        async with async_session_factory() as session:
            await session.execute(text("SELECT 1"))

    try:
        await asyncio.wait_for(probe(), timeout=PROBE_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("健康检查:库在 %.1f 秒内没有应答", PROBE_TIMEOUT_S)
        return False, "数据库在探针时限内没有应答"
    except Exception as exc:  # noqa: BLE001 - 探针要回一个结论,不是把异常甩给调用方
        logger.warning("健康检查:库不通(%s)", exc)
        return False, f"数据库不可达:{type(exc).__name__}"
    return True, ""


@router.get("/api/health")
async def health_check(response: Response = None) -> HealthDTO:  # type: ignore[assignment]
    """库通 = 200,库不通 = 503。

    `response` 有默认值是给进程内的调用方(bootstrap)留的:它只要那份 DTO,
    不关心状态码。走 HTTP 时由 FastAPI 注入 Response,把结论落在状态码上。
    """
    ok, reason = await check_database()
    if not ok and response is not None:
        response.status_code = 503
    return HealthDTO(
        status=HEALTHY if ok else UNHEALTHY,
        version=CORE_VERSION,
        database="ok" if ok else "unreachable",
        detail=reason,
    )
