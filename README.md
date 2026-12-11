# spec-agent

> 面向工程规范文档的 **条文级 RAG + 多 Agent 编排** 问答系统。
> 回答能引用到「《规范》某章某节 › 某条」，并对每个数字做溯源校验，不同规范取值冲突时会显式提示。

---

## 快速开始

需要 Python 3.11+、Docker、Node.js 18+（构建前端用）。

```bash
git clone <repo> && cd spec-agent

# 1) 起数据库（映射到 15432/6380，不影响本机已有 PG/Redis）
#    15432 而非 5433：Windows 上 5433 可能落在系统保留端口段，绑不上
docker compose up -d db redis

# 2) 装依赖
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt   # Windows
# source .venv/bin/activate && pip install -r requirements-dev.txt  # macOS/Linux

# 2b) 构建前端（Vue 3 + TypeScript，产物在 web/dist/）
cd web && npm install && npm run build && cd ..

# 3) 配密钥（复制 .env.example 为 .env）
#    LLM_API_KEY   ← DeepSeek（或任意 OpenAI 兼容端点）
#    EMBED_API_KEY ← 硅基流动 bge-m3（1024 维）

# 4) 灌语料 + 业务演示数据
.venv/Scripts/python.exe -m scripts.ingest
.venv/Scripts/python.exe -m scripts.seed_business

# 5) 启动（Windows 必须用 run.py，不能用 uvicorn 直启，见 run.py 说明）
.venv/Scripts/python.exe run.py            # http://127.0.0.1:8787
```

打开 <http://127.0.0.1:8787> 即是内置演示页。前端开发模式：在 `web/` 执行 `npm run dev`，
Vite 监听 5173 并把 `/api` 代理到 8787。

命令行验证：

```bash
curl -N -X POST http://127.0.0.1:8787/api/chat \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"里表温差限值是多少"}]}'
```

完整演示步骤见 [`docs/14-演示手册.md`](docs/14-演示手册.md)。

---

## 架构设计

```text
┌──────────── 客户端（Web / curl / Cursor） ────────────┐
│  POST /api/chat (SSE)   POST /api/report   MCP(stdio) │
└──────────────────────────┬───────────────────────────┘
                           ▼
┌──────────────── 编排层（LangGraph）───────────────────┐
│  单 Agent 管道：plan → retrieve → answer/data → verify │
│  多 Agent：Supervisor → 4 专职 Agent → 审批 → 校验     │
└──────────────────────────┬───────────────────────────┘
                           ▼
┌──────────────── 知识层 ──────────────────────────────┐
│  parser → splitter（条文级）→ 向量 + BM25 → RRF       │
│  scope 过滤 · 冲突检测 · 数字溯源                      │
└──────────────────────────┬───────────────────────────┘
                           ▼
        PostgreSQL + pgvector（连接池 / 版本化迁移）
```

### 分层

| 层 | 目录 | 职责 |
| --- | --- | --- |
| 接口层 | `app/api/` | `chat`(SSE) / `report` / `stats` / `metrics` / `admin` / `health` |
| 编排层 | `app/agent/` `app/agents/` | LangGraph 图、Supervisor、四个专职 Agent（检索/数据/报告/校验）、状态与提示词 |
| 知识层 | `app/knowledge/` | parser → splitter → bm25/retriever → conflicts → ingest |
| 工具层 | `app/tools/` | 注册表 + 8 个只读工具 + Schema 校验 |
| 数据层 | `app/db/` | psycopg 连接池 + 版本化迁移器 |
| 模型层 | `app/llm/` | LLM / Embedding 客户端（OpenAI 兼容） |
| 观测层 | `app/obs/` | 指标 / 结构化日志 / 成本核算 |
| 前端 | `web/` | Vue 3 + TypeScript（Vite 构建，产物 `web/dist/`） |
| MCP | `mcp_server/` | stdio server，复用工具注册表 |

### 一条问答链路的完整生命周期

以「里表温差限值是多少」为例：

| 步 | 位置 | 发生了什么 |
| --- | --- | --- |
| 1 | `app/api/chat.py` | 校验 → 取最后一条 user 消息 → 生成 `trace_id` |
| 2 | `app/api/chat.py` | 建立有界队列，`emit` 回调塞给编排层，主协程开始 `yield` SSE |
| 3 | `app/agent/graph.py` `plan` | LLM 判断意图 `{task_type, topic}`，失败回落关键词启发式 |
| 4 | `app/agent/graph.py` `retrieve` | 混合检索 top-5 条文，`emit` `citation` 事件 |
| 5 | `app/agent/graph.py` `answer` | 条文拼进提示词流式生成；strict 模式下先缓存、校验通过才外发 |
| 6 | `app/agent/graph.py` `verify` | 数字溯源：无来源数字整段替换为条文原文 |
| 7 | `app/api/chat.py` | 收到 done，结束流；`status=ok` 才写缓存 |

### 关键设计决策

| 决策 | 理由 |
| --- | --- |
| **条文级切分** | 以条文号为锚点，短条区间合并、长条按句再切、表格线性化，回答能精确引用到条文 |
| **数字溯源闸门** | 严格模式下正文先缓存、校验通过才外发，无来源数字永不流到用户面前 |
| **跨规范冲突检测** | 抽取「指标→取值」，取值不一致时确定性提示，不让模型默默挑一个值 |
| **入口不分、链路分** | 问答 / 数据 / 月报都在 `/api/chat` 入口做意图分流，月报重定向到审批链路 |
| **Supervisor 用规则** | 月报流程由业务决定，让模型猜顺序只增加成本与不确定性 |
| **裸 psycopg 而非 ORM** | 向量检索必须手写 `<=>` / `::vector`，ORM 在这里是负担 |
| **自研迁移器** | 版本表 + 事务 + checksum，纯 SQL 与工具解耦 |
| **缓存只存干净答案** | 只缓存单轮、`status=ok`，键带语料版本 + 应用版本，改提示词自动失效 |

---

## 目录

```text
app/
├── api/          chat(SSE) / report / stats / metrics / admin / health
├── agent/        LangGraph 图、Supervisor、state、提示词
├── agents/       四个专职 Agent（检索/数据/报告/校验）
├── knowledge/    parser → splitter → bm25/retriever → conflicts → ingest
├── tools/        注册表 + 8 个只读工具 + Schema 校验
├── db/           连接池 + 版本化迁移器
├── llm/          LLM / Embedding 客户端（OpenAI 兼容）
└── obs/          指标 / 结构化日志 / 成本核算
mcp_server/       MCP stdio server（复用工具注册表）
web/              Vue 3 + TypeScript 前端（Vite 构建，产物 web/dist/）
corpus/           5 篇示例规范
eval/             48 条评测用例 + 脚本
docs/             13 篇设计文档 + 演示手册
```

---

## 测试与评测

```bash
python -m pytest                      # 92 个用例，零外部依赖
python -m scripts.eval --mode offline # 检索评测（40 条问答用例）
python -m scripts.eval --mode online --task data   # 工具选择评测
python -m scripts.loadtest --concurrency 10 --duration 20   # 压测
```

---

## License

[MIT](LICENSE)
