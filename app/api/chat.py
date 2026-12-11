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
from app.cache import build_key, get_cache
from app.db.pool import get_pool
from app.obs import metrics
from app.obs.logging import get_trace_id, set_trace_id

logger = logging.getLogger(__name__)
router = APIRouter()


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(pattern="^(user|assistant)$")
    # 允许空 content：前端某次请求失败时会残留一条空的 assistant 气泡，
    # 直接发上来是常见客户端行为，这里不报 422，而是丢弃空消息。
    content: str = Field(max_length=8000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[ChatMessage]
    # 角色是风格软边界，白名单由接口层守住，未知值直接 422，不进提示词
    role: str = Field(default="default",
                      pattern="^(default|engineer|auditor|concise)$")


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


def _cached_stream(hit: dict, trace_id: str, settings):
    """缓存命中：按同一套事件协议回放，前端无需区分命中与否。"""
    async def gen():
        started = time.perf_counter()
        task_type = hit.get("task_type", "qa")
        verify = hit.get("verify") or {}
        try:
            yield sse({"type": "session", "trace_id": trace_id,
                       "version": settings.app_version})
            yield sse({"type": "plan", "task_type": task_type,
                       "topic": hit.get("topic", ""), "cached": True})
            if hit.get("citations"):
                yield sse({"type": "citation", "items": hit["citations"]})
            if hit.get("conflicts"):
                yield sse({"type": "conflict", "items": hit["conflicts"]})
            for tool in hit.get("tools") or []:
                yield sse({"type": "tool_call", "tool": tool.get("name", ""),
                           "args": tool.get("args") or {}})
                if tool.get("summary"):
                    yield sse({"type": "tool_result", "tool": tool.get("name", ""),
                               "summary": tool.get("summary", ""),
                               "ok": tool.get("ok", True)})
            yield sse({"type": "token", "text": hit.get("answer", ""), "cached": True})
            yield sse({"type": "verify", **verify})
            yield sse({"type": "done", "status": "ok", "trace_id": trace_id,
                       "verify": verify, "cached": True})
        finally:
            metrics.REQUESTS.labels(task_type=task_type, status="cache_hit").inc()
            metrics.REQUEST_LATENCY.labels(task_type=task_type).observe(
                time.perf_counter() - started
            )
            logger.info("缓存命中 trace_id=%s", trace_id)
    return gen()


@router.post("/api/chat")
async def chat(body: ChatRequest, request: Request):
    services = request.app.state.services
    settings = services.settings

    # 丢弃空消息（含空白字符）
    messages = [m for m in body.messages if m.content.strip()]

    if len(messages) > settings.max_messages:
        return JSONResponse(status_code=413, content={
            "code": "TOO_MANY_MESSAGES",
            "message": f"对话轮次过多（{len(messages)} 条，上限 {settings.max_messages}），"
                       "请清理历史或新开会话",
        })

    last_user = -1
    for index, message in enumerate(messages):
        if message.role == "user":
            last_user = index
    if last_user < 0:
        return JSONResponse(status_code=400, content={"code": "NO_USER_MESSAGE",
                                                      "message": "缺少用户消息"})

    question = messages[last_user].content.strip()
    if len(question) > settings.max_question_chars:
        return JSONResponse(status_code=413, content={
            "code": "QUESTION_TOO_LONG",
            "message": f"问题过长（上限 {settings.max_question_chars} 字）",
        })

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

    # ---- 问答缓存 ----
    # 只对单轮问题生效：多轮回答依赖历史，同一个问题在不同上下文里答案不同，缓存会串味。
    # 命中时按同一套 SSE 协议回放，前端不需要区分命中与否。
    cache = get_cache()
    cache_key: str | None = None
    if cache is not None and not history:
        # 版本里同时带上语料版本和应用版本：
        # 只带语料版本时，改了提示词/校验逻辑后旧缓存仍会命中，用户会看到"旧格式"的回答。
        version = f"{await cache.corpus_version(get_pool())}-{settings.app_version}"
        cache_key = build_key(settings.cache_namespace, question,
                              settings.scope_list, settings.top_k, version, body.role)
        cached = await cache.get(cache_key)
        if cached:
            metrics.CACHE_HITS.inc()
            return StreamingResponse(
                _cached_stream(cached, trace_id, settings),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        metrics.CACHE_MISSES.inc()

    async def event_stream():
        queue: asyncio.Queue = asyncio.Queue(maxsize=128)
        sentinel = object()
        task_type = "unknown"
        started = time.perf_counter()
        metrics.INFLIGHT.inc()
        finished = False
        final_status = "error"
        final_verify: dict = {}
        answer_parts: list[str] = []
        citations_seen: list[dict] = []
        conflicts_seen: list[dict] = []
        tools_seen: list[dict] = []
        topic_seen = ""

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
                            "role": body.role,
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
                    topic_seen = item.get("topic", "")
                elif item.get("type") == "token":
                    answer_parts.append(item.get("text", "") or "")
                elif item.get("type") == "citation":
                    citations_seen = item.get("items") or citations_seen
                elif item.get("type") == "conflict":
                    conflicts_seen = item.get("items") or []
                elif item.get("type") == "tool_call":
                    tools_seen.append({"name": item.get("tool") or "",
                                       "args": item.get("args") or {},
                                       "summary": "", "ok": None})
                elif item.get("type") == "tool_result":
                    # 结果事件紧跟对应的调用事件，从后往前找第一个还没填摘要的
                    for entry in reversed(tools_seen):
                        if entry["name"] == (item.get("tool") or "") and not entry["summary"]:
                            entry["summary"] = item.get("summary") or ""
                            entry["ok"] = item.get("ok")
                            break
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
            # 只缓存"干净"的答案：status=ok 说明校验通过。
            # 降级答案（数字没通过溯源）不缓存——否则一次坏结果会被固化一整个 TTL。
            # 带冲突的答案要缓存：冲突是确定性的，同一问题同一语料必然冲突同样两项，
            # 缓存里连冲突项一起存，回放时重放 conflict 事件即可。
            if (cache_key and cache is not None and finished
                    and final_status == "ok" and answer_parts):
                await cache.set(cache_key, {
                    "answer": "".join(answer_parts),
                    "citations": citations_seen[:8],
                    "conflicts": conflicts_seen,
                    # 工具调用一起存：只回放正文的话，同一问题第二次问，
                    # 气泡上的工具卡片就消失了——同一会话里一会儿有一会儿没有
                    "tools": tools_seen,
                    "verify": final_verify,
                    "task_type": task_type,
                    "topic": topic_seen,
                })
            logger.info("请求结束 trace_id=%s", get_trace_id())

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
