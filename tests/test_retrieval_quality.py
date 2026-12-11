"""BM25 与数字溯源测试。"""
from __future__ import annotations

from app.agent import nodes
from app.agent.prompts import QA_SYSTEM, apply_role, build_data_messages, build_qa_messages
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


def test_time_scope_detects_explicit_ranges() -> None:
    assert nodes.has_time_scope("5号坝段本月浇筑进度")
    assert nodes.has_time_scope("上周温控记录")
    assert nodes.has_time_scope("最近一个月浇筑了多少方")
    assert nodes.has_time_scope("2026-11-01 之后的验收记录")


def test_time_scope_ignores_bare_recent() -> None:
    """只说「最近」没有时段：模型只能猜，必须按"未指定"处理。"""
    assert not nodes.has_time_scope("3号坝段最近浇筑了多少方")


def test_sanitize_tool_args_drops_dates_without_time_scope() -> None:
    """没给时段却传了起止日期 → 删掉，保证每次都是同一口径（全部记录）。"""
    args = {"dam_block": 3, "start_date": "2026-11-11", "end_date": "2026-12-11"}
    cleaned = nodes.sanitize_tool_args(args, "3号坝段最近浇筑了多少方")
    assert cleaned == {"dam_block": 3}


def test_sanitize_tool_args_keeps_dates_with_time_scope() -> None:
    args = {"dam_block": 5, "start_date": "2026-12-01", "end_date": "2026-12-11"}
    assert nodes.sanitize_tool_args(args, "5号坝段本月浇筑了多少方") == args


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


def test_number_pool_includes_history() -> None:
    """多轮里模型复用上一轮的数字，不能被判成编造。

    复现的线上问题：data 分支把上一轮问答喂给模型，模型重答同一问题时
    直接复用「30768.0 / 55 仓」并且不再调工具 → tool_facts 为空 →
    这些数字全被判成无出处 → 整段降级。
    """
    history = [
        {"role": "user", "content": "3号坝段最近浇筑了多少方"},
        {"role": "assistant",
         "content": "累计 30768.0 立方米，共 55 仓，日期 2026-09-12 至 2026-12-10"},
    ]
    pool = nodes.number_pool([], "3号坝段最近浇筑了多少方", history=history)
    # 池里的数字已归一化（30768.0 → 30768），比对时也用归一化后的写法
    assert "30768" in pool and "55" in pool
    assert "2026" in pool


def test_history_carryover_answer_passes_verification() -> None:
    """同一问题重答、且本轮没调工具：只要数字来自历史，就不该降级。"""
    answer = "3号坝段累计浇筑方量为 30768.0 立方米，共 55 仓。"
    history = [{"role": "assistant",
                "content": "累计浇筑 30768.0 立方米，浇筑仓次 55 仓。"}]
    pool = nodes.number_pool([], "3号坝段最近浇筑了多少方", history=history)
    assert nodes.collect_issues(answer, pool) == []


def test_number_pool_still_flags_new_numbers_when_history_present() -> None:
    """放宽历史不等于放宽幻觉：历史里没有的数字仍然要被拦下。"""
    pool = nodes.number_pool([], "3号坝段最近浇筑了多少方",
                             history=[{"role": "assistant",
                                       "content": "累计浇筑 30768.0 立方米。"}])
    issues = nodes.collect_issues("累计浇筑 40000 立方米。", pool)
    assert any(i["number"] == "40000" for i in issues)


def test_tool_fallback_uses_summary_not_retrieval_text() -> None:
    """数据分支降级要展示工具摘要，不能误报「未检索到资料」。"""
    text = nodes.build_tool_fallback_text(
        ["共 55 仓，累计浇筑 30768.0m³，浇筑日期 2026-09-12～2026-12-10。"],
        "【安全降级】",
    )
    assert "30768.0" in text
    assert "未检索到" not in text


def test_tool_fallback_without_data_is_honest() -> None:
    text = nodes.build_tool_fallback_text([], "【安全降级】")
    assert "未返回可用数据" in text


def test_number_pool_includes_citation_doc_code() -> None:
    """标准号（SL-176）也是数字，模型引用它必须算有出处。"""
    pool = nodes.number_pool(
        [{"text": "优良率不低于 70%", "doc_code": "SL-176", "item_no": "4.1.6",
          "section_path": "4 质量评定"}], "优良率是多少"
    )
    assert "176" in pool and "70" in pool


def test_standard_based_judgement_is_sourced() -> None:
    """「69.4%，低于 SL-176 规定的 70%」这类回答不该被降级。

    数据分支现在会带条文进来，判定用的限值和标准号都必须能在池里找到出处。
    """
    citations = [{"doc_name": "质量检验与评定规程", "doc_code": "SL-176",
                  "section_path": "4 质量评定", "item_no": "4.1.6",
                  "text": "分部工程优良标准：所含单元工程全部合格，其中优良率不低于 70%。"}]
    facts = [{"label": "单元工程总数", "value": 36, "unit": "个"},
             {"label": "优良率", "value": 69.4, "unit": "%"}]
    pool = nodes.number_pool(citations, "单元工程验收优良率是多少", facts)
    answer = "优良率 69.4%，低于 SL-176 4.1.6 条规定的 70%。"
    assert nodes.collect_issues(answer, pool) == []


def test_build_data_messages_includes_citations() -> None:
    citations = [{"doc_name": "质量检验与评定规程", "doc_code": "SL-176",
                  "section_path": "4 质量评定", "item_no": "4.1.6",
                  "text": "优良率不低于 70%。"}]
    content = build_data_messages("优良率是多少", [], role="default",
                                  citations=citations)[-1]["content"]
    assert "【参考规范条文】" in content
    assert "SL-176" in content and "4.1.6" in content


def test_build_data_messages_without_citations_is_question_only() -> None:
    content = build_data_messages("3号坝段浇筑了多少方", [])[-1]["content"]
    assert content == "3号坝段浇筑了多少方"


def test_build_data_messages_injects_today() -> None:
    """「本月」要能换算成日期：模型不知道今天是哪天，只能靠提示词告诉它。"""
    messages = build_data_messages("5号坝段本月浇筑了多少方", [])
    assert "【当前日期】" in messages[0]["content"]


def test_role_hint_is_additive_and_default_is_unchanged() -> None:
    assert apply_role(QA_SYSTEM, "default") == QA_SYSTEM
    hinted = apply_role(QA_SYSTEM, "auditor")
    assert hinted.startswith(QA_SYSTEM)
    assert "质量审计员" in hinted
    assert "禁止编造" in hinted  # 角色只改风格，不覆盖硬规则


def test_build_qa_messages_applies_role() -> None:
    citations = [{"doc_name": "温控规范", "section_path": "3.2",
                  "item_no": "3.2.1", "scope": "通用", "text": "里表温差不应大于 20℃"}]
    default = build_qa_messages("里表温差限值？", citations, [], role="default")
    concise = build_qa_messages("里表温差限值？", citations, [], role="concise")
    assert default[0]["content"] == QA_SYSTEM
    assert "3 句以内" in concise[0]["content"]
