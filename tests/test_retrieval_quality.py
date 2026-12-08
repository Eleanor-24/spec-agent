"""BM25 与数字溯源测试。"""
from __future__ import annotations

from app.agent import nodes
from app.knowledge.bm25 import BM25Index, tokenize


def test_tokenize_keeps_clause_numbers() -> None:
    tokens = tokenize("应符合 3.2.1 条的规定")
    assert "3.2.1" in tokens


def test_tokenize_chinese_uses_bigrams() -> None:
    tokens = tokenize("里表温差")
    assert "里表" in tokens and "表温" in tokens


def test_bm25_ranks_exact_term_higher() -> None:
    index = BM25Index()
    index.build([
        ("c1", "混凝土浇筑温度不宜超过 28℃"),
        ("c2", "钢筋保护层厚度允许偏差为 ±5mm"),
        ("c3", "里表温差不应大于 20℃，降温速率不超过 1.5℃/d"),
    ])
    hits = index.search("里表温差限值", top_k=2)
    assert hits[0][0] == "c3"


def test_bm25_empty_index_is_safe() -> None:
    assert BM25Index().search("任意查询") == []


def test_number_pool_collects_from_citations_and_question() -> None:
    pool = nodes.number_pool(
        [{"text": "里表温差不应大于 20℃", "item_no": "3.2.1",
          "section_path": "3 质量标准 › 3.2 温控"}], "7 号坝段情况如何"
    )
    assert "20" in pool
    assert "3.2.1" in pool
    assert "3.2" in pool          # 章节号也必须进池，否则引用格式会被误判


def test_number_pool_includes_tool_text() -> None:
    pool = nodes.number_pool([], "问题", [{"label": "方量", "value": 30768.0, "unit": "m³"}],
                             "浇筑日期 2026-09-09")
    assert "30768.0" in pool or "30768" in pool
    assert "2026" in pool


def test_number_pool_includes_conflict_values() -> None:
    """冲突提示里的取值和条文号必须进池。

    冲突检测的召回面比回答引用面大，提示里会出现"没被引用但真实存在"的条文号；
    模型会照着提示写，不纳入池就会把正确回答判成编造。
    """
    conflicts = [{
        "metric": "里表温差",
        "values": [
            {"value": "20", "doc_name": "水工规范", "item_no": "7.1.5～7.1.6"},
            {"value": "25", "doc_name": "国标", "item_no": "5.1.4"},
        ],
    }]
    pool = nodes.number_pool([], "问题", conflicts=conflicts)
    assert "20" in pool and "25" in pool
    assert "7.1.5" in pool and "7.1.6" in pool


def test_collect_issues_flags_unsourced_number() -> None:
    answer = "根据规范，里表温差应控制在 25℃ 以内。"
    pool = {"20"}
    issues = nodes.collect_issues(answer, pool)
    assert any(i["number"] == "25" for i in issues)


def test_collect_issues_ignores_list_markers() -> None:
    answer = "1. 第一条结论\n2. 第二条结论"
    assert nodes.collect_issues(answer, set()) == []


def test_collect_issues_ignores_bold_list_markers() -> None:
    """模型常把序号写成 `**1. xxx**`，不能当成编造数字。"""
    answer = "**1. 《大体积混凝土施工标准》：25℃**\n**2. 《水工混凝土施工规范》：20℃**"
    assert nodes.collect_issues(answer, {"25", "20"}) == []


def test_collect_issues_still_flags_real_numbers() -> None:
    assert nodes.collect_issues("应控制在 99℃ 以内", {"20"})


def test_collect_issues_passes_when_all_numbers_sourced() -> None:
    answer = "里表温差不应大于 20℃，依据 3.2.1 条。"
    assert nodes.collect_issues(answer, {"20", "3.2.1"}) == []


def test_heuristic_plan_routes_chat() -> None:
    assert nodes.heuristic_plan("你好")["task_type"] == "chat"


def test_looks_like_data_accepts_quantity_questions() -> None:
    assert nodes.looks_like_data("3号坝段最近浇筑了多少方混凝土")
    assert nodes.looks_like_data("本月浇筑进度怎么样")
    assert nodes.looks_like_data("最近温控有多少条超限")


def test_looks_like_data_rejects_standard_questions() -> None:
    assert not nodes.looks_like_data("里表温差限值是多少")
    assert not nodes.looks_like_data("钢筋保护层厚度允许偏差要求")


def test_heuristic_plan_defaults_to_qa() -> None:
    assert nodes.heuristic_plan("里表温差限值是多少")["task_type"] == "qa"


def test_parse_plan_tolerates_fenced_json() -> None:
    raw = '```json\n{"task_type": "qa", "topic": "温控要求"}\n```'
    assert nodes.parse_plan(raw) == {"task_type": "qa", "topic": "温控要求"}


def test_parse_plan_falls_back_on_illegal_type() -> None:
    assert nodes.parse_plan('{"task_type": "unknown"}')["task_type"] == "qa"


def test_fallback_text_only_contains_citations() -> None:
    text = nodes.build_fallback_text(
        [{"doc_name": "温控规范", "section_path": "3.2", "item_no": "3.2.1",
          "text": "里表温差不应大于 20℃"}],
        "【安全降级】",
    )
    assert "里表温差不应大于 20℃" in text
    assert "3.2.1" in text
