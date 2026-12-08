"""并发压测（SSE 场景）。

为什么自己写而不用 k6：
  - 不用额外装工具，依赖只有 httpx（已在 requirements 里）；
  - 需要的是 **TTFT（首字延迟）**，而 k6 对 SSE 的首字节统计不直观；
  - 顺手能把结果和 usage_log 的成本对上。

用法：
    python -m scripts.loadtest --concurrency 10 --duration 20
    python -m scripts.loadtest --concurrency 50 --duration 20 --mix data

输出：RPS、TTFT p50/p95、总耗时 p50/p95、错误率与错误分布。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from dataclasses import dataclass, field

import httpx

BASE = "http://127.0.0.1:8787"

QA_QUESTIONS = [
    "里表温差限值是多少",
    "混凝土入仓温度不宜超过多少",
    "帷幕灌浆检查孔数量占比要求",
    "钢筋保护层厚度检验合格率要求",
    "大坝安全鉴定多久开展一次",
    "隧洞开挖径向超挖允许多少",
]

DATA_QUESTIONS = [
    "3号坝段累计浇筑了多少方混凝土",
    "单元工程验收优良率是多少",
    "现在有哪些质量预警需要处理",
    "试块强度合格率怎么样",
]


@dataclass
class Sample:
    ok: bool
    ttft_ms: float = 0.0
    total_ms: float = 0.0
    error: str = ""


@dataclass
class Stats:
    samples: list[Sample] = field(default_factory=list)
    started: float = 0.0
    finished: float = 0.0


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round((p / 100) * (len(ordered) - 1))))
    return ordered[idx]


async def _one(client: httpx.AsyncClient, question: str) -> Sample:
    payload = {"messages": [{"role": "user", "content": question}]}
    started = time.perf_counter()
    ttft = 0.0
    buffer = ""
    try:
        async with client.stream("POST", f"{BASE}/api/chat", json=payload) as resp:
            if resp.status_code != 200:
                await resp.aread()
                return Sample(ok=False, total_ms=(time.perf_counter() - started) * 1000,
                              error=f"HTTP {resp.status_code}")
            async for raw in resp.aiter_text():
                buffer += raw
                if not ttft and '"type": "token"' in buffer:
                    ttft = (time.perf_counter() - started) * 1000
    except Exception as exc:  # noqa: BLE001
        return Sample(ok=False, total_ms=(time.perf_counter() - started) * 1000,
                      error=type(exc).__name__)

    total = (time.perf_counter() - started) * 1000
    done = '"type": "done"' in buffer
    return Sample(ok=done, ttft_ms=ttft, total_ms=total,
                  error="" if done else "no_done_event")


async def _worker(client: httpx.AsyncClient, idx: int, deadline: float,
                  questions: list[str], stats: Stats) -> None:
    i = idx
    while time.perf_counter() < deadline:
        stats.samples.append(await _one(client, questions[i % len(questions)]))
        i += 1


def _report(stats: Stats, concurrency: int) -> dict:
    total_s = stats.finished - stats.started
    ok = [s for s in stats.samples if s.ok]
    ttfts = [s.ttft_ms for s in ok if s.ttft_ms > 0]
    totals = [s.total_ms for s in ok]
    errors: dict[str, int] = {}
    for s in stats.samples:
        if not s.ok:
            errors[s.error] = errors.get(s.error, 0) + 1

    result = {
        "concurrency": concurrency,
        "duration_s": round(total_s, 1),
        "requests": len(stats.samples),
        "ok": len(ok),
        "errors": len(stats.samples) - len(ok),
        "error_rate": round((len(stats.samples) - len(ok)) / max(1, len(stats.samples)), 4),
        "rps": round(len(stats.samples) / total_s, 2) if total_s else 0,
        "ttft_p50_ms": round(_pct(ttfts, 50)),
        "ttft_p95_ms": round(_pct(ttfts, 95)),
        "total_p50_ms": round(_pct(totals, 50)),
        "total_p95_ms": round(_pct(totals, 95)),
        "error_kinds": errors,
    }
    return result


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--duration", type=int, default=20)
    parser.add_argument("--mix", choices=["qa", "data"], default="qa")
    args = parser.parse_args()

    questions = QA_QUESTIONS if args.mix == "qa" else DATA_QUESTIONS
    stats = Stats()
    limits = httpx.Limits(max_connections=args.concurrency + 10,
                          max_keepalive_connections=args.concurrency)
    async with httpx.AsyncClient(timeout=120, limits=limits) as client:
        # 预热：避免第一发的连接建立算进样本
        await _one(client, "你好")
        stats.started = time.perf_counter()
        deadline = stats.started + args.duration
        await asyncio.gather(*[
            _worker(client, i, deadline, questions, stats)
            for i in range(args.concurrency)
        ])
        stats.finished = time.perf_counter()

    result = _report(stats, args.concurrency)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
