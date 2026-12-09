"""月报导出测试：只测格式化逻辑，不依赖图和数据库。"""
from __future__ import annotations

from app.report_export import build_markdown, build_xlsx

VALUES = {
    "status": "ok",
    "draft": "# 2026 年 11 月混凝土质量月报\n\n### 一、施工进度\n本月完成浇筑 19 仓。",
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


def test_markdown_contains_draft_and_appendix() -> None:
    text = build_markdown(VALUES).decode("utf-8")
    assert "本月完成浇筑 19 仓" in text
    assert "附录 A：数据事实" in text
    assert "浇筑仓次" in text
    assert "《水工混凝土温控施工规范》7.1.5～7.1.6" in text
    assert "里表温差" in text


def test_markdown_handles_empty_values() -> None:
    text = build_markdown({}).decode("utf-8")
    assert "月报草稿（空）" in text
    assert "（本期无工具数据）" in text


def test_xlsx_is_a_zip_with_expected_sheets() -> None:
    content = build_xlsx(VALUES)
    # xlsx 本质是 zip，前两个字节是 PK
    assert content[:2] == b"PK"

    import io

    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(content))
    assert workbook.sheetnames == ["概览", "数据事实", "引用条文", "冲突提示", "报告正文"]
    assert workbook["数据事实"]["A2"].value == "浇筑仓次"
    assert workbook["引用条文"]["C2"].value == "7.1.5～7.1.6"
