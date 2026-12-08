"""MCP 自测脚本：起一个 stdio 服务端，列工具，调一个工具。

这条链路验证的是"外部 AI 客户端能不能真的调用我的能力"，
而不是"我写了一个 MCP server 文件"。

用法：
    python -m scripts.mcp_smoke
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def main() -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server.server"],
        cwd=str(ROOT),
        env={"PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(ROOT)},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            print(f"已连接：{init.serverInfo.name}")

            tools = await session.list_tools()
            print(f"工具数：{len(tools.tools)}")
            for tool in tools.tools:
                required = tool.inputSchema.get("required", [])
                print(f"  - {tool.name:<22} required={required}")

            print("\n调用 query_pour_progress(dam_block=3) ...")
            result = await session.call_tool("query_pour_progress", {"dam_block": 3})
            for block in result.content:
                text = getattr(block, "text", "")
                data = json.loads(text)
                print("  summary:", data.get("summary"))
                print("  facts:  ", len(data.get("facts", [])), "条")

            print("\n调用非法参数（dam_block=9）验证 Schema 拦截 ...")
            bad = await session.call_tool("query_pour_progress", {"dam_block": 9})
            for block in bad.content:
                print("  ", getattr(block, "text", "")[:120])
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
