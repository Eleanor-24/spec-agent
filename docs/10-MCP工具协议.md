# 10 · MCP：把 8 个工具暴露给任意 AI 客户端

> 这一层不增加任何能力，只是把已有能力**协议化**。
> 价值在于：Cursor / Claude Desktop 这类客户端可以直接调用你的业务工具。

---

## 一、为什么要做

没有 MCP 时，能力只能在自家对话框里用；有了 MCP：

```
用户 → Cursor/Claude Desktop → MCP 协议 → spec-agent → 3 张业务表 / 452 个条文块
```

在 Cursor 里直接问"3 号坝段浇筑了多少方"，它会调用你的 `query_pour_progress`，
拿回结构化 facts 再组织回答——**用的是你定义的业务口径，不是模型瞎猜**。

---

## 二、三个设计决定

### 1. 工具定义不重写，直接从 ToolRegistry 生成

```python
@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(name=spec.name, description=spec.description,
                   inputSchema=spec.parameters)          # ← 现成的 JSON Schema
        for spec in services.registry.tools.values()
    ]
```

**为什么**：两套 schema 必然漂移。改了内置工具忘了改 MCP，就会出现
"对话框里能调、Cursor 里调不了"的诡异问题。**单一事实源是唯一可靠的做法。**

### 2. 用低层 Server API，不用 FastMCP

`FastMCP` 从函数签名推断 schema，而我们的 schema 是现成的 JSON Schema（含 enum、范围校验）。
用 `Server` 的 `list_tools` / `call_tool` 处理器可以直接返回它，零转换。

### 3. stdio 传输 + 日志走 stderr

```python
logging.basicConfig(stream=sys.stderr, ...)   # ← 关键
async with stdio_server() as (read, write):
    await server.run(read, write, server.create_initialization_options())
```

**stdout 是 MCP 协议通道**，往 stdout 打日志会让客户端解析失败（表现为"连上了但不响应"）。

---

## 三、实测（不是设计图）

```
$ python -m scripts.mcp_smoke

已连接：spec-agent
工具数：8
  - query_pour_progress    required=[]
  - query_acceptances      required=[]
  - query_thermal_alerts   required=[]
  - query_test_blocks      required=[]
  - forecast_completion    required=[]
  - scan_quality_warnings  required=[]
  - simulate_schedule      required=['intensity_delta_pct']
  - match_handling_plan    required=['issue']

调用 query_pour_progress(dam_block=3) ...
  summary: 共 55 仓，累计浇筑 30768.0m³，浇筑日期 2026-09-09～2026-12-07，最高高程 1906.92m。
  facts:   3 条

调用非法参数（dam_block=9）验证 Schema 拦截 ...
   Input validation error: 9 is not one of [3, 5, 7]
```

三条都验证了：**能列工具、能取真数据、非法参数被拦在协议层。**

---

## 四、接入 Cursor

`~/.cursor/mcp.json`（或 Cursor 设置 → MCP）：

```json
{
  "mcpServers": {
    "spec-agent": {
      "command": "D:\\work\\spec-agent\\.venv\\Scripts\\python.exe",
      "args": ["-m", "mcp_server.server"],
      "cwd": "D:\\work\\spec-agent",
      "env": { "PYTHONPATH": "D:\\work\\spec-agent" }
    }
  }
}
```

重启 Cursor 后，在对话里问"用 query_thermal_alerts 查 3 号坝段温差超限情况"即可。

---

## 五、三个坑

| 坑 | 症状 | 解法 |
|---|---|---|
| **stdout 打日志** | 客户端连上但所有请求超时 | 日志强制写 stderr |
| **starlette 版本冲突** | `pip install mcp` 后 fastapi 起不来（`starlette 1.10` vs `fastapi 需要 <0.42`） | 钉死 `starlette==0.41.3` |
| **schema 重写** | 内置工具加了参数，MCP 侧没同步 | 从 ToolSpec 生成，绝不多写一份 |

第三条尤其重要：**协议层的价值在于"多一种调用方式"，不在于"多一份实现"。**

---

## 六、面试怎么讲

> "我把 8 个业务工具用 MCP 协议暴露出去，Cursor 里可以直接调。
> 关键设计是工具定义不重写——从 ToolRegistry 的 ToolSpec 直接生成 inputSchema，
> 保证对话框和外部客户端用的是同一套定义。
> 实测在 stdio 客户端里能列工具、取真数据，非法参数（坝段传 9）会在协议层就被 schema 拦下。"

这段话证明了三件事：**懂协议、懂单一事实源、真的跑通过。**
