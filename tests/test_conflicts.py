"""跨规范冲突检测测试。

冲突检测是"垂直领域 RAG"区别于通用 RAG 的核心能力，
误报（把重复引用当冲突）和漏报（该提示时没提示）都要锁住。
"""
from __future__ import annotations

from app.knowledge.conflicts import detect_conflicts, extract_values, format_conflict_note


def test_extract_value_after_qualifier() -> None:
    text = "里表温差不应大于 20℃，检查频次每 8h。"
    assert extract_values(text, "里表温差") == ["20"]


def test_extract_value_with_an_or_phrase() -> None:
    text = "关于里表温差控制值：本标准在验收评定时按 22℃ 掌握。"
    assert extract_values(text, "里表温差") == ["22"]


def test_extract_ignores_unrelated_numbers() -> None:
    # "连续 2d" 里的 2 不是限值，不应被抽出
    text = "里表温差连续 2d 超过控制标准时，应暂停上层混凝土浇筑。"
    assert extract_values(text, "里表温差") == []


def test_detect_conflict_between_two_docs() -> None:
    citations = [
        {"doc_name": "温控施工规范", "item_no": "8.1.2",
         "text": "里表温差不应大于 20℃"},
        {"doc_name": "验收评定标准", "item_no": "5.2.3",
         "text": "里表温差在验收评定时按 22℃ 掌握"},
    ]
    conflicts = detect_conflicts(citations)
    assert len(conflicts) == 1
    assert conflicts[0]["metric"] == "里表温差"
    assert {v["value"] for v in conflicts[0]["values"]} == {"20", "22"}


def test_same_value_is_not_conflict() -> None:
    citations = [
        {"doc_name": "A", "item_no": "1.1", "text": "里表温差不应大于 20℃"},
        {"doc_name": "B", "item_no": "2.1", "text": "里表温差不宜大于 20℃"},
    ]
    assert detect_conflicts(citations) == []


def test_no_conflict_when_only_one_doc() -> None:
    assert detect_conflicts([
        {"doc_name": "A", "item_no": "1.1", "text": "入仓温度不宜超过 28℃"},
    ]) == []


def test_conflict_note_lists_all_sources() -> None:
    conflicts = [{
        "metric": "里表温差",
        "values": [
            {"value": "20", "doc_name": "温控施工规范", "item_no": "8.1.2"},
            {"value": "22", "doc_name": "验收评定标准", "item_no": "5.2.3"},
        ],
    }]
    note = format_conflict_note(conflicts)
    assert "规范差异提示" in note
    assert "20" in note and "22" in note
    assert "温控施工规范" in note and "验收评定标准" in note


def test_empty_conflicts_render_nothing() -> None:
    assert format_conflict_note([]) == ""
