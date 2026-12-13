"""Prometheus 指标。

设计原则：**标签基数要小**。
  - 可以打 `task_type` / `stage` / `tool` / `status`（枚举值有限）
  - 绝不能打 `trace_id` / `session_id` / `question`（无上界 → 指标爆炸）
明细要按 trace 查，那是日志和数据库的事，不是指标的事。
"""
from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram, generate_latest

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

# ---- 请求级 ----
REQUESTS = Counter(
    "agent_requests_total", "对话请求数", ["task_type", "status"]
)
REQUEST_LATENCY = Histogram(
    "agent_request_latency_seconds", "端到端耗时", ["task_type"],
    buckets=(0.5, 1, 2, 3, 5, 8, 13, 21, 34, 60),
)
INFLIGHT = Gauge("agent_inflight_requests", "进行中的对话请求数")
SSE_DISCONNECTS = Counter("agent_sse_disconnects_total", "客户端提前断开数")

# ---- 模型级 ----
LLM_TOKENS = Counter(
    "agent_llm_tokens_total", "模型 token 用量", ["model", "stage", "kind"]
)
LLM_LATENCY = Histogram(
    "agent_llm_latency_seconds", "模型调用耗时", ["stage"],
    buckets=(0.2, 0.5, 1, 2, 4, 8, 15, 30, 60),
)
LLM_COST = Counter("agent_llm_cost_yuan_total", "模型调用成本（元）", ["stage"])
LLM_ERRORS = Counter("agent_llm_errors_total", "模型调用失败数", ["stage", "kind"])

# ---- 检索级 ----
RETRIEVAL_LATENCY = Histogram(
    "agent_retrieval_latency_seconds", "检索耗时",
    buckets=(0.05, 0.1, 0.2, 0.4, 0.8, 1.6, 3),
)
RETRIEVAL_HITS = Histogram(
    "agent_retrieval_hits", "单次检索返回条数", buckets=(0, 1, 2, 3, 5, 8, 12)
)
EMBED_COST = Counter("agent_embed_cost_yuan_total", "向量化成本（元）")

# ---- 工具级 ----
TOOL_CALLS = Counter(
    "agent_tool_calls_total", "工具调用数", ["tool", "status"]
)
TOOL_LATENCY = Histogram(
    "agent_tool_latency_seconds", "工具调用耗时", ["tool"],
    buckets=(0.01, 0.05, 0.1, 0.3, 1, 3, 10),
)

# ---- 校验/质量 ----
VERIFY_RESULT = Counter(
    "agent_verify_total", "数字溯源校验结果", ["status", "action"]
)
CONFLICTS = Counter("agent_conflicts_total", "跨规范冲突检出数", ["metric"])

# ---- 重排 ----
RERANK_TOTAL = Counter("agent_rerank_total", "候选池重排结果", ["status"])
RERANK_LATENCY = Histogram(
    "agent_rerank_latency_seconds", "重排耗时",
    buckets=(0.01, 0.05, 0.1, 0.3, 0.5, 1, 2, 5),
)
RERANK_TOKENS = Counter("agent_rerank_tokens_total", "重排消耗的输入 token")

# ---- 缓存 ----
CACHE_HITS = Counter("agent_cache_hits_total", "问答缓存命中次数")
CACHE_MISSES = Counter("agent_cache_misses_total", "问答缓存未命中次数")


def render() -> bytes:
    return generate_latest()
