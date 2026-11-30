"""Дымовой прогон всех механизмов на fair_small."""
import pytest

from izumrudsk.agents.bidding import Adaptive, LLMStrategy, Markup, Truthful, make_strategy
from izumrudsk.config import load_scenario
from izumrudsk.sim import Simulation

from _common import MECHANISMS

KEYS = ["on_time_ratio", "completed_ratio", "lead_time_mean", "lead_time_p95", "coordination_latency_mean",
        "coordination_latency_p95", "social_cost", "treasury_spend", "overpay_ratio", "welfare_util",
        "welfare_min", "gini_income", "jain_income", "messages_total", "messages_per_order", "bytes_total",
        "comm_efficiency", "idle_share", "llm_tokens_per_order", "failure_reasons"]


@pytest.mark.parametrize("mechanism", MECHANISMS)
def test_smoke(fair_runs, mechanism):
    m = fair_runs[mechanism].metrics
    for k in KEYS:
        assert k in m
    assert m["orders"] > 10
    assert m["delivered"] > 0
    if mechanism == "oracle":
        assert m["messages_total"] == 0  # указы без сообщений
    else:
        assert m["messages_total"] > 0
    assert 0 <= m["on_time_ratio"] <= m["completed_ratio"] <= 1
    assert 0 <= m["overpay_ratio"] <= 3  # неустойка может снижать выплаты казны ниже себестоимости
    assert set(m["failure_reasons"]) == {"no_executor", "coordination_wait", "breached", "late"}
    assert fair_runs[mechanism].events[-1]["kind"] == "run_end"


def test_scale_generator_runs():
    sc = load_scenario("scenarios/fair_scale.json", {"generator.n": 16, "days": 1})
    assert len(sc.artels) == 16
    res = Simulation(sc, "central", 1).run()
    assert res.metrics["orders"] > 0


def test_strategies():
    assert Truthful().bid(50, 100) == 50
    assert Markup(0.2).bid(50, 100) == 60
    assert Markup(0.5).bid(80, 100) == 100  # не выше R
    a = Adaptive(0.1, 0.05, 0.2)
    a.observe(True)
    a.observe(True)
    a.observe(True)
    assert a.k == 0.2
    for _ in range(10):
        a.observe(False)
    assert a.k == 0.0
    assert make_strategy("markup", {"markup_k": 0.3}).k == 0.3


def test_llm_stub_validates_and_falls_back():
    s = LLMStrategy(advisor=lambda ctx: {"bid": 10})
    assert s.bid(50, 100) == 25  # обрезка снизу cost·0.5
    s = LLMStrategy(advisor=lambda ctx: {"bid": 1e6})
    assert s.bid(50, 100) == 100  # обрезка сверху R
    s = LLMStrategy(advisor=lambda ctx: {"bid": "дорого"})
    assert s.bid(50, 100) == 50 and s.fallbacks == 1
    assert LLMStrategy().bid(50, 100) == 50
