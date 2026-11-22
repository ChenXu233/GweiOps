# engine/shared/settings_store.py
"""配置值的落库层 —— 让"填一次"能活过重启,并且按租户分开。

和账本、事故一样两个后端:db 默认,file 给演示与离线调试。选哪个由同一个开关决定。
读回来的是 {租户: {scope: {键: 值}}};租户为空串是公共值。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

GLOBAL_TENANT = ""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@runtime_checkable
class SettingsStore(Protocol):
    async def load(self) -> dict[str, dict[str, dict[str, str]]]: ...

    async def put(
        self, scope: str, values: dict[str, str], by: str = "", tenant: str = ""
    ) -> dict[str, str]: ...

    async def delete(self, scope: str, key: str, tenant: str = "") -> bool: ...


class JsonlSettingsStore:
    """一个 JSON 文件装全部租户与 scope。只配演示与离线调试。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _read(self) -> dict[str, dict[str, dict[str, str]]]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return {}

    def _write(self, data: dict[str, dict[str, dict[str, str]]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
        )

    async def load(self) -> dict[str, dict[str, dict[str, str]]]:
        return self._read()

    async def put(
        self, scope: str, values: dict[str, str], by: str = "", tenant: str = ""
    ) -> dict[str, str]:
        data = self._read()
        bucket = data.setdefault(tenant or GLOBAL_TENANT, {}).setdefault(scope, {})
        for key, value in values.items():
            bucket[str(key)] = str(value)
        self._write(data)
        return dict(bucket)

    async def delete(self, scope: str, key: str, tenant: str = "") -> bool:
        data = self._read()
        bucket_tenant = data.get(tenant or GLOBAL_TENANT, {})
        bucket = bucket_tenant.get(scope)
        if not bucket or str(key) not in bucket:
            return False
        bucket.pop(str(key))
        if not bucket:
            bucket_tenant.pop(scope, None)
        if not bucket_tenant:
            data.pop(tenant or GLOBAL_TENANT, None)
        self._write(data)
        return True


class DbSettingsStore:
    def __init__(self, session_factory: Any = None) -> None:
        if session_factory is None:
            from engine.db.engine import async_session_factory

            session_factory = async_session_factory
        self._session_factory = session_factory

    async def load(self) -> dict[str, dict[str, dict[str, str]]]:
        from sqlalchemy import select

        from engine.db.models.plugin_setting import PluginSetting

        async with self._session_factory() as session:
            rows = (await session.execute(select(PluginSetting))).scalars().all()
        out: dict[str, dict[str, dict[str, str]]] = {}
        for row in rows:
            out.setdefault(row.tenant, {}).setdefault(row.scope, {})[row.key] = row.value
        return out

    async def put(
        self, scope: str, values: dict[str, str], by: str = "", tenant: str = ""
    ) -> dict[str, str]:
        from sqlalchemy import select

        from engine.db.models.plugin_setting import PluginSetting

        tenant = tenant or GLOBAL_TENANT
        stamp = _now()
        async with self._session_factory() as session:
            existing = {
                row.key: row
                for row in (
                    await session.execute(
                        select(PluginSetting).where(
                            PluginSetting.tenant == tenant,
                            PluginSetting.scope == scope,
                        )
                    )
                )
                .scalars()
                .all()
            }
            for key, value in values.items():
                row = existing.get(str(key))
                if row is None:
                    session.add(
                        PluginSetting(
                            tenant=tenant,
                            scope=scope,
                            key=str(key),
                            value=str(value),
                            updated_at=stamp,
                            updated_by=by,
                        )
                    )
                else:
                    row.value = str(value)
                    row.updated_at = stamp
                    row.updated_by = by
            await session.commit()
        return {
            **{key: row.value for key, row in existing.items()},
            **{str(k): str(v) for k, v in values.items()},
        }

    async def delete(self, scope: str, key: str, tenant: str = "") -> bool:
        from sqlalchemy import delete as sql_delete

        from engine.db.models.plugin_setting import PluginSetting

        async with self._session_factory() as session:
            result = await session.execute(
                sql_delete(PluginSetting).where(
                    PluginSetting.tenant == (tenant or GLOBAL_TENANT),
                    PluginSetting.scope == scope,
                    PluginSetting.key == str(key),
                )
            )
            await session.commit()
        return bool(result.rowcount)


def create_settings_store() -> SettingsStore:
    from engine.shared.config import config

    if config.settings.change_ledger_backend == "file":
        ledger = Path(config.settings.change_ledger_path)
        return JsonlSettingsStore(ledger.with_name("settings.json"))

    return DbSettingsStore()


async def _ensure_settings_index(connection) -> None:
    """索引也必须是 (tenant, scope);旧版只有 scope。"""
    from sqlalchemy import inspect, text

    expected = ["tenant", "scope"]
    indexes = await connection.run_sync(
        lambda sync: inspect(sync).get_indexes("plugin_settings")
    )
    for index in indexes:
        if index.get("name") == "ix_plugin_settings_scope" and index.get("column_names") == expected:
            return
    await connection.execute(text("DROP INDEX IF EXISTS ix_plugin_settings_scope"))
    await connection.execute(
        text("CREATE INDEX ix_plugin_settings_scope ON plugin_settings (tenant, scope)")
    )


async def _legacy_policy_exists(connection) -> bool:
    if connection.dialect.name != "postgresql":
        return False
    from sqlalchemy import text

    result = await connection.execute(
        text(
            "SELECT EXISTS(SELECT 1 FROM pg_policies "
            "WHERE schemaname = 'public' AND tablename = 'plugin_settings' "
            "AND policyname = 'tenant_isolation')"
        )
    )
    return bool(result.scalar_one())


async def _restore_settings_policy(connection) -> None:
    """只有旧表本来就有策略时才恢复,不能给未迁移的库提前加一道锁。"""
    from sqlalchemy import text

    from engine.db.tenancy import isolated_tables, visible

    expression = visible(isolated_tables()["plugin_settings"])
    await connection.execute(text("ALTER TABLE plugin_settings ENABLE ROW LEVEL SECURITY"))
    await connection.execute(text("ALTER TABLE plugin_settings FORCE ROW LEVEL SECURITY"))
    await connection.execute(
        text(
            "CREATE POLICY tenant_isolation ON plugin_settings "
            f"USING ({expression}) WITH CHECK ({expression})"
        )
    )


async def ensure_schema() -> None:
    """建表,并把 (scope,key) 旧表原地升级为 (tenant,scope,key)。

    旧配置全部归到公共租户空串。重建在一个事务内完成,重复启动只检查形状,
    不要求管理员先删表,也不改变任何已有配置的含义。
    """
    from sqlalchemy import Column, MetaData, PrimaryKeyConstraint, String, Table, Text, inspect, text

    from engine.db.engine import engine, reset_tenant, use_tenant
    from engine.db.models.plugin_setting import PluginSetting

    # 如果旧表已经有 RLS,读取与搬迁必须显式声明跨工作区。
    tenant_token = use_tenant("*")
    try:
        async with engine.begin() as conn:
            has_table = await conn.run_sync(
                lambda sync: inspect(sync).has_table("plugin_settings")
            )
            if not has_table:
                await conn.run_sync(
                    lambda sync: PluginSetting.__table__.create(sync, checkfirst=True)
                )
                return

            columns = {
                column["name"]
                for column in await conn.run_sync(
                    lambda sync: inspect(sync).get_columns("plugin_settings")
                )
            }
            primary_key = list(
                (
                    await conn.run_sync(
                        lambda sync: inspect(sync).get_pk_constraint("plugin_settings")
                    )
                ).get("constrained_columns")
                or []
            )
            expected = ["tenant", "scope", "key"]
            if "tenant" in columns and primary_key == expected:
                await _ensure_settings_index(conn)
                return

            had_policy = await _legacy_policy_exists(conn)
            temporary = Table(
                "_gwei_plugin_settings_upgrade",
                MetaData(),
                Column("tenant", String(64), nullable=False, default=""),
                Column("scope", String(64), nullable=False),
                Column("key", String(64), nullable=False),
                Column("value", Text, nullable=False, default=""),
                Column("updated_at", String(40), nullable=False, default=""),
                Column("updated_by", String(64), nullable=False, default=""),
                PrimaryKeyConstraint("tenant", "scope", "key", name="pk_plugin_settings"),
            )
            await conn.run_sync(lambda sync: temporary.drop(sync, checkfirst=True))
            await conn.run_sync(lambda sync: temporary.create(sync))
            tenant_value = "COALESCE(tenant, '')" if "tenant" in columns else "''"
            await conn.execute(
                text(
                    "INSERT INTO _gwei_plugin_settings_upgrade "
                    "(tenant, scope, key, value, updated_at, updated_by) "
                    f"SELECT {tenant_value}, scope, key, value, updated_at, updated_by "
                    "FROM plugin_settings"
                )
            )
            await conn.execute(text("DROP TABLE plugin_settings"))
            await conn.execute(
                text("ALTER TABLE _gwei_plugin_settings_upgrade RENAME TO plugin_settings")
            )
            await _ensure_settings_index(conn)
            if had_policy:
                await _restore_settings_policy(conn)
    finally:
        reset_tenant(tenant_token)


__all__ = [
    "SettingsStore",
    "JsonlSettingsStore",
    "DbSettingsStore",
    "create_settings_store",
    "ensure_schema",
    "GLOBAL_TENANT",
]
