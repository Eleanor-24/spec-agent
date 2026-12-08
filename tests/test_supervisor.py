"""多 Agent 编排测试：supervisor 路由 + 图可编译 + 审批上限。

真实跑图需要 LLM 与数据库，这里只锁"不需要外部依赖"的部分：
  - 决策顺序是否与业务一致（这是多 Agent 最容易写错的地方）
  - 图能否编译（节点名与 state key 冲突会直接抛异常）
  - 审批是否有上限（防无限打回）
"""
from __future__ import annotations

from langgraph.checkpoint.memory import MemorySaver

from app.agent.report_state import ReportState
from app.agent.supervisor import MAX_APPROVAL_ROUNDS, ReportDeps, build_report_graph
from app.agent.supervisor import decide_next
from app.config import Settings


def _state(**kwargs) -> ReportState:
    base: ReportState = {
        "question": "生成 11 月质量月报",
        "citations": [],
        "conflicts": [],
        "facts": [],
        "tool_text": "",
        "data_done": False,
        "draft": "",
        "approved": False,
        "approval_count": 0,
        "degraded_reasons": [],
    }
    base.update(kwargs)  # type: ignore[typeddict-item]
    return base


def test_first_step_is_retrieval() -> None:
    assert decide_next(_state()) == "retrieval_agent"


def test_after_citations_goes_to_data() -> None:
    assert decide_next(_state(citations=[{"doc_name": "A"}])) == "data_agent"


def test_after_data_goes_to_report() -> None:
    state = _state(citations=[{"doc_name": "A"}], data_done=True)
    assert decide_next(state) == "report_agent"


def test_after_draft_goes_to_approval() -> None:
    state = _state(citations=[{"doc_name": "A"}], data_done=True, draft="草稿")
    assert decide_next(state) == "approval"


def test_after_approved_goes_to_verify() -> None:
    state = _state(citations=[{"doc_name": "A"}], data_done=True,
                   draft="草稿", approved=True)
    assert decide_next(state) == "verify_agent"


def test_rejected_approval_sends_back_to_report() -> None:
    # 被打回后草稿被清空，supervisor 会重新路由到报告 Agent
    state = _state(citations=[{"doc_name": "A"}], data_done=True,
                   draft="", approved=False, approval_count=1)
    assert decide_next(state) == "report_agent"


def test_graph_compiles_with_node_names_not_colliding_state_keys() -> None:
    deps = ReportDeps(settings=Settings(), llm=None, retriever=None, registry=None)
    graph = build_report_graph(deps, MemorySaver())
    assert graph is not None


def test_approval_round_limit_is_bounded() -> None:
    # 上限存在的意义：反复打回不能变成无限循环（每轮都要花一次 LLM 调用）
    assert 1 <= MAX_APPROVAL_ROUNDS <= 3
