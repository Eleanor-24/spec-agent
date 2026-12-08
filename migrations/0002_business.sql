-- 0002_business: 业务数据表（演示用，数据由 scripts/seed_business.py 灌入）

CREATE TABLE IF NOT EXISTS pour_records (
    id         BIGSERIAL PRIMARY KEY,
    dam_block  INTEGER NOT NULL,
    pour_date  DATE    NOT NULL,
    volume_m3  NUMERIC(12, 1) NOT NULL,
    elevation  NUMERIC(6, 2)  NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_pour_block_date ON pour_records (dam_block, pour_date);

CREATE TABLE IF NOT EXISTS acceptance_records (
    id         BIGSERIAL PRIMARY KEY,
    dam_block  INTEGER NOT NULL,
    unit_code  TEXT    NOT NULL,
    eval_date  DATE    NOT NULL,
    result     TEXT    NOT NULL,       -- 优良 / 合格 / 不合格
    score      NUMERIC(5, 1) NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_acc_block_date ON acceptance_records (dam_block, eval_date);

CREATE TABLE IF NOT EXISTS thermal_records (
    id        BIGSERIAL PRIMARY KEY,
    dam_block INTEGER NOT NULL,
    bay_no    TEXT    NOT NULL,
    obs_date  DATE    NOT NULL,
    diff_c    NUMERIC(6, 2) NOT NULL,   -- 里表温差 ℃
    inner_c   NUMERIC(6, 2) NOT NULL DEFAULT 0,
    surface_c NUMERIC(6, 2) NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_thermal_block_date ON thermal_records (dam_block, obs_date);
