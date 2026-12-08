"""评测指标测试：指标算错，后面所有结论都是错的。"""
from __future__ import annotations

from app.eval_metrics import (
    contains_any,
    first_hit_rank,
    mrr,
    recall_at_k,
    summarize,
)


def test_first_hit_rank_finds_position() -> None:
    assert first_hit_rank(["A规范", "B规范", "C规范"], ["B规范"]) == 1


def test_first_hit_rank_returns_minus_one_when_missing() -> None:
    assert first_hit_rank(["A", "B"], ["C"]) == -1


def test_first_hit_rank_matches_keyword_substring() -> None:
    assert first_hit_rank(["水工混凝土温控施工规范"], ["温控施工规范"]) == 0


def test_recall_counts_hits() -> None:
    assert recall_at_k([True, False, True, True]) == 0.75


def test_recall_of_empty_is_zero() -> None:
    assert recall_at_k([]) == 0.0


def test_mrr_weights_early_hits_higher() -> None:
    # 命中第 1 名得 1.0，命中第 2 名得 0.5
    assert mrr([0, 1]) == 0.75


def test_mrr_ignores_misses() -> None:
    assert mrr([-1, 0]) == 0.5


def test_contains_any_checks_across_texts() -> None:
    assert contains_any(["里表温差不应大于 20℃"], ["20"])
    assert not contains_any(["里表温差"], ["20"])


def test_summarize_shape() -> None:
    result = summarize([0, -1], [True, False], [True, True])
    assert result["cases"] == 2
    assert result["recall"] == 0.5
    assert result["mrr"] == 0.5
    assert result["clause_hit_rate"] == 0.5
    assert result["number_hit_rate"] == 1.0
