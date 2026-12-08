"""灌库：语料 → 解析 → 切分 → 向量化 → 入库 → 重建 BM25。

四条纪律（每一条都对应一次真实事故）：
  1. 单文档一个事务：要么这篇文档整篇换掉，要么一点不动，绝不出现"半篇新半篇旧"；
  2. 向量先校验再写入：数量、维度、有限数三项全过才允许落库；
  3. 只替换本文件自己的 chunk：按 doc_code 删除，不碰别的文档；
  4. BM25 在全部文档入库后统一重建：中途重建会得到与库不一致的索引。
"""
from __future__ import annotations

import logging
import math
import time
from datetime import datetime

from psycopg_pool import AsyncConnectionPool

from app.config import Settings
from app.knowledge.bm25 import BM25Index
from app.knowledge.parser import load_corpus
from app.knowledge.splitter import Chunk, split_corpus
from app.llm.client import LLMClient

logger = logging.getLogger(__name__)

_USAGE_BATCH = 64


def _validate_vectors(vectors: list[list[float]], chunks: list[Chunk], dim: int) -> None:
    if len(vectors) != len(chunks):
        raise ValueError(f"向量数量不匹配: chunks={len(chunks)} vectors={len(vectors)}")
    for index, vec in enumerate(vectors):
        if len(vec) != dim:
            raise ValueError(f"第 {index + 1} 个向量维度错误: {len(vec)} != {dim}")
        if not all(isinstance(x, float) and math.isfinite(x) for x in vec):
            raise ValueError(f"第 {index + 1} 个向量含非法数值")


async def _upsert_document(
    pool: AsyncConnectionPool, doc_code: str, doc_name: str, doc_type: str,
    chunks: list[Chunk],
) -> None:
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM chunks WHERE doc_code = %s", (doc_code,))
            async with conn.cursor() as cur:
                await cur.executemany(
                    """
                    INSERT INTO chunks
                        (chunk_id, doc_code, doc_name, doc_type,
                         section_path, item_no, kind, text, scope, embed)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)
                    """,
                    [
                        (
                            c.chunk_id, c.doc_code, c.doc_name, c.doc_type,
                            c.section_path, c.item_no, c.kind, c.text, c.scope,
                            "[" + ",".join(f"{x:.6f}" for x in c.embed) + "]",
                        )
                        for c in chunks
                    ],
                )
            await conn.execute(
                """
                INSERT INTO documents (doc_code, doc_name, doc_type, chunk_count, scope, ingested_at)
                VALUES (%s, %s, %s, %s, %s, now())
                ON CONFLICT (doc_code) DO UPDATE
                    SET doc_name = EXCLUDED.doc_name,
                        doc_type = EXCLUDED.doc_type,
                        chunk_count = EXCLUDED.chunk_count,
                        scope = EXCLUDED.scope,
                        ingested_at = now()
                """,
                (doc_code, doc_name, doc_type, len(chunks), chunks[0].scope),
            )


async def rebuild_bm25(pool: AsyncConnectionPool) -> BM25Index:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT chunk_id, text FROM chunks")
        rows = await cur.fetchall()
    index = BM25Index()
    index.build((r[0], r[1]) for r in rows)
    return index


async def ingest_all(
    settings: Settings, pool: AsyncConnectionPool, llm: LLMClient
) -> dict:
    started = time.time()
    docs = load_corpus(settings.corpus_dir)
    if not docs:
        raise RuntimeError(f"语料目录为空: {settings.corpus_dir}")

    manifest: list[dict] = []
    total_chunks = 0

    for doc in docs:
        chunks = split_corpus([doc])
        if not chunks:
            logger.warning("切分结果为空，跳过: %s", doc.doc_name)
            manifest.append({"doc": doc.doc_name, "status": "empty"})
            continue

        try:
            vectors = []
            for start in range(0, len(chunks), _USAGE_BATCH):
                piece = chunks[start : start + _USAGE_BATCH]
                vectors.extend(await llm.embed([c.embed_text for c in piece]))
            _validate_vectors(vectors, chunks, settings.embed_dim)
            for chunk, vec in zip(chunks, vectors):
                chunk.embed = vec  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 单文档失败不阻塞整体
            logger.error("向量化失败 %s: %s", doc.doc_name, exc)
            manifest.append({"doc": doc.doc_name, "status": "embed_failed",
                             "error": str(exc)})
            continue

        try:
            await _upsert_document(pool, doc.doc_code, doc.doc_name, doc.doc_type, chunks)
        except Exception as exc:  # noqa: BLE001
            logger.error("入库失败 %s: %s", doc.doc_name, exc)
            manifest.append({"doc": doc.doc_name, "status": "store_failed",
                             "error": str(exc)})
            continue

        total_chunks += len(chunks)
        logger.info("已入库 %s: %d chunks", doc.doc_name, len(chunks))
        manifest.append({"doc": doc.doc_name, "chunks": len(chunks), "status": "ok"})

    ok = sum(1 for m in manifest if m["status"] == "ok")
    failed = len(manifest) - ok
    status = "ok" if failed == 0 else ("partial" if ok else "failed")

    return {
        "status": status,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "duration_s": round(time.time() - started, 1),
        "documents": manifest,
        "total_documents": len(manifest),
        "succeeded_documents": ok,
        "failed_documents": failed,
        "total_chunks": total_chunks,
        "embedding_model": settings.embed_model,
        "embed_dim": settings.embed_dim,
    }
