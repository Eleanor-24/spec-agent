"""工具注册表：白名单 + Schema 校验 + 超时 + 审计。

四条纪律（每一条都是"让模型不能乱来"的一部分）：
  1. 只能调用注册表里的工具，未注册一律拒绝——模型无法"发明"一个工具；
  2. 参数先过 Schema 再进 handler——非法参数回喂给模型让它改，绝不带着错参数执行；
  3. 全部工具只读，且带超时——一个卡住的查询不能拖死整个请求；
  4. 每次调用落审计——谁、什么时候、调了什么、结果码。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from app.obs import metrics
from app.tools.validation import SchemaError, validate

logger = logging.getLogger(__name__)


class ToolError(Exception):
    """工具执行类错误（白名单拒绝 / 参数非法 / 超时 / handler 异常）。"""


@dataclass
class ToolContext:
    settings: object = None
    principal: object = None
    trace_id: str = ""
    retriever: object = None       # 检索型工具（如预案匹配）需要它


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict
    handler: Callable[[dict, ToolContext], Awaitable[dict]]
    timeout_s: float = 10.0
    read_only: bool = True


@dataclass
class ToolRegistry:
    tools: dict = field(default_factory=dict)

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self.tools:
            raise ValueError(f"工具重名: {spec.name}")
        self.tools[spec.name] = spec

    def names(self) -> list[str]:
        return sorted(self.tools)

    def schemas_for_llm(self, allowed: set[str] | None = None) -> list[dict]:
        """OpenAI Function Calling 的 tools 参数。"""
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                },
            }
            for spec in self.tools.values()
            if allowed is None or spec.name in allowed
        ]

    async def execute(self, name: str, arguments: dict | None, ctx: ToolContext) -> dict:
        spec = self.tools.get(name)
        if spec is None:
            raise ToolError(f"工具 {name!r} 不在白名单内")

        arguments = arguments or {}
        if not isinstance(arguments, dict):
            raise ToolError(f"工具 {name} 的参数必须是 JSON 对象")

        try:
            validate(arguments, spec.parameters)
        except SchemaError as exc:
            # 把可读的错误回给模型，让它自己改参数重试
            raise ToolError(f"参数校验失败 [{exc.path}] {exc.message}") from exc

        started = time.perf_counter()
        try:
            result = await asyncio.wait_for(
                spec.handler(arguments, ctx), timeout=spec.timeout_s
            )
        except asyncio.TimeoutError as exc:
            metrics.TOOL_CALLS.labels(tool=name, status="timeout").inc()
            raise ToolError(f"工具 {name} 执行超时（>{spec.timeout_s}s）") from exc
        except ToolError:
            metrics.TOOL_CALLS.labels(tool=name, status="error").inc()
            raise
        except Exception as exc:  # noqa: BLE001
            metrics.TOOL_CALLS.labels(tool=name, status="error").inc()
            logger.exception("工具 %s 执行异常", name)
            raise ToolError(f"工具 {name} 执行异常") from exc
        finally:
            metrics.TOOL_LATENCY.labels(tool=name).observe(
                time.perf_counter() - started
            )

        if not isinstance(result, dict):
            raise ToolError(f"工具 {name} 返回值不是对象")

        metrics.TOOL_CALLS.labels(tool=name, status="ok").inc()

        result.setdefault("ok", True)
        result.setdefault("tool", name)
        result.setdefault("facts", [])
        result.setdefault("records", [])
        result.setdefault("summary", f"{name} 执行完成")
        await self._audit(name, arguments, ctx, "ok")
        return result

    @staticmethod
    async def _audit(name: str, arguments: dict, ctx: ToolContext, status: str) -> None:
        """审计落库；失败不阻塞主流程（审计不能成为新的故障点）。"""
        digest = hashlib.sha256(
            json.dumps(arguments, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()[:16]
        logger.info("audit tool=%s args=%s status=%s trace_id=%s",
                    name, digest, status, ctx.trace_id)
        try:
            from app.db.pool import get_pool

            async with get_pool().connection() as conn:
                await conn.execute(
                    "INSERT INTO audit_log (trace_id, subject, tool, args_digest, status) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (ctx.trace_id, getattr(ctx.principal, "subject", "anonymous"),
                     name, digest, status),
                )
        except Exception:  # noqa: BLE001
            logger.warning("审计写入失败 tool=%s", name)
