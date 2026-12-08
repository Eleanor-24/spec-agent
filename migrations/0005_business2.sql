-- 0005_business2: 四预所需的节点目标表 + 试块检测表

CREATE TABLE IF NOT EXISTS schedule_targets (
    dam_block           INTEGER NOT NULL,
    target_el           NUMERIC(6, 2) NOT NULL,
    remaining_volume_m3 NUMERIC(12, 1) NOT NULL,
    deadline            DATE NOT NULL,
    PRIMARY KEY (dam_block, target_el)
);

CREATE TABLE IF NOT EXISTS test_block_records (
    id            BIGSERIAL PRIMARY KEY,
    dam_block     INTEGER NOT NULL,
    block_id      TEXT NOT NULL,
    test_date     DATE NOT NULL,
    design_mpa    NUMERIC(6, 2) NOT NULL,
    measured_mpa  NUMERIC(6, 2) NOT NULL,
    pass          BOOLEAN NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_test_block_dam_date
    ON test_block_records (dam_block, test_date);
