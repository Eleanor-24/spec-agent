"""PostgreSQL 连接池。

为什么必须用池：
  1. 每次请求新建连接 = 一次 TCP + 一次认证，几十毫秒起步；
  2. 单条全局连接 + 锁 = 所有查询串行，并发直接被压成 1；
  3. 池带 pre_ping，数据库重启/断连后能自愈，单连接做不到。

注意 psycopg_pool 3.2 之后禁止在构造函数里 open，必须 open=False + await open()。
"""
from __future__ import annotations

import logging

from psycopg_pool import AsyncConnectionPool

from app.config import Settings

logger = logging.getLogger(__name__)

_pool: AsyncConnectionPool | None = None


async def init_pool(settings: Settings) -> AsyncConnectionPool:
    global _pool
    if _pool is not None:
        return _pool
    _pool = AsyncConnectionPool(
        conninfo=settings.pg_dsn,
        min_size=settings.pg_pool_min,
        max_size=settings.pg_pool_max,
        timeout=settings.pg_pool_timeout_s,
        open=False,
        # 取连接前探活：数据库重启后第一条请求不会直接报错
        check=AsyncConnectionPool.check_connection,
    )
    await _pool.open(wait=True, timeout=10)
    logger.info(
        "连接池就绪 min=%s max=%s", settings.pg_pool_min, settings.pg_pool_max
    )
    return _pool


def get_pool() -> AsyncConnectionPool:
    if _pool is None:
        raise RuntimeError("连接池尚未初始化：应在 lifespan 里调用 init_pool()")
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("连接池已关闭")
