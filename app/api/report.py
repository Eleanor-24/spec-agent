"""月报接口：起草 → 挂起等审批 → 恢复 → 校验。

为什么单独一组接口而不是复用 /api/chat：
  月报是"长流程 + 有人工环节"，不是一问一答。
  用 JSON 同步返回草稿、用第二个接口提交审批，语义比塞进 SSE 清楚得多。
  （将来把它改成真正的异步任务时，这两个接口可以原样保留，只是内部换成队列。）
"""
from __future__ import annotations

import logging
import uuid
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field

from app.obs import metrics
from app.report_export import build_markdown, build_xlsx

logger = logging.getLogger(__name__)
router = APIRouter()


def _count(status: str) -> None:
    metrics.REQUESTS.labels(task_type="report", status=status).inc()


class ReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=2000)
    thread_id: str | None = None


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    thread_id: str = Field(min_length=4, max_length=64)
    approved: bool
    comment: str = Field(default="", max_length=1000)


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    thread_id: str = Field(min_length=4, max_length=64)
    format: Literal["xlsx", "md"] = "xlsx"

async def _snapshot(graph, config) -> tuple[dict, dict | None]:
    """读取当前状态 + 是否被 interrupt 挂起。

    注意：LangGraph 0.2.x 的 ainvoke 返回值里**不含** `__interrupt__`，
    挂起与否要看 `aget_state()` 的 `next`（还有没有待执行节点）。
    这是实现时踩的一个坑——第一次写成了读返回值里的 `__interrupt__`，
    结果永远判成"已完成"，草稿也没返回。
    """
    snapshot = await graph.aget_state(config)
    values = dict(snapshot.values or {})
    if not getattr(snapshot, "next", None):
        return values, None
    for task in (getattr(snapshot, "tasks", ()) or ()):
        for item in (getattr(task, "interrupts", ()) or ()):
            return values, getattr(item, "value", item)
    return values, {"type": "approval_required"}


def _shape(thread_id: str, values: dict, payload: dict | None,
           events: list[dict]) -> dict:
    body = {
        "thread_id": thread_id,
        "status": "waiting_approval" if payload else values.get("status", "ok"),
        "verify": values.get("verify_result", {}),
        "citations": [
            {"doc_name": c["doc_name"], "item_no": c.get("item_no", ""),
             "section_path": c.get("section_path", "")}
            for c in (values.get("citations") or [])
        ],
        "conflicts": values.get("conflicts") or [],
        "facts_count": len(values.get("facts") or []),
        # 优先取状态里记录的工具名：审批恢复时本次请求没有 tool_call 事件，
        # 只看 events 会显示成"工具调用 0 次"
        "tool_calls": (values.get("tool_names")
                       or [e["tool"] for e in events if e.get("type") == "tool_call"]),
    }
    if payload:
        body["approval"] = payload
    else:
        body["draft"] = values.get("draft", "")
    return body


@router.post("/api/report")
async def create_report(body: ReportRequest, request: Request):
    services = request.app.state.services
    graph = getattr(services, "report_graph", None)
    if graph is None:
        return JSONResponse(status_code=503, content={
            "code": "REPORT_UNAVAILABLE",
            "message": "月报链路未启用（checkpointer 初始化失败时会关闭它）"})

    thread_id = body.thread_id or f"report-{uuid.uuid4().hex[:12]}"
    events: list[dict] = []

    async def emit(event: dict) -> None:
        events.append(event)

    config = {"configurable": {"thread_id": thread_id, "emit": emit},
              "recursion_limit": 30}
    try:
        await graph.ainvoke({
            "question": body.question,
            "trace_id": thread_id,
            "citations": [], "conflicts": [],
            "facts": [], "tool_text": "", "data_done": False,
            "draft": "", "approved": False, "approval_count": 0,
            "degraded_reasons": [],
        }, config)
        values, payload = await _snapshot(graph, config)
    except Exception:  # noqa: BLE001
        logger.exception("月报编排失败 thread_id=%s", thread_id)
        return JSONResponse(status_code=500, content={
            "code": "REPORT_FAILED", "message": "月报生成失败，请查看服务端日志"})

    body = _shape(thread_id, values, payload, events)
    _count(body.get("status", "ok"))
    return body


@router.post("/api/report/approve")
async def approve_report(body: ApproveRequest, request: Request):
    services = request.app.state.services
    graph = getattr(services, "report_graph", None)
    if graph is None:
        return JSONResponse(status_code=503, content={"code": "REPORT_UNAVAILABLE"})

    events: list[dict] = []

    async def emit(event: dict) -> None:
        events.append(event)

    config = {"configurable": {"thread_id": body.thread_id, "emit": emit},
              "recursion_limit": 30}
    try:
        await graph.ainvoke(
            Command(resume={"approved": body.approved, "comment": body.comment}),
            config,
        )
        values, payload = await _snapshot(graph, config)
    except Exception:  # noqa: BLE001
        logger.exception("月报审批恢复失败 thread_id=%s", body.thread_id)
        return JSONResponse(status_code=500, content={
            "code": "APPROVE_FAILED", "message": "审批恢复失败"})

    body_out = _shape(body.thread_id, values, payload, events)
    body_out["approval_comment"] = body.comment
    _count(body_out.get("status", "ok"))
    return body_out


@router.post("/api/report/export")
async def export_report(body: ExportRequest, request: Request):
    """把一份月报导出成文件（xlsx 或 md）。导出的是图状态快照，不重新生成。"""
    services = request.app.state.services
    graph = getattr(services, "report_graph", None)
    if graph is None:
        return JSONResponse(status_code=503, content={"code": "REPORT_UNAVAILABLE"})

    snapshot = await graph.aget_state({"configurable": {"thread_id": body.thread_id}})
    values = dict(snapshot.values or {})
    if not values.get("draft"):
        return JSONResponse(status_code=404, content={"code": "REPORT_NOT_FOUND",
                                                      "message": "该报告不存在或尚未生成草稿"})

    if body.format == "md":
        content = build_markdown(values)
        media_type = "text/markdown; charset=utf-8"
        extension = "md"
    else:
        content = build_xlsx(values)
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        extension = "xlsx"

    filename = quote(f"质量月报-{body.thread_id[-8:]}.{extension}")
    _count("exported")
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )

@router.get("/api/report/{thread_id}")
async def report_detail(thread_id: str, request: Request):
    services = request.app.state.services
    graph = getattr(services, "report_graph", None)
    if graph is None:
        return JSONResponse(status_code=503, content={"code": "REPORT_UNAVAILABLE"})
    snapshot = await graph.aget_state(
        {"configurable": {"thread_id": thread_id}}
    )
    values = snapshot.values or {}
    return {
        "thread_id": thread_id,
        "status": values.get("status", "unknown"),
        "draft": values.get("draft", ""),
        "approved": values.get("approved", False),
        "verify": values.get("verify_result", {}),
    }
