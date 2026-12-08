"""检索 Agent：只做"找条文"，不做生成。

为什么要拆成独立 Agent 而不是一个节点：
  1. 它有自己的系统提示词与纪律（只准引用条文，必须给条文号）；
  2. 它有自己的输出契约（citations + conflicts），其它 Agent 依赖这个契约而不是它的对话过程；
  3. 将来给它单独的工具白名单（比如只给 vector_search，不给业务工具）时，不需要改别人。
"""
from __future__ import annotations

import logging

from app.agent.report_state import ReportState
from app.agent import nodes
from app.knowledge.conflicts import detect_conflicts
from app.knowledge.retriever import Retriever

logger = logging.getLogger(__name__)

# 冲突检测的召回面要大于引用面：冲突源常排在 6~12 名
SCAN_K = 12


class RetrievalAgent:
    name = "retrieval"

    def __init__(self, retriever: Retriever, top_k: int, scopes: list[str]):
        self.retriever = retriever
        self.top_k = top_k
        self.scopes = scopes

    async def run(self, state: ReportState, emit) -> dict:
        await emit({"type": "node", "node": "retrieval_agent", "status": "start"})
        query = state["question"]
        try:
            results = await self.retriever.search(
                query, top_k=max(self.top_k, SCAN_K), scopes=self.scopes
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("检索 Agent 失败")
            await emit({"type": "node", "node": "retrieval_agent",
                        "status": "error", "detail": str(exc)[:200]})
            return {"citations": [], "conflicts": [],
                    "degraded_reasons": ["retrieval_failed"]}

        citations = nodes.to_citation_list(results[: self.top_k])
        conflicts = detect_conflicts(nodes.to_citation_list(results))
        await emit({"type": "citation", "items": citations})
        if conflicts:
            await emit({"type": "conflict", "items": conflicts})
        await emit({"type": "node", "node": "retrieval_agent", "status": "done"})
        return {"citations": citations, "conflicts": conflicts}
