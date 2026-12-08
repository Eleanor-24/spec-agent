"""用量记账：把每次模型调用的 token 与成本写进 usage_log。

为什么要落库而不是只看指标：
  指标是聚合值（这小时花了多少钱），落库才有明细（这一次为什么贵）。
  排查"某个问题的成本异常高"时，只有明细能回答。

写失败绝不影响主流程 —— 记账不应该成为新的故障点。
"""
from __future__ import annotations

import logging

from app.config import Settings

logger = logging.getLogger(__name__)


def token_cost(settings: Settings, prompt_tokens: int, completion_tokens: int) -> float:
    """按千 token 单价折算成本（元）。"""
    return round(
        prompt_tokens / 1000 * settings.llm_price_input_per_1k
        + completion_tokens / 1000 * settings.llm_price_output_per_1k,
        6,
    )


def embed_cost(settings: Settings, tokens: int) -> float:
    return round(tokens / 1000 * settings.embed_price_per_1k, 6)


async def record_usage(
    settings: Settings,
    trace_id: str,
    stage: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    latency_ms: int,
) -> None:
    cost = token_cost(settings, prompt_tokens, completion_tokens)
    try:
        from app.db.pool import get_pool

        async with get_pool().connection() as conn:
            await conn.execute(
                """
                INSERT INTO usage_log
                    (trace_id, stage, model, prompt_tokens, completion_tokens,
                     latency_ms, cost_yuan)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (trace_id, stage, model, prompt_tokens, completion_tokens,
                 latency_ms, cost),
            )
    except Exception:  # noqa: BLE001 记账失败不影响主流程
        logger.debug("usage_log 写入失败 stage=%s trace=%s", stage, trace_id)
