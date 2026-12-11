"""问答结果缓存（Redis）。

设计取舍（三条，都是有原因的）：

1. **只缓存单轮问题**：多轮回答依赖历史，同一个问题在不同上下文里答案不同，
   缓存了就会串味。所以「有历史」的请求一律 bypass。

2. **只缓存"干净"的答案**：`status == ok` 且没有跨规范冲突。
   降级的答案（数字没通过溯源）和带冲突的答案都不缓存——
   否则一次坏结果会被固化 7 天，用户会反复看到同一个"降级"。

3. **键里带语料版本**：重新灌库后 `documents` 表变化 → 版本变化 → 旧键自然失效。
   这比"灌库后遍历删 key"可靠得多（也不怕多实例部署时漏删）。

可用性：Redis 不可用时所有操作 fail-open，等价于"永远 miss"，
只是慢，不会让问答挂掉。缓存是优化，不是依赖。
"""
from __future__ import annotations

import hashlib
import json
import logging
import time

from app.config import Settings

logger = logging.getLogger(__name__)

_VERSION_TTL_S = 60.0


def build_key(namespace: str, question: str, scopes: list[str], top_k: int,
              version: str, role: str = "") -> str:
    """缓存键：问题 + 适用范围 + top_k + 语料版本 + 角色，缺一个都会串味。"""
    raw = "|".join([question.strip(), ",".join(sorted(scopes)), str(top_k), version, role])
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return f"{namespace}:qa:{digest}"


class AnswerCache:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = None
        self._broken_until = 0.0
        self._version: str = "unknown"
        self._version_at: float = 0.0

    # ---------- 生命周期 ----------

    async def connect(self) -> None:
        if not self._settings.cache_enabled:
            logger.info("缓存已关闭（CACHE_ENABLED=false）")
            return
        try:
            from redis.asyncio import from_url

            self._client = from_url(
                self._settings.redis_url,
                decode_responses=True,
                socket_timeout=0.5,
                socket_connect_timeout=0.5,
            )
            await self._client.ping()
            logger.info("缓存就绪 %s", self._settings.redis_url)
        except Exception as exc:  # noqa: BLE001
            self._client = None
            self._broken_until = time.time() + 60
            logger.warning("缓存不可用，退化为不缓存：%s", exc)

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:  # noqa: BLE001
                pass
            self._client = None

    # ---------- 语料版本 ----------

    async def corpus_version(self, pool) -> str:
        """语料版本 = 文档数 + 最近灌库时间。灌库后变化，旧键自然失效。

        documents 的主键是 doc_code，没有自增 id；ingested_at 在每次
        ON CONFLICT 更新时都会被 now() 刷新，所以用它做版本信号。
        """
        now = time.time()
        if now - self._version_at < _VERSION_TTL_S:
            return self._version
        try:
            async with pool.connection() as conn:
                cur = await conn.execute(
                    "SELECT count(*), max(ingested_at) FROM documents"
                )
                count, latest = await cur.fetchone()
            self._version = f"{count}-{latest.isoformat() if latest else 0}"
        except Exception:  # noqa: BLE001
            self._version = "unknown"
        self._version_at = now
        return self._version

    # ---------- 读写 ----------

    def _available(self) -> bool:
        return self._client is not None and time.time() >= self._broken_until

    async def get(self, key: str) -> dict | None:
        if not self._available():
            return None
        try:
            raw = await self._client.get(key)
        except Exception as exc:  # noqa: BLE001
            self._mark_broken(exc)
            return None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    async def set(self, key: str, payload: dict) -> None:
        if not self._available():
            return
        try:
            await self._client.set(
                key,
                json.dumps(payload, ensure_ascii=False),
                ex=self._settings.cache_ttl_s,
            )
        except Exception as exc:  # noqa: BLE001
            self._mark_broken(exc)

    def _mark_broken(self, exc: Exception) -> None:
        # 熔断 30 秒，避免 Redis 抖动时每个请求都等超时
        self._broken_until = time.time() + 30
        logger.warning("缓存读写失败，熔断 30s：%s", exc)


_cache: AnswerCache | None = None


def init_cache(settings: Settings) -> AnswerCache:
    global _cache
    _cache = AnswerCache(settings)
    return _cache


def get_cache() -> AnswerCache | None:
    return _cache
