"""检索 / 端到端评测。

两种模式：
  offline —— 只跑检索（向量 + BM25 + RRF），不调对话模型。
             测的是"找不找得到"：Recall@K、MRR、条文命中率、数字命中率。
  online  —— 跑完整图（规划 + 检索/工具 + 生成 + 校验），会真调对话模型。
             测的是"答得对不对"：数字溯源通过率、工具选择准确率。

用法：
    python -m scripts.eval --mode offline
    python -m scripts.eval --mode offline --k 10
    python -m scripts.eval --mode online --limit 10     # 控制花费

为什么先做离线：检索是生成的上游。检索召回不到，后面再强也没用；
而离线评测不花钱、几秒出结果，适合每次改检索参数后跑一遍做回归。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from datetime import datetime
from pathlib import Path

from app.agent.graph import Deps, build_graph
from app.compat import ensure_selector_loop
from app.config import get_settings
from app.db.pool import close_pool, init_pool
from app.eval_metrics import contains_any, first_hit_rank, summarize
from app.knowledge.ingest import rebuild_bm25
from app.knowledge.retriever import Retriever
from app.llm.client import LLMClient
from app.obs.logging import setup_logging
from app.tools.builtin import register_all

CASES_PATH = Path(__file__).resolve().parents[1] / "eval" / "cases.jsonl"
REPORT_DIR = Path(__file__).resolve().parents[1] / "eval"


def load_cases() -> list[dict]:
    cases = []
    with CASES_PATH.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                cases.append(json.loads(line))
    return cases


async def run_offline(settings, retriever: Retriever, k: int, cases: list[dict],
                      scopes: list[str] | None) -> dict:
    qa_cases = [c for c in cases if c.get("task_type") == "qa"]
    ranks: list[int] = []
    clause_hits: list[bool] = []
    number_hits: list[bool] = []
    misses: list[dict] = []
    latencies: list[float] = []

    for case in qa_cases:
        started = time.perf_counter()
        results = await retriever.search(case["question"], top_k=k, scopes=scopes)
        latencies.append((time.perf_counter() - started) * 1000)

        titles = [r.doc_name for r in results]
        texts = [r.text for r in results]
        clauses = [r.item_no for r in results]

        rank = first_hit_rank(titles, case.get("expect_docs", []))
        ranks.append(rank)
        clause_hits.append(contains_any(clauses, case.get("expect_clauses", [])))
        # 只有"明确期望某个数字"的用例才计入数字命中率，
        # 否则空期望会被当成 miss，把整体指标拉低（这是指标口径错误，不是效果差）
        if case.get("expect_numbers"):
            number_hits.append(contains_any(texts, case["expect_numbers"]))

        if rank < 0 or not clause_hits[-1]:
            misses.append({
                "id": case["id"],
                "question": case["question"],
                "expect_docs": case.get("expect_docs"),
                "expect_clauses": case.get("expect_clauses"),
                "got": [f"{t}|{c}" for t, c in zip(titles, clauses)],
            })

    summary = summarize(ranks, clause_hits, number_hits)
    summary.update({
        "mode": "offline",
        "k": k,
        "scopes": scopes or "全部",
        "recall_at_k": summary.pop("recall"),
        "p50_latency_ms": round(statistics.median(latencies), 1) if latencies else 0,
    })
    return {"summary": summary, "misses": misses}


async def run_online(settings, llm: LLMClient, retriever: Retriever,
                     registry, cases: list[dict], limit: int) -> dict:
    from app.tools.registry import ToolRegistry

    assert isinstance(registry, ToolRegistry)
    selected = cases[:limit] if limit else cases
    passed = 0
    tool_ok = 0
    tool_total = 0
    latencies: list[float] = []
    failures: list[dict] = []

    for case in selected:
        events: list[dict] = []

        async def emit(event: dict, bucket=events) -> None:
            bucket.append(event)

        deps = Deps(settings=settings, llm=llm, retriever=retriever,
                    registry=registry, emit=emit)
        graph = build_graph(deps)
        started = time.perf_counter()
        try:
            state = await asyncio.wait_for(
                graph.ainvoke({
                    "question": case["question"],
                    "history": [],
                    "trace_id": f"eval-{case['id']}",
                    "citations": [],
                    "degraded_reasons": [],
                }),
                timeout=120,
            )
        except Exception as exc:  # noqa: BLE001
            failures.append({"id": case["id"], "error": str(exc)[:200]})
            continue
        latencies.append((time.perf_counter() - started) * 1000)

        ok = state.get("verify_result", {}).get("status") == "pass"
        passed += 1 if ok else 0
        if not ok:
            failures.append({
                "id": case["id"],
                "question": case["question"],
                "verify": state.get("verify_result", {}),
            })

        expect_tools = case.get("expect_tools") or []
        if expect_tools:
            tool_total += 1
            used = [e["tool"] for e in events if e.get("type") == "tool_call"]
            if any(t in used for t in expect_tools):
                tool_ok += 1
            else:
                failures.append({"id": case["id"], "expect_tools": expect_tools,
                                 "used_tools": used})

    return {
        "summary": {
            "mode": "online",
            "cases": len(selected),
            "verify_pass_rate": round(passed / len(selected), 4) if selected else 0.0,
            "tool_accuracy": round(tool_ok / tool_total, 4) if tool_total else None,
            "p50_latency_ms": round(statistics.median(latencies), 1) if latencies else 0,
        },
        "failures": failures,
    }


def print_offline(result: dict) -> None:
    s = result["summary"]
    print("=" * 62)
    print(f"离线评测（纯检索，K={s['k']}）")
    print("=" * 62)
    print(f"用例数        {s['cases']}")
    print(f"Recall@{s['k']}       {s['recall_at_k']:.1%}")
    print(f"MRR           {s['mrr']:.3f}")
    print(f"条文命中率     {s['clause_hit_rate']:.1%}")
    print(f"数字命中率     {s['number_hit_rate']:.1%}  （{s.get('number_cases', 0)} 条有数字期望的用例）")
    print(f"P50 检索延迟   {s['p50_latency_ms']} ms")
    if result["misses"]:
        print(f"\n未命中/条文不符 {len(result['misses'])} 条：")
        for m in result["misses"][:10]:
            print(f"  [{m['id']}] {m['question']}")
            print(f"       期望条文 {m['expect_clauses']}  实得 {m['got'][:2]}")


def print_online(result: dict) -> None:
    s = result["summary"]
    print("=" * 62)
    print("在线评测（完整链路，含对话模型调用）")
    print("=" * 62)
    print(f"用例数          {s['cases']}")
    print(f"溯源通过率       {s['verify_pass_rate']:.1%}")
    if s["tool_accuracy"] is not None:
        print(f"工具选择准确率    {s['tool_accuracy']:.1%}")
    print(f"P50 端到端延迟   {s['p50_latency_ms']} ms")
    if result["failures"]:
        print(f"\n失败 {len(result['failures'])} 条：")
        for f in result["failures"][:8]:
            print(f"  [{f.get('id')}] {json.dumps(f, ensure_ascii=False)[:200]}")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["offline", "online", "all"], default="offline")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--limit", type=int, default=0, help="在线模式最多跑多少条")
    parser.add_argument("--no-scope", action="store_true",
                        help="关闭适用范围过滤（用于观察不同地区规范的互相干扰）")
    parser.add_argument("--task", choices=["all", "qa", "data"], default="all",
                        help="只跑某一类任务（data 用来评工具选择准确率）")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging("WARNING")
    cases = load_cases()
    pool = await init_pool(settings)
    llm = LLMClient(settings)

    try:
        bm25 = await rebuild_bm25(pool)
        retriever = Retriever(settings, llm, bm25)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

        if args.mode in ("offline", "all"):
            scopes = None if args.no_scope else settings.scope_list
            result = await run_offline(settings, retriever, args.k, cases, scopes)
            print_offline(result)
            path = REPORT_DIR / f"report-offline-{stamp}.json"
            path.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                            encoding="utf-8")
            print(f"\n报告已写入 {path.name}")

        if args.mode in ("online", "all"):
            registry = register_all()
            online_cases = cases
            if args.task != "all":
                online_cases = [c for c in cases if c.get("task_type") == args.task]
            result = await run_online(settings, llm, retriever, registry,
                                      online_cases, args.limit)
            print()
            print_online(result)
            path = REPORT_DIR / f"report-online-{stamp}.json"
            path.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                            encoding="utf-8")
            print(f"\n报告已写入 {path.name}")
    finally:
        await llm.close()
        await close_pool()


if __name__ == "__main__":
    ensure_selector_loop()
    asyncio.run(main())
