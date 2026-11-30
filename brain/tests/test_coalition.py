"""Коалиции (ЛР3, по желанию): Шепли (точно и Монте-Карло), аксиомы, расписание v(S),
ядро, протокол формирования через шину, делёж в симуляции.

Пример из лекции 5 (сл. 18–20): три игрока A/B/C → 15 / 21.5 / 23.5. Характеристическая
функция подобрана: v(AB)=36, v(AC)=40, v(BC)=53, v(ABC)=60, синглтоны 0.
"""
import itertools
import random

from izumrudsk.config import load_scenario
from izumrudsk.sim import Simulation
from izumrudsk.mechanisms.allocation.hungarian import hungarian
from izumrudsk.mechanisms.conflict.coalition import (
    best_plan,
    build_game,
    core_check,
    int_split,
    shapley_exact,
    shapley_mc,
    split_profits,
    summarize_trace,
)

LECTURE = {
    frozenset({"A", "B"}): 36.0,
    frozenset({"A", "C"}): 40.0,
    frozenset({"B", "C"}): 53.0,
    frozenset({"A", "B", "C"}): 60.0,
}


def test_shapley_lecture_example():
    """Ответ из лекции: A/B/C = 15 / 21.5 / 23.5."""
    phi = shapley_exact(LECTURE, ["A", "B", "C"])
    assert abs(phi["A"] - 15.0) < 1e-9
    assert abs(phi["B"] - 21.5) < 1e-9
    assert abs(phi["C"] - 23.5) < 1e-9
    assert abs(sum(phi.values()) - 60.0) < 1e-9  # эффективность


def test_shapley_axioms():
    """Эффективность, симметричность, нулевой игрок, аддитивность на явных играх."""
    rng = random.Random(3)
    players = ["p1", "p2", "p3", "p4"]
    # аддитивность: v3 = v1 + v2 (поточечно) → φ3 = φ1 + φ2
    v1 = {frozenset({"p1", "p2"}): 10.0, frozenset({"p1", "p2", "p3"}): 30.0,
          frozenset({"p2", "p3"}): 5.0, frozenset({"p1", "p3"}): 20.0,
          frozenset({"p1"}): 4.0, frozenset({"p2"}): 6.0, frozenset({"p3"}): 8.0}
    v2 = {frozenset({"p1", "p2"}): 2.0, frozenset({"p1", "p3"}): 4.0,
          frozenset({"p2", "p3"}): 6.0, frozenset({"p1", "p2", "p3"}): 15.0,
          frozenset({"p1"}): 1.0, frozenset({"p2"}): 2.0, frozenset({"p3"}): 3.0}
    v3 = {}
    for k in set(v1) | set(v2):
        v3[k] = v1.get(k, 0.0) + v2.get(k, 0.0)
    f1, f2, f3 = (shapley_exact(v, ["p1", "p2", "p3"]) for v in (v1, v2, v3))
    for p in f1:
        assert abs(f3[p] - f1[p] - f2[p]) < 1e-9
    # симметричность: перестановка имён переставляет доли
    vs = {frozenset({"x", "y"}): 30.0, frozenset({"y", "z"}): 10.0,
          frozenset({"x", "z"}): 20.0, frozenset({"x", "y", "z"}): 50.0}
    phi = shapley_exact(vs, ["x", "y", "z"])
    assert abs(phi["x"] - phi["y"]) > 1e-9  # x и y не симметричны в этой игре
    perm = {frozenset({"x" if p == "y" else "y" if p == "x" else p for p in k}): val
            for k, val in vs.items()}
    phi2 = shapley_exact(perm, ["x", "y", "z"])
    assert abs(phi["x"] - phi2["y"]) < 1e-9 and abs(phi["y"] - phi2["x"]) < 1e-9
    assert abs(phi["z"] - phi2["z"]) < 1e-9
    # нулевой игрок: v(S∪n) = v(S) для всех S → φ_n = 0
    # нулевой игрок: v(S∪N) = v(S) для всех S → φ_N = 0
    vn = {**LECTURE, **{frozenset(set(k) | {"N"}): v for k, v in LECTURE.items()}}
    phi_n = shapley_exact(vn, ["A", "B", "C", "N"])
    assert abs(phi_n["N"]) < 1e-9
    # эффективность на случайных супераддитивных играх
    for _ in range(20):
        v = {}
        names = rng.sample(players, 3)
        for k in range(1, 4):
            for comb in itertools.combinations(names, k):
                v[frozenset(comb)] = 5.0 * k + rng.randint(0, 3)
        phi = shapley_exact(v, names)
        assert abs(sum(phi.values()) - max(v.values())) < 1e-9


def test_shapley_mc_converges_and_efficient():
    exact = shapley_exact(LECTURE, ["A", "B", "C"])
    mc = shapley_mc(LECTURE, ["A", "B", "C"], 20000, random.Random(7))
    for p in exact:
        assert abs(mc[p] - exact[p]) < 0.25, (p, mc[p], exact[p])
    assert abs(sum(mc.values()) - 60.0) < 1e-9  # эффективность при любой выборке
    mc_small = shapley_mc(LECTURE, ["A", "B", "C"], 100, random.Random(7))
    assert sum(abs(mc_small[p] - exact[p]) for p in exact) >= \
        sum(abs(mc[p] - exact[p]) for p in exact)  # больше выборок — ближе к точному


def test_best_plan_split_matches_hungarian():
    """Раскладка «каждому по одному подзаказу» не дороже венгерского разделения."""
    subs = [{"id": "t", "pre": None, "deadline": 100, "price": 180},
            {"id": "p", "pre": "t", "deadline": 130, "price": 170}]
    est = {
        "a1": {"start": 10, "t": {"cost": 50, "dur": 30}, "p": {"cost": 80, "dur": 40}},
        "a2": {"start": 10, "t": {"cost": 70, "dur": 20}, "p": {"cost": 60, "dur": 50}},
        "a3": {"start": 20, "t": {"cost": 60, "dur": 25}, "p": {"cost": 70, "dur": 35}},
    }
    plan = best_plan(est, subs, coord_delay=2)
    value, assign, done = plan
    # венгерский на матрице «подзаказ × член» даёт нижнюю границу: перебор с
    # разрешением совмещения работ у одного двора не дороже чистого разделения
    matrix = [[est[a]["t"]["cost"] for a in est], [est[a]["p"]["cost"] for a in est]]
    _pairs, h_cost = hungarian(matrix)
    assert 350 - value <= h_cost
    assert set(assign.values()) <= set(est)
    assert done["t"] <= 100 and done["p"] <= 130
    # предшествование: доски сдаются не раньше инструмента + пауза координации
    assert done["p"] >= done["t"] + 2
    # частичная сдача: когда весь мост не успеть, инструмент всё ещё можно сдать
    tight = [{"id": "t", "pre": None, "deadline": 40, "price": 180},
             {"id": "p", "pre": "t", "deadline": 60, "price": 170}]
    plan2 = best_plan(est, tight, 2)
    assert plan2 is not None and plan2[0] == 240  # полный мост: a1 инструмент + a2 доски
    # совсем неисполнимо → None
    tight2 = [{"id": "t", "pre": None, "deadline": 15, "price": 180},
              {"id": "p", "pre": "t", "deadline": 30, "price": 170}]
    assert best_plan(est, tight2, 2) is None
    # запрет совмещения меняет раскладку на чистое разделение
    plan3 = best_plan(est, subs, 2, allow_same=False)
    assert len(set(plan3[1].values())) == 2


def test_game_and_core():
    # сроки тесны: мост целиком — только вместе, но инструмент каждый сдаёт и один
    subs = [{"id": "t", "pre": None, "deadline": 40, "price": 180},
            {"id": "p", "pre": "t", "deadline": 65, "price": 170}]
    est = {
        "a1": {"start": 10, "t": {"cost": 50, "dur": 30}, "p": {"cost": 80, "dur": 40}},
        "a2": {"start": 10, "t": {"cost": 70, "dur": 20}, "p": {"cost": 60, "dur": 50}},
    }
    game = build_game(est, subs, 2)
    assert game[frozenset({"a1", "a2"})] >= max(game.values()) - 1e-9  # монотонность
    assert game[frozenset({"a1"})] == 130.0 and game[frozenset({"a2"})] == 110.0  # частичная сдача
    assert game[frozenset({"a1", "a2"})] == 240.0  # a1: инструмент (50), a2: доски (60)
    # ядро: симметричная игра — равный делёж устойчив
    sym = {frozenset({"x"}): 0.0, frozenset({"y"}): 0.0,
           frozenset({"x", "y"}): 100.0}
    ok, margin, blocking = core_check(sym, ["x", "y"], {"x": 50.0, "y": 50.0})
    assert ok and blocking == []
    # пример из лекции: ядро пусто, у Шепли есть блокирующая подкоалиция
    phi = shapley_exact(LECTURE, ["A", "B", "C"])
    ok, margin, blocking = core_check(LECTURE, ["A", "B", "C"], phi)
    assert not ok and blocking  # AB требует 36, у A+B только 15+21.5


def test_split_profits_and_int_split():
    costs = {"a1": 120, "a2": 80}
    phi = {"a1": 30.4, "a2": 9.6}
    eq = split_profits("equal", 40.0, costs, phi)
    pr = split_profits("proportional", 40.0, costs, phi)
    sh = split_profits("shapley", 40.0, costs, phi)
    assert abs(eq["a1"] - 20.0) < 1e-9 and abs(eq["a2"] - 20.0) < 1e-9
    assert abs(pr["a1"] - 24.0) < 1e-9 and abs(pr["a2"] - 16.0) < 1e-9
    assert abs(sh["a1"] - 30.4) < 1e-9 and abs(sh["a2"] - 9.6) < 1e-9
    for prof in (eq, pr, sh):
        pay = int_split(prof, costs)
        assert sum(pay.values()) == sum(costs.values()) + round(sum(prof.values()))
        for a in pay:
            assert pay[a] >= costs[a]  # выплата покрывает себестоимость
    try:
        split_profits("unknown", 10.0, costs, phi)
        raise AssertionError("должна быть ошибка")
    except ValueError:
        pass


def _coal_over(rule):
    return {
        "conflict.coalition.enabled": True,
        "conflict.coalition.sharing": rule,
        "conflict.opportunists": 0.0,
    }


def test_sim_coalition_forms_and_builds_bridge():
    """В famine коалиция формируется через шину и мост сдаётся в порядке «инструмент раньше досок»."""
    sc = load_scenario("scenarios/famine.json", _coal_over("shapley"))
    res = Simulation(sc, "cnp", 17).run()
    formed = [e for e in res.events if e.get("what") == "coalition_formed"]
    done = [e for e in res.events if e.get("what") == "coalition_done"]
    assert formed, "коалиция не сформировалась"
    assert len(formed[0]["members"]) == 2
    assert done and done[0]["ok"], "мост не сдан"
    assert done[0]["precedence_ok"] == 1, "доски сданы раньше инструмента"
    # протокол шёл через шину: есть PROPOSE(coalition) и ACCEPT артели
    perfs = {(e["perf"], e["sender"]) for e in res.events
             if e["kind"] == "msg_sent" and e.get("conv") == "coal|bridge"}
    assert ("PROPOSE", "magistrate") in perfs
    assert any(p == "ACCEPT" for p, _ in perfs)
    # выплаты членам коалиции идут по грамотам, сумма — цена заказа
    bridge_pay = sum(e["paid"] for e in res.events
                     if e["kind"] == "delivery" and e["order"].startswith("b1"))
    assert bridge_pay > 0
    # заказы моста видны в трассе и закрыты сдачами
    assert any(e["kind"] == "order_published" and e["order"]["id"] == "b1-tools"
               for e in res.events)


def test_sim_sharing_rules_differ_in_shares():
    """Правила дележа дают разные доли при одной и той же прибыли коалиции."""
    profits = {}
    for rule in ("shapley", "equal", "proportional"):
        sc = load_scenario("scenarios/famine.json", _coal_over(rule))
        res = Simulation(sc, "cnp", 4).run()
        formed = [e for e in res.events if e.get("what") == "coalition_formed"]
        if formed:
            profits[rule] = formed[0]["profits"]
    assert len(profits) >= 2
    vals = {r: tuple(sorted(p.values())) for r, p in profits.items()}
    assert len(set(vals.values())) >= 2  # доли реально разные


def test_coalition_summary_from_trace():
    sc = load_scenario("scenarios/famine.json", _coal_over("shapley"))
    res = Simulation(sc, "cnp", 17).run()
    s = summarize_trace(res.events)
    assert s["rule"] == "shapley"
    assert s["formed"] == 1 and s["members"] == 2
    assert s["coal_msgs"] > 0
    assert s["bridge_ok"] == 1 and s["precedence_ok"] == 1


def test_coalition_off_by_default():
    """Без включённого флага поведение famine не меняется (регрессия ЛР2/ЛР3)."""
    sc = load_scenario("scenarios/famine.json")
    res = Simulation(sc, "cnp", 1).run()
    assert not [e for e in res.events if str(e.get("what", "")).startswith("coalition")]
    assert not [e for e in res.events
                if e["kind"] == "order_published" and e["order"]["id"].startswith("b1")]


def test_coalition_and_toll_invariants():
    """Коалиция и плата за паром вместе: деньги сохраняются, склады и кошельки неотрицательны."""
    over = {**_coal_over("shapley"),
            "conflict.toll.enabled": True, "conflict.toll.wait_price": 1.0,
            "conflict.toll.max_defers": 4, "conflict.toll.patience": 12,
            "conflict.toll.defer_spread": 12}
    sc = load_scenario("scenarios/famine.json", over)
    sim = Simulation(sc, "cnp", 5)
    money0 = sim.world.ledger.total()
    res = sim.run()
    assert sim.world.ledger.total() == money0, "деньги не сохраняются"
    assert all(v >= 0 for v in sim.world.ledger.wallets.values())
    for stock in sim.world.stocks.values():
        assert all(q >= 0 for q in stock.values()), "отрицательный склад"
