"""缓存层测试：键的稳定性、失效条件、fail-open 行为。

不连真实 Redis：缓存是"优化"，它的正确性应该能在没有 Redis 的机器上被证明。
"""
from __future__ import annotations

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


def test_key_changes_with_scope_and_topk() -> None:
    base = build_key("ns", "问题", ["通用"], 5, "1-1")
    assert base != build_key("ns", "问题", ["通用", "严寒地区"], 5, "1-1")
    assert base != build_key("ns", "问题", ["通用"], 8, "1-1")


def test_key_namespaced() -> None:
    """同一台 Redis 可能被多个项目共用，键必须带命名空间。"""
    key = build_key("spec-agent", "问题", ["通用"], 5, "1-1")
    assert key.startswith("spec-agent:qa:")


def test_missing_redis_degrades_to_no_cache() -> None:
    """Redis 没连上（或已熔断）时：读返回 None，写不抛异常。"""
    import asyncio

    cache = AnswerCache(Settings(llm_api_key="x", embed_api_key="y"))

    async def scenario() -> None:
        assert await cache.get("any") is None
        await cache.set("any", {"answer": "x"})   # 不应抛异常

    asyncio.run(scenario())
