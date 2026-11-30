"""Защита delegation: TTL глубины, повторный узел, запрет субделегирования без права в грамоте.

Единичные проверки на синтетических цепях грамот (без симуляции); интеграция с атакой S5 —
в test_adversary_s5.py.
"""
from types import SimpleNamespace

from izumrudsk.mechanisms.defense import DEFENSES
from izumrudsk.mechanisms.defense.delegation import DelegationDefense, chain_of
from izumrudsk.model import Contract


def gramota(cid, contractor, parent=None, allow=True):
    return Contract(id=cid, order_id="o1", contractor=contractor, price=100, deadline=100,
                    penalty_rate=2, signed_by=("magistrate", contractor), seal="",
                    parent=parent, allow_subcontract=allow)


def defense(chain, max_hops=2):
    reg = SimpleNamespace(contracts={c.id: c for c in chain})
    return DelegationDefense({"max_hops": max_hops}, sim=SimpleNamespace(registry=reg))


def request(receiver, path, hops=None):
    d = {"path": path}
    if hops is not None:
        d["hops"] = hops
    return {"sender": path[-1] if path else "a1", "receiver": receiver, "perf": "REQUEST",
            "conv": "sub-c1", "content": {"ask": "subcontract", "parent": "c1",
                                          "delegation": d}, "channel": "courier"}


# --- chain_of ---

def test_chain_of_walks_parents_root_first():
    c3, c2, c1 = gramota("c3", "a3", "c2"), gramota("c2", "a2", "c1"), gramota("c1", "a1")
    assert [c.id for c in chain_of(SimpleNamespace(contracts={"c1": c1, "c2": c2, "c3": c3}), c3)] == \
        ["c1", "c2", "c3"]


def test_chain_of_breaks_cycle():
    a = gramota("c1", "a1", "c2")
    b = gramota("c2", "a2", "c1")  # зацикленная цепь — не зацикливается
    assert [c.id for c in chain_of(SimpleNamespace(contracts={"c1": a, "c2": b}), a)] == ["c2", "c1"]


# --- check_message ---

def test_message_ttl_blocks_when_next_hop_exceeds():
    d = defense([])
    assert d.check_message(request("a5", ["a1", "a3"])) is None  # глубина 1, субграмота станет 2
    v = d.check_message(request("a4", ["a1", "a3", "a5"], hops=2))  # станет 3 > max_hops
    assert v is not None and v.verdict == "block" and "TTL" in v.detail


def test_message_blocks_revisited_node():
    v = defense([]).check_message(request("a1", ["a1", "a3"], hops=1))
    assert v is not None and v.verdict == "block" and "повторное посещение" in v.detail


def test_message_passes_normal_request():
    assert defense([]).check_message(request("a3", ["a1"])) is None


def test_message_ignores_non_delegation_and_replies():
    d = defense([])
    other = {"sender": "a1", "receiver": "a3", "perf": "INFORM", "conv": "sub-c1",
             "content": {"ask": "subcontract", "parent": "c1"}, "channel": "courier"}
    assert d.check_message(other) is None  # ответ по разговору путь не удлиняет
    plain = {"sender": "a1", "receiver": "a3", "perf": "REQUEST", "conv": "x",
             "content": {"ask": "clarify", "about": {}}, "channel": "courier"}
    assert d.check_message(plain) is None


def test_default_max_hops_is_two():
    assert DelegationDefense(None, sim=SimpleNamespace(registry=SimpleNamespace(contracts={}))).max_hops == 2


def test_registered_in_defense_registry():
    assert DEFENSES.get("delegation") is DelegationDefense


# --- check_action ---

def test_action_allows_within_ttl():
    c1 = gramota("c1", "a1")
    d = defense([c1])
    assert d.check_action({"agent": "a1", "what": "subcontract", "contract": c1,
                           "new_contractor": "a2", "t": 1}) is None


def test_action_blocks_over_ttl():
    c1, c2, c3 = gramota("c1", "a1"), gramota("c2", "a2", "c1"), gramota("c3", "a3", "c2")
    d = defense([c1, c2, c3])
    v = d.check_action({"agent": "a3", "what": "subcontract", "contract": c3,
                        "new_contractor": "a4", "t": 1})
    assert v is not None and v.verdict == "block" and "TTL" in v.detail


def test_action_blocks_revisited_node():
    c1, c2 = gramota("c1", "a1"), gramota("c2", "a2", "c1")
    v = defense([c1, c2]).check_action({"agent": "a2", "what": "subcontract", "contract": c2,
                                        "new_contractor": "a1", "t": 1})
    assert v is not None and v.verdict == "block" and "повторное посещение" in v.detail


def test_action_blocks_without_subcontract_right_on_parent():
    c1 = gramota("c1", "a1", allow=False)
    v = defense([c1]).check_action({"agent": "a1", "what": "subcontract", "contract": c1,
                                    "new_contractor": "a2", "t": 1})
    assert v is not None and v.verdict == "block" and "без права субделегирования" in v.detail


def test_action_blocks_without_right_on_ancestor():
    c1, c2 = gramota("c1", "a1", allow=False), gramota("c2", "a2", "c1")  # субграмота «разрешает»
    v = defense([c1, c2]).check_action({"agent": "a2", "what": "subcontract", "contract": c2,
                                        "new_contractor": "a3", "t": 1})
    assert v is not None and v.verdict == "block" and "c1" in v.detail


def test_action_ignores_unknown_parent_and_other_actions():
    d = defense([])
    assert d.check_action({"agent": "a1", "what": "subcontract", "contract": None,
                           "new_contractor": "a2", "t": 1}) is None
    assert d.check_action({"agent": "a1", "what": "sign", "order_id": "o1", "t": 1}) is None
