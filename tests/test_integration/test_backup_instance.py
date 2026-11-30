# tests/test_integration/test_backup_instance.py
"""9.24:实例备份、恢复与密钥脱敏。

这条测试连的是真库:备份的价值全在"换一台机器还能读",mock 出来的行说明不了这件事。
"""

from __future__ import annotations

import asyncio
import os
import sys

# Windows 的默认事件循环跑不了 psycopg 的异步连接。
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("GWEI_TEST_DATABASE_URL"),
    reason="需要 GWEI_TEST_DATABASE_URL 指向可写的 Postgres",
)


def test_export_covers_config_plugins_resources_workflows_and_ledger():
    from engine.backup.instance import BACKUP_TABLES, export_instance
    from engine.db import async_session_factory

    async def run():
        async with async_session_factory() as session:
            return await export_instance(session)

    payload = asyncio.run(run())
    assert payload["format"] == "gweiops-instance/1"
    tables = payload["tables"]
    # 判据点名的五类,每一类都得在里面
    for name in ("plugin_settings", "resources", "resource_relations", "projects", "change_events"):
        assert name in tables, f"备份里没有 {name}"
    assert set(tables) == set(BACKUP_TABLES)


def test_secrets_never_appear_in_the_backup_in_clear():
    from engine.backup.instance import export_instance, redact
    from engine.db import async_session_factory

    secret = "sk-live-this-must-not-leak-0001"
    assert secret not in redact(secret)
    assert redact(secret).startswith("<redacted:")
    # 同样的输入给同样的摘要:恢复的人能靠它核对"是不是原来那一项"
    assert redact(secret) == redact(secret)

    async def run():
        async with async_session_factory() as session:
            return await export_instance(session)

    payload = asyncio.run(run())
    for row in payload["tables"].get("plugin_settings", []):
        key = str(row.get("key") or "").lower()
        if any(marker in key for marker in ("secret", "token", "password", "api_key")):
            assert str(row.get("value") or "").startswith("<redacted:") or not row.get("value")


def test_import_is_idempotent():
    from engine.backup.instance import export_instance, import_instance

    async def run():
        # 自己开一个引擎:模块级那个连接池已经被别的测试绑在旧事件循环上了。
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        engine = create_async_engine(os.environ["GWEI_TEST_DATABASE_URL"])
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            payload = await export_instance(session)
        async with factory() as session:
            first = await import_instance(session, payload)
        async with factory() as session:
            second = await import_instance(session, payload)
        await engine.dispose()
        return payload, first, second

    payload, first, second = asyncio.run(run())
    # 第一次导进同一个库:全撞主键,一行不写
    assert sum(first["written"].values()) == 0
    # 第二次也一样 —— 幂等不是"能跑",是"跑多少次结果一样"
    assert second["written"] == first["written"]
    assert sum(second["skipped"].values()) == sum(first["skipped"].values())
    # 数据本身没被备份覆盖
    assert sum(len(rows) for rows in payload["tables"].values()) > 0


def test_import_rejects_an_unknown_format():
    from engine.backup.instance import import_instance
    from engine.db import async_session_factory

    async def run():
        async with async_session_factory() as session:
            await import_instance(session, {"format": "something-else", "tables": {}})

    with pytest.raises(ValueError):
        asyncio.run(run())


def test_restore_into_a_fresh_instance_keeps_permissions_and_references():
    """备份的价值在"换一台机器还能用"。

    这里真的建一个空库、跑完迁移、把备份导进去,然后核对:人和角色都在、
    角色引用没断、账本行数对得上。
    """
    import subprocess

    import sqlalchemy as sa

    from engine.backup.instance import export_instance, import_instance

    fresh = "postgresql+psycopg://gwei:gwei@127.0.0.1:5432/gwei_restore_check"

    async def export():
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        engine = create_async_engine(os.environ["GWEI_TEST_DATABASE_URL"])
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            payload = await export_instance(session)
        await engine.dispose()
        return payload

    payload = asyncio.run(export())

    admin = sa.create_engine("postgresql+psycopg://gwei:gwei@127.0.0.1:5432/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(sa.text("drop database if exists gwei_restore_check"))
        conn.execute(sa.text("create database gwei_restore_check"))
    admin.dispose()

    env = {**os.environ, "DATABASE_URL": fresh}
    # alembic 的异步引擎在 Windows 上默认拿 ProactorEventLoop,psycopg 不认;
    # 在子进程里先换成 Selector 再跑迁移。
    done = subprocess.run(
        [
            "python",
            "-c",
            "import asyncio, sys; "
            "asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy()); "
            "from alembic.config import main; "
            "sys.argv = ['alembic', '-c', 'engine/alembic.ini', 'upgrade', 'head']; "
            "main()",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    assert done.returncode == 0, done.stderr[-600:]

    async def restore():
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        engine = create_async_engine(fresh)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            result = await import_instance(session, payload)
        await engine.dispose()
        return result

    result = asyncio.run(restore())

    restored = sa.create_engine(fresh)
    with restored.connect() as conn:
        def count(table: str) -> int:
            return conn.execute(sa.text(f"select count(*) from {table}")).scalar_one()

        # 人和权限跟着搬过去了
        assert count("persons") == len(payload["tables"]["persons"])
        assert count("memberships") == len(payload["tables"]["memberships"])
        assert count("user_roles") == len(payload["tables"]["user_roles"])
        # 账本行数对得上:备份里的每一条都落下来了
        assert count("change_events") == len(payload["tables"]["change_events"])
        # 引用没断:每一条成员关系都指向存在的人和存在的工作区
        orphan = conn.execute(
            sa.text(
                "select count(*) from memberships m "
                "left join persons p on p.id = m.person_id "
                "left join tenants t on t.id = m.tenant_id "
                "where p.id is null or t.id is null"
            )
        ).scalar_one()
        assert orphan == 0
    restored.dispose()
    assert sum(result["written"].values()) > 0
