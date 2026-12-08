-- 0006_request_log: 请求级日志（用于算溯源通过率、成功率的历史趋势）

CREATE TABLE IF NOT EXISTS request_log (
    id            BIGSERIAL PRIMARY KEY,
    trace_id      TEXT NOT NULL,
    task_type     TEXT NOT NULL DEFAULT 'unknown',
    status        TEXT NOT NULL DEFAULT 'ok',
    verify_status TEXT NOT NULL DEFAULT '',
    checked       INTEGER NOT NULL DEFAULT 0,
    issues        INTEGER NOT NULL DEFAULT 0,
    latency_ms    INTEGER NOT NULL DEFAULT 0,
    disconnect    BOOLEAN NOT NULL DEFAULT FALSE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_request_log_time ON request_log (created_at);
CREATE INDEX IF NOT EXISTS idx_request_log_type ON request_log (task_type, status);
