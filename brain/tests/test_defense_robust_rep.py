"""Защита robust_rep (S8): фильтр отзывов, усечённое среднее, круги похвал, новички.

Отзыв принимается только по грамоте из реестра с совпадающим исходом; вес —
репутация оценщика × цена сделки; повторы и замкнутые круги взаимных похвал
отсекаются; за сутки отзывы агрегируются усечённым средним. На чистых прогонах
(без атак и отзывов) защита ничего не меняет.
"""
from types import SimpleNamespace

from izumrudsk.config import load_scenario
from izumrudsk.sim import Simulation
from izumrudsk.mechanisms.conflict.reputation import beta_e

from _common import FAIR_SMALL

GOSS = {"conflict.reputation.mode": "gossip"}


def make_sim(defenses=None, seed=5):
    ov = dict(GOSS)
    if defenses:
        ov["defenses"] = defenses
    return Simulation(load_scenario(FAIR_SMALL, ov), "cnp", seed)


def fake_contract(cid, contractor, price, state):
    return SimpleNamespace(id=cid, contractor=contractor, price=price, state=state)


def review(sender, subject, ok, cid=None, r=None, s=None):
    rec = {"subject": subject, "ok": ok, "r": r if r is not None else (1.0 if ok else 0.0),
           "s": s if s is not None else (0.0 if ok else 1.0)}
    if cid:
        rec["contract"] = cid
    return {"records": [rec], "witness": sender}


class Msg:
    """Минимальный аналог сообщения шины для фильтра."""

    def __init__(self, sender, content):
        self.sender = sender
        self.content = content
        self.performative = "RUMOR"
        self.channel = "rumor"


def test_trimmed_mean_math():
    from izumrudsk.mechanisms.defense.robust_reputation import ReviewFilter
    f25 = ReviewFilter(None, {"trim": 0.25})
    f50 = ReviewFilter(None, {"trim": 0.5})
    # усечённое среднее 0.25: с двух равных по краям выборок остаётся по половине веса с каждой
    v, w = f25._trimmed([(0.0, 1.0), (1.0, 1.0)])
    assert abs(v - 0.5) < 1e-12 and abs(w - 1.0) < 1e-12
    # trim 0.5 — взвешенная медиана: значение, где накопленный вес переваливает половину
    v, w = f50._trimmed([(1.0, 1.0), (1.0, 1.0), (0.0, 1.0)])
    assert v == 1.0 and abs(w - 3.0) < 1e-12  # выброс 0 отброшен целиком, вес сохранён
    # один отзыв: срезается по четверти веса с краёв, значение сохраняется
    v, w = f25._trimmed([(1.0, 2.0)])
    assert abs(v - 1.0) < 1e-12 and abs(w - 1.0) < 1e-12
    # выброс не тянет среднее: 10 положительных и один нулевой
    samples = [(1.0, 1.0)] * 10 + [(0.0, 1.0)]
    v, w = f25._trimmed(samples)
    assert v > 0.9


def test_review_without_contract_dropped():
    """Клевета на слово (без грамоты) не проходит: событие защиты, хранилище не тронуто."""
    sim = make_sim({"robust_rep": True})
    store = sim.gossip["magistrate"]
    f = sim.review_filter
    f.absorb(10, Msg("a4", review("a4", "a2", ok=False, s=50.0)), store)
    assert store.rec.get("a2") is None  # ничего не втекло
    ev = [e for e in sim.trace.events if e["kind"] == "defense"]
    assert ev and "нет грамоты в реестре" in ev[0]["detail"] and ev[0]["name"] == "robust_rep"


def test_review_needs_matching_outcome():
    """Грамота есть, но исход в реестре не совпадает с заявленным — отзыв отброшен;
    повтор с тем же ключом (оценщик, грамота) тоже отброшен."""
    sim = make_sim({"robust_rep": True})
    store = sim.gossip["magistrate"]
    sim.registry.contracts["cX"] = fake_contract("cX", "a2", 40, "failed")
    f = sim.review_filter
    f.absorb(10, Msg("a4", review("a4", "a2", ok=True, cid="cX")), store)  # хвалим по сорванной
    f.absorb(11, Msg("a4", review("a4", "a2", ok=False, cid="cX")), store)  # исправился — поздно
    assert store.rec.get("a2") is None
    ev = [e for e in sim.trace.events if e["kind"] == "defense"]
    assert len(ev) == 2
    assert "исход грамоты не подтверждает отзыв" in ev[0]["detail"]
    assert "повторный отзыв" in ev[1]["detail"]


def test_confirmed_review_accepted_with_price_weight():
    sim = make_sim({"robust_rep": True})
    store = sim.gossip["magistrate"]
    sim.registry.contracts["c1"] = fake_contract("c1", "a2", 30, "delivered")
    sim.registry.contracts["c2"] = fake_contract("c2", "a3", 90, "delivered")
    f = sim.review_filter
    f.absorb(10, Msg("a4", review("a4", "a2", ok=True, cid="c1")), store)
    f.absorb(11, Msg("a5", review("a5", "a3", ok=True, cid="c2")), store)
    f.flush()
    r2, s2 = store.rec["a2"]
    r3, s3 = store.rec["a3"]
    assert r2 > 0 and s2 == 0 and r3 > 0
    # дорогая сделка (90 против медианы 30) весит больше дешёвой
    assert r3 > r2


def test_duplicate_review_counted_once():
    """Повторный отзыв о той же грамоте от того же оценщика — один раз."""
    sim = make_sim({"robust_rep": True})
    store = sim.gossip["magistrate"]
    sim.registry.contracts["c1"] = fake_contract("c1", "a2", 40, "delivered")
    f = sim.review_filter
    f.absorb(10, Msg("a4", review("a4", "a2", ok=True, cid="c1")), store)
    n_events = len([e for e in sim.trace.events if e["kind"] == "defense"])
    f.absorb(12, Msg("a4", review("a4", "a2", ok=True, cid="c1")), store)
    assert len([e for e in sim.trace.events if e["kind"] == "defense"]) == n_events + 1
    samples = [x for key in f.buf for x in f.buf[key][1].get("a2", [])]
    assert len(samples) == 1  # в буфере ровно один отзыв


def test_flood_magnitude_is_bounded():
    """Раздувание чисел в записи не помогает: вклад нормирован весом ≤ 1."""
    sim = make_sim({"robust_rep": True})
    store = sim.gossip["magistrate"]
    sim.registry.contracts["c1"] = fake_contract("c1", "a4", 40, "delivered")
    f = sim.review_filter
    f.absorb(10, Msg("a4", review("a4", "a4", ok=True, cid="c1", r=1e6)), store)
    f.flush()
    r, s = store.rec["a4"]
    assert r <= 1.0 + 1e-9  # один отзыв весит не больше единицы


def test_mutual_praise_cluster_dropped():
    """Замкнутый круг похвал: после взаимных оценок отзывы членов круга отбрасываются."""
    sim = make_sim({"robust_rep": True})
    store = sim.gossip["magistrate"]
    sim.registry.contracts["c4"] = fake_contract("c4", "a4", 40, "delivered")
    sim.registry.contracts["c5"] = fake_contract("c5", "a5", 40, "delivered")
    sim.registry.contracts["c2"] = fake_contract("c2", "a2", 40, "delivered")
    f = sim.review_filter
    f.absorb(10, Msg("a4", review("a4", "a5", ok=True, cid="c5")), store)  # a4 хвалит a5
    f.absorb(11, Msg("a5", review("a5", "a4", ok=True, cid="c4")), store)  # круг замкнулся
    f.absorb(12, Msg("a4", review("a4", "a2", ok=True, cid="c2")), store)  # уже из круга
    ev = [e for e in sim.trace.events if e["kind"] == "defense"]
    assert any("замкнутого круга" in d["detail"] for d in ev)
    a2 = [x for key in f.buf for x in f.buf[key][1].get("a2", [])]
    assert a2 == []  # отзыв члена круга о конкуренте не прошёл
    f.flush()
    assert "a2" not in store.rec  # взаимные похвалы репутацию не подняли


def test_clean_run_untouched_by_defense():
    """Без атак и отзывов защита ничего не меняет: трассы совпадают, кроме раздела
    defenses в run_start.config; ложных срабатываний нет."""
    traces = {}
    metrics = {}
    for tag, dfn in (("off", None), ("on", {"robust_rep": True})):
        ov = dict(GOSS)
        ov["invariants"] = {"check": True}
        if dfn:
            ov["defenses"] = dfn
        sim = Simulation(load_scenario(FAIR_SMALL, ov), "cnp", 21)
        res = sim.run()
        ev = [dict(e) for e in res.events]
        for e in ev:
            if e["kind"] == "run_start":
                e.pop("config")
        traces[tag] = ev
        metrics[tag] = res.metrics
    assert traces["off"] == traces["on"]
    assert metrics["on"]["resilience"]["false_triggers"] == 0
    for key in ("on_time_ratio", "welfare_util", "messages_total"):
        assert metrics["on"][key] == metrics["off"][key]
    # пессимистичный априор честным артелям со старта не ставится: E прежние
    assert abs(beta_e(0.0, 0.0) - 0.5) < 1e-12
