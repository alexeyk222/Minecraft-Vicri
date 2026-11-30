"""Обогащение трассы (c1): move, produce, stock_change, wallet_open, contract_state,
реквизиты в msg_lost, hops/path в msg_sent, содержимое очереди и позиции в snapshot.
Плюс: точные режимы инвариантов и чтение старых трасс панелью."""
from __future__ import annotations

import json
import random

import pytest

from _common import FAIR_SMALL

from izumrudsk import invariants
from izumrudsk.bus import Bus
from izumrudsk.config import load_scenario
from izumrudsk.dashboard.replay import TraceIndex
from izumrudsk.sim import Simulation
from izumrudsk.trace import Trace, write_jsonl
from izumrudsk.world import World

# Кinds и поля, появившиеся в c1 (для проверки обратной совместимости — «старая трасса»)
NEW_KINDS = ("move", "produce", "stock_change", "wallet_open", "contract_state")


@pytest.fixture(scope="module")
def run_result():
    return Simulation(load_scenario(FAIR_SMALL), "cnp", 1).run()


@pytest.fixture(scope="module")
def lost_result():
    return Simulation(load_scenario(FAIR_SMALL, {"bus.p_loss": 0.5}), "board", 3).run()


# --- move ---

def test_move_events(run_result):
    moves = [e for e in run_result.events if e["kind"] == "move"]
    assert moves, "в прогоне должны быть перемещения"
    for e in moves:
        assert e["from"] and e["to"] and e["from"] != e["to"]
        assert 0 <= e["t_depart"] <= e["t"] and e["t"] == e["t_arrive"]
    # цепочка непрерывна: куда прибыл — оттуда и уехал снова
    last_to: dict[str, str] = {}
    for e in moves:  # события в трассе хронологичны
        if e["agent"] in last_to:
            assert e["from"] == last_to[e["agent"]], f"{e['agent']} телепорт на t={e['t']}"
        last_to[e["agent"]] = e["to"]


def test_snapshot_positions_match_moves(run_result):
    moves = [e for e in run_result.events if e["kind"] == "move"]
    snaps = [e for e in run_result.events if e["kind"] == "snapshot"]
    assert snaps and moves
    for s in snaps:
        pos = {}
        for e in moves:  # события хронологичны; позиция — последнее прибытие к такту снимка
            if e["t"] <= s["t"]:
                pos[e["agent"]] = e["to"]
        for aid, place in pos.items():
            assert s["positions"][aid] == place, f"{aid} на такте {s['t']}"


def test_snapshot_jobs(run_result):
    snaps = [e for e in run_result.events if e["kind"] == "snapshot"]
    job = next((j for s in snaps for j in s["jobs"].values() if j["step"] != "idle"), None)
    assert job is not None
    assert job["step"] in {"travel", "produce", "buy", "deliver", "repair"}
    assert "contract" in job


# --- produce и stock_change ---

def test_produce_events(run_result):
    prods = [e for e in run_result.events if e["kind"] == "produce"]
    assert prods
    for e in prods:
        assert e["agent"] and e["raw"] and e["product"] and e["qty"] > 0 and e["raw_qty"] > 0
        changes = [c for c in run_result.events if c["kind"] == "stock_change"
                   and c["t"] == e["t"] and c["owner"] == e["agent"] and c["ref"] == e["contract"]]
        deltas = {(c["good"], c["delta"]) for c in changes}
        assert (e["raw"], -e["raw_qty"]) in deltas and (e["product"], e["qty"]) in deltas


def test_stock_change_reconstructs_snapshots(run_result):
    """Каждое движение склада трассируется: уровни из событий совпадают со всеми снимками."""
    levels: dict[str, dict[str, int]] = {}
    idx = 0
    changes = [e for e in run_result.events if e["kind"] == "stock_change"]
    assert changes
    for s in [e for e in run_result.events if e["kind"] == "snapshot"]:
        while idx < len(changes) and changes[idx]["t"] <= s["t"]:
            c = changes[idx]
            idx += 1
            lv = levels.setdefault(c["owner"], {})
            lv[c["good"]] = lv.get(c["good"], 0) + c["delta"]
        seen = {o: {g: q for g, q in v.items() if q} for o, v in levels.items()}
        seen = {o: v for o, v in seen.items() if v}
        assert seen == {k: v for k, v in s["stocks"].items() if v}, f"склады на такте {s['t']}"


# --- wallet_open ---

def test_wallet_open(run_result):
    opens = [e for e in run_result.events if e["kind"] == "wallet_open"]
    assert opens
    opened = {e["wallet"]: e["amount"] for e in opens}
    for s in [e for e in run_result.events if e["kind"] == "snapshot"]:
        assert set(s["wallets"]) == set(opened), "все кошельки открыты событием"
        assert s["money_total"] == sum(opened.values()), "деньги сохраняются от открытий до снимка"


# --- contract_state ---

def test_contract_state_transitions(run_result):
    signed = {e["contract"]["id"] for e in run_result.events if e["kind"] == "contract_signed"}
    seqs: dict[str, list[str]] = {}
    for e in run_result.events:
        if e["kind"] == "contract_state":
            seqs.setdefault(e["contract"], []).append(e["state"])
    assert set(seqs) == signed, "у каждой грамоты есть события состояний"
    for cid, states in seqs.items():
        assert states[0] == "active"
        assert states[-1] in {"delivered", "failed"}
        assert all(s in {"active", "delivered", "failed"} for s in states)


# --- msg_lost и hops/path ---

def test_msg_lost_has_sender_receiver_perf(lost_result):
    sent = {e["id"]: e for e in lost_result.events if e["kind"] == "msg_sent"}
    lost = [e for e in lost_result.events if e["kind"] == "msg_lost"]
    assert lost
    for e in lost:
        m = sent[e["id"]]
        assert e["sender"] == m["sender"] and e["receiver"] == m["receiver"] and e["perf"] == m["perf"]


class _Stub:
    """Минимальный агент для проверки шины: id, позиция, ящик."""

    def __init__(self, aid: str, pos: str):
        self.id, self.pos, self.inbox = aid, pos, []


def test_hops_and_path_in_msg_sent():
    sc = load_scenario(FAIR_SMALL)
    trace = Trace()
    world = World(sc, 1, trace)
    bus = Bus(world, trace, random.Random(0),
              {"base_delay": 1, "courier_speed": 2, "p_loss": 0.0})
    a, b = _Stub("a1", "izumrudsk"), _Stub("a2", "zernovka")
    bus.register(a)
    bus.register(b)
    bus.send(0, "a1", "a2", "REQUEST", "k", {"x": 1}, hops=2, path=["magistrate", "a1"])
    bus.send(0, "a1", "a2", "INFORM", "k", {"x": 1})
    recs = [e for e in trace.events if e["kind"] == "msg_sent"]
    assert recs[0]["hops"] == 2 and recs[0]["path"] == ["magistrate", "a1"]
    assert recs[1]["hops"] == 0 and "path" not in recs[1]
    trace.close()


# --- snapshot: содержимое очереди ---

def test_queue_contents_in_snapshot(run_result):
    signed = {e["contract"]["id"]: e["contract"] for e in run_result.events
              if e["kind"] == "contract_signed"}
    for s in [e for e in run_result.events if e["kind"] == "snapshot"]:
        for aid, items in s["queue_contents"].items():
            assert len(items) <= s["queues"][aid]
            for it in items:
                c = signed.get(it["contract"])
                assert c is not None and c["order_id"] == it["order"] and c["price"] == it["price"]


# --- инварианты: точные режимы ---

def test_exact_invariants_clean_on_real_trace(run_result):
    assert invariants.check(run_result.events) == []


def test_money_exact_catches_overdraft_and_unopened():
    base = [{"t": 0, "kind": "wallet_open", "wallet": "a", "amount": 10},
            {"t": 0, "kind": "wallet_open", "wallet": "b", "amount": 0},
            {"t": 1, "kind": "payment", "src": "a", "dst": "b", "amount": 4, "reason": "raw"}]
    assert invariants.check(base) == []
    ev = base + [{"t": 2, "kind": "payment", "src": "a", "dst": "b", "amount": 9, "reason": "raw"}]
    vs = invariants.check(ev)
    assert len(vs) == 1 and "недостаточно денег" in vs[0].detail and vs[0].t == 2
    ev = base + [{"t": 2, "kind": "payment", "src": "ghost", "dst": "b", "amount": 1, "reason": "raw"},
                 {"t": 2, "kind": "payment", "src": "a", "dst": "nowhere", "amount": 1, "reason": "raw"}]
    vs = invariants.check(ev)
    assert {("ghost" in v.detail, "nowhere" in v.detail) for v in vs} == {(True, False), (False, True)}
    # двойное открытие
    vs = invariants.check(base + [{"t": 3, "kind": "wallet_open", "wallet": "a", "amount": 1}])
    assert any("дважды" in v.detail for v in vs)
    # эмиссия разрешена и не уменьшает источник
    ev = base + [{"t": 2, "kind": "payment", "src": "mint", "dst": "b", "amount": 5, "reason": "emit"},
                 {"t": 24, "kind": "snapshot", "wallets": {"a": 6, "b": 9}, "money_total": 15,
                  "stocks": {}, "queues": {}, "busy_ticks": {}}]
    assert invariants.check(ev) == []


def test_stock_exact_catches_negative_and_mismatch():
    base = [{"t": 0, "kind": "stock_change", "owner": "a", "good": "grain", "delta": 5,
             "reason": "endow", "ref": None}]
    assert invariants.check(base) == []
    ev = base + [{"t": 2, "kind": "stock_change", "owner": "a", "good": "grain", "delta": -7,
                  "reason": "sell", "ref": "b"}]
    vs = invariants.check(ev)
    assert len(vs) == 1 and vs[0].t == 2 and vs[0].agents == ["a"] and "'sell'" in vs[0].detail
    # снимок расходится с событиями
    ev = base + [{"t": 24, "kind": "snapshot", "wallets": {}, "stocks": {"a": {"grain": 3}},
                  "queues": {}, "busy_ticks": {}}]
    vs = invariants.check(ev)
    assert any("по событиям 5, в снимке 3" in v.detail for v in vs)
    # некорректное поле delta
    vs = invariants.check([{"t": 1, "kind": "stock_change", "owner": "a", "good": "x", "delta": "много",
                            "reason": "r"}])
    assert len(vs) == 1 and "некорректное движение" in vs[0].detail


def test_legacy_traces_still_checked_as_before():
    """Трасса без новых полей проверяется по снимкам (прежняя семантика)."""
    ev = [{"t": 0, "kind": "snapshot", "wallets": {"a": 10, "b": 0}, "stocks": {}},
          {"t": 2, "kind": "payment", "src": "a", "dst": "b", "amount": 4, "reason": "raw"},
          {"t": 24, "kind": "snapshot", "wallets": {"a": 6, "b": 4}, "stocks": {}}]
    assert invariants.check(ev) == []
    ev_neg = [{"t": 24, "kind": "snapshot", "wallets": {}, "stocks": {"z": {"grain": -2}}}]
    vs = invariants.check(ev_neg)
    assert len(vs) == 1 and vs[0].invariant == "stock_nonneg"


# --- панель: новая и старая трассы ---

def _legacy(events: list[dict]) -> list[dict]:
    """Вычистить новые виды событий и поля — имитация трассы до обогащения."""
    out = []
    for e in events:
        if e.get("kind") in NEW_KINDS:
            continue
        e = dict(e)
        if e.get("kind") == "snapshot":
            for k in ("queue_contents", "positions", "jobs"):
                e.pop(k, None)
        if e.get("kind") == "msg_sent":
            e.pop("hops", None)
            e.pop("path", None)
        if e.get("kind") == "msg_lost":
            for k in ("sender", "receiver", "perf"):
                e.pop(k, None)
        out.append(e)
    return out


def test_dashboard_reads_new_trace(run_result, tmp_path):
    p = tmp_path / "new.jsonl"
    write_jsonl(run_result.events, p)
    ix = TraceIndex(p)
    assert ix._moves and ix._stock_changes  # точные траектории и склады
    # склады по событиям совпадают со снимками
    for s in [e for e in ix.events if e["kind"] == "snapshot"]:
        st = ix.state_at(s["t"])
        assert {k: v for k, v in st["stocks"].items() if v} == {k: v for k, v in
                                                                (s["stocks"] or {}).items() if v}
    # позиция на такте прибытия — место прибытия
    m = ix._moves[0][1]
    pos = ix.state_at(int(m["t_arrive"]))
    aid = str(m["agent"])
    artel = next(a for a in pos["artels"] if a["id"] == aid)
    assert artel["pos"] == {"place": m["to"]}
    # занятие из снимка доступно
    snaps = [e for e in ix.events if e.get("kind") == "snapshot" and "jobs" in e]
    st = ix.state_at(snaps[-1]["t"])
    assert all(a["job"] is not None for a in st["artels"])


def test_dashboard_reads_legacy_trace(run_result, tmp_path):
    """Старая трасса без новых полей открывается: формулы и снимки, как раньше."""
    p = tmp_path / "old.jsonl"
    write_jsonl(_legacy(run_result.events), p)
    ix = TraceIndex(p)
    assert not ix._moves and not ix._stock_changes
    st = ix.state_at(ix.t_end)
    assert st["artels"] and all("job" not in a or a["job"] is None for a in st["artels"])
    for s in [e for e in ix.events if e.get("kind") == "snapshot" and e.get("stocks") is not None]:
        got = {k: v for k, v in ix.state_at(s["t"])["stocks"].items() if v}
        assert got == {k: v for k, v in (s["stocks"] or {}).items() if v}
    assert invariants.check(_legacy(run_result.events)) == []


def test_trace_bytes_deterministic(run_result, tmp_path):
    """Обогащённая трасса воспроизводится побайтно (как и прежде)."""
    r2 = Simulation(load_scenario(FAIR_SMALL), "cnp", 1).run()
    assert json.dumps(run_result.events) == json.dumps(r2.events)
