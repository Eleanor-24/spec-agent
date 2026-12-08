"""报告 Agent：把"数据 Agent 的事实"和"检索 Agent 的条文"组装成月报草稿。

它的纪律和其它 Agent 不同：
  - 不许自己算数（只准引用 facts 里的数字）；
  - 不许自己编条文（只准引用 citations 里的条文号）；
  - 结构固定（六段），因为工程月报要能归档、要能被监理按固定格式审。
"""
from __future__ import annotations

import logging

from app.agent.report_state import ReportState
from app.knowledge.conflicts import format_conflict_note
from app.llm.client import LLMClient

logger = logging.getLogger(__name__)

SYSTEM = """你是水利水电工程的监理总工，为混凝土浇筑编写月度质量报告初稿。

输入会给你两部分：
1. 【数据事实】——由数据 Agent 通过只读工具查回的结构化数字（label/value/unit/来源工具）；
2. 【依据条文】——由检索 Agent 从规范库召回并去重后的条文原文（含文档名与条文号）。

写作纪律（违反即视为不合格）：
1. 报告中出现的每一个数字都必须来自【数据事实】，并在其后标注（来源：工具名）；
2. 涉及标准、限值、措施时必须引用【依据条文】，格式：（依据《文档名》章节 › 条文号）；
3. 严禁编造未在输入中出现的数字或结论；数据缺失时写"本期无记录"，不要推测；
4. 若输入给出【规范差异】，必须在相应段落说明差异与适用条件，不得只写一个值；
5. 结构固定为六段：一、施工进度；二、质量验收评定；三、试块强度；四、温控监测；五、问题与预警；六、依据条文摘录；
6. 用 Markdown，小节用 ###，数据尽量用表格或列表，全文控制在 700 字左右。"""


class ReportAgent:
    name = "report"

    def __init__(self, llm: LLMClient):
        self.llm = llm

    async def run(self, state: ReportState, emit) -> dict:
        await emit({"type": "node", "node": "report_agent", "status": "start"})

        facts = state.get("facts") or []
        citations = state.get("citations") or []
        conflicts = state.get("conflicts") or []

        fact_block = "\n".join(
            f"- {f.get('label')}：{f.get('value')}{f.get('unit', '')}"
            for f in facts
        ) or "（本期无工具数据）"

        citation_block = "\n\n".join(
            f"[{i}] 《{c['doc_name']}》{c['section_path']}"
            + (f" › {c['item_no']}条" if c.get("item_no") else "")
            + (f"（适用范围：{c['scope']}）" if c.get("scope") and c["scope"] != "通用" else "")
            + f"\n{c['text']}"
            for i, c in enumerate(citations[:5], 1)
        ) or "（未检索到条文）"

        extra = ""
        if conflicts:
            extra = "\n\n【规范差异】\n" + format_conflict_note(conflicts)

        messages = [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": (
                f"报告需求：{state['question']}\n\n"
                f"【数据事实】\n{fact_block}\n\n"
                f"【依据条文】\n{citation_block}{extra}"
            )},
        ]

        try:
            result = await self.llm.chat(messages, temperature=0.2, stage="report",
                                         trace_id=state.get("trace_id", ""))
            draft = result.content.strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning("报告生成失败: %s", exc)
            draft = (
                "【降级输出】报告生成服务暂不可用，以下为本期数据事实摘要：\n"
                + fact_block
            )
            await emit({"type": "node", "node": "report_agent",
                        "status": "error", "detail": str(exc)[:200]})

        await emit({"type": "node", "node": "report_agent", "status": "done"})
        return {"draft": draft}
