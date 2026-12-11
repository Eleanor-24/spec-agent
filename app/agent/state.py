"""Agent 运行时状态。

两条硬约束：
  1. 所有字段必须可 JSON 序列化 —— 将来上 checkpointer（月报审批挂起）时，
     状态要能存进 PostgreSQL，任何 set / dataclass / ORM 对象都会让序列化失败；
  2. 状态只放"事实"，不放"服务对象"（连接池、客户端不能进 state）。
"""
from __future__ import annotations

from typing import TypedDict


class AgentState(TypedDict, total=False):
    # 输入
    question: str
    history: list[dict]          # [{role, content}]
    trace_id: str
    role: str                    # 角色白名单：default | engineer | auditor | concise

    # 规划结果
    task_type: str               # qa | chat
    topic: str

    # 检索结果（已裁剪成纯 dict，可直接序列化）
    citations: list[dict]
    conflicts: list[dict]        # 跨规范取值冲突：[{metric, values:[...]}]

    # 生成与校验
    # 注意：state 的 key 不能和 LangGraph 的节点 id 重名，
    # 否则 add_node 会直接抛 ValueError（'xxx' is already being used as a state key）。
    # 所以节点叫 answer/verify，状态字段叫 final_answer/verify_result。
    final_answer: str
    verify_result: dict          # {status, checked, issues}
    tool_facts: list[dict]       # 工具返回的事实（数字溯源的来源之一）
    tool_text: str               # 工具返回的原始文本（含日期等，也属于"有来源"）
    tool_summaries: list[str]    # 工具摘要（可直接展示的安全文本，降级时兜底用）

    # 终态
    status: str                  # ok | degraded | error
    degraded_reasons: list[str]
