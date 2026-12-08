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

DEGRADED_NOTE = "【安全降级】模型输出未通过数字溯源校验，以下仅展示本轮检索到的条文原文。\n"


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
        await deps.emit({"type": "citation", "items": citations})

        # 跨规范冲突：同一指标在不同规范里取值不同时，必须显式提示，不能默默挑一个
        from app.knowledge.conflicts import detect_conflicts

        conflicts = detect_conflicts(nodes.to_citation_list(results))
        for conflict in conflicts:
            metrics.CONFLICTS.labels(metric=conflict["metric"]).inc()
        if conflicts:
            await deps.emit({"type": "conflict", "items": conflicts})

        await deps.emit({"type": "node", "node": "retrieve", "status": "done"})
        return {"citations": citations, "conflicts": conflicts}

    # ---------------- answer ----------------
    async def answer_node(state: AgentState) -> dict:
        await deps.emit({"type": "node", "node": "answer", "status": "start"})
        messages = build_qa_messages(
            state["question"], state.get("citations", []), state.get("history", []),
            state.get("conflicts"),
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
            {"role": "system", "content": CHAT_SYSTEM},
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
        messages = build_data_messages(state["question"], state.get("history", []))
        schemas = deps.registry.schemas_for_llm()
        ctx = ToolContext(settings=settings, trace_id=state.get("trace_id", ""),
                          retriever=deps.retriever)
        facts: list[dict] = []
        texts: list[str] = []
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
            # 把 assistant 的 tool_calls 原样回填，否则下一轮模型不知道调过什么
            messages.append({
                "role": "assistant",
                "content": result.content or None,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                        },
                    }
                    for tc in result.tool_calls
                ],
            })

            for tc in result.tool_calls:
                await deps.emit({"type": "tool_call", "tool": tc.name, "args": tc.arguments})
                try:
                    tool_result = await deps.registry.execute(tc.name, tc.arguments, ctx)
                    summary = tool_result.get("summary", "")
                    facts.extend(tool_result.get("facts", []))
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
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(tool_result, ensure_ascii=False, default=str)[:4000],
                })
                texts.append(summary)
                texts.append(
                    json.dumps(tool_result, ensure_ascii=False, default=str)[:2000]
                )
        else:
            answer = "（工具调用轮次已达上限，请缩小问题范围后重试）"

        if not answer:
            answer = "（本轮未取到数据）"
        # strict 模式下正文由 verify 节点统一外发，避免重复推送
        if not settings.strict_output_validation:
            await _emit_text(deps, answer)
        await deps.emit({"type": "node", "node": "data", "status": "done"})
        return {"final_answer": answer, "tool_facts": facts,
                "tool_text": "\n".join(texts)}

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
        )
        issues = nodes.collect_issues(answer, pool)
        checked = len(set(nodes.NUMBER_RE.findall(answer)))

        action = "pass"
        base = answer
        degraded = state.get("degraded_reasons", [])

        if issues and settings.strict_output_validation:
            # 草稿还没外发（answer 节点在 strict 模式下只缓存不发送），
            # 所以可以安全地整段替换成"可核验的条文原文"，绝不让无来源数字流出去。
            base = nodes.build_fallback_text(citations, DEGRADED_NOTE)
            action = "replaced"
            degraded = [*degraded, "verification_failed"]

        # 跨规范冲突提示：确定性拼接，不依赖模型是否照做
        conflicts = state.get("conflicts") or []
        final = base
        if conflicts:
            from app.knowledge.conflicts import format_conflict_note

            final = format_conflict_note(conflicts) + base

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
        task = state.get("task_type")
        return task if task in ("qa", "data", "chat") else "qa"

    graph = StateGraph(AgentState)
    graph.add_node("plan", plan_node)
    graph.add_node("retrieve", retrieve_node)
    graph.add_node("answer", answer_node)
    graph.add_node("data", data_node)
    graph.add_node("chat", chat_node)
    graph.add_node("verify", verify_node)

    graph.add_edge(START, "plan")
    graph.add_conditional_edges(
        "plan", route, {"qa": "retrieve", "data": "data", "chat": "chat"}
    )
    graph.add_edge("retrieve", "answer")
    graph.add_edge("answer", "verify")
    graph.add_edge("data", "verify")
    graph.add_edge("verify", END)
    graph.add_edge("chat", END)
    return graph.compile()
