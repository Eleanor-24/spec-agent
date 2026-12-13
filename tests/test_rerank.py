"""重排测试：排序语义、分数解析、失败降级。"""
from __future__ import annotations

import asyncio

import httpx

from app.config import Settings
from app.knowledge.rerank import Reranker
from app.knowledge.retriever import Retrieved, apply_rerank


def _item(text: str, rrf: float) -> Retrieved:
    return Retrieved(chunk_id=text, doc_name="规范", doc_type="施工规范",
                     section_path="1", item_no="1.0.1", kind="条文", text=text,
                     score=rrf)


def test_apply_rerank_orders_by_score() -> None:
    items = [_item("a", 0.3), _item("b", 0.2), _item("c", 0.1)]
    ranked = apply_rerank(items, [0.1, 0.9, 0.5])
    assert [item.chunk_id for item in ranked] == ["b", "c", "a"]
    assert ranked[0].rerank_score == 0.9


def test_apply_rerank_keeps_rrf_order_on_missing_scores() -> None:
    items = [_item("a", 0.3), _item("b", 0.2)]
    assert apply_rerank(items, None) is items
    # 长度对不上（接口返回缺项）也保持原序，不能凭残缺分数乱排
    assert apply_rerank(items, [1.0]) is items


def _reranker(handler) -> Reranker:
    settings = Settings(llm_api_key="x", embed_api_key="y")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Reranker(settings, client=client)


def test_reranker_parses_scores_by_index() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [
            {"index": 2, "relevance_score": 0.9},
            {"index": 0, "relevance_score": 0.4},
            {"index": 1, "relevance_score": 0.1},
        ]})

    scores = asyncio.run(_reranker(handler).score("q", ["a", "b", "c"]))
    assert scores == [0.4, 0.1, 0.9]


def test_reranker_fails_open_on_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "boom"})

    assert asyncio.run(_reranker(handler).score("q", ["a", "b"])) is None


def test_reranker_fails_open_on_network_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network")

    assert asyncio.run(_reranker(handler).score("q", ["a"])) is None
