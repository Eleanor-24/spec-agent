-- 0001_init: 知识库 + 运行记录
-- 说明：embed 维度写在 vector(1024) 里，换向量模型必须同时改 EMBED_DIM 并重建该列。

CREATE EXTENSION IF NOT EXISTS vector;

-- 文档表 ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS documents (
    doc_code    TEXT PRIMARY KEY,
    doc_name    TEXT        NOT NULL,
    doc_type    TEXT        NOT NULL,
    chunk_count INTEGER     NOT NULL DEFAULT 0,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 知识块表 -------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id     TEXT PRIMARY KEY,
    doc_code     TEXT  NOT NULL,
    doc_name     TEXT  NOT NULL,
    doc_type     TEXT  NOT NULL,
    section_path TEXT  NOT NULL DEFAULT '',
    item_no      TEXT  NOT NULL DEFAULT '',
    kind         TEXT  NOT NULL DEFAULT '条文',
    text         TEXT  NOT NULL,
    embed        vector(1024)
);

CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks (doc_code);
-- HNSW：近似最近邻，查询从全表扫描降为图搜索
CREATE INDEX IF NOT EXISTS idx_chunks_embed_hnsw
    ON chunks USING hnsw (embed vector_cosine_ops);

-- 用量记账（M4 成本核算用）-------------------------------------------
CREATE TABLE IF NOT EXISTS usage_log (
    id                BIGSERIAL PRIMARY KEY,
    trace_id          TEXT NOT NULL,
    stage             TEXT NOT NULL,
    model             TEXT NOT NULL DEFAULT '',
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms        INTEGER NOT NULL DEFAULT 0,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_usage_trace ON usage_log (trace_id);
CREATE INDEX IF NOT EXISTS idx_usage_time ON usage_log (created_at);

-- 工具调用审计 --------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_log (
    id         BIGSERIAL PRIMARY KEY,
    trace_id   TEXT NOT NULL,
    subject    TEXT NOT NULL DEFAULT 'anonymous',
    tool       TEXT NOT NULL,
    args_digest TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'ok',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_log (created_at);
