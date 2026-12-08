"""多 Agent 协作用的状态。

与单 Agent 快路径（agent/state.py）分开，因为月报流程的状态更多：
需要记录"数据查了没""草稿写了没""审批过没"。

硬约束依旧：所有字段必须可 JSON 序列化 —— checkpointer 会把整个状态存进 PostgreSQL。
"""
from __future__ import annotations

from typing import TypedDict


class ReportState(TypedDict, total=False):
    # 输入
    question: str
    trace_id: str

    # 检索 Agent 产出
    citations: list[dict]
    conflicts: list[dict]

    # 数据 Agent 产出
    facts: list[dict]
    tool_text: str
    data_summary: str
    data_done: bool
    tool_names: list[str]        # 调过哪些工具（审批恢复后仍要能展示）

    # 报告 Agent 产出
    draft: str

    # 人工审批
    approved: bool
    approval_comment: str
    approval_count: int

    # 校验 Agent 产出
    verify_result: dict

    # 调度
    next_agent: str

    # 终态
    status: str
    degraded_reasons: list[str]
