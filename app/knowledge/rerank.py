"""候选池重排（Cross-Encoder）。

为什么加：RRF 只看两路召回的名次，不懂"这段条文到底答不答这个问题"；
候选池里常有"词面很像、语义无关"的条文。Cross-Encoder 把 (query, passage)
拼在一起过一遍模型打分，精度明显高于双塔，但贵（每个候选都要算一次），
所以只对 RRF 的候选池重排，不碰全库。

失败策略：任何异常都返回 None，调用方保持 RRF 顺序——重排是优化，不是依赖。
"""
from __future__ import annotations

import logging
import time

import httpx

from app.config import Settings
from app.obs import metrics

logger = logging.getLogger(__name__)


class Reranker:
    """SiliconFlow /v1/rerank（bge-reranker-v2-m3），复用 embedding 的 key。

    换成别的厂商时只需要改 `_url` 和响应解析——接口是 Cohere/Jina 同款：
    返回 [{index, relevance_score}]，不是嵌套结构。
    """

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self._settings = settings
        self._url = settings.embed_base_url.rstrip("/") + "/rerank"
        self._client = client or httpx.AsyncClient(timeout=settings.rerank_timeout_s)

    async def score(self, query: str, documents: list[str]) -> list[float] | None:
        """返回与 documents 等长的分数；失败返回 None。"""
        if not documents:
            return None

        started = time.perf_counter()
        try:
            resp = await self._client.post(
                self._url,
                headers={"Authorization": f"Bearer {self._settings.embed_api_key}"},
                json={
                    "model": self._settings.rerank_model,
                    "query": query,
                    "documents": documents,
                    "top_n": len(documents),
                    "return_documents": False,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 重排失败不能拖垮检索
            metrics.RERANK_TOTAL.labels(status="error").inc()
            logger.warning("rerank 失败，保持 RRF 顺序: %s", exc)
            return None
        finally:
            metrics.RERANK_LATENCY.observe(time.perf_counter() - started)

        scores = [0.0] * len(documents)
        for item in data.get("results") or []:
            index = int(item.get("index", -1))
            if 0 <= index < len(scores):
                scores[index] = float(item.get("relevance_score", 0.0))
        metrics.RERANK_TOTAL.labels(status="ok").inc()

        tokens = (data.get("meta") or {}).get("tokens") or {}
        input_tokens = int(tokens.get("input_tokens", 0) or 0)
        if input_tokens:
            # 重排按输入 token 计费；这里只记 token 指标，不写 usage_log——
            # 项目没配重排单价，写 0 会把成本看板拉低，写 LLM 单价又会算高
            metrics.RERANK_TOKENS.inc(input_tokens)
        return scores

    async def close(self) -> None:
        await self._client.aclose()
