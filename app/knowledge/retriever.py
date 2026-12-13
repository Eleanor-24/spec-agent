"""混合检索：向量召回 + BM25 召回 + RRF 融合 + 适用范围过滤。

两路为什么要合：
  向量擅长"语义近似"（"浇了多少方"能召回"混凝土浇筑方量"），
  但对条文号、专有名词这种精确串不敏感；
  BM25 恰好相反。两者错开，融合后覆盖面明显变宽。

为什么用 RRF 而不是加权平均：
  两路的分值量纲不同（余弦相似度 ∈ [-1,1]，BM25 无上界），
  加权平均需要人工调权重且换模型就得重调；
  RRF 只用名次（1/(k+rank)），换模型、换语料都不用改参数。

为什么要有 scope 过滤：
  多版规范并存时（一般地区 20℃ / 严寒地区 18℃），
  不带范围过滤的检索会把不适用的条文排到前面——
  这是评测里真实掉分的原因（MRR 0.986 → 0.943）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from app.config import Settings
from app.db.pool import get_pool
from app.knowledge.bm25 import BM25Index
from app.knowledge.rerank import Reranker
from app.llm.client import LLMClient
from app.obs import metrics


@dataclass
class Retrieved:
    chunk_id: str
    doc_name: str
    doc_type: str
    section_path: str
    item_no: str
    kind: str
    text: str
    scope: str = "通用"
    score: float = 0.0
    vector_score: float = 0.0
    bm25_score: float = 0.0
    rerank_score: float = 0.0
    via: list[str] = field(default_factory=list)

    @property
    def citation(self) -> str:
        base = f"《{self.doc_name}》{self.section_path}"
        return f"{base} › {self.item_no}条" if self.item_no else base


def apply_rerank(results: list[Retrieved], scores: list[float] | None) -> list[Retrieved]:
    """按重排分数排序（稳定排序：同分保持 RRF 原序）。

    scores 为 None 或长度不符时原样返回——调用方据此实现 fail-open。
    """
    if not scores or len(scores) != len(results):
        return results
    for item, score in zip(results, scores):
        item.rerank_score = score
    return sorted(results, key=lambda item: item.rerank_score, reverse=True)


_VECTOR_SQL = """
SELECT chunk_id, doc_name, doc_type, section_path, item_no, kind, text, scope,
       1 - (embed <=> %s::vector) AS score
FROM chunks
WHERE embed IS NOT NULL
ORDER BY embed <=> %s::vector
LIMIT %s
"""

_VECTOR_SQL_SCOPED = """
SELECT chunk_id, doc_name, doc_type, section_path, item_no, kind, text, scope,
       1 - (embed <=> %s::vector) AS score
FROM chunks
WHERE embed IS NOT NULL AND scope = ANY(%s)
ORDER BY embed <=> %s::vector
LIMIT %s
"""

_BY_IDS_SQL = """
SELECT chunk_id, doc_name, doc_type, section_path, item_no, kind, text, scope
FROM chunks
WHERE chunk_id = ANY(%s)
"""


class Retriever:
    def __init__(self, settings: Settings, llm: LLMClient, bm25: BM25Index,
                 reranker: "Reranker | None" = None):
        self.settings = settings
        self.llm = llm
        self.bm25 = bm25
        # 显式注入优先（测试用 noop）；没注入就按配置自建
        self.reranker = reranker
        if self.reranker is None and settings.rerank_enabled:
            self.reranker = Reranker(settings)

    async def _vector_search(self, query: str, k: int, scopes: list[str] | None) -> list[dict]:
        try:
            vectors = await self.llm.embed([query])
        except Exception as exc:  # noqa: BLE001 向量通道故障不阻塞关键词通道
            # 降级而不是失败：没有向量模型时，BM25 仍能给出可用结果
            self.last_error = f"embed_failed: {exc}"
            return []

        vec = "[" + ",".join(f"{x:.6f}" for x in vectors[0]) + "]"
        pool = get_pool()
        async with pool.connection() as conn:
            if scopes:
                cur = await conn.execute(_VECTOR_SQL_SCOPED, (vec, scopes, vec, k))
            else:
                cur = await conn.execute(_VECTOR_SQL, (vec, vec, k))
            rows = await cur.fetchall()

        out = []
        for r in rows:
            if float(r[8]) < self.settings.vector_min_score:
                continue
            out.append({
                "chunk_id": r[0], "doc_name": r[1], "doc_type": r[2],
                "section_path": r[3], "item_no": r[4], "kind": r[5],
                "text": r[6], "scope": r[7], "score": float(r[8]),
            })
        return out

    async def _fetch_meta(self, chunk_ids: list[str]) -> dict[str, dict]:
        if not chunk_ids:
            return {}
        pool = get_pool()
        async with pool.connection() as conn:
            cur = await conn.execute(_BY_IDS_SQL, (chunk_ids,))
            rows = await cur.fetchall()
        return {
            r[0]: {
                "chunk_id": r[0], "doc_name": r[1], "doc_type": r[2],
                "section_path": r[3], "item_no": r[4], "kind": r[5],
                "text": r[6], "scope": r[7],
            }
            for r in rows
        }

    async def search(
        self, query: str, top_k: int | None = None, scopes: list[str] | None = None
    ) -> list[Retrieved]:
        """scopes 为 None 或空列表时不做范围过滤（全库检索）。"""
        top_k = top_k or self.settings.top_k
        candidate_k = self.settings.candidate_k
        scopes = [s for s in (scopes or []) if s] or None

        started = time.perf_counter()
        vector_hits = await self._vector_search(query, candidate_k, scopes)
        bm25_hits = self.bm25.search(query, candidate_k) if self.bm25.doc_count else []

        pool: dict[str, dict] = {}

        def absorb(hits, channel: str) -> None:
            for rank, hit in enumerate(hits):
                if isinstance(hit, tuple):
                    chunk_id, score = hit
                    row = None
                else:
                    chunk_id = hit["chunk_id"]
                    score = float(hit.get("score", 0.0))
                    row = hit
                entry = pool.setdefault(
                    chunk_id, {"rrf": 0.0, "vec": 0.0, "bm25": 0.0,
                               "via": set(), "row": row}
                )
                entry["rrf"] += 1.0 / (self.settings.rrf_k + rank + 1)
                if channel == "vector":
                    entry["vec"] = max(entry["vec"], score)
                else:
                    entry["bm25"] = max(entry["bm25"], score)
                entry["via"].add(channel)
                if row is not None:
                    entry["row"] = row

        absorb(vector_hits, "vector")
        absorb(bm25_hits, "bm25")

        # 只在 BM25 命中的 chunk 需要补元数据（批量查，绝不全表扫描）
        need = [cid for cid, e in pool.items() if e["row"] is None]
        meta = await self._fetch_meta(need)
        for cid in need:
            pool[cid]["row"] = meta.get(cid)

        results: list[Retrieved] = []
        for cid, entry in pool.items():
            row = entry["row"]
            if not row:
                continue
            # BM25 通道不带 scope 信息，这里统一按元数据过滤，保证两路口径一致
            if scopes and row.get("scope") not in scopes:
                continue
            results.append(
                Retrieved(
                    chunk_id=cid,
                    doc_name=row["doc_name"],
                    doc_type=row["doc_type"],
                    section_path=row["section_path"],
                    item_no=row["item_no"],
                    kind=row["kind"],
                    text=row["text"],
                    scope=row.get("scope", "通用"),
                    score=round(entry["rrf"], 6),
                    vector_score=round(entry["vec"], 4),
                    bm25_score=round(entry["bm25"], 4),
                    via=sorted(entry["via"]),
                )
            )
        results.sort(key=lambda r: r.score, reverse=True)

        # 重排只作用于候选池（RRF 的前 N 名），池外的保持原顺序接在后面。
        # 候选池要比 top_k 大：冲突检测要扫 12 条，只重排前 5 条就白扫了。
        head = results[: self.settings.rerank_candidates]
        tail = results[self.settings.rerank_candidates :]
        if self.reranker is not None and len(head) > 1:
            scores = await self.reranker.score(query, [item.text for item in head])
            head = apply_rerank(head, scores)

        results = (head + tail)[:top_k]
        metrics.RETRIEVAL_LATENCY.observe(time.perf_counter() - started)
        metrics.RETRIEVAL_HITS.observe(len(results))
        return results

    @staticmethod
    def cosine(a: list[float], b: list[float]) -> float:
        va, vb = np.asarray(a, dtype=np.float32), np.asarray(b, dtype=np.float32)
        denom = (np.linalg.norm(va) or 1.0) * (np.linalg.norm(vb) or 1.0)
        return float(np.dot(va, vb) / denom)
