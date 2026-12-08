"""灌库 CLI。

用法：
    python -m scripts.ingest              # 全量灌库
    python -m scripts.ingest --stats      # 只看当前库里的统计

退出码：0 全部成功 / 2 部分成功 / 1 失败（方便 CI 里判断）
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from app.compat import ensure_selector_loop
from app.config import get_settings
from app.db.migrate import migrate
from app.db.pool import close_pool, init_pool
from app.knowledge.ingest import ingest_all, rebuild_bm25
from app.llm.client import LLMClient
from app.obs.logging import setup_logging


async def _stats() -> int:
    pool = await init_pool(get_settings())
    try:
        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT doc_code, doc_name, chunk_count FROM documents ORDER BY doc_code"
            )
            rows = await cur.fetchall()
    finally:
        await close_pool()

    if not rows:
        print("知识库为空，先执行 python -m scripts.ingest")
        return 0
    total = 0
    for code, name, count in rows:
        total += count
        print(f"{code:<12} {name:<40} {count:>6} chunks")
    print(f"{'合计':<12} {'':<40} {total:>6} chunks")
    return 0


async def _ingest() -> int:
    settings = get_settings()
    setup_logging(settings.log_level)
    pool = await init_pool(settings)
    llm = LLMClient(settings)
    try:
        applied = await migrate(pool, settings.migrations_dir)
        if applied:
            print(f"已应用迁移: {', '.join(applied)}")

        manifest = await ingest_all(settings, pool, llm)
        index = await rebuild_bm25(pool)
        manifest["bm25_chunks"] = index.doc_count
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return {"ok": 0, "partial": 2, "failed": 1}[manifest["status"]]
    finally:
        await llm.close()
        await close_pool()


def main() -> None:
    parser = argparse.ArgumentParser(description="灌库 / 查看统计")
    parser.add_argument("--stats", action="store_true", help="只打印统计")
    args = parser.parse_args()
    ensure_selector_loop()
    code = asyncio.run(_stats() if args.stats else _ingest())
    sys.exit(code)


if __name__ == "__main__":
    main()
