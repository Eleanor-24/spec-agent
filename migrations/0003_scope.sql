-- 0003_scope: 文档适用范围（用于检索过滤：不同地区/版本的规范不应混召回）

ALTER TABLE documents ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT '通用';
ALTER TABLE chunks    ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT '通用';

CREATE INDEX IF NOT EXISTS idx_chunks_scope ON chunks (scope);

-- 存量数据统一先标成通用
UPDATE documents SET scope = '通用' WHERE scope IS NULL;
UPDATE chunks    SET scope = '通用' WHERE scope IS NULL;
