"""校验 Agent：不生成，只核对。

它是整条链路的"守门员"：
  - 核对报告里每个数字是否能在 facts / 条文 / 工具返回原文里找到出处；
  - 检出未溯源数字时不修正文案，而是把事实摆出来（降级输出）。

为什么单独一个 Agent 而不是塞进报告 Agent 的提示词：
  模型不会严格检查自己刚写的东西。独立角色 + 确定性规则才拦得住。
"""
from __future__ import annotations

import logging

from app.agent import nodes
from app.agent.report_state import ReportState
from app.knowledge.conflicts import format_conflict_note

logger = logging.getLogger(__name__)

DEGRADED_NOTE = "【安全降级】报告未通过数字溯源校验，以下仅展示本期数据事实与条文原文。\n"


class VerifyAgent:
    name = "verify"

    def __init__(self, strict: bool = True):
        self.strict = strict

    async def run(self, state: ReportState, emit) -> dict:
        await emit({"type": "node", "node": "verify_agent", "status": "start"})

        draft = state.get("draft", "")
        citations = state.get("citations") or []
        facts = state.get("facts") or []
        conflicts = state.get("conflicts") or []

        pool = nodes.number_pool(
            citations, state.get("question", ""), facts, state.get("tool_text", ""),
            conflicts,
        )
        issues = nodes.collect_issues(draft, pool)
        checked = len(set(nodes.NUMBER_RE.findall(draft)))

        final = draft
        degraded = list(state.get("degraded_reasons") or [])
        if issues and self.strict:
            fact_block = "\n".join(
                f"- {f.get('label')}：{f.get('value')}{f.get('unit', '')}"
                for f in facts
            ) or "（本期无工具数据）"
            final = DEGRADED_NOTE + fact_block
            degraded.append("verification_failed")

        conflicts = state.get("conflicts") or []
        if conflicts:
            final = format_conflict_note(conflicts) + final
        result = {"status": "pass" if not issues else "warn",
                  "checked": checked, "issues": issues[:20]}
        await emit({"type": "verify", "checked": checked,
                    "status": result["status"], "issues": issues[:10],
                    "action": "replaced" if (issues and self.strict) else "pass"})
        await emit({"type": "node", "node": "verify_agent", "status": "done"})
        return {
            "draft": final,
            "verify_result": result,
            "status": "ok" if not issues else "degraded",
            "degraded_reasons": degraded,
        }
