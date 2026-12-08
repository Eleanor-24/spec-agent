"""运维接口：知识库概览、在线灌库、用量统计。

生产环境应挂在网关鉴权之后（本项目 M5 前不实现用户体系，
通过 ADMIN_TOKEN 做最简保护，缺失即拒绝 —— fail closed）。
"""
from __future__ import annotations

import logging
import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.db.pool import get_pool

logger = logging.getLogger(__name__)
router = APIRouter()


def _admin_denied(request: Request) -> JSONResponse | None:
    expected = os.environ.get("ADMIN_TOKEN", "")
    if not expected:
        return JSONResponse(status_code=503, content={
            "code": "ADMIN_NOT_CONFIGURED",
            "message": "未配置 ADMIN_TOKEN，管理接口已关闭"})
    supplied = request.headers.get("x-admin-token", "")
    if supplied != expected:
        return JSONResponse(status_code=401, content={"code": "UNAUTHORIZED"})
    return None


@router.get("/api/admin/knowledge")
async def knowledge(request: Request):
    denied = _admin_denied(request)
    if denied:
        return denied
    pool = get_pool()
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT doc_code, doc_name, doc_type, chunk_count, ingested_at "
            "FROM documents ORDER BY doc_code"
        )
        rows = await cur.fetchall()
    docs = [
        {"doc_code": r[0], "doc_name": r[1], "doc_type": r[2],
         "chunk_count": r[3], "ingested_at": r[4].isoformat()}
        for r in rows
    ]
    return {"documents": docs, "total_chunks": sum(d["chunk_count"] for d in docs)}


@router.post("/api/admin/ingest")
async def ingest(request: Request):
    denied = _admin_denied(request)
    if denied:
        return denied
    services = request.app.state.services
    if services.ingest_lock.locked():
        return JSONResponse(status_code=409, content={"code": "INGEST_IN_PROGRESS"})

    from app.knowledge.ingest import ingest_all, rebuild_bm25

    async with services.ingest_lock:
        manifest = await ingest_all(services.settings, get_pool(), services.llm)
        services.retriever.bm25 = await rebuild_bm25(get_pool())
        services.bm25_docs = services.retriever.bm25.doc_count

    code = {"ok": 200, "partial": 207, "failed": 500}[manifest["status"]]
    return JSONResponse(status_code=code, content=manifest)


@router.get("/api/admin/usage")
async def usage(request: Request):
    denied = _admin_denied(request)
    if denied:
        return denied
    pool = get_pool()
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT stage,
                   count(*)                        AS calls,
                   COALESCE(SUM(prompt_tokens), 0)     AS prompt_tokens,
                   COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                   COALESCE(SUM(latency_ms), 0)        AS latency_ms
            FROM usage_log
            GROUP BY stage ORDER BY stage
            """
        )
        rows = await cur.fetchall()
    return {
        "by_stage": [
            {"stage": r[0], "calls": r[1], "prompt_tokens": r[2],
             "completion_tokens": r[3], "latency_ms": r[4]}
            for r in rows
        ]
    }
