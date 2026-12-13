"""节点里的纯逻辑：可单独测试，不依赖网络与数据库。

把这些函数从 LangGraph 的节点里剥出来，是为了让"判断"和"接线"分离：
  - 这里只做纯函数运算（启发式规划、解析、数字核对）；
  - graph.py 负责把 LLM / 检索器 / 事件回调接起来。
这样 80% 的逻辑可以零依赖单测，只有 20% 需要真调模型。
"""
from __future__ import annotations

import json
import re

# 支持 3.2.1 这种多级条文号整体匹配；
# 如果写成 \d+(\.\d+)? 会把 "3.2.1" 拆成 "3.2" 和 "1"，制造大量误报。
NUMBER_RE = re.compile(r"\d+(?:\.\d+)*")

# 四类意图的关键词兜底（LLM 规划失败时用）
_CHAT_RE = re.compile(r"^(你好|您好|hi|hello|在吗|你是谁|你能做什么|谢谢|再见)")
_QA_HINT_RE = re.compile(
    r"要求|规定|标准|限值|不得|不应|允许|偏差|温度|温差|强度|龄期|验收|评定|"
    r"条文|规范|怎么办|如何处理|多少"
)

# 「要查数据」的强信号：出现数量/统计类说法，且不是在问标准
_DATA_RE = re.compile(
    r"浇筑了?多少|多少方|多少条|几方|方量|浇筑量|累计|进度|优良率|合格率|"
    r"几条|几个仓|统计|本月浇筑|最近浇筑|超限|"
    r"工期|按期|提前几天|滞后|预警|处置|预案|怎么处理|富余系数|试块强度"
)
_EXCLUDE_RE = re.compile(r"限值|标准|规定|要求|规范|条文|依据|什么是")

# 「要出报告」的强信号：报告需要多 Agent 协作 + 人工审批，不该走单 Agent 管道
_REPORT_RE = re.compile(r"月报|日报|周报|质量报告|生成.{0,6}报告|编写.{0,6}报告|起草.{0,6}报告")


def looks_like_report(question: str) -> bool:
    """判断是不是"生成报告"类请求。

    为什么要单独判：报告链路是多 Agent + 人工审批，和单 Agent 的问答链完全不同。
    如果不在入口分流，模型会拿规范条文硬答一份"没有实测数据的月报"——
    用户看到的是"答非所问"，而且完全没用到报告能力。
    """
    return bool(_REPORT_RE.search(question or ""))


def looks_like_data(question: str) -> bool:
    """规则判定：这个问题是不是在问「本工程的实际数据」。

    为什么要这条规则：LLM 规划器偶尔会把"3 号坝段浇筑了多少方"判成 qa，
    于是走了检索而不是工具，最后拿规范条文回答数据问题——答非所问。
    规则兜底比调提示词更可靠，也更容易测试。
    """
    text = question or ""
    return bool(_DATA_RE.search(text)) and not _EXCLUDE_RE.search(text)


# 「问题里有没有明确的时间范围」——决定要不要让模型自己换算起止日期。
# 刻意不收裸的「最近」：那句话没有时段，模型只能猜，猜出来就是一会儿一个月一会儿全部。
_TIME_SCOPE_RE = re.compile(
    r"今天|昨天|前天|本周|这周|上周|下周|本月|这个月|当月|上月|上个月|"
    r"今年|去年|明年|季度|上半年|下半年|"
    r"(最近|近|过去)\s*[一二三四五六七八九十百两\d]+\s*(天|日|周|星期|个月|月|年)|"
    r"\d{4}\s*[-/年]|\d{1,2}\s*月"
)


def has_time_scope(question: str) -> bool:
    return bool(_TIME_SCOPE_RE.search(question or ""))


def sanitize_tool_args(args: dict, question: str) -> dict:
    """用户没给时间范围时，删掉模型自作主张加的起止日期。

    同一句「最近浇筑了多少方」，模型有时按最近一个月查、有时按全部查——
    口径随采样漂移，比答错更难排查。统一成：没给时段就查全部，
    并在回答里写明统计区间。
    """
    if not args:
        return {}
    if has_time_scope(question):
        return args
    return {k: v for k, v in args.items() if k not in ("start_date", "end_date")}


def heuristic_plan(question: str) -> dict:
    text = (question or "").strip()
    if _CHAT_RE.search(text.lower()):
        return {"task_type": "chat", "topic": text[:30]}
    # 兜底一律判 qa：本项目的默认路径是知识库问答，判错成本最低
    return {"task_type": "qa", "topic": text[:30]}


def parse_plan(raw: str) -> dict:
    """解析规划器 JSON；模型偶尔会包 ```json 或加解释，这里做容错。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            raise
        data = json.loads(match.group(0))

    task_type = data.get("task_type")
    if task_type not in ("qa", "chat"):
        task_type = "qa"
    topic = str(data.get("topic") or "")[:60]
    return {"task_type": task_type, "topic": topic}


def to_citation_list(results) -> list[dict]:
    """把检索结果裁成可 JSON 序列化的 dict（状态必须可序列化，见 state.py）。"""
    return [
        {
            "index": i,
            "chunk_id": r.chunk_id,
            # chunk_id 的格式是 "{doc_code}#{序号}"（见 splitter），标准号直接取出来，
            # 提示词里给模型看、溯源池里也算它有出处——否则模型写「SL 176」会被判编造
            "doc_code": r.chunk_id.split("#", 1)[0],
            "doc_name": r.doc_name,
            "doc_type": r.doc_type,
            "section_path": r.section_path,
            "item_no": r.item_no,
            "kind": r.kind,
            "scope": r.scope,
            "text": r.text[:400],
            "score": r.score,
            "rerank_score": round(getattr(r, "rerank_score", 0.0), 4),
            "vector_score": r.vector_score,
            "bm25_score": r.bm25_score,
            "via": list(r.via),
        }
        for i, r in enumerate(results, 1)
    ]


def _canonical(num: str) -> str:
    """把「整数的小数写法」归一到整数，消除格式漂移导致的误判。

    数字溯源是字符串精确比对，工具返回 30768.0、模型写 30768 会被判成两个数字。
    这里把 30768.0 / 30768.00 这类整数的小数形式统一成 30768。
    非整数（3.08）与条文号（3.2.1，float 解析失败）保持原样。
    """
    try:
        value = float(num)
        if value == int(value):
            return str(int(value))
    except ValueError:
        pass
    return num


def number_pool(
    citations: list[dict],
    question: str,
    facts: list[dict] | None = None,
    tool_text: str = "",
    conflicts: list[dict] | None = None,
    history: list[dict] | None = None,
) -> set[str]:
    """允许出现的数字集合 = 检索条文 ∪ 工具返回 ∪ 用户问题 ∪ 冲突提示 ∪ 对话历史。

    conflicts 必须纳入：冲突检测的召回面（12 条）大于回答引用面（5 条），
    提示里会出现「没被引用但确实存在」的条文号和取值。
    模型会照着提示写这些数字，不纳入池就会被误判成编造。

    history 也必须纳入：data 分支把上一轮问答原样喂给模型（build_data_messages），
    模型重答同一问题时常常直接复用上一轮已经核验过的数字、并且不再调工具
    ——此时 tool_facts 为空，上一轮的 30768.0 / 55 仓全被判成编造，整段降级。
    把历史算进池不会放过幻觉：历史里出现的只能是「用户已经看到的」内容，
    要么通过了溯源，要么是降级时由条文/工具摘要拼出来的，本身就是有出处的。
    """
    pool: set[str] = set(NUMBER_RE.findall(question or ""))
    for msg in history or []:
        pool.update(NUMBER_RE.findall(str(msg.get("content", ""))))
    for c in citations:
        pool.update(NUMBER_RE.findall(c.get("text", "")))
        pool.update(NUMBER_RE.findall(c.get("item_no", "")))
        # 标准号（SL-176 / GB-50496）也是模型会写出来的数字，必须算有出处
        pool.update(NUMBER_RE.findall(c.get("doc_code", "")))
        pool.update(NUMBER_RE.findall(c.get("doc_name", "")))
        # 章节路径里也有数字（"4 浇筑温度控制"、"4.2 入仓温度"），
        # 模型引用时会原样写出来，不纳入池就会被误判成编造。
        pool.update(NUMBER_RE.findall(c.get("section_path", "")))
    for fact in facts or []:
        pool.update(NUMBER_RE.findall(f"{fact.get('value', '')}{fact.get('unit', '')}"))
        pool.update(NUMBER_RE.findall(str(fact.get("label", ""))))
    pool.update(NUMBER_RE.findall(tool_text or ""))
    for conflict in conflicts or []:
        pool.update(NUMBER_RE.findall(str(conflict.get("metric", ""))))
        for item in conflict.get("values", []) or []:
            pool.update(NUMBER_RE.findall(str(item.get("value", ""))))
            pool.update(NUMBER_RE.findall(str(item.get("item_no", ""))))
            pool.update(NUMBER_RE.findall(str(item.get("doc_name", ""))))
            # 章节号也要进池：模型引用时会写「《规范》7 温控设计 › 7.1.5条」，
            # 这个 7 来自 section_path，不收进来就会被判成编造
            pool.update(NUMBER_RE.findall(str(item.get("section_path", ""))))
    # 归一化：整数的小数写法统一成整数（30768.0 → 30768），
    # 否则模型换个精度写同一个数就被误判为「无出处数字」。
    return {_canonical(n) for n in pool}


def _is_list_marker(text: str, start: int, end: int) -> bool:
    """豁免列表序号（"1." "2、" "**3.**"），它们不是业务数字。

    注意：模型经常把序号写成加粗形式（`**1. 《规范》**`），
    如果只判断"行首是否为空"就会把它们当成编造数字——
    这是实测踩到的误杀，一行正确定位就能避免整段被降级。
    """
    after = text[end : end + 2]
    if not re.match(r"^\s*[.、)）]", after):
        return False
    line_prefix = text[:start].rsplit("\n", 1)[-1]
    # 允许行首只有 markdown 修饰符：空格、*、#、-、>
    return re.fullmatch(r"[\s*#>\-]*", line_prefix) is not None


def collect_issues(answer: str, pool: set[str]) -> list[dict]:
    """找出回答里"没有来源"的数字。

    这是防幻觉的硬边界：模型可能凭空写出一个"应控制在 25℃ 以内"，
    提示词拦不住它，只有逐数字比对才拦得住。
    """
    issues: list[dict] = []
    seen: set[str] = set()
    for match in NUMBER_RE.finditer(answer or ""):
        token = match.group(0)
        seen.add(token)
        if _canonical(token) in pool or _is_list_marker(answer, match.start(), match.end()):
            continue
        left = max(0, match.start() - 24)
        right = min(len(answer), match.end() + 24)
        issues.append({
            "number": token,
            "context": answer[left:right].replace("\n", " "),
        })
    return issues


def build_fallback_text(citations: list[dict], note: str) -> str:
    """校验不通过时的安全输出：只给可核验的条文原文，不给模型的话。"""
    if not citations:
        return note + "本轮未检索到相关资料，请补充关键词后重试。"
    lines = [note]
    for c in citations[:3]:
        head = f"《{c['doc_name']}》{c['section_path']}"
        if c.get("item_no"):
            head += f" › {c['item_no']}条"
        lines.append(f"\n【{head}】\n{c['text'][:200]}")
    return "".join(lines)


def build_tool_fallback_text(summaries: list[str], note: str) -> str:
    """数据分支降级时的安全输出：退回工具摘要（数据库算出来的原文）。

    为什么不能复用 build_fallback_text：数据分支根本不走检索，citations 永远是空的，
    复用会输出「本轮未检索到相关资料」——数据其实查到了，只是答案没通过溯源，
    这句话会让用户以为查库失败，从而去补关键词重试。
    """
    kept = [s for s in (summaries or []) if s]
    if not kept:
        return note + "本轮工具未返回可用数据，请补充查询条件后重试。"
    return note + "".join(f"\n{summaries_text}" for summaries_text in kept[:3])
