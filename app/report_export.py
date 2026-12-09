"""月报导出：把图状态里的草稿、数据事实、引用条文、冲突项导成 Word 交付文件。

现场交付习惯是 Word（可编辑、可套用单位模板、可打印盖章），Markdown/Excel 不用于正式月报，
所以只提供 docx 一种格式。

两条排版约定（都是按现场反馈改的）：
- 不输出"生成时间/状态/数据事实"这类系统元信息——那是给运维看的，不该进交付件；
- 草稿里的 Markdown 表格要转成真正的 Word 表格，不能把 `| a | b |` 原样留给读者。

放在独立模块而不是塞进 api/report.py，是因为它是纯格式化逻辑，
可以脱离 HTTP 与数据库单测。
"""

from __future__ import annotations

import io
import re

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt

_TABLE_SEP_RE = re.compile(r"^\s*\|[\s:\-|]+\|\s*$")


def _strip_markdown(text: str) -> str:
    """去掉正文里的 markdown 记号（**加粗**、`代码`），Word 里不需要这些符号。"""
    return text.replace("**", "").replace("`", "")


def _split_row(line: str) -> list[str]:
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    return [_strip_markdown(cell) for cell in cells]


def _is_table_start(lines: list[str], index: int) -> bool:
    """表格的判定：当前行是 |...|，且下一行是 |---|---| 这样的分隔行。"""
    if index + 1 >= len(lines):
        return False
    head, sep = lines[index].lstrip(), lines[index + 1].lstrip()
    return head.startswith("|") and bool(_TABLE_SEP_RE.match(sep)) and "-" in sep


def _collect_table(lines: list[str], index: int) -> tuple[list[list[str]], int]:
    """收集一张表格的所有行（跳过第二行的分隔行），返回行数据与下一处待处理下标。"""
    rows: list[list[str]] = []
    cursor = index
    while cursor < len(lines) and lines[cursor].lstrip().startswith("|"):
        if not _TABLE_SEP_RE.match(lines[cursor]):
            rows.append(_split_row(lines[cursor]))
        cursor += 1
    return rows, cursor


def _add_table(document: Document, rows: list[list[str]]) -> None:
    if not rows:
        return
    columns = max(len(row) for row in rows)
    table = document.add_table(rows=0, cols=columns)
    table.style = "Table Grid"
    for row in rows:
        cells = table.add_row().cells
        for column in range(columns):
            cells[column].text = row[column] if column < len(row) else ""
    document.add_paragraph("")


def build_docx(values: dict) -> bytes:
    """生成 Word 文档：标题 + 正文（含表格）+ 三张附录表。

    刻意不写"生成时间/状态/数字校验"等系统信息：月报是交付件，不是系统日志。
    """
    document = Document()

    normal = document.styles["Normal"]
    normal.font.name = "宋体"
    normal.font.size = Pt(10.5)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")

    document.add_heading("混凝土质量月报", level=1)

    draft = (values.get("draft") or "").strip()
    if draft:
        lines = draft.splitlines()
        # 首行如果是标题，跳过（上面已经写了标题）
        if lines and lines[0].lstrip().startswith("#"):
            lines = lines[1:]

        index = 0
        while index < len(lines):
            if _is_table_start(lines, index):
                rows, index = _collect_table(lines, index)
                _add_table(document, rows)
                continue

            line = lines[index].rstrip()
            index += 1
            if not line.strip():
                continue
            stripped = line.lstrip()
            if stripped.startswith("#"):
                level = min(len(stripped) - len(stripped.lstrip("#")), 3)
                document.add_heading(_strip_markdown(stripped.lstrip("# ").strip()), level=level)
            elif stripped.startswith(("- ", "* ")):
                document.add_paragraph(_strip_markdown(stripped[2:].strip()), style="List Bullet")
            else:
                document.add_paragraph(_strip_markdown(stripped))

    facts = values.get("facts") or []
    document.add_heading("附录 A  数据事实", level=2)
    if facts:
        table = document.add_table(rows=1, cols=3)
        table.style = "Table Grid"
        header = table.rows[0].cells
        header[0].text, header[1].text, header[2].text = "指标", "数值", "单位"
        for fact in facts:
            row = table.add_row().cells
            row[0].text = str(fact.get("label", ""))
            row[1].text = str(fact.get("value", ""))
            row[2].text = str(fact.get("unit", ""))
    else:
        document.add_paragraph("（本期无工具数据）")

    citations = values.get("citations") or []
    document.add_heading("附录 B  引用条文", level=2)
    if citations:
        for index, cite in enumerate(citations, 1):
            document.add_paragraph(
                f"{index}. 《{cite.get('doc_name', '')}》{cite.get('item_no', '')} "
                f"{cite.get('section_path', '')}".rstrip()
            )
    else:
        document.add_paragraph("（无引用）")

    conflicts = values.get("conflicts") or []
    document.add_heading("附录 C  规范差异提示", level=2)
    if conflicts:
        for conflict in conflicts:
            parts = [
                f"{item.get('value', '')}《{item.get('doc_name', '')}》{item.get('item_no', '')}"
                for item in conflict.get("values", [])
            ]
            document.add_paragraph(f"{conflict.get('metric', '')}：{' / '.join(parts)}")
    else:
        document.add_paragraph("（本期未检出跨规范冲突）")

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
