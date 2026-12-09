# spec-agent

> 面向工程规范文档的 **条文级 RAG + 多 Agent 编排** 问答系统。
> 回答能引用到「《规范》某章某节 › 某条」，并对每个数字做溯源校验，不同规范取值冲突时会显式提示。

[![tests](https://img.shields.io/badge/tests-73%20passed-brightgreen)](#测试)
[![python](https://img.shields.io/badge/python-3.11%2B-blue)](#快速开始)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

---

## 为什么做这个

工程规范文档的检索有三个坑，通用 RAG 方案都踩：

| 坑 | 通用做法的问题 | 本项目的做法 |
|---|---|---|
| **条文被切碎** | 512 token 滑窗把一条切成两半，一半没条文号、一半没前提 | 以**条文号**为锚点切分，表格线性化并抽取表号 |
| **模型编数字** | 提示词写"禁止编造"，拦不住 | **数字溯源**：逐数字比对允许池，未通过则替换为条文原文 |
| **规范打架** | 同一指标在不同规范里取值不同，模型默默挑一个 | **冲突检测**：抽取「指标→取值」，取值不一致时显式提示 |

---

## 特性

- **条文级切分**：条文号锚点、短条区间合并（5.1.3～5.1.4）、长条按句再切、表格线性化 + 表号抽取
- **混合检索**：向量（bge-m3，1024 维）+ 字符 bigram BM25，RRF 融合；支持按适用范围过滤
- **数字溯源闸门**：严格模式下正文先缓存，校验通过才外发，原始草稿不外发
- **跨规范冲突检测**：同一指标多取值时触发 `conflict` 事件，回答开头确定性输出差异提示
- **多 Agent + 人工确认**：Supervisor 编排检索/数据/报告/校验四个 Agent，月报支持挂起审批与跨请求恢复
- **Function Calling 工具**：8 个只读业务工具，JSON Schema 校验 + 超时 + 审计
- **MCP 协议**：8 个工具通过 stdio 暴露，Cursor / Claude Desktop 可直接调用
- **可观测**：11 组 Prometheus 指标 + 结构化日志（traceId）+ 请求级明细落库
- **问答缓存**：Redis 结果缓存，命中即不再调用模型（实测 3.8s → 35ms，成本 0）
- **评测与压测**：40 条用例（离线/在线双轨）、SSE 压测脚本

---

## 架构

```
┌──────────── 客户端（Web / curl / Cursor） ────────────┐
│  POST /api/chat (SSE)   POST /api/report   MCP(stdio) │
└──────────────────────────┬───────────────────────────┘
                           ▼
┌──────────────── 编排层（LangGraph）───────────────────┐
│  单 Agent 管道：plan → retrieve/data → answer → verify │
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

---

## 快速开始

需要 Python 3.11+、Docker。

```bash
git clone <repo> && cd spec-agent

# 1) 起数据库（映射到 15432/6380，不影响本机已有 PG/Redis）
#    15432 而非 5433：Windows 上 5433 可能落在系统保留端口段（netsh 可查），绑不上
docker compose up -d db redis

# 2) 装依赖
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt   # Windows
# source .venv/bin/activate && pip install -r requirements-dev.txt  # macOS/Linux

# 3) 配密钥（复制 .env.example 为 .env）
#    LLM_API_KEY   ← DeepSeek（或任意 OpenAI 兼容端点）
#    EMBED_API_KEY ← 硅基流动 bge-m3（1024 维）

# 4) 灌语料 + 业务演示数据
python -m scripts.ingest
python -m scripts.seed_business

# 5) 启动（Windows 必须用 run.py，见下方"踩过的坑"）
python run.py            # http://127.0.0.1:8787
```

打开 <http://127.0.0.1:8787> 即是内置演示页（**单输入框 + 意图分发**：问答、数据查询、月报都在同一个对话流里，按意图渲染不同卡片）。

命令行验证：

```bash
curl -N -X POST http://127.0.0.1:8787/api/chat \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"里表温差限值是多少"}]}'
```

---

## 演示

**① 条文问答 + 冲突提示**

```
你：里表温差限值是多少
AI：⚠️ 规范差异提示
    · 里表温差：《水工混凝土施工规范》7.1.6条 为 20；《大体积混凝土施工标准》5.1.4条 为 25
    结论：按水工规范 20℃，大体积混凝土按国标 25℃，取严者执行……
```

**② 数据查询（Function Calling）**

```
你：3号坝段最近浇筑了多少方
AI：[工具调用] query_pour_progress(dam_block=3) → 55 仓 / 30768.0m³
```

**③ 月报生成 + 人工审批（同一个对话流里，不切页）**

```
你：生成2026年11月3号坝段混凝土质量月报
AI：[报告卡片] 生成中 → 待审批（数据事实 9 / 引用 5 / 工具 3）
     → 打回（填意见）→ 待审批（第 2 轮）→ 通过 → 校验通过（核对 33 个数字）
```

**设计取舍**：执行链路必须分（问答 2s vs 报告 15s、有无审批、状态管理都不同），
但**入口不分**——用户不关心后端有几条链路，只关心"我说一句话，它办对事"。
所以后端在 `/api/chat` 入口做意图分流，返回 `redirect` 事件，前端在同一个对话流里渲染报告卡片。

---

## 问答缓存（为什么缓存，以及缓存什么）

规范问答的重复率很高——"里表温差限值是多少"会被不同的人反复问。命中缓存时**不调用模型**，
既省延迟也省钱。

实测（同一问题连问三次）：

| 请求 | 结果 | 耗时 | 模型调用 |
|---|---|---|---|
| 第 1 次 | miss（走完整链路） | 3.8 s | 2 次 |
| 第 2 次 | hit | **35 ms** | **0 次** |
| 第 3 次 | hit | 45 ms | 0 次 |

三次请求后 `usage_log` 行数与成本**没有任何增长**（82 行 / ¥0.602288 → 不变）。

三条设计取舍：

| 取舍 | 原因 |
|---|---|
| **只缓存单轮问题** | 多轮回答依赖历史，同一问题在不同上下文里答案不同，缓存会串味 |
| **只缓存 `status=ok`** | 降级答案（数字没通过溯源）不缓存，否则一次坏结果会被固化一整个 TTL |
| **键里带语料版本 + 应用版本** | 语料版本 = `documents` 的（条数 + 最大 id）；再拼 `app_version`，灌库或改提示词后旧缓存都自动失效，不需要遍历清 key |

Redis 不可用时 **fail-open**：所有操作返回 miss，服务照常工作，只是慢一点。
**缓存是优化，不是依赖**——这是它能被上线的前提。

---

## 测试与评测

```bash
python -m pytest                      # 73 个用例，零外部依赖
python -m scripts.eval --mode offline # 检索评测（40 条用例）
python -m scripts.eval --mode online --task data   # 工具选择评测
python -m scripts.loadtest --concurrency 10 --duration 20   # 压测
```

当前指标（5 篇示例规范 / 113 个条文级 chunk）：

| 指标 | 数值 |
|---|---|
| Recall@5 | 100% |
| MRR | 0.942 |
| 条文命中率 | 100% |
| 数字命中率 | 100%（25 条有数字期望的用例） |
| 工具选择准确率 | 100%（8 工具 / 8 用例） |
| 检索 P50 | ~160ms |
| 单实例吞吐 | 10 并发 RPS 4.1 / 50 并发 RPS 9.8，错误率 0 |

---

## 目录

```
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
web/index.html    单文件演示页（无需构建）
corpus/           5 篇示例规范
eval/             40 条评测用例 + 脚本
docs/             设计文档（切分、编排、评测、压测、踩坑）
```

---

## 关于语料（重要）

`corpus/` 下的 5 篇文档是**按公开标准组织方式编写的示例摘编**：
章节与条文编号参照真实标准，条文内容已改写，**不是标准原文**。

之所以这样做：

1. 标准的正式文本有版权，不能整篇放进公开仓库；
2. 演示需要文档之间存在"同一指标不同取值"的真实场景（水工规范 20℃ / 国标 25℃），
   这个场景在示例里被刻意保留，用来展示冲突检测。

**想用自己的规范？** 把文件放进 `corpus/`（支持 `.md` / `.docx`），保证文件头有：

```yaml
---
doc_code: GB-XXXXX
doc_name: 你的规范名称
doc_type: 国家标准
scope: 通用
---
```

然后重新 `python -m scripts.ingest` 即可，代码无需改动。

---

## 几个技术选择

| 选择 | 理由 |
|---|---|
| **LangGraph** 而非手写状态机 | 需要 checkpointer + interrupt 做审批挂起；状态可持久化 |
| **Supervisor 用规则** 而非 LLM | 月报流程由业务决定，让模型猜顺序只增加成本与不确定性 |
| **裸 psycopg** 而非 ORM | 向量检索必须手写 `<=>` / `::vector`，ORM 在这里是负担 |
| **自研 40 行迁移器** | 版本表 + 事务 + checksum，纯 SQL 与工具解耦 |
| **严格模式先缓存再发** | 用首字延迟换"不输出无来源数字"，实测 TTFT +0.8s |

更多见 [`docs/`](docs/)：切分策略、编排设计、评测方法、压测数据、以及
[`docs/06-踩坑记录.md`](docs/06-踩坑记录.md) 里 7 个真实踩过的坑。

---

## 已知限制

- 语料仅 5 篇示例，指标已接近饱和，换成真实规范后需重跑基线
- 未实现用户体系（当前用 `ADMIN_TOKEN` 保护管理接口）
- 未做分布式 trace（只有 traceId 日志）
- 月报链路未做长时间稳定性压测

---

## License

[MIT](LICENSE)
