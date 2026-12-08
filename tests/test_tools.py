"""工具层测试：白名单、Schema 校验、超时、错误包装。

这一层是"模型不能乱来"的第一道闸门，所以测试重点不是"成功路径"，
而是**失败路径**：非法工具名、非法参数、类型错误、超时。
"""
from __future__ import annotations

import asyncio

import pytest

from app.tools.registry import ToolContext, ToolError, ToolRegistry, ToolSpec
from app.tools.validation import SchemaError, validate


def _registry() -> ToolRegistry:
    registry = ToolRegistry()

    async def echo(args, ctx):
        return {"summary": f"收到 {args.get('n')}", "facts": [
            {"label": "n", "value": args.get("n"), "unit": ""}]}

    async def slow(args, ctx):
        await asyncio.sleep(5)
        return {"summary": "太慢了"}

    registry.register(ToolSpec(
        name="echo",
        description="回显",
        parameters={
            "type": "object",
            "properties": {
                "n": {"type": "integer", "minimum": 1, "maximum": 10},
                "dam_block": {"type": "integer", "enum": [3, 5, 7]},
            },
            "required": ["n"],
            "additionalProperties": False,
        },
        handler=echo,
    ))
    registry.register(ToolSpec(
        name="slow", description="慢工具", parameters={"type": "object"},
        handler=slow, timeout_s=0.1,
    ))
    return registry


def test_unknown_tool_is_rejected():
    registry = _registry()
    with pytest.raises(ToolError, match="不在白名单"):
        asyncio.run(registry.execute("drop_table", {}, ToolContext()))


def test_missing_required_argument_is_rejected():
    registry = _registry()
    with pytest.raises(ToolError, match="必填"):
        asyncio.run(registry.execute("echo", {}, ToolContext()))


def test_out_of_range_integer_is_rejected():
    registry = _registry()
    with pytest.raises(ToolError, match="不大于"):
        asyncio.run(registry.execute("echo", {"n": 99}, ToolContext()))


def test_enum_violation_is_rejected():
    registry = _registry()
    with pytest.raises(ToolError, match="取值必须是"):
        asyncio.run(registry.execute("echo", {"n": 1, "dam_block": 9}, ToolContext()))


def test_extra_field_is_rejected():
    registry = _registry()
    with pytest.raises(ToolError, match="额外字段"):
        asyncio.run(registry.execute("echo", {"n": 1, "evil": "x"}, ToolContext()))


def test_timeout_is_wrapped():
    registry = _registry()
    with pytest.raises(ToolError, match="超时"):
        asyncio.run(registry.execute("slow", {}, ToolContext()))


def test_successful_call_returns_normalized_result():
    registry = _registry()
    result = asyncio.run(registry.execute("echo", {"n": 3}, ToolContext()))
    assert result["ok"] is True
    assert result["tool"] == "echo"
    assert result["facts"][0]["value"] == 3
    assert result["records"] == []


def test_boolean_is_not_accepted_as_integer():
    with pytest.raises(SchemaError):
        validate(True, {"type": "integer"})


def test_nested_object_validation_reports_path():
    schema = {"type": "object", "properties": {
        "a": {"type": "object", "properties": {"b": {"type": "string"}}}}}
    with pytest.raises(SchemaError) as exc:
        validate({"a": {"b": 1}}, schema)
    assert "a.b" in str(exc.value)


def test_schemas_for_llm_shape():
    registry = _registry()
    schemas = registry.schemas_for_llm()
    assert schemas[0]["type"] == "function"
    assert schemas[0]["function"]["name"] in ("echo", "slow")
    assert "parameters" in schemas[0]["function"]


def test_builtin_registry_has_eight_tools():
    """工具数量是"工具选择"评测的前提：3 个工具时闭眼都能选对，没有区分度。"""
    from app.tools.builtin import register_all

    registry = register_all()
    assert len(registry.tools) == 8
    expected = {
        "query_pour_progress", "query_acceptances", "query_thermal_alerts",
        "query_test_blocks", "forecast_completion", "scan_quality_warnings",
        "simulate_schedule", "match_handling_plan",
    }
    assert set(registry.names()) == expected


def test_every_builtin_tool_has_valid_schema():
    from app.tools.builtin import register_all

    for spec in register_all().tools.values():
        assert spec.parameters.get("type") == "object", spec.name
        assert spec.parameters.get("properties"), spec.name
        assert spec.read_only is True, spec.name
        assert spec.timeout_s > 0, spec.name


def test_required_argument_missing_for_fourpre_tool():
    """情景预演必须给强度变化百分比，缺了要被 Schema 拦下。"""
    import asyncio as _asyncio

    from app.tools.builtin import register_all

    registry = register_all()
    with pytest.raises(ToolError, match="必填"):
        _asyncio.run(registry.execute("simulate_schedule", {}, ToolContext()))
