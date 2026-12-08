"""月报多 Agent 编排（Supervisor 模式）。

结构：

                ┌──────────────────────────────┐
                ▼                              │
    START ─▶ supervisor ─┬─▶ retrieval_agent ──┤
                         ├─▶ data_agent ───────┤
                         ├─▶ report_agent ─────┤
                         ├─▶ approval ─────────┘   （interrupt 挂起，等人工确认）
                         └─▶ verify_agent ─▶ END

三个关键设计：

1. **Supervisor 用规则而不是 LLM 决定下一个 Agent。**
   月报流程的顺序是由业务决定的（先查数与条文，再起草，再审批，再校验），
   让 LLM 猜顺序只会增加成本和不稳定性。多 Agent 的价值在于**角色隔离**
   （各自的提示词、工具白名单、输出契约），不在"让模型决定流程"。

2. **Agent 之间只交换结论，不交换过程。**
   `citations` / `facts` / `draft` 都是结构化产物；
   每个 Agent 的完整对话上下文不外泄，否则上下文会指数膨胀。

3. **审批用 interrupt + checkpointer。**
   这是自研 DAG 最难补的能力：状态存 PostgreSQL，人可以两天后再来点"通过"，
   图从断点继续跑，不需要重新查一遍数据。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.agent.report_state import ReportState
from app.agents.data import DataAgent
from app.agents.report import ReportAgent
from app.agents.retrieval import RetrievalAgent
from app.agents.verify import VerifyAgent
from app.config import Settings
from app.knowledge.retriever import Retriever
from app.llm.client import LLMClient
from app.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

Emit = Callable[[dict], Awaitable[None]]
MAX_APPROVAL_ROUNDS = 2


async def _noop(_event: dict) -> None:
    return None


def _emit_of(config) -> Emit:
    """emit 通过 config 传入：图是进程级单例（要挂 checkpointer），
    不能再用闭包按请求注入回调。"""
    try:
        return config["configurable"].get("emit") or _noop
    except Exception:  # noqa: BLE001
        return _noop


@dataclass
class ReportDeps:
    settings: Settings
    llm: LLMClient
    retriever: Retriever
    registry: ToolRegistry


def decide_next(state: ReportState) -> str:
    """Supervisor 的决策逻辑（纯函数，可单测）。

    顺序由业务决定：先找依据、再查数据、再起草、再审批、最后校验。
    用规则而不是 LLM：可预测、可测试、零成本。
    """
    if not state.get("citations"):
        return "retrieval_agent"
    if not state.get("data_done"):
        return "data_agent"
    if not state.get("draft"):
        return "report_agent"
    if not state.get("approved"):
        return "approval"
    return "verify_agent"


def build_report_graph(deps: ReportDeps, checkpointer):
    retrieval_agent = RetrievalAgent(
        deps.retriever, deps.settings.top_k, deps.settings.scope_list
    )
    report_agent = ReportAgent(deps.llm)
    verify_agent = VerifyAgent(strict=deps.settings.strict_output_validation)

    # ---------------- supervisor ----------------
    async def supervisor(state: ReportState) -> dict:
        """决定下一步由谁执行。"""
        return {"next_agent": decide_next(state)}

    # ---------------- 各专业 Agent ----------------
    async def retrieval_node(state: ReportState, config) -> dict:
        return await retrieval_agent.run(state, _emit_of(config))

    async def data_node(state: ReportState, config) -> dict:
        agent = DataAgent(deps.llm, deps.registry, deps.settings,
                          retriever=deps.retriever)
        return await agent.run(state, _emit_of(config))

    async def report_node(state: ReportState, config) -> dict:
        return await report_agent.run(state, _emit_of(config))

    async def verify_node(state: ReportState, config) -> dict:
        return await verify_agent.run(state, _emit_of(config))

    # ---------------- 人工审批（interrupt）----------------
    async def approval_node(state: ReportState, config) -> dict:
        emit = _emit_of(config)
        count = int(state.get("approval_count") or 0)
        await emit({"type": "node", "node": "approval", "status": "start"})

        if count >= MAX_APPROVAL_ROUNDS:
            # 反复被打回时不无限循环：直接带意见进入校验，由人看最终稿
            await emit({"type": "node", "node": "approval", "status": "skipped"})
            return {"approved": True,
                    "approval_comment": state.get("approval_comment", ""),
                    "next_agent": "verify_agent"}

        # 挂起：状态写入 checkpointer，人可以很久以后再来决定
        decision = interrupt({
            "type": "approval_required",
            "draft": state.get("draft", ""),
            "round": count + 1,
            "question": state.get("question", ""),
        })

        approved = bool((decision or {}).get("approved"))
        comment = str((decision or {}).get("comment") or "")
        await emit({"type": "approval", "approved": approved, "comment": comment[:200]})
        await emit({"type": "node", "node": "approval", "status": "done"})

        if approved:
            return {"approved": True, "approval_comment": comment,
                    "next_agent": "verify_agent"}
        # 未通过：清空草稿，让 supervisor 路由回报告 Agent 重写
        return {"approved": False, "approval_comment": comment,
                "draft": "", "approval_count": count + 1,
                "next_agent": "report_agent"}

    def route(state: ReportState) -> str:
        return state.get("next_agent", "verify_agent")

    graph = StateGraph(ReportState)
    graph.add_node("supervisor", supervisor)
    graph.add_node("retrieval_agent", retrieval_node)
    graph.add_node("data_agent", data_node)
    graph.add_node("report_agent", report_node)
    graph.add_node("approval", approval_node)
    graph.add_node("verify_agent", verify_node)

    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges("supervisor", route, {
        "retrieval_agent": "retrieval_agent",
        "data_agent": "data_agent",
        "report_agent": "report_agent",
        "approval": "approval",
        "verify_agent": "verify_agent",
    })
    graph.add_edge("retrieval_agent", "supervisor")
    graph.add_edge("data_agent", "supervisor")
    graph.add_edge("report_agent", "supervisor")
    graph.add_edge("approval", "supervisor")
    graph.add_edge("verify_agent", END)

    return graph.compile(checkpointer=checkpointer)
