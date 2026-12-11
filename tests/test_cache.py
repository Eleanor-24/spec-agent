"""缓存层测试：键的稳定性、失效条件、fail-open 行为。

不连真实 Redis：缓存是"优化"，它的正确性应该能在没有 Redis 的机器上被证明。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from app.cache import AnswerCache, build_key
from app.config import Settings


def test_key_is_stable_for_same_input() -> None:
    a = build_key("ns", "里表温差限值", ["通用", "一般地区"], 5, "5-100")
    b = build_key("ns", "里表温差限值", ["一般地区", "通用"], 5, "5-100")
    # 适用范围顺序不同（来自配置字符串的顺序）不应产生不同缓存键
    assert a == b


def test_key_changes_with_question() -> None:
    a = build_key("ns", "里表温差限值", ["通用"], 5, "5-100")
    b = build_key("ns", "浇筑温度限值", ["通用"], 5, "5-100")
    assert a != b


def test_key_changes_with_corpus_version() -> None:
    """重新灌库后版本变化，旧缓存必须自然失效，不能靠手动清 key。"""
    a = build_key("ns", "同一问题", ["通用"], 5, "5-100")
    b = build_key("ns", "同一问题", ["通用"], 5, "6-120")
    assert a != b


def test_key_changes_with_role() -> None:
    """不同角色的答案风格不同，不能互相命中缓存。"""
    a = build_key("ns", "同一问题", ["通用"], 5, "5-100", "default")
    b = build_key("ns", "同一问题", ["通用"], 5, "5-100", "auditor")
    assert a != b
    assert a == build_key("ns", "同一问题", ["通用"], 5, "5-100", "default")


def test_key_changes_with_scope_and_topk() -> None:
    base = build_key("ns", "问题", ["通用"], 5, "1-1")
    assert base != build_key("ns", "问题", ["通用", "严寒地区"], 5, "1-1")
    assert base != build_key("ns", "问题", ["通用"], 8, "1-1")


def test_key_namespaced() -> None:
    """同一台 Redis 可能被多个项目共用，键必须带命名空间。"""
    key = build_key("spec-agent", "问题", ["通用"], 5, "1-1")
    assert key.startswith("spec-agent:qa:")


class _Conn:
    def __init__(self, row) -> None:
        self._row = row

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    async def execute(self, *args, **kwargs):
        return self

    async def fetchone(self):
        return self._row


class _Pool:
    """只实现 corpus_version 用到的那一小块连接池接口。"""

    def __init__(self, row) -> None:
        self._row = row

    def connection(self) -> _Conn:
        return _Conn(self._row)


def test_corpus_version_changes_after_ingest() -> None:
    """灌库时间变了 → 版本跟着变；60s 内不重复查库。"""
    first = datetime(2026, 11, 1, tzinfo=timezone.utc)
    second = datetime(2026, 11, 2, tzinfo=timezone.utc)

    async def scenario() -> None:
        cache = AnswerCache(Settings(llm_api_key="x", embed_api_key="y"))
        v1 = await cache.corpus_version(_Pool((5, first)))
        assert v1 == f"5-{first.isoformat()}"

        # 60s TTL 内直接复用，不再打库
        v2 = await cache.corpus_version(_Pool((5, second)))
        assert v2 == v1

        # 模拟 60s TTL 到期后再查
        cache._version_at = 0.0
        v3 = await cache.corpus_version(_Pool((5, second)))
        assert v3 == f"5-{second.isoformat()}"

    asyncio.run(scenario())


def test_missing_redis_degrades_to_no_cache() -> None:
    """Redis 没连上（或已熔断）时：读返回 None，写不抛异常。"""
    cache = AnswerCache(Settings(llm_api_key="x", embed_api_key="y"))

    async def scenario() -> None:
        assert await cache.get("any") is None
        await cache.set("any", {"answer": "x"})   # 不应抛异常

    asyncio.run(scenario())
