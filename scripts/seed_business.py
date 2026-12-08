"""灌入业务演示数据（确定性随机，可重复执行）。

用途：让 Function Calling 工具有真实数据可查。
注意：这是合成的演示数据，不含任何企业真实数据。
"""
from __future__ import annotations

import asyncio
import random
from datetime import date, timedelta

from app.compat import ensure_selector_loop
from app.config import get_settings
from app.db.migrate import migrate
from app.db.pool import close_pool, init_pool

DAM_BLOCKS = (3, 5, 7)
DAYS = 90
SEED = 20261208


def _gen() -> tuple[list[tuple], list[tuple], list[tuple], list[tuple], list[tuple]]:
    rnd = random.Random(SEED)
    today = date.today()
    pours, acceptances, thermals = [], [], []
    targets, test_blocks = [], []

    for dam in DAM_BLOCKS:
        elevation = 1800.0 + dam * 10
        for day in range(DAYS):
            d = today - timedelta(days=DAYS - day)
            if rnd.random() < 0.35:          # 不是每天都浇筑
                continue
            volume = round(rnd.uniform(300, 900), 1)
            elevation += volume / 400.0
            pours.append((dam, d, volume, round(elevation, 2)))

        for i in range(12):
            d = today - timedelta(days=rnd.randint(1, DAYS))
            roll = rnd.random()
            result = "优良" if roll < 0.78 else ("合格" if roll < 0.95 else "不合格")
            acceptances.append(
                (dam, f"{dam}-{i + 1:03d}", d, result, round(rnd.uniform(70, 98), 1))
            )

        for i in range(20):
            d = today - timedelta(days=rnd.randint(1, 30))
            diff = round(rnd.uniform(12, 26), 2)     # 部分超过 20℃ 限值
            inner = round(rnd.uniform(28, 42), 2)
            thermals.append((dam, f"{dam}-{i + 1:02d}", d, diff, inner,
                             round(inner - diff, 2)))

        # 节点目标：两个高程节点，一个近一个远
        for idx, (el_off, days_left, remain) in enumerate((
            (8.0, 25, round(rnd.uniform(4000, 9000), 1)),
            (16.0, 70, round(rnd.uniform(12000, 22000), 1)),
        )):
            targets.append((dam, round(elevation + el_off, 2), remain,
                            today + timedelta(days=days_left)))

        # 试块检测：每组 3 个试件取代表值
        for i in range(8):
            d = today - timedelta(days=rnd.randint(1, 40))
            design = 25.0 if i % 2 else 30.0
            measured = round(design * rnd.uniform(0.92, 1.30), 1)
            test_blocks.append((dam, f"{dam}-TB-{i + 1:02d}", d, design,
                                measured, measured >= design))

    return pours, acceptances, thermals, targets, test_blocks


async def main() -> None:
    settings = get_settings()
    pool = await init_pool(settings)
    try:
        await migrate(pool, settings.migrations_dir)
        pours, acceptances, thermals, targets, test_blocks = _gen()
        async with pool.connection() as conn:
            async with conn.transaction():
                await conn.execute(
                    "TRUNCATE pour_records, acceptance_records, thermal_records,"
                    " schedule_targets, test_block_records")
                async with conn.cursor() as cur:
                    await cur.executemany(
                        "INSERT INTO pour_records (dam_block, pour_date, volume_m3, elevation)"
                        " VALUES (%s, %s, %s, %s)", pours)
                    await cur.executemany(
                        "INSERT INTO acceptance_records"
                        " (dam_block, unit_code, eval_date, result, score)"
                        " VALUES (%s, %s, %s, %s, %s)", acceptances)
                    await cur.executemany(
                        "INSERT INTO thermal_records"
                        " (dam_block, bay_no, obs_date, diff_c, inner_c, surface_c)"
                        " VALUES (%s, %s, %s, %s, %s, %s)", thermals)
                    await cur.executemany(
                        "INSERT INTO schedule_targets"
                        " (dam_block, target_el, remaining_volume_m3, deadline)"
                        " VALUES (%s, %s, %s, %s)", targets)
                    await cur.executemany(
                        "INSERT INTO test_block_records"
                        " (dam_block, block_id, test_date, design_mpa, measured_mpa, pass)"
                        " VALUES (%s, %s, %s, %s, %s, %s)", test_blocks)
        print(f"业务数据已灌入: pours={len(pours)} "
              f"acceptances={len(acceptances)} thermal={len(thermals)} "
              f"targets={len(targets)} test_blocks={len(test_blocks)}")
    finally:
        await close_pool()


if __name__ == "__main__":
    ensure_selector_loop()
    asyncio.run(main())
