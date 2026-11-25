"""From repository root: python -m scripts.import_bill_demo [--apply]."""
import argparse
import asyncio
import json
import os


async def apply():
    if not os.getenv("DATABASE_URL"):
        raise SystemExit("导入需要显式设置 DATABASE_URL；Docker 中请使用现有 backend 容器。")
    from backend.app.database.connection import AsyncSessionLocal, close_db
    from backend.app.services.bank.bill_demo import import_history
    try:
        async with AsyncSessionLocal() as db:
            async with db.begin():
                result = await import_history(db)
            print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        await close_db()


def main():
    parser = argparse.ArgumentParser(description="预览或一次性导入虚构账单演示数据（默认只预览）")
    parser.add_argument("--apply", action="store_true", help="导入明确配置的现有数据库")
    if parser.parse_args().apply:
        asyncio.run(apply())
    else:
        from backend.app.services.bank.bill_demo import preview_history
        print(json.dumps(preview_history(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
