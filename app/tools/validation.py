"""极简 JSON Schema 校验器。

为什么自己写：只用到 type / required / enum / minimum / maximum / items 五个关键字，
引入 jsonschema 这个依赖不值当；而且自己写的错误信息更友好（能指出具体字段路径），
回喂给模型后它更容易改对。
"""
from __future__ import annotations


class SchemaError(Exception):
    def __init__(self, path: str, message: str):
        self.path = path or "$"
        self.message = message
        super().__init__(f"{self.path}: {message}")


_TYPE_MAP = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
}


def _check_type(value, expected: str, path: str) -> None:
    if expected == "integer":
        # bool 是 int 的子类，必须排除，否则 True 会被当成 1
        if isinstance(value, bool) or not isinstance(value, int):
            raise SchemaError(path, f"应为 integer，实际 {type(value).__name__}")
        return
    if expected == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SchemaError(path, f"应为 number，实际 {type(value).__name__}")
        return
    py_type = _TYPE_MAP.get(expected)
    if py_type is None:
        return
    if not isinstance(value, py_type):
        raise SchemaError(path, f"应为 {expected}，实际 {type(value).__name__}")


def validate(instance, schema: dict, path: str = "") -> None:
    if not schema:
        return

    expected = schema.get("type")
    if expected:
        _check_type(instance, expected, path)
        if expected == "integer" or expected == "number":
            if "minimum" in schema and instance < schema["minimum"]:
                raise SchemaError(path, f"应不小于 {schema['minimum']}")
            if "maximum" in schema and instance > schema["maximum"]:
                raise SchemaError(path, f"应不大于 {schema['maximum']}")

    if "enum" in schema and instance not in schema["enum"]:
        raise SchemaError(path, f"取值必须是 {schema['enum']} 之一")

    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance or instance[key] is None:
                raise SchemaError(f"{path}.{key}", "必填字段缺失")
        properties = schema.get("properties", {})
        for key, value in instance.items():
            sub = properties.get(key)
            if sub is None:
                if schema.get("additionalProperties") is False:
                    raise SchemaError(f"{path}.{key}", "不允许的额外字段")
                continue
            validate(value, sub, f"{path}.{key}")

    if isinstance(instance, list) and "items" in schema:
        for i, item in enumerate(instance):
            validate(item, schema["items"], f"{path}[{i}]")
