"""评测指标（纯函数，可单测）。

为什么把指标算法单独抽出来：
  评测脚本要连数据库、调模型，跑一次几十秒；
  但"Recall 怎么算"是纯数学，必须能被 10 个用例瞬间验证。
  指标算错了，后面所有结论都是错的——这是评测体系里最该先锁住的部分。
"""
from __future__ import annotations


def first_hit_rank(titles: list[str], expect_docs: list[str]) -> int:
    """返回第一条命中期望文档的名次（0-based），未命中返回 -1。

    expect_docs 是"文档名关键词"，比如 ["温控施工规范"]，
    只要检索结果的文档名里包含它就算命中。
    """
    for rank, title in enumerate(titles):
        if any(keyword in title for keyword in expect_docs):
            return rank
    return -1


def recall_at_k(hits: list[bool]) -> float:
    if not hits:
        return 0.0
    return sum(1 for h in hits if h) / len(hits)


def mrr(ranks: list[int]) -> float:
    """Mean Reciprocal Rank：命中越靠前分越高，未命中记 0。"""
    if not ranks:
        return 0.0
    total = 0.0
    for rank in ranks:
        if rank >= 0:
            total += 1.0 / (rank + 1)
    return total / len(ranks)


def contains_any(texts: list[str], keywords: list[str]) -> bool:
    if not keywords:
        return False
    return any(k in text for text in texts for k in keywords)


def summarize(ranks: list[int], clause_hits: list[bool], number_hits: list[bool]) -> dict:
    total = len(ranks)
    return {
        "cases": total,
        "recall": round(recall_at_k([r >= 0 for r in ranks]), 4),
        "mrr": round(mrr(ranks), 4),
        "clause_hit_rate": round(recall_at_k(clause_hits), 4) if clause_hits else 0.0,
        "number_hit_rate": round(recall_at_k(number_hits), 4) if number_hits else 0.0,
        "number_cases": len(number_hits),
    }
