# tests/test_integration/test_plugin_settings_migration.py
"""plugin_settings 从 (scope,key) 旧表升级,不删配置。"""

from __future__ import annotations

import asyncio
import importlib

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from engine.shared.settings_store import DbSettingsStore, ensure_schema


def _legacy_engine(tmp_path):
    return create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'legacy-settings.db'}")


def test_legacy_table_is_upgraded_in_place_and_is_idempotent(tmp_path, monkeypatch):
    async def scenario():
        sqlite = _legacy_engine(tmp_path)
        async with sqlite.begin() as conn:
            await conn.execute(
                text(
                    "CREATE TABLE plugin_settings ("
                    "scope VARCHAR(64) NOT NULL, "
                    "key VARCHAR(64) NOT NULL, "
                    "value TEXT NOT NULL, "
                    "updated_at VARCHAR(40) NOT NULL, "
                    "updated_by VARCHAR(64) NOT NULL, "
                    "PRIMARY KEY (scope, key))"
                )
            )
            await conn.execute(
                text("CREATE INDEX ix_plugin_settings_scope ON plugin_settings (scope)")
            )
            await conn.execute(
                text(
                    "INSERT INTO plugin_settings VALUES "
                    "('release', 'mode', 'compose', '2026-01-01', 'test'), "
                    "('llm', 'model', 'old-model', '2026-01-01', 'test')"
                )
            )

        db_module = importlib.import_module("engine.db.engine")
        monkeypatch.setattr(db_module, "engine", sqlite)
        await ensure_schema()
        await ensure_schema()  # 重启只检查,不再次重建

        async with sqlite.begin() as conn:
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
                )["constrained_columns"]
            )
            indexes = await conn.run_sync(
                lambda sync: inspect(sync).get_indexes("plugin_settings")
            )
            result = await conn.execute(
                text("SELECT tenant, scope, key, value FROM plugin_settings ORDER BY scope")
            )
            rows = result.mappings().all()

        assert {"tenant", "scope", "key"} <= columns
        assert primary_key == ["tenant", "scope", "key"]
        scope_index = next(index for index in indexes if index["name"] == "ix_plugin_settings_scope")
        assert scope_index["column_names"] == ["tenant", "scope"]
        assert [dict(row) for row in rows] == [
            {"tenant": "", "scope": "llm", "key": "model", "value": "old-model"},
            {"tenant": "", "scope": "release", "key": "mode", "value": "compose"},
        ]

        factory = async_sessionmaker(sqlite, expire_on_commit=False)
        store = DbSettingsStore(session_factory=factory)
        loaded = await store.load()
        assert loaded[""]["release"]["mode"] == "compose"
        assert loaded[""]["llm"]["model"] == "old-model"
        await store.put("release", {"mode": "off"}, tenant="acme", by="test")
        assert (await store.load())["acme"]["release"]["mode"] == "off"
        assert await store.delete("release", "mode") is True
        assert "release" not in (await store.load())[""]
        await sqlite.dispose()

    asyncio.run(scenario())


def test_a_fresh_database_still_gets_the_current_table(tmp_path, monkeypatch):
    async def scenario():
        sqlite = _legacy_engine(tmp_path)
        db_module = importlib.import_module("engine.db.engine")
        monkeypatch.setattr(db_module, "engine", sqlite)

        await ensure_schema()

        async with sqlite.begin() as conn:
            primary_key = list(
                (
                    await conn.run_sync(
                        lambda sync: inspect(sync).get_pk_constraint("plugin_settings")
                    )
                )["constrained_columns"]
            )
        assert primary_key == ["tenant", "scope", "key"]
        store = DbSettingsStore(session_factory=async_sessionmaker(sqlite))
        assert await store.load() == {}
        await sqlite.dispose()

    asyncio.run(scenario())
