"""MCP Server：把 8 个只读工具暴露给任意 MCP 客户端（Cursor / Claude Desktop）。

设计要点：
1. **单一事实源**：工具定义不在这里重写，而是直接从 `ToolRegistry` 的 ToolSpec 生成
   inputSchema。否则两套 schema 必然漂移（改了内置工具忘了改 MCP）。
2. **低层 Server API**：`FastMCP` 需要从函数签名推断 schema，而我们的 schema 是现成的
   JSON Schema；用 `Server` 的 list_tools/call_tool 处理器可以直接返回它。
3. **stdio 传输**：本机客户端最简单的方式；注意 stdout 是协议通道，
   所有日志必须走 stderr，否则协议会被日志污染。

用法：
    python -m mcp_server.server                 # stdio，供客户端拉起
    python -m scripts.mcp_smoke                 # 自测：起服务 → 列工具 → 调一个
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from app.compat import ensure_selector_loop
from app.config import get_settings
from app.db.pool import close_pool, init_pool
from app.knowledge.ingest import rebuild_bm25
from app.knowledge.retriever import Retriever
from app.llm.client import LLMClient
from app.tools.builtin import register_all
from app.tools.registry import ToolContext, ToolError

logger = logging.getLogger("hydro-mcp")


class Services:
    def __init__(self, settings, pool, llm, registry, retriever):
        self.settings = settings
        self.pool = pool
        self.llm = llm
        self.registry = registry
        self.retriever = retriever

    async def close(self) -> None:
        await self.llm.close()
        await close_pool()


async def build_services() -> Services:
    settings = get_settings()
    pool = await init_pool(settings)
    llm = LLMClient(settings)
    bm25 = await rebuild_bm25(pool)
    retriever = Retriever(settings, llm, bm25)
    return Services(settings, pool, llm, register_all(), retriever)


def create_server(services: Services) -> Server:
    server = Server("spec-agent")

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name=spec.name,
                description=spec.description,
                inputSchema=spec.parameters,
            )
            for spec in services.registry.tools.values()
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict | None) -> list[types.TextContent]:
        ctx = ToolContext(settings=services.settings, retriever=services.retriever,
                          trace_id=f"mcp-{name}")
        try:
            result = await services.registry.execute(name, arguments or {}, ctx)
        except ToolError as exc:
            # 工具错误作为文本返回，让客户端模型自己决定怎么改参数
            return [types.TextContent(type="text", text=json.dumps(
                {"ok": False, "tool": name, "error": str(exc)}, ensure_ascii=False))]

        payload = {
            "ok": True,
            "tool": name,
            "summary": result.get("summary", ""),
            "facts": result.get("facts", []),
            "records": result.get("records", [])[:20],
        }
        return [types.TextContent(type="text",
                                  text=json.dumps(payload, ensure_ascii=False, default=str))]

    return server


async def serve() -> None:
    # logging 必须写 stderr：stdout 是 MCP 协议通道
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    services = await build_services()
    server = create_server(services)
    logger.info("MCP server 就绪，工具数=%d", len(services.registry.tools))
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream,
                             server.create_initialization_options())
    finally:
        await services.close()


def main() -> None:
    ensure_selector_loop()
    asyncio.run(serve())


if __name__ == "__main__":
    main()
