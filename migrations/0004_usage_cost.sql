-- 0004_usage_cost: 用量表补成本列（按当时单价记账，便于回溯）

ALTER TABLE usage_log ADD COLUMN IF NOT EXISTS cost_yuan NUMERIC(12, 6) NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_usage_stage ON usage_log (stage);
