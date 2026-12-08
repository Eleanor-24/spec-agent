"""数据 Agent：只做"查数据"，用 Function Calling 白名单工具。

与检索 Agent 的边界很硬：
  - 它拿不到检索工具，只能调 3 个业务工具；
  - 它的产出是结构化的 facts（不是自然语言），报告 Agent 只认 facts。
这样做的好处是"数字来源可追溯"——报告里每个数字都能回指到某个工具的返回。
"""
from __future__ import annotations

import json
import logging

from app.agent.prompts import build_data_messages
from app.agent.report_state import ReportState
from app.llm.client import LLMClient
from app.tools.registry import ToolContext, ToolError, ToolRegistry

logger = logging.getLogger(__name__)

MAX_ROUNDS = 3


class DataAgent:
    name = "data"

    def __init__(self, llm: LLMClient, registry: ToolRegistry, settings,
                 trace_id: str = "", retriever=None):
        self.llm = llm
        self.registry = registry
        self.settings = settings
        self.trace_id = trace_id
        self.retriever = retriever

    async def run(self, state: ReportState, emit) -> dict:
        await emit({"type": "node", "node": "data_agent", "status": "start"})
        messages = build_data_messages(state["question"], [])
        schemas = self.registry.schemas_for_llm()
        ctx = ToolContext(settings=self.settings, trace_id=state.get("trace_id", ""),
                          retriever=self.retriever)

        facts: list[dict] = []
        texts: list[str] = []
        used_tools: list[str] = []
        summary = ""

        for _ in range(MAX_ROUNDS):
            try:
                result = await self.llm.chat(messages, tools=schemas, stage="data",
                                             trace_id=state.get("trace_id", ""))
            except Exception as exc:  # noqa: BLE001
                logger.warning("数据 Agent 模型失败: %s", exc)
                summary = "数据查询服务暂时不可用"
                break

            if not result.tool_calls:
                summary = result.content
                break

            messages.append({
                "role": "assistant",
                "content": result.content or None,
                "tool_calls": [
                    {"id": tc.id, "type": "function",
                     "function": {"name": tc.name,
                                  "arguments": json.dumps(tc.arguments, ensure_ascii=False)}}
                    for tc in result.tool_calls
                ],
            })

            for tc in result.tool_calls:
                await emit({"type": "tool_call", "tool": tc.name, "args": tc.arguments})
                used_tools.append(tc.name)
                try:
                    tool_result = await self.registry.execute(tc.name, tc.arguments, ctx)
                    one_line = tool_result.get("summary", "")
                    facts.extend(tool_result.get("facts", []))
                except ToolError as exc:
                    tool_result = {"ok": False, "error": str(exc)}
                    one_line = f"失败: {exc}"
                await emit({"type": "tool_result", "tool": tc.name,
                            "summary": one_line[:160],
                            "ok": bool(tool_result.get("ok", False))})
                messages.append({
                    "role": "tool", "tool_call_id": tc.id,
                    "content": json.dumps(tool_result, ensure_ascii=False,
                                          default=str)[:4000],
                })
                texts.append(one_line)

        await emit({"type": "node", "node": "data_agent", "status": "done"})
        return {
            "facts": facts,
            "tool_text": "\n".join(texts),
            "data_summary": summary,
            "data_done": True,
            "tool_names": used_tools,
        }
