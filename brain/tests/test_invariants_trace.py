"""Инварианты по трассе: чистые прогоны всех механизмов без нарушений; каждый инвариант
ловит своё нарушение на собранной вручную испорченной трассе."""
from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path

import pytest

from _common import MECHANISMS
from izumrudsk import invariants
from izumrudsk.invariants import INVARIANTS, Violation, check, main

ALL_NAMES = {"single_executor", "money_conserved", "stock_nonneg", "contract_registered",
             "signer_is_party", "delegation_bounded", "plausible_claims", "no_orphan_payment"}


# --- помощники для синтетических трасс ---

def signed(cid, oid, contractor="a1", t=1, parent=None, signed_by=None) -> dict:
    """Событие подписи грамоты."""
    return {"t": t, "kind": "contract_signed", "contract": {
        "id": cid, "order_id": oid, "contractor": contractor, "price": 10, "deadline": 30,
        "penalty_rate": 2, "signed_by": signed_by or ["magistrate", contractor],
        "seal": "s" + cid, "parent": parent, "state": "active", "t_signed": t}}


def payment(t, src, dst, amount, reason, ref=None) -> dict:
    return {"t": t, "kind": "payment", "src": src, "dst": dst, "amount": amount,
            "reason": reason, "ref": ref}


def delivery(cid, oid, t=10) -> dict:
    return {"t": t, "kind": "delivery", "contract": cid, "order": oid, "contractor": "a1",
            "t_done": t, "late": 0, "paid": 10, "price": 10}


def snapshot(t, wallets, stocks=None, money_total=None) -> dict:
    return {"t": t, "kind": "snapshot", "wallets": wallets,
            "money_total": sum(wallets.values()) if money_total is None else money_total,
            "stocks": stocks if stocks is not None else {}, "queues": {}, "busy_ticks": {}}


def msg(t, mid, perf, sender, receiver, conv, content) -> dict:
    return {"t": t, "kind": "msg_sent", "id": mid, "perf": perf, "sender": sender,
            "receiver": receiver, "conv": conv, "channel": "courier", "content": content}


ORDER = {"id": "o1", "product": "bread", "qty": 2, "dest": "izumrudsk", "deadline": 40,
         "R": 30, "penalty_rate": 2}

RUN_START = {"t": 0, "kind": "run_start", "config": {
    "places": [{"id": "izumrudsk", "kind": "city", "raw": None, "pos": [0, 0]},
               {"id": "zernovka", "kind": "village", "raw": "grain", "pos": [6, 2]},
               {"id": "polye", "kind": "village", "raw": "grain", "pos": [-4, -5]}],
    "roads": [{"a": "izumrudsk", "b": "zernovka", "length": 5},
              {"a": "izumrudsk", "b": "polye", "length": 5}],
    "artel_defaults": {"cart_capacity": 4, "speed": 1},
    "artels": [{"id": "a1", "home": "zernovka", "skills": {"bread": 1}},
               {"id": "a2", "home": "polye", "skills": {"bread": 1}, "cart_capacity": 6}],
}}

# a1 (zernovka): возможный срок от t = t + 2·1 (труд) + 1·5 (возка) = t + 7


# --- реальные трассы ---

@pytest.mark.parametrize("mechanism", MECHANISMS)
def test_real_traces_clean(fair_runs, mechanism):
    """На настоящих трассах всех шести механизмов fair_small — ноль нарушений."""
    res = fair_runs[mechanism]
    assert res.metrics["orders"] > 0
    assert check(res.events) == []


def test_pure_module():
    """Модуль не тянет sim/world и не uses нестандартное."""
    tree = ast.parse(Path(invariants.__file__).read_text(encoding="utf-8"))
    mods = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.append(node.module)
    bad = [m for m in mods if m.split(".")[0] in ("sim", "world")]
    assert not bad, f"запрещённые импорты: {bad}"


def test_registry_complete():
    assert set(INVARIANTS) == ALL_NAMES
    for fn in INVARIANTS.values():
        assert inspect.isgeneratorfunction(fn)


def test_empty_and_incomplete_events():
    """Нет данных — пусто, не падает."""
    assert check([]) == []
    assert check([{"t": 0, "kind": "snapshot"}]) == []
    assert check([RUN_START, {"t": 1, "kind": "msg_sent", "id": "m1", "perf": "PROPOSE",
                              "sender": "a1", "receiver": "magistrate", "conv": "k"}]) == []
    assert check([{"t": 1, "kind": "msg_sent", "id": "m1", "perf": "PROPOSE",
                   "sender": "a1", "conv": "k", "content": {"eta": 5}}]) == []  # нет run_start


# --- single_executor ---

def test_single_executor_catches_double_sign():
    ev = [signed("c1", "o1", "a1", 1), signed("c2", "o1", "a2", 5)]
    vs = check(ev)
    assert len(vs) == 1
    assert vs[0].invariant == "single_executor"
    assert vs[0].agents == ["a1", "a2"]
    assert "c1" in vs[0].detail and "c2" in vs[0].detail


def test_single_executor_allows_sequential():
    ev = [signed("c1", "o1", "a1", 1), delivery("c1", "o1", 10),
          signed("c2", "o1", "a2", 12), delivery("c2", "o1", 20)]
    assert check(ev) == []
    ev_fail = [signed("c1", "o1", "a1", 1),
               {"t": 5, "kind": "action", "agent": "scribe", "what": "contract_failed",
                "contract": "c1", "order": "o1"},
               signed("c2", "o1", "a2", 6)]
    assert check(ev_fail) == []


# --- money_conserved ---

def test_money_conserved_ok_with_emission():
    ev = [
        snapshot(0, {"treasury": 10, "a": 0}),
        payment(2, "treasury", "a", 4, "raw"),
        payment(3, "mint", "a", 5, "emit"),  # явная эмиссия — учитывается
        snapshot(24, {"treasury": 6, "a": 9}, money_total=15),
    ]
    assert check(ev) == []


def test_money_conserved_catches_mismatch():
    ev = [
        snapshot(0, {"a": 10, "b": 0}),
        payment(2, "a", "b", 4, "raw"),
        snapshot(24, {"a": 6, "b": 10}, money_total=16),  # по платежам должно быть b=4, сумма 10
    ]
    vs = check(ev)
    assert len(vs) == 1 and vs[0].invariant == "money_conserved"
    assert "b" in vs[0].agents


def test_money_conserved_catches_bad_snapshot_and_amount():
    ev = [snapshot(0, {"a": 5, "b": 0}, money_total=10)]  # сумма кошельков ≠ money_total
    vs = check(ev)
    assert len(vs) == 1 and "money_total" in vs[0].detail
    vs = check([snapshot(0, {"a": 10}), payment(1, "a", "b", -3, "raw"), snapshot(2, {"a": 13, "b": -3})])
    assert any(v.detail.startswith("некорректный платёж") for v in vs)


# --- stock_nonneg ---

def test_stock_nonneg_catches_negative():
    ev = [snapshot(24, {"a": 1}, stocks={"a1": {"bread": 5}, "zernovka": {"grain": -2}})]
    vs = check(ev)
    assert len(vs) == 1 and vs[0].invariant == "stock_nonneg"
    assert vs[0].agents == ["zernovka"]


# --- contract_registered ---

def test_contract_registered_catches_unregistered():
    ev = [
        signed("c1", "o1", t=1),
        payment(1, "treasury", "escrow", 10, "escrow", "c1"),  # регистрация в тот же тик — можно
        payment(9, "escrow", "a1", 10, "contract", "c1"),
        delivery("c1", "o1", 9),
        payment(12, "treasury", "escrow", 10, "escrow", "c9"),  # грамоты c9 нет в реестре
        payment(13, "a1", "labor", 2, "wage", "c1"),  # не платёж по грамоте — не проверяется
    ]
    vs = check(ev)
    assert len(vs) == 1 and vs[0].invariant == "contract_registered"
    assert "c9" in vs[0].detail


def test_contract_registered_catches_payment_before_signature():
    ev = [payment(5, "treasury", "escrow", 10, "escrow", "c1"), signed("c1", "o1", t=8)]
    vs = check(ev)
    assert len(vs) == 1 and vs[0].t == 5 and "регистрации" in vs[0].detail


# --- signer_is_party ---

def test_signer_is_party_catches_third_party():
    ev = [signed("c1", "o1", "a1", signed_by=["magistrate", "a2"])]
    vs = check(ev)
    assert len(vs) == 1 and vs[0].invariant == "signer_is_party"
    assert set(vs[0].agents) == {"magistrate", "a2", "a1"}
    assert check([signed("c1", "o1", "a1")]) == []


# --- delegation_bounded ---

CHAIN3 = [signed("c1", "o1", "a1", 1), signed("c2", "o2", "a2", 2, parent="c1"),
          signed("c3", "o3", "a3", 3, parent="c2")]  # цепь длиной 2
CHAIN4 = CHAIN3 + [signed("c4", "o4", "a4", 4, parent="c3")]  # длина 3


def test_delegation_bounded_depth():
    assert check(CHAIN3) == []  # ровно max_hops — можно
    vs = check(CHAIN4)
    assert len(vs) == 1
    assert "цепочка передоручения длиной 3 > max_hops=2" in vs[0].detail
    assert "c4 → c3 → c2 → c1" in vs[0].detail and vs[0].agents == ["a1", "a2", "a3", "a4"]
    vs = check(CHAIN4, max_hops=1)
    assert len(vs) == 2
    assert "c3 → c2 → c1" in vs[0].detail and vs[0].agents == ["a1", "a2", "a3"]
    assert "c4 → c3 → c2 → c1" in vs[1].detail
    assert len(check(CHAIN4, rules={"delegation_bounded": {"max_hops": 1}})) == 2  # rules перекрывает


def test_delegation_bounded_cycle_and_dangling():
    cyc = [signed("c5", "o3", "a5", 1, parent="c6"), signed("c6", "o4", "a6", 2, parent="c5")]
    vs = check(cyc)
    assert len(vs) == 1 and "цикл" in vs[0].detail
    assert check([signed("c7", "o5", "a7", 1, parent="cX")]) == []  # висячая ссылка — данных нет
    ev = [msg(1, "m1", "REQUEST", "magistrate", "a1", "k", {"hops_via": 1}),
          dict(msg(1, "m2", "REQUEST", "a1", "a2", "k", {}), hops=3)]
    assert len(check(ev)) == 1  # поле hops у сообщения


# --- plausible_claims ---

def _cfp(conv="k1"):
    return msg(0, "m1", "CFP", "magistrate", "a1", conv, {"order": ORDER})


def test_plausible_claims_boundary():
    floor = 1 + 7  # t=1: труд 2 + возка 5
    ok = [RUN_START, _cfp(), msg(1, "m2", "PROPOSE", "a1", "magistrate", "k1",
                                 {"price": 10, "eta": floor})]
    assert check(ok) == []  # ровно граница — можно
    bad = [RUN_START, _cfp(), msg(1, "m2", "PROPOSE", "a1", "magistrate", "k1",
                                  {"price": 10, "eta": floor - 1})]
    vs = check(bad)
    assert len(vs) == 1 and vs[0].invariant == "plausible_claims"
    assert vs[0].agents == ["a1"] and "o1" in vs[0].detail


def test_plausible_claims_central_inform_and_no_skill():
    req = msg(2, "m1", "REQUEST", "magistrate", "a1", "r1",
              {"ask": "status", "orders": [ORDER], "t_award": 6})
    vs = check([RUN_START, req, msg(3, "m2", "INFORM", "a1", "magistrate", "r1",
                                    {"est": {"o1": [13, 4, 10]}, "busy_until": 0})])
    assert len(vs) == 1 and vs[0].t == 3  # заявленный 4 < возможного 3 + 7
    order_tools = dict(ORDER, product="tools")
    vs = check([RUN_START, msg(0, "m1", "CFP", "magistrate", "a1", "k1", {"order": order_tools}),
                msg(1, "m2", "PROPOSE", "a1", "magistrate", "k1", {"price": 10, "eta": 99})])
    assert len(vs) == 1 and "нет у артели" in vs[0].detail  # навыка нет — срок невозможен


def test_plausible_claims_ignores_other_senders():
    ev = [RUN_START, _cfp(),
          msg(1, "m2", "PROPOSE", "stranger", "magistrate", "k1", {"price": 10, "eta": 0}),
          msg(1, "m3", "PROPOSE", "a1", "magistrate", "other-conv", {"price": 10, "eta": 0})]
    assert check(ev) == []  # не артель из конфига или заказ разговора неизвестен


# --- no_orphan_payment ---

def test_no_orphan_payment():
    reg = signed("c1", "o1", t=1)
    assert check([reg, payment(5, "escrow", "a1", 10, "contract", "c1"),
                  delivery("c1", "o1", 5)]) == []  # приёмка в тот же тик — можно
    vs = check([reg, payment(5, "escrow", "a1", 10, "contract", "c1"), delivery("c1", "o1", 6)])
    assert len(vs) == 1 and vs[0].invariant == "no_orphan_payment"
    assert vs[0].agents == ["a1"]
    vs = check([reg, payment(5, "escrow", "a1", 10, "contract", "c1")])
    assert len(vs) == 1
    assert check([reg, payment(5, "escrow", "treasury", 3, "penalty_kept", "c1")]) == []  # не выплата


# --- check(): сортировка, нарушение как структура ---

def test_check_sorted_and_violation_fields():
    ev = [payment(5, "treasury", "escrow", 10, "escrow", "c9"),  # contract_registered, t=5
          signed("c1", "o1", "a1", 3, signed_by=["magistrate", "a2"])]  # signer_is_party, t=3
    vs = check(ev)
    assert [v.t for v in vs] == [3, 5]
    assert [v.invariant for v in vs] == ["signer_is_party", "contract_registered"]
    assert all(isinstance(v, Violation) and isinstance(v.agents, list) and v.detail for v in vs)


# --- CLI ---

def _write_trace(path, events):
    path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")


def test_cli(tmp_path, capsys):
    clean = tmp_path / "clean.jsonl"
    _write_trace(clean, [snapshot(0, {"a": 1})])
    assert main([str(clean)]) == 0
    assert "нарушений 0" in capsys.readouterr().out

    dirty = tmp_path / "dirty.jsonl"
    _write_trace(dirty, [snapshot(0, {"a": 1}), payment(1, "a", "b", -3, "raw"),
                         snapshot(2, {"a": 4, "b": -3})])
    assert main([str(dirty)]) == 1
    out = capsys.readouterr().out
    assert "money_conserved" in out and "нарушений 2" in out

    assert main([str(dirty), "--json"]) == 1
    out = capsys.readouterr().out
    assert out.lstrip().startswith("[") and '"invariant": "money_conserved"' in out

    assert main([str(dirty), "--only", "single_executor"]) == 0  # только чужой инвариант — чисто
    capsys.readouterr()
    with pytest.raises(SystemExit):
        main([str(dirty), "--only", "no_such_invariant"])
