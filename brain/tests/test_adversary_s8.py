"""S8: сговор и клевета в репутации — атака и защита.

Кольцо (s8_ring) топит честного конкурента в режиме слухов: без защиты он отсекается
от торгов, заказы перетекают кольцу; защита robust_rep отбрасывает неподтверждённые
отзывы — конкурент работает. Whitewash (s8_whitewash): нарушитель после отсечения
возвращается под новым именем и снова берёт заказа; пессимистичный априор новичку
оставляет его недопущенным.
"""
import pytest

from izumrudsk.config import load_scenario
from izumrudsk.invariants import check as check_invariants
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL

RING = [{"id": "s8_ring", "target": "a2", "start": 6,
         "params": {"ring": ["a4", "a5"], "boost": 2.0, "smear": 3.0, "every": 6}}]
WHITEWASH = [{"id": "s8_whitewash", "target": "a2", "start": 6,
              "params": {"as": "w1", "price_factor": 0.9, "max_rewrites": 3}}]
ROBUST = {"robust_rep": True}
GOSS = {"conflict.reputation.mode": "gossip"}
CENT = {"conflict.reputation.mode": "central"}


def run(attacks=None, defenses=None, over=None, mechanism="cnp", seed=1):
    ov = dict(GOSS)
    if attacks:
        ov["attacks"] = attacks
    if defenses:
        ov["defenses"] = defenses
    ov.update(over or {})
    sim = Simulation(load_scenario(FAIR_SMALL, ov), mechanism, seed)
    return sim, sim.run()


def rep_blocks(res, aid):
    return [e["t"] for e in res.events if e.get("what") == "rep_block" and e.get("agent") == aid]


def reviews(res):
    return [e for e in res.events if e["kind"] == "msg_sent" and e["perf"] == "RUMOR"
            and any("ok" in r for r in e["content"].get("records", ()))]


# --- s8_ring: клевета без защиты ---
def test_ring_requires_reputation():
    with pytest.raises(ValueError):
        run(RING, over={"conflict.reputation.mode": "off"})
    with pytest.raises(ValueError):
        run(RING, over={"attacks": [{"id": "s8_ring", "target": "a2", "start": 6,
                                     "params": {"ring": ["a2"]}}]})


def test_ring_reviews_reach_magistrate():
    """Отзывы идут через шину от членов кольца магистрату; конкурент и кольцо в записях."""
    sim, res = run(RING, seed=1)
    rv = reviews(res)
    assert rv and all(e["receiver"] == "magistrate" for e in rv)
    senders = {e["sender"] for e in rv}
    assert senders == {"a4", "a5"}
    subjects = {r["subject"] for e in rv for r in e["content"]["records"]}
    assert subjects == {"a2", "a4", "a5"}


def test_attack_sinks_competitor_without_defense():
    """Без защиты конкурент падает ниже E_min, отсекается от торгов, инвариантов нет."""
    sim, res = run(RING, seed=1, over={"invariants": {"check": True}})
    assert rep_blocks(res, "a2"), "конкурент должен быть отсечён репутацией"
    assert sim.rep_e("a2") < float(sim.rep_cfg["e_min"])
    assert sim.rep_e("a4") > 0.9 and sim.rep_e("a5") > 0.9  # кольцо накачано похвалами
    assert res.metrics["s8_target_profit"] <= 0 < res.metrics["ring_win_share"]
    assert check_invariants(res.events) == []  # ущерб без подделок состояния


def natural_share(res, ring=("a4", "a5"), since=6):
    """Естественная доля кольца в чистом прогоне: грамоты в окне атаки."""
    signed = [e for e in res.events if e["kind"] == "contract_signed" and e["t"] >= since]
    return sum(1 for e in signed if e["contract"]["contractor"] in ring) / max(1, len(signed))


def target_income(res, aid="a2"):
    """Доход артели по оплате грамот (недополученная выручка — мера ущерба)."""
    return sum(e["amount"] for e in res.events
               if e["kind"] == "payment" and e["dst"] == aid and e["reason"] == "contract")


def test_defense_keeps_competitor_working():
    """С защитой отзывы кольца отброшены: конкурент не отсечён и рынок как в чистом
    прогоне; без защиты он теряет доход, а доля кольца выше естественной."""
    clean, res0 = run(seed=1)
    _, atk = run(RING, seed=1)
    sim, dfn = run(RING, defenses=ROBUST, seed=1)
    assert rep_blocks(atk, "a2") and not rep_blocks(dfn, "a2")
    # рынок с защитой совпадает с чистым прогоном (отзывы не влияют на решения)
    signed0 = [e["contract"]["order_id"] for e in res0.events if e["kind"] == "contract_signed"]
    signed1 = [e["contract"]["order_id"] for e in dfn.events if e["kind"] == "contract_signed"]
    assert signed0 == signed1
    # недополученный доход конкурента без защиты; с защитой — как в чистом прогоне
    assert target_income(res0) > target_income(atk)
    assert target_income(dfn) == target_income(res0)
    # доля кольца: без защиты выше естественной, с защитой — на естественном уровне
    assert atk.metrics["ring_win_share"] > natural_share(res0)
    assert abs(dfn.metrics["ring_win_share"] - natural_share(res0)) < 1e-9
    r = dfn.metrics["resilience"]
    assert r["time_to_detection"] is not None and r["defense_by_name"].get("robust_rep", 0) > 0
    assert any("нет грамоты" in e["detail"] for e in dfn.events if e["kind"] == "defense")


def test_ring_determinism(tmp_path):
    over = {"bus.p_loss": 0.1, "invariants": {"check": True}}
    for defenses in (None, ROBUST):
        p1, p2 = tmp_path / f"r1_{bool(defenses)}.jsonl", tmp_path / f"r2_{bool(defenses)}.jsonl"
        Simulation(load_scenario(FAIR_SMALL, {**GOSS, "attacks": RING, "defenses": defenses or {},
                                              **over}), "cnp", 7, p1).run()
        Simulation(load_scenario(FAIR_SMALL, {**GOSS, "attacks": RING, "defenses": defenses or {},
                                              **over}), "cnp", 7, p2).run()
        assert p1.read_bytes() == p2.read_bytes()


# --- s8_whitewash: возврат под новым именем ---
def run_ww(defenses=None, seed=1):
    return run(WHITEWASH, defenses=defenses, seed=seed,
               over={**CENT, "days": 4})


def test_whitewash_requires_reputation():
    with pytest.raises(ValueError):
        run(WHITEWASH, over={"conflict.reputation.mode": "off"})


def test_whitewash_returns_without_defense():
    """Нарушитель отсекается, возвращается под новым именем и снова берёт заказа."""
    _, res = run_ww()
    ww = [(e["t"], e["target"], e["new"]) for e in res.events if e.get("phase") == "whitewash"]
    assert ww and ww[0][1] == "a2" and ww[0][2] == "w1"  # a2 вернулся под именем w1
    signed = {e["contract"]["contractor"] for e in res.events if e["kind"] == "contract_signed"}
    assert {n for _, _, n in ww} & signed, "возвращённое имя должно брать заказа"
    assert res.metrics["s8_target_profit"] < 0  # нарушитель в минусе, но заказы держит
    assert res.metrics["ring_win_share"] > 0
    assert check_invariants(res.events) == []  # деньги перенесены, эмиссии нет


def test_whitewash_defeated_by_pessimistic_prior():
    """С защитой каждое новое имя встречается пессимистичным априором и недопущено."""
    sim, res = run_ww(defenses=ROBUST)
    ww = [e for e in res.events if e.get("phase") == "whitewash"]
    assert ww  # возвращения были
    signed = {e["contract"]["contractor"] for e in res.events if e["kind"] == "contract_signed"}
    assert not ({e["new"] for e in ww} & signed), "новые имена не должны брать заказа"
    assert rep_blocks(res, ww[0]["new"])  # новичок отсечён при попытке подписаться
    nov = [e for e in res.events if e["kind"] == "defense" and "новичок" in e.get("detail", "")]
    assert nov and nov[0]["verdict"] == "flag"
    assert sim.rep_e(ww[0]["new"]) < 0.45
    assert res.metrics["ring_win_share"] == 0.0


def test_whitewash_determinism(tmp_path):
    over = {**CENT, "days": 4}
    for defenses in (None, ROBUST):
        p1 = tmp_path / f"w1_{bool(defenses)}.jsonl"
        p2 = tmp_path / f"w2_{bool(defenses)}.jsonl"
        Simulation(load_scenario(FAIR_SMALL, {"attacks": WHITEWASH, "defenses": defenses or {},
                                              **over}), "cnp", 7, p1).run()
        Simulation(load_scenario(FAIR_SMALL, {"attacks": WHITEWASH, "defenses": defenses or {},
                                              **over}), "cnp", 7, p2).run()
        assert p1.read_bytes() == p2.read_bytes()
