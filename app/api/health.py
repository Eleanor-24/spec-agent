"""健康检查：live / ready 分离。

为什么要分开：
  live  —— 进程还活着（K8s 用它决定要不要重启容器），不查任何外部依赖；
  ready —— 依赖都通了（K8s 用它决定要不要把流量打进来）。
两者混用会导致数据库短暂抖动时容器被反复重启，把小故障放大成大故障。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.db.pool import get_pool

router = APIRouter()
_STARTED_AT = time.time()


@router.get("/api/health/live")
async def live() -> dict:
    return {"status": "ok"}


@router.get("/api/health/ready")
async def ready(request: Request) -> JSONResponse:
    checks: dict[str, str] = {}
    ok = True

    try:
        pool = get_pool()
        async with pool.connection() as conn:
            await conn.execute("SELECT 1")
        checks["postgres"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["postgres"] = f"error: {exc}"
        ok = False

    services = getattr(request.app.state, "services", None)
    checks["bm25_chunks"] = str(getattr(services, "bm25_docs", 0)) if services else "0"
    if services and services.bm25_docs == 0:
        # 空知识库算"没准备好"：此时问答必然答不出东西
        checks["knowledge"] = "empty"
        ok = False
    else:
        checks["knowledge"] = "ok"

    body = {
        "status": "ok" if ok else "unavailable",
        "uptime_s": round(time.time() - _STARTED_AT, 1),
        "checks": checks,
    }
    return JSONResponse(status_code=200 if ok else 503, content=body)
