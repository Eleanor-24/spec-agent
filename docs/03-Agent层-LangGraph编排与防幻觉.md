# 03 · Agent 层：LangGraph 编排与防幻觉闸门

---

## 一、图长什么样

```python
graph = StateGraph(AgentState)
graph.add_node("plan", plan_node)
graph.add_node("retrieve", retrieve_node)
graph.add_node("answer", answer_node)
graph.add_node("chat", chat_node)
graph.add_node("verify", verify_node)

graph.add_edge(START, "plan")
graph.add_conditional_edges("plan", route, {"qa": "retrieve", "chat": "chat"})
graph.add_edge("retrieve", "answer")
graph.add_edge("answer", "verify")
graph.add_edge("verify", END)
graph.add_edge("chat", END)
```

**条件边**是 LangGraph 的核心语法：`route(state)` 返回一个字符串，图按这个字符串选下一条边。
加一个意图（比如 `data`）只需要在 `route` 里多返回一个值、在 mapping 里多一条边，已有节点一行不动。

---

## 二、State 为什么必须可序列化（第 6 天自测题）

`AgentState` 是 `TypedDict`，只放基本类型 + list + dict：

```python
class AgentState(TypedDict, total=False):
    question: str
    citations: list[dict]     # 不是 list[Retrieved]（dataclass 不保证可序列化）
    answer: str
    verify: dict
```

原因：接 checkpointer 时，整个 state 要 JSON 序列化后存进 PostgreSQL。
一旦 state 里放了 `set`、dataclass、数据库连接，序列化直接失败。

> **这是 LangGraph 项目最常见的崩溃点**，也是面试可以讲的坑：*"状态里我只放事实，不放服务对象。"*

---

## 三、四个节点各自在做什么

| 节点 | 输入 | 输出 | 失败怎么办 |
|---|---|---|---|
| `plan` | question | task_type, topic | 回落关键词启发式（保证永远有结果） |
| `retrieve` | topic | citations | 检索异常 → 空 citations + error 事件，链路继续 |
| `answer` | citations, history | answer | 模型故障 → 降级为条文直出 |
| `verify` | answer, citations | verify, status | 有未溯源数字 → 整段替换 |

**统一的失败哲学：任何一个节点挂掉，都不能让整条链挂掉，但也不能假装成功。**
所以有 `degraded_reasons` 和 `status ∈ {ok, degraded, error}`。

---

## 四、防幻觉闸门（本项目最值得讲的设计）

### 问题

模型会写出"里表温差应控制在 25℃ 以内"——而规范里是 20℃。
提示词里写"禁止编造数字"**拦不住**它。

### 解法：数字溯源（verify 节点）

```python
pool = number_pool(citations, question)   # 允许出现的数字集合
issues = collect_issues(answer, pool)     # 回答里不在池中的数字
```

允许池 = 本轮检索到的条文里的数字 ∪ 用户问题里的数字。
凡是不在池里的数字，都是"无来源数字"。

### 严格模式（`STRICT_OUTPUT_VALIDATION=true`）

关键在 **answer 节点不立即发送**：

```python
strict = settings.strict_output_validation
async for token in llm.stream(messages):
    buffer.append(token)
    if not strict:
        await emit({"type": "token", "text": token})   # 非严格：边生成边发
```

于是 verify 节点拿到完整草稿后，可以决定**替换整段**而不是"事后道歉"：

```python
if issues and strict:
    final = build_fallback_text(citations, DEGRADED_NOTE)  # 只给条文原文
    await _emit_text(deps, final)
```

用户看到的是可核验的条文原文 + 一句"未通过校验"，而不是一段可能错误的漂亮话。

### 权衡（面试官一定会问）

| | 严格模式 | 非严格模式 |
|---|---|---|
| 首字延迟 | 高（等整段生成完） | 低（边生成边吐） |
| 幻觉风险 | 无来源数字不会流出 | 可能流出 |
| 适用 | 规范问答、数据结论 | 闲聊、头脑风暴 |

> 一句话：*"我选择用『首字慢 2 秒』换『不输出错误数字』，因为工程场景里错一个温度限值比慢两秒严重得多。"*

### 一个细节：为什么要豁免列表序号

`collect_issues` 里有个 `_is_list_marker`：

```python
return (not before_line_start.strip()) and re.match(r"^\s*[.、)）]", after)
```

否则"1. 结论"里的 `1` 会被当成无来源数字，把每一段正常的分点回答都判成"校验失败"。
**这类边界处理就是"你真的跑过"和"你只是写了个 demo"的区别。**

---

## 五、SSE 那一层（chat.py）

### 三个必须有的机制

| 机制 | 代码 | 不做的后果 |
|---|---|---|
| 心跳 | 15s 没事件就发 `: heartbeat` | 中间代理 60s 断连，用户看到"回答一半停了" |
| 总超时 | `asyncio.wait_for(..., 180s)` | 模型卡住时请求永远不结束，连接堆积 |
| 断开取消 | `finally: task.cancel()` | 用户关页面后，后台还在烧 token |

### 为什么要队列（背压）

```python
queue = asyncio.Queue(maxsize=128)
```

如果直接 `yield` 到网络，客户端读得慢时会撑爆内存。
队列满 → `emit` 里的 `await queue.put()` 阻塞 → 生产端被反压 → 内存不会无限涨。
**这就是"背压"，面试常问。**

### `X-Accel-Buffering: no` 是给谁看的

给 Nginx。不关缓冲，Nginx 会把 token 攒着一次性发，打字机效果消失——
这是"只在本机测过、一上生产就变成一坨"的经典事故。

---

## 六、下一步（M3）要加什么

| 能力 | 实现 | 为什么这层才需要 |
|---|---|---|
| checkpointer | `PostgresSaver`，`thread_id=session_id` | 月报审批要隔天恢复 |
| interrupt | 审批节点 `interrupt()`，前端 `POST /api/report/approve` | 高危动作要人工确认 |
| 条件边回环 | verify 失败 → 回 `answer` 带意见重写，最多 2 次 | 现在是"降级"，将来是"重试" |

**回环一定要加上限**（2 次），否则模型可能无限自我修订，成本失控——
这是"反思循环"类 Agent 最典型的翻车点。

---

## 七、多 Agent：月报链路（已实现）

单 Agent 快路径之外，月报走一条 supervisor 编排的慢路径：

```
                ┌──────────────────────────────┐
                ▼                              │
    START ─▶ supervisor ─┬─▶ retrieval_agent ──┤
                         ├─▶ data_agent ───────┤
                         ├─▶ report_agent ─────┤
                         ├─▶ approval ─────────┘  ← interrupt 挂起
                         └─▶ verify_agent ─▶ END
```

**四个 Agent 的边界是硬的：**

| Agent | 提示词纪律 | 工具白名单 | 输出契约 |
|---|---|---|---|
| retrieval_agent | 只准引用条文，必须给条文号 | 无（只查库） | `citations` / `conflicts` |
| data_agent | 数字只能来自工具返回 | 3 个只读业务工具 | `facts` / `tool_text` |
| report_agent | 六段结构，数字标来源 | 无（只写） | `draft` |
| verify_agent | 不生成，只核对 | 无 | `verify_result` |

**三个设计要点：**

1. **supervisor 用规则而不是 LLM。** 月报流程由业务决定，不存在临场判断的空间；
   用 LLM 决定顺序只多一次调用和一份不确定性。多 Agent 的价值在**角色隔离**，不在让模型猜流程。
2. **Agent 之间只传结论，不传过程。** `citations`/`facts`/`draft` 是结构化契约，
   各自的完整对话上下文不外泄，否则上下文会指数膨胀。
3. **审批用 interrupt + PostgresSaver。** 状态写进 PostgreSQL，人可以两天后再点"通过"，
   图从断点继续，不需要重查数据；打回则清空草稿回 report_agent，最多 2 轮。

**实测：** 发起 → `waiting_approval`（9 条事实、3 次工具调用、5 条引用、六段式草稿）
→ 通过 → 校验 28 个数字 0 问题；打回 → 重写后 round=2 再次挂起。

