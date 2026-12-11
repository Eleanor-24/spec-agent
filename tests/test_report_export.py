"""月报导出测试：只测格式化逻辑，不依赖图和数据库。"""
from __future__ import annotations

import io
from datetime import date

from docx import Document

from app.report_export import build_docx, build_export_filename

DRAFT = """# 2026 年 11 月混凝土质量月报

### 一、施工进度
本月完成浇筑 **19 仓**，累计方量 10217.9m³。

### 二、质量验收评定
| 项目 | 数值 |
| --- | --- |
| 单元工程总数 | 4 个 |
| 优良率 | 100.0% |

评定依据主控项目要求。
"""

VALUES = {
    "status": "ok",
    "draft": DRAFT,
    "facts": [
        {"label": "浇筑仓次", "value": 19, "unit": "仓"},
        {"label": "累计方量", "value": 10217.9, "unit": "m³"},
    ],
    "citations": [
        {"doc_name": "水工混凝土温控施工规范", "item_no": "7.1.5～7.1.6", "section_path": "7 温度控制"},
    ],
    "conflicts": [
        {"metric": "里表温差", "values": [
            {"value": "20", "doc_name": "水工混凝土温控施工规范", "item_no": "7.1.6"},
            {"value": "22", "doc_name": "混凝土单元工程验收评定标准", "item_no": "5.2.3"},
        ]},
    ],
    "tool_names": ["query_pour_progress"],
    "verify_result": {"status": "pass", "checked": 30},
}


def _document(values: dict) -> Document:
    return Document(io.BytesIO(build_docx(values)))


def test_docx_is_a_zip() -> None:
    assert build_docx(VALUES)[:2] == b"PK"


def test_no_system_meta_in_document() -> None:
    """交付件里不应出现"生成时间/状态/数字校验"这类系统信息。"""
    text = "\n".join(p.text for p in _document(VALUES).paragraphs)
    for banned in ("生成时间", "状态：", "数据事实：", "数字校验", "核对数字数"):
        assert banned not in text


def test_body_content_and_markdown_cleaned() -> None:
    text = "\n".join(p.text for p in _document(VALUES).paragraphs)
    assert "一、施工进度" in text
    assert "本月完成浇筑 19 仓" in text
    assert "**" not in text


def test_markdown_table_becomes_word_table() -> None:
    document = _document(VALUES)
    # 第一张表来自正文草稿，第二张是附录 A 的数据事实
    assert len(document.tables) >= 2

    body_table = document.tables[0]
    assert body_table.rows[0].cells[0].text == "项目"
    assert body_table.rows[0].cells[1].text == "数值"
    assert body_table.rows[1].cells[0].text == "单元工程总数"
    assert body_table.rows[2].cells[1].text == "100.0%"

    # 表格的分隔行（|---|---|）不能留在正文里
    text = "\n".join(p.text for p in document.paragraphs)
    assert "|---" not in text


def test_appendix_sections_present() -> None:
    text = "\n".join(p.text for p in _document(VALUES).paragraphs)
    assert "附录 A  数据事实" in text
    assert "附录 B  引用条文" in text
    assert "附录 C  规范差异提示" in text


def test_handles_empty_values() -> None:
    document = _document({})
    text = "\n".join(p.text for p in document.paragraphs)
    assert "混凝土质量月报" in text
    assert "（本期无工具数据）" in text
    assert "（无引用）" in text


def test_filename_has_block_period_and_kind() -> None:
    """文件名自解释：谁（坝段）-哪一期-什么文件。"""
    assert (build_export_filename("生成2026年11月3号坝段混凝土质量月报")
            == "3号坝段-2026年11月-混凝土质量月报")


def test_filename_accepts_dash_year_month_and_week_report() -> None:
    assert (build_export_filename("2026-11 5号坝段质量周报")
            == "5号坝段-2026年11月-混凝土质量周报")


def test_filename_falls_back_to_export_month() -> None:
    assert (build_export_filename("生成月报", date(2026, 12, 12))
            == "2026年12月-混凝土质量月报")


def test_filename_has_no_path_or_space_characters() -> None:
    name = build_export_filename('生成 2026/11 3 号坝段<质量>月报')
    assert not any(ch in name for ch in '\\/:*?"<>| ')
    assert name == "3号坝段-2026年11月-混凝土质量月报"
