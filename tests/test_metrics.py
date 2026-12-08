"""可观测性测试：成本换算与指标注册。

指标名和标签一旦上线就被 Grafana 面板和告警规则引用，改名等于破坏契约，
所以要锁一下"关键指标确实存在"。
"""
from __future__ import annotations

from app.config import Settings
from app.obs import metrics
from app.obs.usage import embed_cost, token_cost


def _settings(**kwargs) -> Settings:
    values = {"llm_price_input_per_1k": 0.002, "llm_price_output_per_1k": 0.008,
              "embed_price_per_1k": 0.0005}
    values.update(kwargs)
    return Settings(**values)


def test_token_cost_splits_input_and_output() -> None:
    s = _settings()
    # 1000 输入 + 1000 输出 = 0.002 + 0.008
    assert token_cost(s, 1000, 1000) == 0.01


def test_token_cost_handles_zero() -> None:
    assert token_cost(_settings(), 0, 0) == 0.0


def test_token_cost_output_is_pricier() -> None:
    s = _settings()
    assert token_cost(s, 0, 1000) > token_cost(s, 1000, 0)


def test_embed_cost() -> None:
    assert embed_cost(_settings(), 2000) == 0.001


def test_render_exposes_core_metric_names() -> None:
    text = metrics.render().decode("utf-8")
    for name in (
        "agent_requests_total",
        "agent_request_latency_seconds",
        "agent_llm_tokens_total",
        "agent_llm_cost_yuan_total",
        "agent_tool_calls_total",
        "agent_retrieval_latency_seconds",
        "agent_verify_total",
        "agent_conflicts_total",
    ):
        assert name in text or "# HELP " + name in text


def test_metrics_do_not_carry_unbounded_labels() -> None:
    # trace_id / question 这类无上界标签会让指标基数爆炸
    text = metrics.render().decode("utf-8")
    assert "trace_id" not in text
