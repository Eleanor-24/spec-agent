"""极简迁移器（约 50 行）。

为什么不用 Alembic：
  - 它强依赖 SQLAlchemy，而本项目用裸 psycopg + 原生 SQL（向量检索必须手写 SQL）；
  - 迁移文件写成纯 SQL，与工具解耦，将来想换 Alembic / Flyway 只需包一层壳。

它做了三件事，每件都能在面试里讲：
  1. 版本表 schema_version 记录已执行的迁移；
  2. 每个迁移单独一个事务 —— 失败整条回滚，绝不留半张表；
  3. 记录 checksum —— 迁移文件被人改过能立刻发现（防漂移）。
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)

_VERSION_TABLE = """
CREATE TABLE IF NOT EXISTS schema_version (
    version    TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    checksum   TEXT NOT NULL
)
"""


def _checksum(sql: str) -> str:
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()[:12]


async def migrate(pool: AsyncConnectionPool, migrations_dir: Path) -> list[str]:
    """按文件名顺序执行未应用的迁移，返回本次执行的版本号列表。"""
    applied_now: list[str] = []
    files = sorted(Path(migrations_dir).glob("*.sql"))
    if not files:
        logger.warning("迁移目录为空: %s", migrations_dir)
        return applied_now

    async with pool.connection() as conn:
        await conn.execute(_VERSION_TABLE)
        cur = await conn.execute("SELECT version, checksum FROM schema_version")
        done = {row[0]: row[1] for row in await cur.fetchall()}

        for path in files:
            version = path.stem
            sql = path.read_text(encoding="utf-8")

            if version in done:
                if done[version] != _checksum(sql):
                    # 不自动修复，只告警：说明有人改过已上线的迁移
                    logger.error(
                        "迁移文件在校验后被修改！version=%s expected=%s actual=%s",
                        version, done[version], _checksum(sql),
                    )
                continue

            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_version (version, checksum) VALUES (%s, %s)",
                    (version, _checksum(sql)),
                )
            applied_now.append(version)
            logger.info("迁移已应用 version=%s", version)

    return applied_now


async def current_version(pool: AsyncConnectionPool) -> str | None:
    async with pool.connection() as conn:
        await conn.execute(_VERSION_TABLE)
        cur = await conn.execute(
            "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
        )
        row = await cur.fetchone()
        return row[0] if row else None
