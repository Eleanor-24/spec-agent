"""LangGraph 编排：plan → retrieve → answer → verify。

为什么用 LangGraph 而不是手写 if-else：
  1. 流程本身成为显式资产（一张图能画出来、能单测、能可视化）；
  2. 条件边把"意图分流"从代码里的分支变成图里的边，新增意图只是加一条边；
  3. 下一步要接 checkpointer + interrupt（月报审批挂起/恢复）时，
     状态机是现成的，手写版要自己实现持久化和恢复。

注意：图是"每次请求编译一次"的（闭包捕获 llm / retriever / emit）。
原因是流式输出需要把 emit 回调注入节点；compile 本身是毫秒级开销。
接 checkpointer 时会改成进程级单例 + 把回调移出状态。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable
from langgraph.graph import END, START, StateGraph

from app.agent import nodes
from app.agent.prompts import (
    CHAT_SYSTEM,
    PLANNER_PROMPT,
    apply_role,
    build_data_messages,
    build_qa_messages,
)
from app.agent.state import AgentState
from app.config import Settings
from app.knowledge.retriever import Retriever
from app.llm.client import LLMClient
from app.obs import metrics
from app.tools.registry import ToolContext, ToolError, ToolRegistry

logger = logging.getLogger(__name__)

Emit = Callable[[dict], Awaitable[None]]
CHUNK_CHARS = 60
# 单次工具结果回喂模型的长度上限。溯源池用的也是这个长度——
# 两者必须一致，否则"模型看到但池子里没有"的数字会被误判成编造。
TOOL_RESULT_CHARS = 4000

DEGRADED_NOTE = "【安全降级】模型输出未通过数字溯源校验，以下仅展示本轮检索到的条文原文。\n"
DEGRADED_DATA_NOTE = "【安全降级】模型输出未通过数字溯源校验，以下仅展示本轮工具返回的数据。\n"


@dataclass
class Deps:
    settings: Settings
    llm: LLMClient
    retriever: Retriever
    registry: ToolRegistry
    emit: Emit


async def _emit_text(deps: Deps, text: str) -> None:
    for i in range(0, len(text), CHUNK_CHARS):
        await deps.emit({"type": "token", "text": text[i : i + CHUNK_CHARS]})


def build_graph(deps: Deps):
    settings = deps.settings

    # ---------------- plan ----------------
    async def plan_node(state: AgentState) -> dict:
        await deps.emit({"type": "node", "node": "plan", "status": "start"})
        question = state["question"]
        plan = nodes.heuristic_plan(question)
        try:
            result = await deps.llm.chat(
                [
                    {"role": "system", "content": PLANNER_PROMPT},
                    {"role": "user", "content": question},
                ],
                json_mode=True,
                temperature=0.0,
                stage="plan",
                trace_id=state.get("trace_id", ""),
            )
            plan = nodes.parse_plan(result.content)
        except Exception as exc:  # noqa: BLE001 规划失败回落启发式，保证可用
            logger.warning("LLM 规划失败，回落启发式: %s", exc)

        # LLM 判成 qa 但问题明显在问数据 → 规则纠正（比反复调提示词可靠）
        if plan["task_type"] == "qa" and nodes.looks_like_data(question):
            plan["task_type"] = "data"
            logger.info("规则纠正意图 qa→data question=%s", question[:40])
        await deps.emit(
            {"type": "plan", "task_type": plan["task_type"], "topic": plan["topic"]}
        )
        await deps.emit({"type": "node", "node": "plan", "status": "done"})
        return {"task_type": plan["task_type"], "topic": plan["topic"]}

    # ---------------- retrieve ----------------
    async def retrieve_node(state: AgentState) -> dict:
        await deps.emit({"type": "node", "node": "retrieve", "status": "start"})
        query = state.get("topic") or state["question"]
        # 冲突检测的召回面要比"回答用的引用"更大：
        # 冲突源常常排在 6~12 名（比如限值写在表格里、表格不一定排进前 5），
        # 只看 top-5 就永远发现不了冲突。
        scan_k = max(settings.top_k, 12)
        try:
            results = await deps.retriever.search(query, top_k=scan_k,
                                                 scopes=settings.scope_list)
        except Exception as exc:  # noqa: BLE001 检索失败不炸整条链，降级为空引用
            logger.exception("检索失败")
            results = []
            await deps.emit({"type": "node", "node": "retrieve",
                             "status": "error", "detail": str(exc)[:200]})
        citations = nodes.to_citation_list(results[: settings.top_k])
        # data 分支也检索（为了给"是否达标"提供条文依据），但前端不展示这些引用：
        # 数据问题里检索到的条文多半与所问指标无关，挂一排引用卡片只是噪音。
        # 模型真在回答里引用了条文时，出处会写在正文里。
        if state.get("task_type") != "data":
            await deps.emit({"type": "citation", "items": citations})

        # 跨规范冲突：同一指标在不同规范里取值不同时，必须显式提示，不能默默挑一个
        from app.knowledge.conflicts import detect_conflicts

        conflicts = detect_conflicts(nodes.to_citation_list(results))
        for conflict in conflicts:
            metrics.CONFLICTS.labels(metric=conflict["metric"]).inc()
        if conflicts and state.get("task_type") != "data":
            await deps.emit({"type": "conflict", "items": conflicts})

        await deps.emit({"type": "node", "node": "retrieve", "status": "done"})
        return {"citations": citations, "conflicts": conflicts}

    # ---------------- answer ----------------
    async def answer_node(state: AgentState) -> dict:
        await deps.emit({"type": "node", "node": "answer", "status": "start"})
        messages = build_qa_messages(
            state["question"], state.get("citations", []), state.get("history", []),
            state.get("conflicts"), state.get("role"),
        )
        buffer: list[str] = []
        strict = settings.strict_output_validation
        try:
            async for token in deps.llm.stream(messages, stage="answer",
                                               trace_id=state.get("trace_id", "")):
                buffer.append(token)
                if not strict:
                    await deps.emit({"type": "token", "text": token})
        except Exception as exc:  # noqa: BLE001 模型故障转降级输出
            logger.warning("模型流式输出失败: %s", exc)
            await deps.emit({"type": "node", "node": "answer",
                             "status": "error", "detail": str(exc)[:200]})
            text = nodes.build_fallback_text(
                state.get("citations", []),
                "【降级输出】模型服务暂不可用，以下仅展示本轮检索到的条文原文。\n",
            )
            # strict 模式下正文由 verify 节点统一外发，这里不能再发一次
            if not settings.strict_output_validation:
                await _emit_text(deps, text)
            await deps.emit({"type": "node", "node": "answer", "status": "done"})
            return {"final_answer": text, "status": "degraded",
                    "degraded_reasons": ["model_unavailable"]}

        text = "".join(buffer).strip()
        await deps.emit({"type": "node", "node": "answer", "status": "done"})
        return {"final_answer": text}

    # ---------------- chat（短路分支，不走检索）----------------
    async def chat_node(state: AgentState) -> dict:
        await deps.emit({"type": "node", "node": "chat", "status": "start"})
        messages = [
            {"role": "system", "content": apply_role(CHAT_SYSTEM, state.get("role"))},
            *[
                {"role": m.get("role", "user"), "content": str(m.get("content", ""))[:500]}
                for m in (state.get("history") or [])[-4:]
            ],
            {"role": "user", "content": state["question"]},
        ]
        text = ""
        try:
            async for token in deps.llm.stream(messages, stage="chat",
                                               trace_id=state.get("trace_id", "")):
                text += token
                await deps.emit({"type": "token", "text": token})
        except Exception as exc:  # noqa: BLE001
            logger.warning("闲聊分支模型失败: %s", exc)
            text = "服务暂时不可用，请稍后重试。"
            await _emit_text(deps, text)
        await deps.emit({"type": "node", "node": "chat", "status": "done"})
        return {"final_answer": text, "status": "ok"}

    # ---------------- data（Function Calling 工具调用）----------------
    async def data_node(state: AgentState) -> dict:
        await deps.emit({"type": "node", "node": "data", "status": "start"})
        messages = build_data_messages(state["question"], state.get("history", []),
                                       state.get("role"), state.get("citations"))
        schemas = deps.registry.schemas_for_llm()
        ctx = ToolContext(settings=settings, trace_id=state.get("trace_id", ""),
                          retriever=deps.retriever)
        facts: list[dict] = []
        texts: list[str] = []
        summaries: list[str] = []
        answer = ""
        max_rounds = 3

        for _ in range(max_rounds):
            try:
                result = await deps.llm.chat(messages, tools=schemas,
                                             stage="data",
                                             trace_id=state.get("trace_id", ""))
            except Exception as exc:  # noqa: BLE001
                logger.warning("数据分支模型失败: %s", exc)
                answer = "数据查询服务暂时不可用，请稍后重试。"
                break

            if not result.tool_calls:
                answer = result.content
                break
            # 参数先用规则校正（没给时间范围就删掉模型自己加的起止日期），
            # 回填给模型的也必须是校正后的参数，否则模型会以为它传的日期生效了
            calls = [(tc, nodes.sanitize_tool_args(dict(tc.arguments or {}),
                                                   state["question"]))
                     for tc in result.tool_calls]
            # 把 assistant 的 tool_calls 回填，否则下一轮模型不知道调过什么
            messages.append({
                "role": "assistant",
                "content": result.content or None,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(args, ensure_ascii=False),
                        },
                    }
                    for tc, args in calls
                ],
            })

            for tc, args in calls:
                await deps.emit({"type": "tool_call", "tool": tc.name, "args": args})
                try:
                    tool_result = await deps.registry.execute(tc.name, args, ctx)
                    summary = tool_result.get("summary", "")
                    facts.extend(tool_result.get("facts", []))
                    if summary:
                        summaries.append(summary)
                except ToolError as exc:
                    # 参数错/超时/越权：把错误回喂给模型，让它自己改
                    tool_result = {"ok": False, "error": str(exc)}
                    summary = f"失败: {exc}"
                await deps.emit({
                    "type": "tool_result",
                    "tool": tc.name,
                    "summary": summary[:200],
                    "ok": bool(tool_result.get("ok", False)),
                })
                payload = json.dumps(tool_result, ensure_ascii=False, default=str)
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": payload[:TOOL_RESULT_CHARS],
                })
                texts.append(summary)
                # 溯源池必须和模型看到的内容一模一样：原先这里是 2000、上面是 4000，
                # 记录一多（比如预警扫描返回 20 条明细），模型引用了 2000 之后的内容
                # 就会被判成编造——工具明明返回过这个数字。
                texts.append(payload[:TOOL_RESULT_CHARS])
                # 本次实际执行的查询参数也算"有出处"：模型会写「我按 2026-01-01 至
                # 2026-01-31 查询」，这些数字是系统真正执行过的，不该判成编造
                texts.append(json.dumps(args, ensure_ascii=False))
        else:
            answer = "（工具调用轮次已达上限，请缩小问题范围后重试）"

        if not answer:
            answer = "（本轮未取到数据）"
        # strict 模式下正文由 verify 节点统一外发，避免重复推送
        if not settings.strict_output_validation:
            await _emit_text(deps, answer)
        await deps.emit({"type": "node", "node": "data", "status": "done"})
        return {"final_answer": answer, "tool_facts": facts,
                "tool_text": "\n".join(texts), "tool_summaries": summaries}

    # ---------------- verify（数字溯源闸门）----------------
    async def verify_node(state: AgentState) -> dict:
        await deps.emit({"type": "node", "node": "verify", "status": "start"})
        answer = state.get("final_answer", "")
        citations = state.get("citations", [])

        if not answer:
            await deps.emit({"type": "node", "node": "verify", "status": "skipped"})
            return {"verify_result": {"status": "skipped", "checked": 0, "issues": []},
                    "status": "degraded", "degraded_reasons": ["empty_answer"]}

        pool = nodes.number_pool(
            citations, state["question"], state.get("tool_facts"),
            state.get("tool_text", ""), state.get("conflicts"),
            state.get("history"),
        )
        issues = nodes.collect_issues(answer, pool)
        checked = len(set(nodes.NUMBER_RE.findall(answer)))

        action = "pass"
        base = answer
        degraded = state.get("degraded_reasons", [])

        if issues and settings.strict_output_validation:
            # 草稿还没外发（answer 节点在 strict 模式下只留在内存不发送），
            # 所以可以安全地整段替换成"可核验的原文"，绝不让无来源数字流出去。
            summaries = state.get("tool_summaries") or []
            if state.get("task_type") == "data" and summaries:
                # 数据问题用户要的是数据，降级时退回工具摘要（数据库算出来的原文），
                # 而不是条文——条文答不了"这个坝段浇了多少方"
                base = nodes.build_tool_fallback_text(summaries, DEGRADED_DATA_NOTE)
            elif citations:
                base = nodes.build_fallback_text(citations, DEGRADED_NOTE)
            elif state.get("task_type") == "data":
                base = nodes.build_tool_fallback_text([], DEGRADED_DATA_NOTE)
            else:
                base = nodes.build_fallback_text([], DEGRADED_NOTE)
            action = "replaced"
            degraded = [*degraded, "verification_failed"]

        # 冲突提示不再拼进正文：前端用 conflict 事件渲染成卡片，
        # 拼进正文会出现"卡片 + 正文"重复展示两份。
        final = base

        if settings.strict_output_validation:
            await _emit_text(deps, final)

        await deps.emit({
            "type": "verify",
            "status": "pass" if not issues else "warn",
            "checked": checked,
            "issues": issues[:10],
            "action": action,
        })
        metrics.VERIFY_RESULT.labels(
            status="pass" if not issues else "warn", action=action
        ).inc()
        await deps.emit({"type": "node", "node": "verify", "status": "done"})
        return {
            "final_answer": final,
            "verify_result": {"status": "pass" if not issues else "warn",
                              "checked": checked, "issues": issues},
            "status": "ok" if not issues else "degraded",
            "degraded_reasons": degraded,
        }

    def route(state: AgentState) -> str:
        """plan 之后：只有闲聊短路，其余都要检索。

        数据分支也要检索：模型看到 69.4% 会自然地判断"是否达标"，
        没有条文它就自己补一个 70%/90%——那个数字必然过不了溯源、整段降级。
        把条文一起给它，判定才有出处（条文不能当实测数据用，见 DATA_SYSTEM）。
        """
        return "chat" if state.get("task_type") == "chat" else "retrieve"

    def route_after_retrieve(state: AgentState) -> str:
        return "data" if state.get("task_type") == "data" else "answer"

    graph = StateGraph(AgentState)
    graph.add_node("plan", plan_node)
    graph.add_node("retrieve", retrieve_node)
    graph.add_node("answer", answer_node)
    graph.add_node("data", data_node)
    graph.add_node("chat", chat_node)
    graph.add_node("verify", verify_node)

    graph.add_edge(START, "plan")
    graph.add_conditional_edges(
        "plan", route, {"retrieve": "retrieve", "chat": "chat"}
    )
    graph.add_conditional_edges(
        "retrieve", route_after_retrieve, {"answer": "answer", "data": "data"}
    )
    graph.add_edge("answer", "verify")
    graph.add_edge("data", "verify")
    graph.add_edge("verify", END)
    graph.add_edge("chat", END)
    return graph.compile()
