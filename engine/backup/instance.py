# engine/backup/instance.py
"""实例备份、恢复与升级前的快照。

备份要能被"另一台机器"读懂,所以它是**自描述的行数据**:表名、列名、值都在里面,
不依赖当前版本的 ORM 映射。恢复时按列名写回,少一列多一列都能报得清楚。

两件事不能忘:

1. **密钥不明文落备份**。配置里的 secret 值替换成它的摘要,恢复时人得重新填;
   留着摘要是因为"这一项原来有没有值"本身是信息,不能一概抹平成空。
2. **恢复要幂等**。同一条备份导两次不该长出两份数据 —— 主键冲突就跳过并报告。
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

FORMAT = "gweiops-instance/1"

# 备份哪些表。判据要的是:配置、插件安装记录、资源关系、工作流与账本。
# 工作流的状态在 DBOS 自己的库里,这里备份的是"工作流读写的那些业务事实"。
BACKUP_TABLES = (
    "tenants",
    "persons",
    "memberships",
    "roles",
    "user_roles",
    "resources",
    "resource_relations",
    "projects",
    # 项目级的值(可见性 / 默认发布参数 / 凭据清单)与租户的插件启停决定:
    # 少了这两张,恢复出来的实例不是同一份 —— 项目对外可见了、插件全开了。
    "project_settings",
    "plugin_tenancy",
    "plugin_settings",
    # 凭据对象:调过就没了比恢复失败更难查(密钥要重新签、邀请要重发)。
    "api_keys",
    "invitations",
    "external_identities",
    "issues",
    "change_events",
    "incidents",
    "quota_usage",
)

# 这些名字里的值算密钥:进备份之前换成摘要。
SECRET_MARKERS = ("secret", "token", "password", "private_key", "api_key", "credential")


def _is_secret(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in SECRET_MARKERS)


def redact(value: str) -> str:
    """把密钥换成一个可核对的摘要。

    留摘要而不是留空:空值和"有值但被抹掉"是两件事,恢复的人需要知道原来填过。
    摘要本身不能还原出原文。
    """
    if not value:
        return ""
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
    return f"<redacted:{digest}>"


def _jsonable(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


async def export_instance(session: AsyncSession) -> dict[str, Any]:
    tables: dict[str, list[dict[str, Any]]] = {}
    for name in BACKUP_TABLES:
        rows = (await session.execute(text(f"select * from {name}"))).mappings().all()
        tables[name] = [{key: _jsonable(value) for key, value in row.items()} for row in rows]

    # 密钥只留摘要。这一条在导出侧做,不在导入侧——备份文件本身就是可能被拿走的东西。
    redacted = 0
    for row in tables.get("plugin_settings", []):
        if _is_secret(str(row.get("key") or "")):
            row["value"] = redact(str(row.get("value") or ""))
            redacted += 1

    return {
        "format": FORMAT,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "redacted_settings": redacted,
        "tables": tables,
    }


async def _table_of(session: AsyncSession, name: str):
    """反射一张表。列类型要拿来绑定参数,不能靠猜。"""
    from sqlalchemy import MetaData, Table

    def reflect(sync_conn):
        return Table(name, MetaData(), autoload_with=sync_conn)

    return await session.run_sync(lambda sync_session: reflect(sync_session.connection()))


async def import_instance(session: AsyncSession, payload: dict[str, Any]) -> dict[str, Any]:
    """把备份写回一个实例。

    先校验格式,再按表写。恢复是**幂等**的:主键已存在就跳过并计入 `skipped`,
    这样"导一半失败再重导"不会长出重复数据。
    """
    if payload.get("format") != FORMAT:
        raise ValueError(f"不认识的备份格式:{payload.get('format')!r}")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise ValueError("备份里没有 tables")

    written: dict[str, int] = {}
    skipped: dict[str, int] = {}
    for name in BACKUP_TABLES:
        rows = tables.get(name) or []
        if not isinstance(rows, list):
            raise ValueError(f"{name} 的行不是列表")
        inserted = 0
        duplicated = 0
        # 用反射出来的表对象插入,而不是拼 SQL 字符串:JSONB、时间戳这些列需要
        # 类型信息才能正确绑定,字符串拼出来的语句会把它们当成普通文本。
        table = await _table_of(session, name)
        for row in rows:
            if not isinstance(row, dict) or not row:
                raise ValueError(f"{name} 里有一条不是映射")
            # 用 RETURNING 判断到底写没写:ON CONFLICT DO NOTHING 下的 rowcount
            # 不可靠(有的驱动给 -1),拿它当"写成功了"会把跳过的也算成新增。
            primary = [column.name for column in table.primary_key.columns]
            statement = pg_insert(table).on_conflict_do_nothing()
            if primary:
                statement = statement.returning(*[table.c[name] for name in primary])
            written_row = (await session.execute(statement, row)).first()
            if written_row is not None:
                inserted += 1
            else:
                duplicated += 1
        written[name] = inserted
        skipped[name] = duplicated
    await session.commit()
    return {"written": written, "skipped": skipped}
