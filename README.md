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

