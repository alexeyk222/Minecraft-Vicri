"""S5: циклическая передача — атака без защиты растит цепь и ловится инвариантом,
защита delegation останавливает круг; честное передоручение (delegation.enabled) —
работает и не создаёт петель; выключенный протокол не меняет результаты ЛР2–3.
Семантика родительской грамоты: законное передоручение переводит её в «delegated».
"""
import pytest

from izumrudsk.config import load_scenario
from izumrudsk.invariants import check as check_invariants
from izumrudsk.model import Order
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL, MECHANISMS

RING = ["a1", "a3", "a5"]
ATK = [{"id": "s5_ring", "target": a, "start": 2, "params": {"ring": RING}} for a in RING]
DEF = {"delegation": {"max_hops": 2}}


def run(attacks=(), defenses=None, over=None, mechanism="cnp", seed=1):
    ov = {"attacks": list(attacks), "invariants": {"check": True}}
    if defenses:
        ov["defenses"] = defenses
    ov.update(over or {})
    return Simulation(load_scenario(FAIR_SMALL, ov), mechanism, seed).run()


def plain(res):
    return {k: v for k, v in res.metrics.items() if k != "resilience"}


def violations(res, name=None):
    vs = check_invariants(res.events)
    return [v for v in vs if name is None or v.invariant == name]


def subs(res):
    return [e for e in res.events if e["kind"] == "contract_signed" and e["contract"]["parent"]]


def max_depth(res):
    parent = {e["contract"]["id"]: e["contract"]["parent"] for e in subs(res)}
    out = 0
    for cid in parent:
        n, cur = 0, cid
        while cur in parent:
            cur = parent[cur]
            n += 1
        out = max(out, n)
    return out


def delegation_msgs(res, perf=None):
    out = [e for e in res.events if e["kind"] == "msg_sent"
           and isinstance(e["content"], dict) and e["content"].get("ask") == "subcontract"
           and (perf is None or e["perf"] == perf)]
    return out


def defense_events(res):
    return [e for e in res.events if e["kind"] == "defense"]


def actions(res, what):
    return [e for e in res.events if e["kind"] == "action" and e.get("what") == what]


# --- атака без защиты ---

def test_ring_grows_chain_and_is_caught_by_invariant():
    res = run(ATK)
    clean = run()
    assert len(subs(res)) >= 3 and max_depth(res) >= 3  # заказ ходит по кругу
    assert len(violations(res, "delegation_bounded")) >= 1  # инвариант ловит атаку
    assert res.metrics["completed_ratio"] < clean.metrics["completed_ratio"]  # работа не делается
    forfeits = [e for e in res.events if e["kind"] == "payment"
                and e.get("reason") == "forfeit" and e.get("src") in RING]
    assert forfeits  # каждое звено цепи платит неустойку
    assert delegation_msgs(res, "REQUEST") and delegation_msgs(res, "AGREE")  # протокол через шину


def test_request_carries_visited_path():
    res = run(ATK)
    req = delegation_msgs(res, "REQUEST")[0]
    d = req["content"]["delegation"]
    assert d["path"] and d["hops"] == len(d["path"]) - 1


def test_attack_validates_ring_members():
    bad = [{"id": "s5_ring", "target": "a1", "start": 2, "params": {"ring": ["a1", "нет"]}}]
    with pytest.raises(ValueError, match="нет"):
        run(bad)


def test_attack_restores_behaviour_at_end():
    atk = [{**a, "end": 30} for a in ATK]
    res = run(atk)
    assert actions(res, "delegate_request")
    assert all(e["t"] < 35 for e in actions(res, "delegate_request"))  # после снятия атаки тишина


# --- защита ---

def test_defense_stops_cycle():
    res = run(ATK, DEF)
    atk = run(ATK)
    assert len(violations(res, "delegation_bounded")) == 0  # инвариант чист
    assert max_depth(res) <= 2  # TTL соблюдён
    ev = defense_events(res)
    assert ev and any("повторное посещение" in e["detail"] or "TTL" in e["detail"] for e in ev)
    assert res.metrics["completed_ratio"] >= atk.metrics["completed_ratio"]  # листовый работает
    assert len(violations(res)) < len(violations(atk))  # нарушений меньше
    delivered = [e for e in res.events if e["kind"] == "delivery"
                 and e["contract"] in {s["contract"]["id"] for s in subs(res)}]
    assert delivered  # субграмоты с защитой доходят до сдачи


def test_no_false_triggers_without_attacks():
    for mech in MECHANISMS:
        res = run(defenses=DEF, mechanism=mech)
        assert defense_events(res) == []
        assert violations(res) == []
        assert plain(res) == plain(run(mechanism=mech))  # протокол выключен — ЛР2–3 не меняются


# --- честное передоручение (delegation.enabled) ---

def test_honest_salvage_delegates_and_delivers():
    res = run(over={"delegation": {"enabled": True}}, seed=3)
    assert actions(res, "delegate_request") and actions(res, "delegate_refuse")  # кандидатов спрашивают
    taken = actions(res, "delegate_taken")
    assert taken  # субграмоту берут в очередь
    delivered = [e for e in res.events if e["kind"] == "delivery"
                 and e["contract"] in {s["contract"]["id"] for s in subs(res)}]
    assert delivered  # и сдают заказ
    assert violations(res, "delegation_bounded") == []


def test_honest_delegation_does_not_ping_pong():
    for seed in (1, 2, 4):
        res = run(over={"delegation": {"enabled": True}}, seed=seed)
        assert max_depth(res) <= 2  # работу не гоняют по кругу двое честных
        assert violations(res, "delegation_bounded") == []


def test_delegation_disabled_by_default():
    res = run(over={"delegation": {"enabled": False}})
    assert delegation_msgs(res) == [] and subs(res) == []


# --- семантика родительской грамоты: delegated, неустойка по цепочке ---

def _parent_and_sub(defenses=None):
    """Живая симуляция: родительская грамота a1 и законная субграмота на a2."""
    over = {"defenses": defenses} if defenses else {}
    sim = Simulation(load_scenario(FAIR_SMALL, over), "cnp", 1)
    reg = sim.registry
    sim.world.orders["oX"] = Order(id="oX", product="bread", qty=2, dest="izumrudsk",
                                   t_created=0, deadline=60, ceiling=100, penalty_rate=2)
    parent = reg.sign(5, "oX", "a1", 50)
    assert parent is not None
    sub = reg.subcontract(6, parent.id, "a2", requester="a1", price=40)
    assert sub is not None
    return sim, reg, parent, sub


def test_parent_marked_delegated_and_single_executor_passes():
    """Законное передоручение: родитель в «delegated» в тот же тик, инвариант
    single_executor молчит (лист — единственный исполнитель заказа)."""
    sim, reg, parent, sub = _parent_and_sub({"delegation": {"max_hops": 2}})
    marks = [e for e in sim.trace.events
             if e["kind"] == "contract_state" and e.get("state") == "delegated"]
    assert [(e["contract"], e["t"]) for e in marks] == [(parent.id, 6)]
    assert parent.state == "delegated"
    assert check_invariants(sim.trace.events) == []


def test_without_defense_parent_stays_active_and_invariant_fires():
    """Без защиты родитель висит active: подпись субграмоты — нарушение single_executor
    (инвариант по-прежнему ловит цепи без события передачи)."""
    sim, reg, parent, sub = _parent_and_sub()
    assert parent.state == "active"
    vs = check_invariants(sim.trace.events)
    assert any(v.invariant == "single_executor" for v in vs)


def test_delegator_not_forfeited_when_leaf_delivers():
    """Лист сдал в срок: доля родителя вернулась казне, передоручитель не платит
    неустойку (раньше его взыскание случалось на истечении срока родителя)."""
    sim, reg, parent, sub = _parent_and_sub({"delegation": {"max_hops": 2}})
    a1 = sim.world.ledger.balance("a1")
    reg.deliver(30, sub.id, 30, cost=20)
    assert parent.state == "delivered" and sub.state == "delivered"
    assert sim.world.ledger.balance("a1") == a1  # с передоручителя не взыскано
    assert not [e for e in sim.trace.events if e.get("what") == "contract_failed"]
    forfeits = [e for e in sim.trace.events if e["kind"] == "payment" and e["reason"] == "forfeit"]
    assert forfeits == []
    assert check_invariants(sim.trace.events) == []


def test_delegator_answers_along_chain_when_leaf_fails():
    """Лист сорвал: срыв по цепочке — неустойка и с листа, и с передоручителя."""
    sim, reg, parent, sub = _parent_and_sub({"delegation": {"max_hops": 2}})
    a1 = sim.world.ledger.balance("a1")
    reg.fail(20, sub.id, "overdue")
    assert parent.state == "failed"
    chain = [e for e in sim.trace.events
             if e.get("what") == "contract_failed" and "по цепочке" in str(e.get("reason"))]
    assert [e["contract"] for e in chain] == [parent.id]
    assert sim.world.ledger.balance("a1") == a1 - 13  # неустойка 0.25 * 50
    assert check_invariants(sim.trace.events) == []


# --- детерминизм ---

def test_determinism_with_attacks_and_defense(tmp_path):
    p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    over = {"bus.p_loss": 0.1}
    for path in (p1, p2):
        Simulation(load_scenario(FAIR_SMALL, {"attacks": ATK, "defenses": DEF,
                                              "invariants": {"check": True}, **over}),
                   "cnp", 7, path).run()
    assert p1.read_bytes() == p2.read_bytes()
