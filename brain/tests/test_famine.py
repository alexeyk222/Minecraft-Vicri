"""Сценарий famine (ЛР3): «до» против «после», инварианты, детерминизм, отсечение, ЛР2 не задет."""
import pytest

from izumrudsk.config import load_scenario
from izumrudsk.sim import Simulation
from izumrudsk.trace import read_jsonl

PROFILES = ["before", "negotiation", "priority", "arbitration", "norms", "reputation", "all"]


def _check(sim, money0):
    w = sim.world
    assert w.ledger.total() == money0, "деньги не сохраняются"
    assert all(v >= 0 for v in w.ledger.wallets.values())
    for stock in w.stocks.values():
        assert all(q >= 0 for q in stock.values()), "отрицательный склад"
    holder = None
    for e in sim.trace.events:
        if e.get("what") == "ferry_grant":
            assert holder is None
            holder = e["cart"]
        elif e.get("what") == "ferry_cross":
            holder = None


@pytest.mark.parametrize("profile", PROFILES)
def test_famine_profiles_invariants_and_smoke(profile):
    """Все профили «после»: инварианты на каждом тике, метрики ЛР3 на месте."""
    sc = load_scenario("scenarios/famine.json", {"conflict.profile": profile})
    sim = Simulation(sc, "cnp", 11)
    money0 = sim.world.ledger.total()
    while sim.t < sim.scenario.t_end:
        sim.step()
        _check(sim, money0)
    res = sim.run()
    m = res.metrics
    assert m["orders"] > 20
    assert m["delivered"] > 0
    assert 0 <= m["garrison_coverage"] <= 1
    assert 0 <= m["garrison_coverage_ontime"] <= 1
    assert "ferry_wait_mean" in m and "raw_price_spread" in m
    assert res.events[-1]["kind"] == "run_end"


def test_ferry_edge_exists_and_bounds_traffic():
    sc = load_scenario("scenarios/famine.json")
    sim = Simulation(sc, "cnp", 1)
    assert sim.ferry is not None
    res = sim.run()
    crossings = [e for e in res.events if e.get("what") == "ferry_cross"]
    assert crossings  # телеги реально ходят через паром


def test_famine_determinism_before_and_all(tmp_path):
    for profile in ("before", "all"):
        p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
        Simulation(load_scenario("scenarios/famine.json", {"conflict.profile": profile}),
                   "cnp", 7, p1).run()
        Simulation(load_scenario("scenarios/famine.json", {"conflict.profile": profile}),
                   "cnp", 7, p2).run()
        assert p1.read_bytes() == p2.read_bytes()
        assert read_jsonl(p1)[-1]["kind"] == "run_end"


def test_merchants_buy_cheap_and_resell_with_markup():
    res = Simulation(load_scenario("scenarios/famine.json"), "cnp", 1).run()
    resells = [e for e in res.events if e.get("what") == "resell"]
    assert resells
    assert all(e["price"] == 2 for e in resells)  # наценка 0.5 к базовой цене 1
    assert "merchant_profit" in res.metrics
    # скупка ограничена дневным бюджетом
    for e in resells:
        pass
    buys = {}
    for e in res.events:
        if e.get("what") == "sell" and e["buyer"] in ("m1", "m2"):
            day = e["t"] // 24
            key = (e["buyer"], day)
            buys[key] = buys.get(key, 0) + e["qty"]
    assert all(q <= 12 + 2 for q in buys.values())  # бюджет дня (±гранты из окна)


def test_opportunists_drop_contracts_and_are_cut_off_by_norms():
    sc = load_scenario("scenarios/famine.json", {
        "conflict.profile": "norms",
        "conflict.opportunists": 0.5,
    })
    sim = Simulation(sc, "cnp", 1)
    res = sim.run()
    drops = [e for e in res.events if e.get("what") == "opportunist_drop"]
    assert drops  # оппортунисты бросают грамоты
    assert res.metrics["opportunist_drops"] == len(drops)
    assert res.metrics["cutoff_tick"] < sim.scenario.t_end  # нормы отсекают нарушителей


def test_poa_oracle_reference_on_famine():
    """PoA = W(oracle)/W(наблюдаемое): полный-info планировщик не хуже по полному благосостоянию."""
    base = Simulation(load_scenario("scenarios/famine.json"), "cnp", 2).run().metrics
    opt = Simulation(load_scenario("scenarios/famine.json"), "oracle", 2).run().metrics
    assert opt["completed_ratio"] >= base["completed_ratio"] - 0.01
    assert opt["garrison_coverage"] >= base["garrison_coverage"] - 0.01
    poa = opt["welfare_full"] / base["welfare_full"]
    assert poa > 1.0  # планировщик с полной информацией строго лучше рыночного «до»


def test_lr2_scenario_untouched_by_conflict_defaults():
    """fair_small: ни купцов, ни судьи, ни парома — числа ЛР2 не меняются."""
    sc = load_scenario("scenarios/fair_small.json")
    sim = Simulation(sc, "cnp", 1)
    assert sim.ferry is None and sim.judge is None and sim.guard is None
    assert sim.merchants == [] and sim.opportunists == []
    assert sim.rep_mode == "off"
    res = sim.run()
    assert "garrison_coverage" not in res.metrics
    assert "merchant_profit" not in res.metrics
    assert not [e for e in res.events if e["kind"] == "violation"]
    assert not [e for e in res.events if e.get("what") == "opportunist_drop"]


def test_unknown_profile_rejected():
    with pytest.raises(ValueError):
        load_scenario("scenarios/famine.json", {"conflict.profile": "nope"})
