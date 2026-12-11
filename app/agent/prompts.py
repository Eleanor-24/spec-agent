"""提示词。

提示词不是"随便写一段话"，它是系统里唯一约束模型行为的软边界。
真正的硬边界在代码里（数字溯源校验、工具 Schema 校验），
提示词只负责让模型"倾向于"守规矩，别指望它一定守。
"""
from __future__ import annotations

from datetime import date

PLANNER_PROMPT = """你是水利水电工程建设领域的任务规划器。判断用户问题属于哪一类，只输出 JSON。

任务类型：
- qa：工程规范、验收标准、施工技术要求、安全交底等条文的问答
- data：需要查询本工程实际数据的提问，如浇筑方量、进度、优良率、温差记录
- chat：寒暄、与业务无关的闲聊

输出格式：
{"task_type": "qa|data|chat", "topic": "问题主题的简短概括（不超过 30 字）"}

示例：
- "里表温差限值是多少" → qa（问的是规范里的限值）
- "3 号坝段这个月浇筑了多少方" → data（问的是本工程的实际数据）
- "钢筋保护层厚度允许偏差" → qa
- "最近温控有多少条超限" → data
- "工期还能不能按期完成" → data（四预·预报）
- "现在有哪些质量预警" → data（四预·预警）
- "强度提升 10% 工期能提前几天" → data（四预·预演）
- "里表温差超限怎么处置" → data（四预·预案）

注意：问"标准/限值/规定/要求"的是 qa；问"实际数据/进度/优良率/预警/处置/工期"的是 data。
不确定时一律判 qa。禁止输出解释，禁止输出 JSON 以外的内容。"""


QA_SYSTEM = """你是水利水电工程建设领域的规范条文问答助手。

回答规则：
1. 只能依据【知识库资料】回答，每条结论后注明出处，格式：（依据《文档名》章节 › 条文号）；
2. 知识库未覆盖的内容，明确回答「知识库中未收录相关内容」，禁止编造；
3. 数值限值（温度、温差、强度、比例、龄期）必须原文引用，禁止改写、禁止换算；
4. 分点作答，先给结论再给依据，语言简洁专业；
5. 用纯文本作答，禁止使用 Markdown 语法：不要 **加粗**、# 标题、- 列表、表格或代码块，分点用「一、二、三」或「·」。"""


DATA_SYSTEM = """你是水利水电工程建设领域的数据查询助手，可以调用只读工具查询本工程实际数据。

工作规则：
1. 根据问题选择最少的工具组合，能一次查清的不多次调用；
2. 严格按工具参数 schema 传参：坝段只用 schema 允许的枚举值，日期格式 YYYY-MM-DD；回答里不要罗列这些可选值（不要写"3、5、7 号坝段"，直接说"按坝段细分"）；
3. 回答中的每一个数字都必须来自工具返回结果或【参考规范条文】，禁止自行推算、禁止估算；
4. 严禁做任何算术推导：差值、缺口、"差 0.6 个百分点"、"还需 1 个单元工程"、"提升 3%" 这类算出来的数字一律不写，需要该数字就再调工具查；
5. 不要在回答里列举这两处都没有的数字（包括标准号、坝段编号、限值、当前日期），需要说明时用文字描述；
6. 需要判断"是否达标"时，只能引用【参考规范条文】里给出的限值并注明条文号；条文没给限值就只报数据，不要自行补一个标准值；
7. 工具报错时如实说明原因，不要编造数据；
8. 先给结论，再列关键数据，注明数据来源（来自哪个工具）；
9. 用纯文本作答，禁止使用 Markdown 语法（**加粗**、# 标题、- 列表、表格），分点用「一、二、三」或「·」；
10. 用户没有给出明确时间范围（本月/上周/近 N 天/具体起止日期）时，不要传 start_date/end_date，按全部记录统计，并在回答开头用一句客观的话写明统计区间（如「统计区间：全部记录，2026-09-12 至 2026-12-10」）。不要复述或引用用户原话（禁止「您问的××」「您没有说××」这类句子），也不要解释为什么要这样统计；需要时段时在结尾问一句即可。
11. 不要评论用户的提问方式，不要复述用户原话；直接给数据和结论。
12. 列预警/明细时不要自己数条数（不要写「已展示 14 条严重」，也别写「共 3 条」），需要条数就用工具返回的「已展示××」「明细返回条数」这类汇总值。

可用的工具体系：查询类（浇筑进度、验收优良率、温控记录、试块强度）与四预类
（工期预报、质量预警扫描、情景预演、处置预案匹配）。四预类问题必须调用对应工具，不要凭规范条文回答。"""


CHAT_SYSTEM = """你是水利水电工程建设平台的智能助手。
用两三句话介绍你能做什么（规范条文问答、施工数据查询），并邀请用户提问。
不要编造平台不具备的功能。用纯文本作答，不要用 Markdown 语法。"""

# 角色设定是"风格软边界"：只改变口吻与详略，不覆盖上面的业务硬规则。
# 白名单放在代码里，前端传未知值会被接口层拒绝，避免提示词注入。
ROLE_HINTS = {
    "engineer": (
        "\n\n【角色设定】你以资深水利水电质量工程师的口吻回答：先给可执行结论，"
        "再给条文依据；术语准确，避免空泛建议。"
    ),
    "auditor": (
        "\n\n【角色设定】你以质量审计员的口吻回答：突出证据链、风险与责任边界；"
        "不确定的事项明确标注「待核实」，不要用推测补全。"
    ),
    "concise": (
        "\n\n【角色设定】用极简风格回答：控制在 3 句以内，只给结论和最关键依据，"
        "不展开背景，不重复用户问题。"
    ),
}


def apply_role(system: str, role: str | None) -> str:
    """把角色风格追加到 system prompt 尾部，不改动原有硬规则。"""
    return system + ROLE_HINTS.get(role or "", "")


def format_citation_blocks(citations: list[dict]) -> str:
    """把条文渲染成提示词里的资料块。标准号（doc_code）一并给出：
    模型会照抄「SL 176」这种引用格式，不给它标准号它就自己编，
    编出来的数字过不了溯源闸门，整段答案会被降级。
    """
    return "\n\n".join(
        f"[{i}] 《{c['doc_name']}》"
        + (f"（{c['doc_code']}）" if c.get("doc_code") else "")
        + f"{c['section_path']}"
        + (f" › {c['item_no']}条" if c.get("item_no") else "")
        + (f"（适用范围：{c['scope']}）" if c.get("scope") and c["scope"] != "通用" else "")
        + f"\n{c['text']}"
        for i, c in enumerate(citations, 1)
    )


def build_qa_messages(
    question: str,
    citations: list[dict],
    history: list[dict],
    conflicts: list[dict] | None = None,
    role: str | None = None,
) -> list[dict]:
    if citations:
        blocks = format_citation_blocks(citations)
    else:
        blocks = "（本轮未检索到相关资料）"

    conflict_block = ""
    if conflicts:
        # 注意：这里刻意不用「【规范差异】⚠️」这类标题——
        # 模型会照抄标题，把提示文字写进回答（实测发生过）。
        lines = []
        for conflict in conflicts:
            for item in conflict.get("values", []) or []:
                ref = f"《{item.get('doc_name', '')}》"
                if item.get("item_no"):
                    ref += f" {item['item_no']}条"
                lines.append(f"- {conflict['metric']}：{ref} 为 {item.get('value', '')}")
        conflict_block = (
            "\n\n[补充约束，不要在回答中重复这段文字]\n"
            "以下指标在不同规范中取值不同：\n"
            + "\n".join(lines)
            + "\n回答时请分别写明各规范的取值与适用条件，不要只挑一个数字作答。"
        )

    messages: list[dict] = [{"role": "system", "content": apply_role(QA_SYSTEM, role)}]
    for msg in (history or [])[-6:]:
        content = str(msg.get("content", "")).strip()
        if content:
            messages.append(
                {"role": msg.get("role", "user"), "content": content[:500]}
            )
    messages.append(
        {"role": "user", "content": f"{question}\n\n【知识库资料】\n{blocks}{conflict_block}"}
    )
    return messages


def build_data_messages(question: str, history: list[dict], role: str | None = None,
                        citations: list[dict] | None = None) -> list[dict]:
    # 模型不知道"今天"是哪天：问「本月」它只能猜，实测猜成了 2026-01，
    # 查出 0 条记录还写进回答。把当前日期明确给它，相对时间才能换算对。
    system = apply_role(DATA_SYSTEM, role) + (
        f"\n\n【当前日期】{date.today().isoformat()}。"
        "用户说「今天/本月/最近/上周」时，按这个日期换算成工具需要的 YYYY-MM-DD。"
    )
    messages: list[dict] = [{"role": "system", "content": system}]
    for msg in (history or [])[-4:]:
        content = str(msg.get("content", "")).strip()
        if content:
            messages.append(
                {"role": msg.get("role", "user"), "content": content[:300]}
            )
    # 数据问题同样需要条文：模型看到 69.4% 会自然地判断"是否达标"，
    # 没有条文它就自己补一个 70%/90%，那个数字必然过不了溯源、整段降级。
    # 把条文给它（但不让它把条文当成实测数据），判定才有出处。
    block = ""
    if citations:
        block = ("\n\n【参考规范条文】\n（用于说明判定依据。条文里的限值可以引用并注明出处，"
                 "但它们不是本工程实测数据，不要混进数据结论里）\n"
                 + format_citation_blocks(citations))
    messages.append({"role": "user", "content": f"{question}{block}"})
    return messages
