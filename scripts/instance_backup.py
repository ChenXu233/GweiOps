#!/usr/bin/env python3
"""实例备份与恢复的命令行入口。

    python scripts/instance_backup.py export --out backup.json
    python scripts/instance_backup.py restore --from backup.json

`engine/backup/instance.py` 早就写完了导出与导入(自描述行数据、密钥换摘要、
主键冲突跳过),但没人能触发它:它只被用例调用过。一份"能读、能写、但没有入口"
的备份能力,在真正需要它的那个夜里等于不存在。

两条命令都不需要应用跑起来:自己连 `DATABASE_URL`,自己开会话。恢复要求目标库
已经跑过迁移(`alembic upgrade head`),这里不替人建表 —— 建表是迁移的事。

出口有几句话必须说清楚:

- 备份里有**被抹掉的密钥摘要**,不是原值。恢复之后那些项要人重新填。
- 恢复是幂等的:主键冲突的行跳过并计数。重导一次不会长出第二份数据。
- 连不上库、文件不对、格式不认,都给非零退出码并说人话,而不是抛一段栈。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _database_url(explicit: str) -> str:
    url = explicit or os.environ.get("DATABASE_URL") or ""
    if not url:
        raise ValueError("没有库地址:用 --database-url 或环境变量 DATABASE_URL 给一个")
    # asyncpg 是引擎在用的驱动;给的是同步写法时补上,别为此要求两台不同的库。
    if url.startswith("postgresql://") or url.startswith("postgres://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1).replace(
            "postgres://", "postgresql+asyncpg://", 1
        )
    return url


async def _export(url: str, out: Path) -> dict:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from engine.backup.instance import export_instance

    engine = create_async_engine(url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            payload = await export_instance(session)
    finally:
        await engine.dispose()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "out": str(out),
        "tables": {name: len(rows) for name, rows in payload["tables"].items()},
        "redacted_settings": payload["redacted_settings"],
    }


async def _restore(url: str, source: Path) -> dict:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from engine.backup.instance import import_instance

    payload = json.loads(source.read_text(encoding="utf-8"))
    engine = create_async_engine(url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            return await import_instance(session, payload)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="实例备份与恢复")
    parser.add_argument("--database-url", default="", help="留空读 DATABASE_URL")
    sub = parser.add_subparsers(dest="command", required=True)

    export = sub.add_parser("export", help="把实例导成一份 JSON")
    export.add_argument("--out", required=True, type=Path)
    restore = sub.add_parser("restore", help="把一份 JSON 写回实例(幂等)")
    restore.add_argument("--from", dest="source", required=True, type=Path)

    args = parser.parse_args(argv)
    try:
        url = _database_url(args.database_url)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    try:
        if args.command == "export":
            result = asyncio.run(_export(url, args.out))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if result["redacted_settings"]:
                print(
                    f"提醒:{result['redacted_settings']} 项配置的密钥在备份里只留了摘要,"
                    "恢复之后要重新填。",
                    file=sys.stderr,
                )
            return 0
        result = asyncio.run(_restore(url, args.source))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        skipped = sum(result["skipped"].values())
        if skipped:
            print(f"跳过 {skipped} 行(主键已存在,恢复是幂等的)", file=sys.stderr)
        return 0
    except FileNotFoundError as exc:
        print(f"找不到这份备份:{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - 连不上库与格式不对是最常见的两种
        print(f"{args.command} 失败:{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
