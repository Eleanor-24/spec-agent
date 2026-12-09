"""月报导出：把图状态里的草稿、数据事实、引用条文、冲突项导成文件。

两种格式：
- xlsx：给不熟悉 Markdown 的人看，也方便贴进汇报材料；
- md：保留原文结构，方便二次编辑或提交到文档库。

放在独立模块里而不是塞进 api/report.py，是因为它是"格式化"逻辑，
与 HTTP 无关，可以单独测试（不需要起图、不需要数据库）。
"""
from __future__ import annotations

import io
from datetime import datetime


def _meta_rows(values: dict) -> list[tuple[str, object]]:
    verify = values.get("verify_result") or {}
    return [
        ("生成时间", datetime.now().strftime("%Y-%m-%d %H:%M")),
        ("状态", values.get("status", "unknown")),
        ("数据事实", len(values.get("facts") or [])),
        ("引用条文", len(values.get("citations") or [])),
        ("工具调用", len(values.get("tool_names") or [])),
        ("数字校验", "通过" if verify.get("status") == "pass" else ("未通过" if verify else "未校验")),
        ("核对数字数", verify.get("checked", 0)),
    ]


def build_markdown(values: dict) -> bytes:
    """导出 Markdown：草稿 + 三张附录表。"""
    lines: list[str] = []
    draft = (values.get("draft") or "").strip()
    lines.append(draft if draft else "# 月报草稿（空）")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 附录 A：数据事实")
    facts = values.get("facts") or []
    if facts:
        lines.append("| 指标 | 数值 | 单位 |")
        lines.append("| --- | --- | --- |")
        for fact in facts:
            lines.append(f"| {fact.get('label', '')} | {fact.get('value', '')} | {fact.get('unit', '')} |")
    else:
        lines.append("（本期无工具数据）")

    lines.append("")
    lines.append("## 附录 B：引用条文")
    citations = values.get("citations") or []
    if citations:
        for index, cite in enumerate(citations, 1):
            lines.append(
                f"{index}. 《{cite.get('doc_name', '')}》"
                f"{cite.get('item_no', '')} {cite.get('section_path', '')}".rstrip()
            )
    else:
        lines.append("（无引用）")

    lines.append("")
    lines.append("## 附录 C：规范差异提示")
    conflicts = values.get("conflicts") or []
    if conflicts:
        for conflict in conflicts:
            parts = [
                f"{item.get('value', '')}《{item.get('doc_name', '')}》{item.get('item_no', '')}"
                for item in conflict.get("values", [])
            ]
            lines.append(f"- {conflict.get('metric', '')}：{' / '.join(parts)}")
    else:
        lines.append("（本期未检出跨规范冲突）")
    lines.append("")
    return "\n".join(lines).encode("utf-8")


def build_xlsx(values: dict) -> bytes:  # pragma: no cover - 依赖 openpyxl
    """导出 Excel：概览、数据事实、引用条文、冲突提示、报告正文 五个 sheet。"""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    workbook = Workbook()

    sheet = workbook.active
    sheet.title = "概览"
    sheet["A1"] = "混凝土质量月报"
    sheet["A1"].font = Font(size=14, bold=True)
    for row, (key, value) in enumerate(_meta_rows(values), start=3):
        sheet.cell(row=row, column=1, value=key).font = Font(bold=True)
        sheet.cell(row=row, column=2, value=value)
    sheet.column_dimensions["A"].width = 16
    sheet.column_dimensions["B"].width = 28

    facts_sheet = workbook.create_sheet("数据事实")
    facts_sheet.append(["指标", "数值", "单位"])
    for cell in facts_sheet[1]:
        cell.font = Font(bold=True)
    for fact in values.get("facts") or []:
        facts_sheet.append([fact.get("label", ""), fact.get("value", ""), fact.get("unit", "")])
    facts_sheet.column_dimensions["A"].width = 34
    facts_sheet.column_dimensions["B"].width = 16
    facts_sheet.column_dimensions["C"].width = 10

    citation_sheet = workbook.create_sheet("引用条文")
    citation_sheet.append(["序号", "规范", "条文号", "章节"])
    for cell in citation_sheet[1]:
        cell.font = Font(bold=True)
    for index, cite in enumerate(values.get("citations") or [], 1):
        citation_sheet.append([
            index,
            cite.get("doc_name", ""),
            cite.get("item_no", ""),
            cite.get("section_path", ""),
        ])
    citation_sheet.column_dimensions["B"].width = 40
    citation_sheet.column_dimensions["C"].width = 18
    citation_sheet.column_dimensions["D"].width = 36

    conflict_sheet = workbook.create_sheet("冲突提示")
    conflict_sheet.append(["指标", "取值", "规范", "条文号"])
    for cell in conflict_sheet[1]:
        cell.font = Font(bold=True)
    for conflict in values.get("conflicts") or []:
        for item in conflict.get("values", []):
            conflict_sheet.append([
                conflict.get("metric", ""),
                item.get("value", ""),
                item.get("doc_name", ""),
                item.get("item_no", ""),
            ])
    conflict_sheet.column_dimensions["A"].width = 16
    conflict_sheet.column_dimensions["C"].width = 40

    body_sheet = workbook.create_sheet("报告正文")
    for line in (values.get("draft") or "").splitlines():
        body_sheet.append([line])
    body_sheet.column_dimensions["A"].width = 100

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
