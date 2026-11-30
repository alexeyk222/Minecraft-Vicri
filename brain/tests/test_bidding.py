"""Стратегии ставок T1b: risk_aware (контроль E5) и LLM-стратегия через decide()."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from izumrudsk.agents.bidding import (LLMStrategy, RiskAware, Truthful, load_env, make_bid_advisor,
                                      make_strategy)
from izumrudsk.trace import Trace

from test_llm_client import FakeTransport, vertex_body

ORDER = {"id": "o1", "product": "bread", "qty": 4, "dest": "izumrudsk", "deadline": 40, "R": 30,
         "penalty_rate": 2}


def fake_llm(answer: str, tin=21, tout=4):
    tr = FakeTransport((200, vertex_body(answer, tin, tout)))
    from izumrudsk.llm import LLMClient

    return LLMClient("vertex", "gemini-test", project="p", transport=tr, sleep=lambda s: None,
                     token_provider=lambda: "tok")


# --- risk_aware ---

def test_risk_aware_plain_equals_cost():
    s = RiskAware()
    assert s.bid(10, 30, {"mechanism": "vickrey", "order": ORDER, "eta": 35, "duration": 12}) == 10


def test_risk_aware_prices_planned_lateness():
    s = RiskAware()
    # eta на 5 тиков позже срока: + penalty_rate·5 = 10
    assert s.bid(10, 40, {"order": ORDER, "eta": 45, "duration": 10}) == 20


def test_risk_aware_opportunity_cost_from_history():
    s = RiskAware()
    s.bid(10, 30, {"order": ORDER, "eta": 35, "duration": 10})
    s.observe(True, 20)  # маржа 10 за 10 тиков → 1 изумруд/тик
    assert s.describe()["margin_per_tick"] == 1.0
    # следующая ставка: cost + 1·12 — упущенная выгода за занятость двора
    assert s.bid(10, 40, {"order": ORDER, "eta": 35, "duration": 12}) == 22


def test_risk_aware_capped_by_ceiling_and_never_below_cost():
    s = RiskAware()
    s.margins = [100.0]  # огромная упущенная выгода
    assert s.bid(10, 15, {"order": ORDER, "eta": 45, "duration": 10}) == 15
    assert s.bid(10, 15, {"order": {**ORDER, "penalty_rate": 0}, "eta": 35, "duration": 0}) == 10


def test_make_strategy_risk_aware():
    assert isinstance(make_strategy("risk_aware"), RiskAware)


# --- LLMStrategy и советник ---

def test_llm_strategy_uses_advisor_answer():
    adv_answer = {"bid": 14}
    s = LLMStrategy(advisor=lambda ctx: adv_answer)
    assert s.bid(10, 20) == 14 and s.fallbacks == 0
    s.observe(True, 14)
    assert s.history == [{"bid": 14, "cost": 10, "won": True, "price_paid": 14}]


def test_llm_strategy_fallback_and_history_of_loss():
    s = LLMStrategy(advisor=lambda ctx: None)
    assert s.bid(10, 20) == 10 and s.fallbacks == 1  # правило: truthful
    s.observe(False, None)
    assert s.history[-1] == {"bid": None, "cost": None, "won": False, "price_paid": None}


def test_validate_clamps_to_half_cost_and_ceiling():
    s = LLMStrategy()
    assert s.validate({"bid": 1}, 10, 20) == 5       # ниже cost·0.5
    assert s.validate({"bid": 99}, 10, 20) == 20     # выше R
    assert s.validate({"bid": "много"}, 10, 20) is None
    assert s.validate({"bid": 12, "note": "x"}, 10, 20) is None  # лишнее поле


def test_advisor_renders_prompt_and_writes_trace():
    tr = Trace()
    c = fake_llm('{"bid": 14}')
    advisor = make_bid_advisor("a1", tr, client=c)
    strategy = LLMStrategy(advisor=advisor)
    bid = strategy.bid(10, 20, {"mechanism": "cnp", "order": ORDER, "eta": 35, "duration": 12, "t": 5})
    assert bid == 14
    calls = [e for e in tr.events if e["kind"] == "llm_call"]
    assert len(calls) == 1
    rec = calls[0]
    assert rec["t"] == 5 and rec["artel"] == "a1" and rec["outcome"] == "llm"
    assert rec["tokens"] == rec["tokens_in"] + rec["tokens_out"] == 25
    assert rec["prompt"] == "bid_strategy"


def test_advisor_prompt_contains_cost_rules_and_history():
    from izumrudsk.llm.decide import build_messages
    from izumrudsk.agents.bidding import BID_LLM_SCHEMA

    history = [{"bid": 12, "cost": 10, "won": False, "price_paid": None}]
    variables = {"mechanism": "vickrey", "product": "bread", "qty": 4, "cost": 10, "ceiling": 20,
                 "eta": 35, "deadline": 40, "history": history}
    msgs = build_messages("bid_strategy", variables, BID_LLM_SCHEMA)
    body = msgs[0]["content"] + msgs[1]["content"]
    assert "{{" not in body
    assert "себестоимость (cost): 10" in body and "20" in body
    assert "вторую" in body and "себестоимость (cost): 10" in msgs[1]["content"]


def test_advisor_bad_json_falls_back_truthful():
    tr = Trace()
    c = fake_llm("ставлю пятнадцать")  # не JSON → invalid_json → правило
    advisor = make_bid_advisor("a1", tr, client=c)
    assert LLMStrategy(advisor=advisor).bid(10, 20, {"order": ORDER, "t": 1}) == 10
    rec = [e for e in tr.events if e["kind"] == "llm_call"][0]
    assert rec["check"] == "invalid_json" and rec["outcome"] == "fallback"


def test_advisor_answer_above_ceiling_rejected_by_schema():
    """full (S7): диапазон есть в самой схеме — ставка вне [cost·0.5, R] отвергнута клиентом,
    работает правило; обрезка в LLMStrategy остаётся вторым рубежом для ответов без схемы."""
    tr = Trace()
    c = fake_llm('{"bid": 99}')  # нарушение maximum в схеме → check=schema → правило
    advisor = make_bid_advisor("a1", tr, client=c)
    assert LLMStrategy(advisor=advisor).bid(10, 20, {"order": ORDER, "t": 1}) == 10
    rec = [e for e in tr.events if e["kind"] == "llm_call"][0]
    assert rec["check"] == "schema" and rec["guard"] == "full" and rec["injected"] is False
    # второй рубеж (защита уровня кода) — обрезка без схемы: advisor вернул dict напрямую
    assert LLMStrategy(advisor=lambda ctx: {"bid": 99}).bid(10, 20) == 20
    assert LLMStrategy(advisor=lambda ctx: {"bid": 1}).bid(10, 20) == 5


def test_disabled_llm_means_truthful_fallback(monkeypatch):
    """Без клиента и модели LLM (пустая IZUM_LLM_MODEL) ставка идёт по правилу, без сети."""
    from izumrudsk.llm.decide import reset_default_client

    monkeypatch.setenv("IZUM_LLM_MODEL", "")
    reset_default_client()
    tr = Trace()
    advisor = make_bid_advisor("a1", tr)  # client не задан → get_default_client → None
    s = LLMStrategy(advisor=advisor)
    assert s.bid(10, 20, {"order": ORDER, "t": 1}) == 10 and s.fallbacks == 1
    rec = [e for e in tr.events if e["kind"] == "llm_call"][0]
    assert rec["check"] == "disabled" and rec["outcome"] == "fallback"


def test_load_env_sets_missing_keys_only(tmp_path, monkeypatch):
    p = tmp_path / ".env"
    p.write_text("# комментарий\nIZUM_TEST_A=1\nIZUM_TEST_B = 2\n\nмусор\n", encoding="utf-8")
    monkeypatch.setenv("IZUM_TEST_A", "keep")
    monkeypatch.delenv("IZUM_TEST_B", raising=False)
    import os

    assert load_env(p) is True
    assert os.environ["IZUM_TEST_A"] == "keep" and os.environ["IZUM_TEST_B"] == "2"
    assert load_env(tmp_path / "net.svg") is False  # файла нет — не ошибка
