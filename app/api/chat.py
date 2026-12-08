"""SSE 对话接口。

这一层只干三件事，其余全交给编排图：
  1. 校验请求、生成 trace_id；
  2. 把图里产出的事件塞进有界队列（背压：客户端读得慢，生产端会被反压）；
  3. 心跳 + 总超时 + 客户端断开时取消后台任务（防止孤儿任务白烧 token）。

事件协议（前端按 type 分发）：
  session / plan / node / citation / token / verify / done / error
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.agent.graph import Deps, build_graph
from app.agent import nodes
from app.obs import metrics
from app.obs.logging import get_trace_id, set_trace_id

logger = logging.getLogger(__name__)
router = APIRouter()


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(min_length=1, max_length=8000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[ChatMessage]


def sse(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


async def _log_request(trace_id: str, task_type: str, status: str,
                       verify: dict, latency_ms: int, disconnect: bool) -> None:
    """请求级日志落库：内存指标重启即清零，历史趋势只能靠这张表。"""
    try:
        from app.db.pool import get_pool

        issues = verify.get("issues") or []
        async with get_pool().connection() as conn:
            await conn.execute(
                """
                INSERT INTO request_log
                    (trace_id, task_type, status, verify_status, checked,
                     issues, latency_ms, disconnect)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (trace_id, task_type or "unknown", status,
                 verify.get("status", ""), int(verify.get("checked") or 0),
                 len(issues), latency_ms, disconnect),
            )
    except Exception:  # noqa: BLE001 日志写失败不影响响应
        logger.debug("request_log 写入失败 trace_id=%s", trace_id)


@router.post("/api/chat")
async def chat(body: ChatRequest, request: Request):
    services = request.app.state.services
    settings = services.settings

    if len(body.messages) > settings.max_messages:
        return JSONResponse(status_code=413, content={"code": "TOO_MANY_MESSAGES"})

    last_user = -1
    for index, message in enumerate(body.messages):
        if message.role == "user" and message.content.strip():
            last_user = index
    if last_user < 0:
        return JSONResponse(status_code=400, content={"code": "NO_USER_MESSAGE",
                                                      "message": "缺少用户消息"})

    question = body.messages[last_user].content.strip()
    if len(question) > settings.max_question_chars:
        return JSONResponse(status_code=413, content={"code": "QUESTION_TOO_LONG"})

    history = [
        {"role": m.role, "content": m.content.strip()[:400]}
        for m in body.messages[:last_user]
        if m.content.strip()
    ][-6:]

    trace_id = set_trace_id()

    # 报告类请求不在单 Agent 管道里答：它要的是多 Agent 协作 + 人工审批。
    # 这里直接回一个 redirect 事件，让前端切到「月报」页，避免拿规范条文硬凑一份月报。
    if nodes.looks_like_report(question):
        async def redirect_stream():
            yield sse({"type": "session", "trace_id": trace_id,
                       "version": settings.app_version})
            yield sse({
                "type": "redirect",
                "target": "report",
                "question": question,
                "reason": "月报需要多 Agent 协作与人工审批，已为你切到「月报」页",
            })
            yield sse({"type": "done", "status": "redirected",
                       "trace_id": trace_id, "verify": {}})
            metrics.REQUESTS.labels(task_type="report_redirect", status="ok").inc()

        return StreamingResponse(redirect_stream(),
                                 media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"})

    async def event_stream():
        queue: asyncio.Queue = asyncio.Queue(maxsize=128)
        sentinel = object()
        task_type = "unknown"
        started = time.perf_counter()
        metrics.INFLIGHT.inc()
        finished = False
        final_status = "error"
        final_verify: dict = {}

        async def emit(event: dict) -> None:
            await queue.put(event)

        deps = Deps(settings=settings, llm=services.llm,
                    retriever=services.retriever, registry=services.registry,
                    emit=emit)
        graph = build_graph(deps)

        async def runner() -> None:
            try:
                state = await asyncio.wait_for(
                    graph.ainvoke(
                        {
                            "question": question,
                            "history": history,
                            "trace_id": trace_id,
                            "citations": [],
                            "degraded_reasons": [],
                        }
                    ),
                    timeout=settings.request_timeout_s,
                )
                await queue.put(("done", state))
            except asyncio.TimeoutError:
                await queue.put(("error", {"code": "PIPELINE_TIMEOUT",
                                           "message": "请求处理超时"}))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("编排失败 trace_id=%s", trace_id)
                await queue.put(("error", {"code": "PIPELINE_ERROR",
                                           "message": "服务处理失败，请根据 trace_id 排查"}))
            finally:
                await queue.put(sentinel)

        task = asyncio.create_task(runner())
        try:
            yield sse({"type": "session", "trace_id": trace_id,
                       "version": settings.app_version})
            while True:
                try:
                    item = await asyncio.wait_for(
                        queue.get(), timeout=settings.sse_heartbeat_s
                    )
                except asyncio.TimeoutError:
                    yield f": heartbeat {trace_id}\n\n"
                    continue
                if item is sentinel:
                    break
                if isinstance(item, tuple):
                    kind, payload = item
                    if kind == "done":
                        finished = True
                        final_status = payload.get("status", "ok")
                        final_verify = payload.get("verify_result", {}) or {}
                        yield sse({"type": "done",
                                   "status": payload.get("status", "ok"),
                                   "trace_id": trace_id,
                                   "verify": payload.get("verify_result", {})})
                    else:
                        finished = True
                        yield sse({"type": "error", **payload})
                    continue
                if item.get("type") == "plan":
                    task_type = item.get("task_type", "unknown")
                yield sse(item)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            metrics.INFLIGHT.dec()
            metrics.REQUEST_LATENCY.labels(task_type=task_type).observe(
                time.perf_counter() - started
            )
            if not finished:
                # 客户端断开（而不是正常结束）时记一笔：这是"白烧 token"的信号
                metrics.SSE_DISCONNECTS.inc()
                metrics.REQUESTS.labels(task_type=task_type, status="disconnect").inc()
            await _log_request(
                trace_id, task_type, final_status, final_verify,
                int((time.perf_counter() - started) * 1000), not finished,
            )
            logger.info("请求结束 trace_id=%s", get_trace_id())

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
