"""内置只读业务工具。

三条约束：
  1. 全部只读 —— Agent 只查不写，避免"模型幻觉导致写坏数据"；
  2. 参数受限 —— 坝段只允许 3/5/7，日期必须是 YYYY-MM-DD；
  3. 返回统一结构 {summary, facts, records} —— facts 供数字溯源校验使用。

facts 是防幻觉的关键：模型回答里的每个数字，都必须能在 facts 里找到出处。
"""
from __future__ import annotations

import math
from datetime import date, timedelta

from app.db.pool import get_pool
from app.tools.registry import ToolContext, ToolRegistry, ToolSpec

DAM_BLOCKS = [3, 5, 7]

_DAM_PARAM = {
    "type": "integer",
    "enum": DAM_BLOCKS,
    "description": "坝段编号，只能是 3、5、7；不传表示全部坝段",
}
_DATE_PARAM = {
    "type": "string",
    "description": "日期，格式 YYYY-MM-DD",
}


def _where(args: dict, date_field: str) -> tuple[str, list]:
    conds, params = ["TRUE"], []
    if args.get("dam_block") is not None:
        conds.append("dam_block = %s")
        params.append(args["dam_block"])
    if args.get("start_date"):
        conds.append(f"{date_field} >= %s")
        params.append(args["start_date"])
    if args.get("end_date"):
        conds.append(f"{date_field} <= %s")
        params.append(args["end_date"])
    return " AND ".join(conds), params


async def query_pour_progress(args: dict, ctx: ToolContext) -> dict:
    where, params = _where(args, "pour_date")
    sql = (
        "SELECT COUNT(*), COALESCE(SUM(volume_m3), 0), "
        "       COALESCE(MIN(pour_date), NULL), COALESCE(MAX(pour_date), NULL), "
        "       COALESCE(MAX(elevation), 0) "
        f"FROM pour_records WHERE {where}"
    )
    async with get_pool().connection() as conn:
        cur = await conn.execute(sql, params)
        count, volume, first_day, last_day, max_el = await cur.fetchone()

    volume = float(volume)
    facts = [
        {"label": "浇筑仓次", "value": int(count), "unit": "仓"},
        {"label": "累计浇筑方量", "value": round(volume, 1), "unit": "m³"},
        {"label": "最高浇筑高程", "value": round(float(max_el), 2), "unit": "m"},
    ]
    if int(count) == 0:
        # 空结果不能拼成「浇筑日期 None～None」：降级兜底会把摘要原样展示给用户，
        # None 看起来像系统坏了，而且 0.00m 这种占位值也会被当成真实数据
        summary = "未查询到符合条件的浇筑记录。"
    else:
        summary = (
            f"共 {int(count)} 仓，累计浇筑 {volume:.1f}m³，"
            f"浇筑日期 {first_day}～{last_day}，最高高程 {float(max_el):.2f}m。"
        )
    return {"summary": summary, "facts": facts,
            "records": [{"仓次": int(count), "方量m³": round(volume, 1)}]}


async def query_acceptances(args: dict, ctx: ToolContext) -> dict:
    where, params = _where(args, "eval_date")
    sql = (
        "SELECT result, COUNT(*) FROM acceptance_records "
        f"WHERE {where} GROUP BY result"
    )
    async with get_pool().connection() as conn:
        cur = await conn.execute(sql, params)
        rows = await cur.fetchall()

    counts = {r[0]: int(r[1]) for r in rows}
    total = sum(counts.values())
    excellent = counts.get("优良", 0)
    rate = (excellent / total * 100) if total else 0.0

    facts = [
        {"label": "单元工程总数", "value": total, "unit": "个"},
        {"label": "优良单元数", "value": excellent, "unit": "个"},
        {"label": "优良率", "value": round(rate, 1), "unit": "%"},
    ]
    detail = "、".join(f"{k} {v} 个" for k, v in sorted(counts.items())) or "无记录"
    return {
        "summary": f"共评定 {total} 个单元工程，优良率 {rate:.1f}%（{detail}）。",
        "facts": facts,
        "records": [{"result": k, "count": v} for k, v in sorted(counts.items())],
    }


async def query_thermal_alerts(args: dict, ctx: ToolContext) -> dict:
    threshold = float(args.get("threshold_c") or 20.0)
    where, params = _where(args, "obs_date")
    sql = (
        "SELECT COUNT(*), COALESCE(MAX(diff_c), 0), "
        "       COUNT(*) FILTER (WHERE diff_c > %s) "
        f"FROM thermal_records WHERE {where} AND TRUE"
    )
    params_with_threshold = [threshold, *params]
    async with get_pool().connection() as conn:
        cur = await conn.execute(sql, params_with_threshold)
        total, max_diff, alerts = await cur.fetchone()

    facts = [
        {"label": "温控观测记录数", "value": int(total), "unit": "条"},
        {"label": "里表温差最大值", "value": round(float(max_diff), 2), "unit": "℃"},
        {"label": f"超 {threshold:.0f}℃ 记录数", "value": int(alerts), "unit": "条"},
    ]
    summary = (
        f"共 {int(total)} 条温控记录，里表温差最大值 {float(max_diff):.2f}℃，"
        f"超过 {threshold:.0f}℃ 的有 {int(alerts)} 条。"
    )
    return {"summary": summary, "facts": facts,
            "records": [{"超限条数": int(alerts), "最大温差℃": round(float(max_diff), 2)}]}


async def query_test_blocks(args: dict, ctx: ToolContext) -> dict:
    """试块强度：合格率、最低实测值、富余系数。"""
    where, params = _where(args, "test_date")
    if args.get("pass_only") is True:
        where += " AND pass = TRUE"
    sql = (
        "SELECT COUNT(*), COUNT(*) FILTER (WHERE pass), "
        "       COALESCE(MIN(measured_mpa), 0), COALESCE(AVG(measured_mpa), 0), "
        "       COALESCE(AVG(design_mpa), 0) "
        f"FROM test_block_records WHERE {where}"
    )
    async with get_pool().connection() as conn:
        cur = await conn.execute(sql, params)
        total, passed, min_mpa, avg_mpa, avg_design = await cur.fetchone()

    total, passed = int(total), int(passed)
    rate = (passed / total * 100) if total else 0.0
    factor = (float(avg_mpa) / float(avg_design)) if avg_design else 0.0
    facts = [
        {"label": "试块组数", "value": total, "unit": "组"},
        {"label": "合格组数", "value": passed, "unit": "组"},
        {"label": "试块合格率", "value": round(rate, 1), "unit": "%"},
        {"label": "最低实测强度", "value": round(float(min_mpa), 1), "unit": "MPa"},
        {"label": "平均富余系数", "value": round(factor, 2), "unit": ""},
    ]
    summary = (f"共 {total} 组试块，合格 {passed} 组（{rate:.1f}%），"
               f"最低实测 {float(min_mpa):.1f}MPa，平均富余系数 {factor:.2f}。")
    return {"summary": summary, "facts": facts,
            "records": [{"试块组数": total, "合格率%": round(rate, 1)}]}


async def forecast_completion(args: dict, ctx: ToolContext) -> dict:
    """工期预报：按近 N 天浇筑强度外推节点完成日期。"""
    window = int(getattr(ctx.settings, "forecast_window_days", 30))
    dam = args.get("dam_block")

    sql = ("SELECT dam_block, target_el, remaining_volume_m3, deadline "
           "FROM schedule_targets")
    params: list = []
    if dam is not None:
        sql += " WHERE dam_block = %s"
        params.append(dam)
    sql += " ORDER BY dam_block, target_el"

    async with get_pool().connection() as conn:
        cur = await conn.execute(sql, params)
        targets = await cur.fetchall()

        if not targets:
            return {"summary": "未找到对应坝段的节点目标。", "facts": [], "records": []}

        # 近 window 天的日均强度
        cur = await conn.execute(
            "SELECT COALESCE(SUM(volume_m3), 0) FROM pour_records "
            "WHERE pour_date >= CURRENT_DATE - %s::int",
            (window,),
        )
        recent_vol = float((await cur.fetchone())[0])

    daily = recent_vol / window if window else 0.0
    facts: list[dict] = []
    records: list[dict] = []
    parts: list[str] = []

    for dam_block, el, remaining, deadline in targets:
        remaining = float(remaining)
        days = math.ceil(remaining / daily) if daily > 0 else None
        eta = date.today() + timedelta(days=days) if days is not None else None
        verdict = "无法外推"
        delta_days = None
        if eta is not None:
            delta_days = (deadline - eta).days
            verdict = "可满足" if eta <= deadline else "存在滞后风险"
        facts.extend([
            {"label": f"{dam_block}号坝段 EL.{float(el):.1f}m 剩余方量",
             "value": round(remaining, 0), "unit": "m³"},
            {"label": f"{dam_block}号坝段近{window}天日均强度",
             "value": round(daily, 1), "unit": "m³/d"},
            {"label": f"{dam_block}号坝段预计天数", "value": days, "unit": "天"},
            {"label": f"{dam_block}号坝段节点工期", "value": str(deadline)},
            # 提前/滞后天数由工具算好：让模型自己用日期相减，等于逼它编数字
            {"label": f"{dam_block}号坝段较节点提前天数",
             "value": delta_days, "unit": "天"},
        ])
        records.append({
            "坝段": dam_block, "目标高程": float(el),
            "剩余方量m³": round(remaining, 0),
            "预计完成": str(eta) if eta else "无法外推",
            "节点日期": str(deadline), "判定": verdict,
        })
        parts.append(
            f"{dam_block}号坝段 EL.{float(el):.1f}m 剩余 {remaining:.0f}m³，"
            f"按近{window}天日均 {daily:.0f}m³/d 需 {days} 天，"
            f"预计 {eta} 完成，节点 {deadline}，{verdict}"
            if eta else f"{dam_block}号坝段近{window}天无浇筑记录，无法外推"
        )

    return {"summary": "；".join(parts) + "。", "facts": facts, "records": records}


async def scan_quality_warnings(args: dict, ctx: ToolContext) -> dict:
    """质量预警扫描：试块不合格 / 富余系数偏低 / 里表温差超限 / 优良率偏低。"""
    dam = args.get("dam_block")
    settings = ctx.settings
    warnings: list[dict] = []

    block_clause = "WHERE dam_block = %s" if dam is not None else ""
    params: list = [dam] if dam is not None else []

    async with get_pool().connection() as conn:
        cur = await conn.execute(
            "SELECT dam_block, block_id, measured_mpa, design_mpa, pass "
            f"FROM test_block_records {block_clause}", params)
        for dam_block, block_id, measured, design, passed in await cur.fetchall():
            measured, design = float(measured), float(design)
            factor = measured / design if design else 0
            if not passed:
                warnings.append({"级别": "严重", "类型": "试块强度不合格",
                                 "对象": f"{dam_block}号坝段 {block_id}",
                                 "描述": f"实测 {measured}MPa 低于设计 {design}MPa"})
            elif factor < settings.strength_min_factor:
                warnings.append({"级别": "关注", "类型": "试块富余偏低",
                                 "对象": f"{dam_block}号坝段 {block_id}",
                                 "描述": f"富余系数 {factor:.2f} 低于 {settings.strength_min_factor}"})

        cur = await conn.execute(
            "SELECT dam_block, bay_no, obs_date, diff_c FROM thermal_records "
            f"{block_clause} AND diff_c > %s" if block_clause
            else "SELECT dam_block, bay_no, obs_date, diff_c FROM thermal_records WHERE diff_c > %s",
            [*params, 20.0])
        for dam_block, bay_no, obs_date, diff in await cur.fetchall():
            warnings.append({"级别": "严重", "类型": "里表温差超限",
                             "对象": f"{dam_block}号坝段 {bay_no} {obs_date}",
                             "描述": f"里表温差 {float(diff)}℃ 超过 20℃"})

        cur = await conn.execute(
            "SELECT dam_block, COUNT(*), COUNT(*) FILTER (WHERE result = '优良') "
            f"FROM acceptance_records {block_clause} GROUP BY dam_block", params)
        for dam_block, total, excellent in await cur.fetchall():
            total, excellent = int(total), int(excellent)
            rate = excellent / total * 100 if total else 0
            if rate < settings.excellent_rate_min:
                warnings.append({"级别": "提示", "类型": "优良率偏低",
                                 "对象": f"{dam_block}号坝段",
                                 "描述": f"优良率 {rate:.1f}%（{total} 个单元）"})

    severe = sum(1 for w in warnings if w["级别"] == "严重")
    watch = sum(1 for w in warnings if w["级别"] == "关注")
    tips = sum(1 for w in warnings if w["级别"] == "提示")
    shown = warnings[:20]
    facts = [
        {"label": "预警总数", "value": len(warnings), "unit": "项"},
        {"label": "严重预警", "value": severe, "unit": "项"},
        {"label": "关注预警", "value": watch, "unit": "项"},
        {"label": "提示预警", "value": tips, "unit": "项"},
        {"label": "明细返回条数", "value": len(shown), "unit": "条"},
        # 由工具算好而不是让模型做减法：模型会写「另有 19 项未展示」，
        # 自己算出来的数字过不了溯源，整段被降级
        {"label": "未展示预警", "value": len(warnings) - len(shown), "unit": "项"},
    ]
    # 明细里的分级条数也由工具算好：模型会写「已展示 14 条严重」，
    # 这个 14 是它数出来的，工具没返回过，同样会被判成编造
    for level, label in (("严重", "已展示严重预警"), ("关注", "已展示关注预警"),
                         ("提示", "已展示提示预警")):
        facts.append({"label": label,
                      "value": sum(1 for w in shown if w["级别"] == level),
                      "unit": "项"})
    summary = (f"质量预警扫描完成：共 {len(warnings)} 项"
               f"（严重 {severe}、关注 {watch}），覆盖试块强度、里表温差、优良率三个维度。")
    return {"summary": summary, "facts": facts, "records": warnings[:20]}


async def simulate_schedule(args: dict, ctx: ToolContext) -> dict:
    """情景预演：浇筑强度 ±X% 对总工期的影响。"""
    pct = float(args["intensity_delta_pct"])
    window = int(getattr(ctx.settings, "forecast_window_days", 30))

    async with get_pool().connection() as conn:
        cur = await conn.execute(
            "SELECT COALESCE(SUM(remaining_volume_m3), 0) FROM schedule_targets")
        remaining = float((await cur.fetchone())[0])
        cur = await conn.execute(
            "SELECT COALESCE(SUM(volume_m3), 0) FROM pour_records "
            "WHERE pour_date >= CURRENT_DATE - %s::int", (window,))
        base_daily = float((await cur.fetchone())[0]) / window

    if base_daily <= 0 or remaining <= 0:
        return {"summary": "缺少浇筑记录或节点目标，无法预演。", "facts": [], "records": []}

    scen_daily = base_daily * (1 + pct / 100)
    base_days = math.ceil(remaining / base_daily)
    scen_days = math.ceil(remaining / scen_daily) if scen_daily > 0 else None
    delta = (scen_days - base_days) if scen_days else 0
    direction = "提前" if delta < 0 else ("滞后" if delta > 0 else "持平")

    facts = [
        {"label": f"近{window}天基准日均强度", "value": round(base_daily, 1), "unit": "m³/d"},
        {"label": "情景日均强度", "value": round(scen_daily, 1), "unit": "m³/d"},
        {"label": "剩余总方量", "value": round(remaining, 0), "unit": "m³"},
        {"label": "基准预计天数", "value": base_days, "unit": "天"},
        {"label": "情景预计天数", "value": scen_days, "unit": "天"},
        {"label": "工期变化", "value": delta, "unit": "天"},
    ]
    summary = (f"浇筑强度{'提升' if pct >= 0 else '下调'} {abs(pct):.0f}% 情景："
               f"日均 {base_daily:.0f}→{scen_daily:.0f}m³/d，剩余 {remaining:.0f}m³，"
               f"工期 {base_days}→{scen_days} 天，{direction} {abs(delta)} 天。")
    return {"summary": summary, "facts": facts,
            "records": [{"情景": f"{pct:+.0f}%", "基准天数": base_days,
                         "情景天数": scen_days, "变化天数": delta}]}


async def match_handling_plan(args: dict, ctx: ToolContext) -> dict:
    """预案匹配：把质量问题描述拿去检索知识库里的处置条文。"""
    issue = str(args.get("issue", "")).strip()
    retriever = getattr(ctx, "retriever", None)
    if retriever is None or not issue:
        return {"summary": "缺少检索能力或问题描述，无法匹配处置预案。",
                "facts": [], "records": []}

    results = await retriever.search(
        f"{issue} 处置 措施 处理", top_k=3,
        scopes=getattr(ctx.settings, "scope_list", None),
    )
    if not results:
        return {"summary": f"知识库中未检索到与「{issue}」相关的处置条文。",
                "facts": [], "records": []}

    facts = [{"label": "匹配条文数", "value": len(results), "unit": "条"}]
    records = []
    for r in results:
        ref = f"《{r.doc_name}》{r.section_path}"
        if r.item_no:
            ref += f" › {r.item_no}条"
        facts.append({"label": ref, "value": round(r.score, 4), "unit": ""})
        records.append({"出处": ref, "条文": r.text[:120]})

    head = "；".join(f"{r.doc_name} {r.item_no}条" for r in results)
    return {"summary": f"匹配到 {len(results)} 条处置依据：{head}。",
            "facts": facts, "records": records}


def register_all() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(ToolSpec(
        name="query_pour_progress",
        description="查询混凝土浇筑进度：仓次数、累计方量、浇筑日期范围、最高高程。",
        parameters={
            "type": "object",
            "properties": {
                "dam_block": _DAM_PARAM,
                "start_date": _DATE_PARAM,
                "end_date": _DATE_PARAM,
            },
            "additionalProperties": False,
        },
        handler=query_pour_progress,
    ))
    registry.register(ToolSpec(
        name="query_acceptances",
        description="查询单元工程验收评定结果与优良率。",
        parameters={
            "type": "object",
            "properties": {
                "dam_block": _DAM_PARAM,
                "start_date": _DATE_PARAM,
                "end_date": _DATE_PARAM,
            },
            "additionalProperties": False,
        },
        handler=query_acceptances,
    ))
    registry.register(ToolSpec(
        name="query_thermal_alerts",
        description="查询大坝混凝土温控记录：里表温差最大值、超限记录数。",
        parameters={
            "type": "object",
            "properties": {
                "dam_block": _DAM_PARAM,
                "start_date": _DATE_PARAM,
                "end_date": _DATE_PARAM,
                "threshold_c": {
                    "type": "number",
                    "minimum": 5,
                    "maximum": 40,
                    "description": "温差限值，默认 20℃",
                },
            },
            "additionalProperties": False,
        },
        handler=query_thermal_alerts,
    ))
    registry.register(ToolSpec(
        name="query_test_blocks",
        description="查询混凝土试块强度检测：组数、合格率、最低实测强度、平均富余系数。",
        parameters={
            "type": "object",
            "properties": {
                "dam_block": _DAM_PARAM,
                "start_date": _DATE_PARAM,
                "end_date": _DATE_PARAM,
                "pass_only": {"type": "boolean", "description": "只统计合格试块"},
            },
            "additionalProperties": False,
        },
        handler=query_test_blocks,
    ))
    registry.register(ToolSpec(
        name="forecast_completion",
        description="工期预报：按近 N 天浇筑强度外推各节点完成日期，并判定是否滞后。",
        parameters={
            "type": "object",
            "properties": {"dam_block": _DAM_PARAM},
            "additionalProperties": False,
        },
        handler=forecast_completion,
    ))
    registry.register(ToolSpec(
        name="scan_quality_warnings",
        description="质量预警扫描：试块强度不合格、富余系数偏低、里表温差超限、优良率偏低。",
        parameters={
            "type": "object",
            "properties": {"dam_block": _DAM_PARAM},
            "additionalProperties": False,
        },
        handler=scan_quality_warnings,
    ))
    registry.register(ToolSpec(
        name="simulate_schedule",
        description="情景预演：浇筑强度提升或下调一定百分比，对总工期的影响。",
        parameters={
            "type": "object",
            "properties": {
                "intensity_delta_pct": {
                    "type": "number", "minimum": -50, "maximum": 50,
                    "description": "浇筑强度变化百分比，正数表示提升",
                },
            },
            "required": ["intensity_delta_pct"],
            "additionalProperties": False,
        },
        handler=simulate_schedule,
    ))
    registry.register(ToolSpec(
        name="match_handling_plan",
        description="预案匹配：输入质量问题描述，检索知识库中对应的处置条文与措施。",
        parameters={
            "type": "object",
            "properties": {
                "issue": {"type": "string",
                          "description": "质量问题描述，如「里表温差超限」「试块强度不足」"},
            },
            "required": ["issue"],
            "additionalProperties": False,
        },
        handler=match_handling_plan,
    ))
    return registry
