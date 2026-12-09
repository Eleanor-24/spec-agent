"""运维统计：给前端用量面板提供 JSON。

两类数据拼在一起：
  1. **落库的聚合值**（usage_log / audit_log / documents）—— 历史趋势，重启不丢；
  2. **进程内指标的即时快照**（prometheus_client registry）—— 校验通过率、冲突数这类
     只在内存里累加的量，不适合每次查库。

为什么不直接让前端解析 /metrics 文本：
  Prometheus 文本格式是给抓取器用的，前端解析容易出错且没人维护；
  给面板单独做一个语义化的 JSON 更稳。
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from prometheus_client import REGISTRY

from app.db.pool import get_pool

router = APIRouter()

_WANTED = {
    "agent_requests_total",
    "agent_verify_total",
    "agent_conflicts_total",
    "agent_sse_disconnects_total",
    "agent_inflight_requests",
    "agent_tool_calls_total",
    "agent_cache_hits_total",
    "agent_cache_misses_total",
}


def _live_counters() -> dict:
    """把内存里的指标快照成 JSON（只取面板需要的几组）。"""
    snapshot: dict[str, list[dict]] = {name: [] for name in _WANTED}
    for metric in REGISTRY.collect():
        for sample in metric.samples:
            if sample.name in _WANTED:
                snapshot[sample.name].append({
                    "labels": dict(sample.labels),
                    "value": sample.value,
                })
    return snapshot


def _ratio(part: float, total: float) -> float:
    return round(part / total, 4) if total else 0.0


@router.get("/api/stats")
async def stats(request: Request):
    pool = get_pool()
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM documents")
        documents = (await cur.fetchone())[0]

        cur = await conn.execute("SELECT count(*) FROM chunks")
        chunks = (await cur.fetchone())[0]

        cur = await conn.execute(
            "SELECT scope, count(*) FROM chunks GROUP BY scope ORDER BY 2 DESC"
        )
        scopes = [{"scope": r[0], "chunks": int(r[1])} for r in await cur.fetchall()]

        # 用量：全量与近 24 小时各一份
        cur = await conn.execute(
            """
            SELECT stage, count(*), COALESCE(SUM(prompt_tokens),0),
                   COALESCE(SUM(completion_tokens),0),
                   COALESCE(SUM(cost_yuan),0), COALESCE(AVG(latency_ms),0)
            FROM usage_log GROUP BY stage ORDER BY stage
            """
        )
        by_stage = [
            {
                "stage": r[0], "calls": int(r[1]),
                "prompt_tokens": int(r[2]), "completion_tokens": int(r[3]),
                "cost_yuan": round(float(r[4]), 6), "avg_latency_ms": round(float(r[5])),
            }
            for r in await cur.fetchall()
        ]

        cur = await conn.execute(
            """
            SELECT count(*), COALESCE(SUM(prompt_tokens),0),
                   COALESCE(SUM(completion_tokens),0), COALESCE(SUM(cost_yuan),0)
            FROM usage_log WHERE created_at > now() - interval '24 hours'
            """
        )
        calls_24h, ptok_24h, ctok_24h, cost_24h = await cur.fetchone()

        cur = await conn.execute(
            "SELECT tool, count(*) FROM audit_log GROUP BY tool ORDER BY 2 DESC LIMIT 10"
        )
        by_tool = [{"tool": r[0], "calls": int(r[1])} for r in await cur.fetchall()]

        # 请求级质量指标（重启不清零）
        cur = await conn.execute(
            """
            SELECT count(*),
                   count(*) FILTER (WHERE verify_status = 'pass'),
                   count(*) FILTER (WHERE verify_status = 'warn'),
                   count(*) FILTER (WHERE disconnect)
            FROM request_log
            """
        )
        req_total, req_pass, req_warn, req_disc = await cur.fetchone()

        cur = await conn.execute(
            "SELECT task_type, count(*) FROM request_log GROUP BY task_type ORDER BY 2 DESC"
        )
        by_task = [{"task_type": r[0], "calls": int(r[1])} for r in await cur.fetchall()]

        cur = await conn.execute(
            "SELECT trace_id, subject, tool, status, created_at FROM audit_log "
            "ORDER BY id DESC LIMIT 10"
        )
        recent = [
            {"trace_id": r[0], "subject": r[1], "tool": r[2],
             "status": r[3], "at": r[4].isoformat(timespec="seconds")}
            for r in await cur.fetchall()
        ]

    live = _live_counters()

    # 溯源通过率：pass / (pass + warn)，取自内存计数
    verify = {"pass": 0, "warn": 0}
    for item in live["agent_verify_total"]:
        status = item["labels"].get("status", "")
        if status == "pass":
            verify["pass"] += item["value"]
        elif status == "warn":
            verify["warn"] += item["value"]
    verify["pass_rate"] = _ratio(verify["pass"], verify["pass"] + verify["warn"])

    conflicts = 0
    for item in live["agent_conflicts_total"]:
        conflicts += item["value"]

    requests_total = 0
    for item in live["agent_requests_total"]:
        requests_total += item["value"]

    cache_hits = sum(i["value"] for i in live["agent_cache_hits_total"])
    cache_misses = sum(i["value"] for i in live["agent_cache_misses_total"])

    return {
        "knowledge": {"documents": documents, "chunks": chunks, "scopes": scopes},
        "cache": {
            "hits": int(cache_hits),
            "misses": int(cache_misses),
            "hit_rate": _ratio(cache_hits, cache_hits + cache_misses),
        },
        "usage": {
            "by_stage": by_stage,
            "total_calls": sum(s["calls"] for s in by_stage),
            "total_cost_yuan": round(sum(s["cost_yuan"] for s in by_stage), 6),
            "last_24h": {
                "calls": int(calls_24h),
                "prompt_tokens": int(ptok_24h),
                "completion_tokens": int(ctok_24h),
                "cost_yuan": round(float(cost_24h), 6),
            },
        },
        "quality": {
            "verify_pass": verify["pass"],
            "verify_warn": verify["warn"],
            "verify_pass_rate": verify["pass_rate"],
            "conflicts_detected": conflicts,
            "requests_total": requests_total,
            # 历史口径（重启不清零）
            "history": {
                "requests": int(req_total),
                "verify_pass": int(req_pass),
                "verify_warn": int(req_warn),
                "verify_pass_rate": _ratio(req_pass, req_pass + req_warn),
                "disconnects": int(req_disc),
                "by_task": by_task,
            },
        },
        "tools": {"by_tool": by_tool, "recent": recent},
    }
