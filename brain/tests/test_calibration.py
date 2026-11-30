"""Калибровка ЛР2: случайность исполнения, опоздания, случайное назначение, oracle, E5, метрики, генератор."""
from izumrudsk.config import load_scenario, make_scale_layout
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL, MECHANISMS


def _actions(events):
    return [e for e in events if e["kind"] == "action"]


def test_disruptions_in_trace():
    sc = load_scenario(FAIR_SMALL, {"disruptions.cart_p_break": 0.1, "disruptions.prod_sigma": 0.3,
                                    "orders.lambda": 0.5})
    ev = Simulation(sc, "cnp", 5).run().events
    whats = {e.get("what") for e in _actions(ev)}
    assert "breakdown" in whats
    assert "produce_noise" in whats


def test_zero_disruptions_no_events():
    sc = load_scenario(FAIR_SMALL, {"disruptions.cart_p_break": 0.0, "disruptions.prod_sigma": 0.0})
    ev = Simulation(sc, "central", 5).run().events
    whats = {e.get("what") for e in _actions(ev)}
    assert "breakdown" not in whats and "produce_noise" not in whats


def test_random_assigns_even_if_late():
    """Без допуска и шума CNP не берёт неуспеваемое, случайное назначение обязано брать."""
    over = {"contracts.accept_slack": 0, "disruptions.cart_p_break": 0.0, "disruptions.prod_sigma": 0.0}
    bad = lambda ev: [e for e in ev if (e["kind"] == "delivery" and e["late"] > 0)  # noqa: E731
                      or (e["kind"] == "action" and e.get("what") == "contract_failed")]
    rnd = Simulation(load_scenario(FAIR_SMALL, over), "random", 21).run().events
    cnp = Simulation(load_scenario(FAIR_SMALL, over), "cnp", 21).run().events
    assert bad(rnd)  # назначенное неуспеваемое: опоздания или срывы
    assert len(bad(rnd)) > len(bad(cnp))


def test_late_penalty_hits_profit():
    """Опоздавшие сдают дешевле грамоты: неустойка реально влияет на прибыль."""
    res = Simulation(load_scenario(FAIR_SMALL), "central", 5).run().events
    lates = [e for e in res if e["kind"] == "delivery" and e["late"] > 0]
    assert lates
    assert any(e["paid"] < e["price"] for e in lates)


def test_oracle_signs_without_messages():
    res = Simulation(load_scenario(FAIR_SMALL), "oracle", 1).run()
    assert not [e for e in res.events if e["kind"] == "msg_sent"]
    assert [e for e in res.events if e["kind"] == "contract_signed"]
    assert [e for e in _actions(res.events) if e.get("what") == "oracle_assign"]


def test_focus_strategy_paired():
    sc = load_scenario(FAIR_SMALL, {"strategies.focus_artel": "a1", "strategies.focus_k": 0.4})
    sim = Simulation(sc, "vickrey", 3)
    assert getattr(sim.artels[0].strategy, "k", None) == 0.4
    m = sim.run().metrics
    assert {"focus_profit", "focus_income", "focus_wins", "focus_win_share"} <= set(m)
    # нулевая наценка — парная контрольная точка (честная ставка)
    sc0 = load_scenario(FAIR_SMALL, {"strategies.focus_artel": "a1", "strategies.focus_k": 0})
    assert Simulation(sc0, "vickrey", 3).artels[0].strategy.name == "truthful"


def test_silence_defers_publication_and_metrics():
    sc = load_scenario(FAIR_SMALL, {"magistrate.silent": [24, 36]})
    res = Simulation(sc, "cnp", 3).run()
    pubs = [e for e in res.events if e["kind"] == "order_published"]
    assert all(not (24 <= e["t"] < 36) for e in pubs)
    assert any(e["t"] >= 36 for e in pubs)  # заказы времени молчания опубликованы после возвращения
    assert res.metrics["silence_window"]["orders"] > 0


def test_metrics_extensions():
    m = Simulation(load_scenario(FAIR_SMALL), "central", 2).run().metrics
    assert isinstance(m["welfare_util"], (int, float)) and m["welfare_min"] <= m["welfare_util"]
    assert 0 <= m["jain_income"] <= 1
    assert 0 <= m["gini_income"] <= 1
    assert m["coordination_latency_p95"] >= m["coordination_latency_mean"]
    shares = sum(v for k, v in m.items() if k.startswith("msg_share_"))
    assert abs(shares - 1) < 1e-9
    assert set(m["failure_reasons"]) == {"no_executor", "coordination_wait", "breached", "late"}


def test_scale_generator_balance():
    lo = make_scale_layout(12, 0, {"load": 0.5})
    hi = make_scale_layout(12, 0, {"load": 1.3})
    assert make_scale_layout(12, 0, {"load": 0.9}) == make_scale_layout(12, 0, {"load": 0.9})
    # спрос масштабируется с load: λ = load × Σмощность / (средний заказ × 24)
    for layout, load in ((lo, 0.5), (hi, 1.3)):
        o = layout["orders"]
        eq = 5.0  # средний заказ (2 + 8) / 2
        expected = load * sum(o["products"].values()) / (eq * 24)
        assert abs(o["lambda"] - expected) < 5e-4
        assert o["slack"][0] >= 16 and o["slack"][1] > o["slack"][0]
    assert abs((hi["orders"]["lambda"] / lo["orders"]["lambda"]) - 1.3 / 0.5) < 1e-3
    arts = lo["artels"]
    cov = [sum(1 for a in arts if p in a["skills"]) for p in ("bread", "planks", "tools")]
    assert min(cov) >= 6 and max(cov) - min(cov) <= 2  # навыки сбалансированы (≈2/3 на изделие)
    assert len({a["wage"] for a in arts}) >= 2  # разброс ставок


def test_timeouts_fixed_in_scenarios():
    for path in (FAIR_SMALL, "scenarios/fair_scale.json"):
        mech = load_scenario(path).data["mechanisms"]
        for name in ("central", "cnp", "vickrey", "oracle"):
            for key in ("t_wait", "t_bid", "t_commit"):
                if key in mech[name]:
                    assert isinstance(mech[name][key], int), f"{path}/{name}/{key} не в тактах"


def test_all_mechanisms_listed():
    from izumrudsk.mechanisms.allocation import MECHANISMS as REG
    assert set(REG) == set(MECHANISMS)
