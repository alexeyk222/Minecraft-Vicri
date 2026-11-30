"""Нормы (ЛР3): деонтическая форма, жизненный цикл, стража, санкции судьи."""
from izumrudsk.config import load_scenario
from izumrudsk.mechanisms.conflict.norms import NormBase, base_norms
from izumrudsk.sim import Simulation

CFG = {"raw_per_day": 32, "slot_extra": 1, "fine": 20, "ban_ticks": 48,
       "yield_price": 6, "patrol_idle": 2}


def test_norm_shape_and_lifecycle():
    norms = base_norms(CFG)
    assert {n.modality for n in norms.values()} == {"O", "F", "P"}
    assert norms["n1"].deadline == "contract.deadline"
    base = NormBase(CFG)
    key = base.activate(5, "n1", "a1", {"order": "o1"})
    assert base.instances[-1]["state"] == "active"
    assert base.resolve(key, False, 9) is None            # исполнено — санкции нет
    assert base.instances[-1]["state"] == "fulfilled"
    key2 = base.activate(10, "n2", "m1", {"bought": 40})
    rec = base.resolve(key2, True, 11)
    assert rec and rec["subject"] == "m1"
    base.sanctioned(key2, {"fine": 20, "ban_until": 59})
    assert base.instances[-1]["state"] == "sanctioned"


def test_judge_receive_violation_fines_and_bans():
    sc = load_scenario("scenarios/famine.json", {"conflict.norms.enabled": True})
    sim = Simulation(sc, "cnp", 3)
    judge = sim.judge
    before = sim.world.ledger.balance("a1")
    judge.receive_violation(sim.t, "n1", "a1", "artel", {"order": "oX", "late": 5}, "registry")
    assert sim.world.ledger.balance("a1") == before - CFG["fine"]
    assert judge.is_banned("a1", sim.t + 1)
    assert not judge.is_banned("a1", sim.t + CFG["ban_ticks"] + 1)
    kinds = [e["kind"] for e in sim.trace.events[-2:]]
    assert "violation" in kinds
    # норма-разрешение P не наказывается
    judge.receive_violation(sim.t, "n4", "a1", "artel", {}, "guard")
    # купцу бан не назначается (его нет на торгах)
    assert not judge.is_banned("m1", sim.t + 1)


def test_sim_norms_violations_sanctions_and_conservation():
    sc = load_scenario("scenarios/famine.json", {
        "conflict.norms.enabled": True,
        "disruptions.cart_p_break": 0.3,  # поломки на пароме → норма n3 работает
    })
    sim = Simulation(sc, "cnp", 3)
    money0 = sim.world.ledger.total()
    res = sim.run()
    m = res.metrics
    assert m.get("violations", 0) >= 1
    assert m.get("fines", 0) > 0
    assert sim.world.ledger.total() == money0
    assert all(q >= 0 for w in sim.world.stocks.values() for q in w.values())
    # у наказанной артели появляется запрет торгов
    assert sum(1 for e in res.events if e.get("what") == "sanction") >= 1
    # стража реально обходит маршрут
    assert any(e.get("what") == "patrol" for e in res.events)


def test_norms_off_no_violations():
    sc = load_scenario("scenarios/famine.json", {"disruptions.cart_p_break": 0.3})
    res = Simulation(sc, "cnp", 3).run()
    assert not [e for e in res.events if e["kind"] == "violation"]
    assert res.metrics.get("fines", 0) == 0
