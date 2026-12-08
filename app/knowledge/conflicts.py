"""跨规范冲突检测（纯函数）。

真实工程里同一个指标常常在多本规范里出现且取值不同：
  - 施工规范：里表温差不应大于 20℃
  - 验收标准：验收评定时按 22℃ 掌握
  - 严寒地区补充规定：里表温差不应大于 18℃

通用 RAG 会默默挑一个数字给你，这在工程上是危险的。
本模块做的事：从检索结果里抽出「指标 → 取值」，同一指标出现多个不同取值时报警，
由上层在回答里显式说明差异与适用条件。

为什么用规则而不是让模型判断：
  模型可能"没注意到"，而规范冲突是有客观事实的（同一指标不同数值），
  规则能 100% 复现，也方便写测试。模型只负责把冲突解释清楚。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# 需要监控的指标词（可扩展）
METRICS = [
    "里表温差",
    "入仓温度",
    "出机温度",
    "浇筑温度",
    "降温速率",
    "养护时间",
    "表面与环境温差",
    "搭接长度",
    "保护层厚度",
]

# 指标 + 限定词 + 数字，例如「里表温差...不应大于 20」「按 22℃ 掌握」
_QUALIFIERS = r"(?:不应大于|不得大于|不宜大于|不得超过|不宜超过|不超过|不大于|按|取)"
_VALUE_PATTERN = r"(\d+(?:\.\d+)?)"


@dataclass
class MetricValue:
    metric: str
    value: str
    doc_name: str
    item_no: str
    text: str
    section_path: str = ""


def extract_values(text: str, metric: str) -> list[str]:
    """从一段文本里抽取某个指标的取值。

    窗口允许跨分号（表格行是「项目：里表温差；控制标准：不应大于 20」这种形式），
    但**不允许跨句号**，否则会把下一句的数字算进来。
    """
    pattern = re.compile(
        re.escape(metric) + r"[^\n。]{0,25}?" + _QUALIFIERS + r"\s*" + _VALUE_PATTERN
    )
    return [m.group(1) for m in pattern.finditer(text)]


def collect(citations: list[dict]) -> list[MetricValue]:
    found: list[MetricValue] = []
    for citation in citations:
        text = citation.get("text", "")
        for metric in METRICS:
            for value in extract_values(text, metric):
                found.append(MetricValue(
                    metric=metric,
                    value=value,
                    doc_name=citation.get("doc_name", ""),
                    item_no=citation.get("item_no", ""),
                    text=text[:80],
                    section_path=citation.get("section_path", ""),
                ))
    return found


def detect_conflicts(citations: list[dict]) -> list[dict]:
    """返回 [{metric, values: [{value, doc_name, item_no}]}]，无冲突返回 []。"""
    grouped: dict[str, list[MetricValue]] = {}
    for item in collect(citations):
        grouped.setdefault(item.metric, []).append(item)

    conflicts = []
    for metric, items in grouped.items():
        distinct = {i.value for i in items}
        # 同一指标至少两个不同取值才算冲突；同值多来源只是重复引用
        if len(distinct) < 2:
            continue
        seen: set[tuple[str, str]] = set()
        values = []
        for item in items:
            key = (item.value, item.doc_name)
            if key in seen:
                continue
            seen.add(key)
            values.append({
                "value": item.value,
                "doc_name": item.doc_name,
                "item_no": item.item_no,
                "section_path": item.section_path,
            })
        conflicts.append({"metric": metric, "values": values})
    return conflicts


def format_conflict_note(conflicts: list[dict]) -> str:
    """把冲突渲染成一段可直接拼进回答的提示。"""
    if not conflicts:
        return ""
    lines = ["⚠️ 规范差异提示（同一指标在不同规范中取值不同，请按工程条件选用）："]
    for conflict in conflicts:
        detail = "；".join(
            f"《{v['doc_name']}》"
            + (f" {v['item_no']}条" if v.get("item_no") else "")
            + f" 为 {v['value']}"
            for v in conflict["values"]
        )
        lines.append(f"· {conflict['metric']}：{detail}")
    return "\n".join(lines) + "\n\n"
