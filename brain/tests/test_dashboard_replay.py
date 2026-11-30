"""Тесты панели: восстановление состояния мира из трассы (dashboard/replay.py)."""
from __future__ import annotations

import json
import math

import pytest

from _common import FAIR_SMALL

from izumrudsk.config import load_scenario
from izumrudsk.dashboard.replay import TraceIndex
from izumrudsk.sim import Simulation
from izumrudsk.trace import write_jsonl


@pytest.fixture(scope="module")
def run_result():
    sc = load_scenario(FAIR_SMALL)
    return Simulation(sc, "cnp", 1).run()


@pytest.fixture(scope="module")
def idx(run_result, tmp_path_factory):
    p = tmp_path_factory.mktemp("traces") / "cnp_s1.jsonl"
    write_jsonl(run_result.events, p)
    return TraceIndex(p)


def test_meta_from_run_start(idx, run_result):
    m = idx.meta()
    assert m["scenario"] == "fair_small"
    assert m["mechanism"] == "cnp"
    assert m["seed"] == 1
    assert m["t_end"] == run_result.t_end
    assert m["n_events"] == len(run_result.events)
    assert m["metrics"] == run_result.metrics
    assert m["places"] and m["roads"]
    assert "CFP" in m["performatives"]
    assert "courier" in m["channels"]
    assert "magistrate" in m["agents_list"]


def test_wallets_and_stocks_exact_on_snapshots(idx):
    snaps = [e for e in idx.events if e["kind"] == "snapshot"]
    assert len(snaps) >= 3
    for s in snaps:
        st = idx.state_at(s["t"])
        assert st["wallets"] == s["wallets"], f"кошельки на такте {s['t']}"
        assert st["money_total"] == s["money_total"]
        a = {k: v for k, v in st["stocks"].items() if v}
        b = {k: v for k, v in (s["stocks"] or {}).items() if v}
        assert a == b, f"склады на такте {s['t']}"


def test_state_at_start(idx):
    st = idx.state_at(0)
    assert st["wallets"]["treasury"] == idx.config["treasury"]
    for a in st["artels"]:
        assert a["pos"] == {"place": a["home"]}
    # всё, что подписано в такт 0, действительно записано в такте 0
    for c in st["contracts"]:
        assert c["t_signed"] == 0


def test_final_state_matches_metrics(idx):
    m = idx.metrics
    end = idx.state_at(idx.t_end)
    delivered = [o for o in end["orders"] if o["state"] == "delivered"]
    assert len(delivered) == m["delivered"]
    assert len(end["orders"]) == m["orders"]
    assert sum(1 for c in end["contracts"] if c["state"] == "delivered") == len(delivered)
    assert all(o["contractor"] and o["paid"] is not None for o in delivered)
    assert end["wallets"].get("escrow") == 0  # все грамоты к концу разрешены
    st0 = idx.state_at(0)
    assert sum(end["wallets"].values()) == st0["money_total"]  # деньги сохраняются


def test_order_lifecycle_states(idx):
    st = idx.state_at(idx.t_end)
    for o in st["orders"]:
        assert o["state"] in {"open", "contracted", "returned", "delivered", "expired"}
        assert o["phase"] in {"published", "assigned", "in_work", "delivered", "delivered_late",
                              "expired", "failed"}
    done = [o for o in st["orders"] if o["state"] == "delivered"]
    assert done, "в прогоне должны быть сданные заказы"
    assert any(o["marks"] and o["marks"][-1]["k"] == "delivered" for o in done)


def test_artel_positions(idx):
    # в середине прогона кто-то в пути
    seen = False
    for t in range(20, 70):
        st = idx.state_at(t)
        for a in st["artels"]:
            p = a["pos"]
            if "from" in p:
                seen = True
                assert p["from"] != p["to"]
                assert 0.0 <= p["frac"] <= 1.0
        if seen:
            break
    assert seen, "ни на одном такте никто не в пути"


def test_queue_and_load_consistent(idx):
    st = idx.state_at(40)
    active = {c["id"] for c in st["contracts"] if c["state"] == "active"}
    for a in st["artels"]:
        ids = [c["id"] for c in a["queue"]] + ([a["current"]["id"]] if a["current"] else [])
        assert set(ids) <= active, f"{a['id']}: грамоты вне реестра"
        assert a["load"] == len(a["queue"]) + (1 if a["current"] else 0)
        assert a["load"] <= a["max_queue"]


def test_events_slice(idx):
    d = idx.events_slice(t_from=10, t_to=20)
    assert all(10 <= e["t"] <= 20 for e in d["events"])
    assert d["total"] >= len(d["events"])
    lim = idx.events_slice(t_from=0, t_to=idx.t_end, kinds="msg_sent", limit=5)
    assert len(lim["events"]) == 5 and lim["truncated"] and lim["total"] > 5
    assert lim["total"] == sum(idx.performatives.values())
    ag = idx.events_slice(agent="a1", kinds="msg_sent", limit=1000)
    assert ag["total"] > 0
    assert all("a1" in (e["sender"], e["receiver"]) for e in ag["events"])
    conv = idx.events_slice(conv="o0001", kinds="msg_sent", limit=1000)
    assert conv["total"] > 0
    assert all("o0001" in str(e.get("conv", "")) for e in conv["events"])


def test_order_conversation_filter(idx):
    d = idx.events_slice(order="o0001", limit=1000)
    assert d["total"] > 0
    kinds = {e["kind"] for e in d["events"]}
    assert "order_published" in kinds


def test_series(idx):
    s = idx.series()
    n = idx.t_end - idx.t_min + 1
    assert len(s["treasury"]) == n
    assert len(s["msgs_tick"]) == n
    assert s["msgs_tick"] and sum(s["msgs_tick"]) == idx.metrics["messages_total"]
    end = idx.state_at(idx.t_end)
    assert s["treasury"][-1] == end["wallets"]["treasury"]
    counts = {}
    for e in idx.events:
        if e["kind"] == "msg_sent":
            counts[e["perf"]] = counts.get(e["perf"], 0) + 1
    for p, c in counts.items():
        assert s["msgs_cum"][p][-1] == c


def test_comm_matrix(idx):
    d = idx.comm_matrix()
    assert d["total"] == idx.metrics["messages_total"]
    assert sum(p["n"] for p in d["pairs"]) == d["total"]
    part = idx.comm_matrix(0, 10)
    assert 0 < part["total"] < d["total"]
    assert all(p["n"] >= 1 for p in part["pairs"])


def test_tolerance_to_unknown_events(tmp_path):
    """Незнакомые виды событий и отсутствующие поля не должны ронять панель."""
    p = tmp_path / "weird.jsonl"
    recs = [
        {"t": 0, "kind": "run_start", "scenario": "weird", "mechanism": "x", "seed": 2, "t_end": 5,
         "config": {"ticks_per_day": 24, "treasury": 10, "artels": [], "places": [], "roads": []}},
        {"t": 1, "kind": "alien_probe"},                       # неизвестный вид
        {"t": 1, "kind": "msg_sent", "sender": "a", "receiver": "b"},  # без perf/conv/content
        {"t": 2, "kind": "violation", "who": "a"},             # событие защиты без обычных полей
        {"t": 3, "kind": "snapshot"},                          # snapshot без wallets/stocks
        {"t": 4, "kind": "run_end", "metrics": {}},
    ]
    p.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    ix = TraceIndex(p)
    assert ix.t_end == 5
    assert ix.kinds.get("alien_probe") == 1
    assert ix.alert_kinds.get("violation") == 1
    st = ix.state_at(3)
    assert st["wallets"].get("treasury") == 10  # кошельки восстановлены из конфига
    assert ix.series() and ix.comm_matrix()["total"] == 1
    assert ix.events_slice(limit=10)["total"] == 6


def test_lost_messages_visible(tmp_path):
    """Потерянные сообщения (p_loss > 0) попадают в срез событий."""
    sc = load_scenario(FAIR_SMALL, {"bus.p_loss": 0.5})
    res = Simulation(sc, "board", 3).run()
    assert any(e["kind"] == "msg_lost" for e in res.events)
    p = tmp_path / "lost.jsonl"
    write_jsonl(res.events, p)
    ix = TraceIndex(p)
    d = ix.events_slice(kinds="msg_lost", limit=1000)
    assert d["total"] > 0


# ---------- полосы жизни, contract_state, инварианты, панели ЛР3 ----------

def test_order_marks_use_event_ticks(idx):
    """Регрессия: отметки полосы жизни — время события, а не номер записи в трассе
    (было: в mark попадал индекс события, отметки уходили за конец прогона и все
    сегменты на экране рисованы серыми)."""
    st = idx.state_at(idx.t_end)
    signed = {}
    for e in idx.events:
        if e["kind"] == "contract_signed" and isinstance(e.get("contract"), dict):
            signed[str(e["contract"].get("order_id"))] = int(e["t"])
    checked = 0
    for o in st["orders"]:
        marks = o.get("marks") or []
        for m in marks:
            assert m["t"] <= idx.t_end, f"{o['id']}: отметка {m} за пределами прогона"
            if m["k"] == "contract":
                assert m["t"] == signed[o["id"]]
                checked += 1
    assert checked, "нет заказов с отметкой назначения"


def test_order_marks_not_duplicated_by_contract_state(run_result, tmp_path_factory):
    """contract_state и delivery одним тактом дают одну отметку, а не две."""
    p = tmp_path_factory.mktemp("cs") / "run.jsonl"
    write_jsonl(run_result.events, p)
    ix = TraceIndex(p)
    st = ix.state_at(ix.t_end)
    for o in st["orders"]:
        marks = o.get("marks") or []
        keys = [(m["t"], m["k"]) for m in marks]
        assert len(keys) == len(set(keys)), f"{o['id']}: повтор отметок {keys}"


def test_contract_state_only_trace(tmp_path):
    """Грамота, известная только из событий contract_state, видна в состоянии и в заказах."""
    recs = [
        {"t": 0, "kind": "run_start", "scenario": "x", "mechanism": "cnp", "seed": 1, "t_end": 6,
         "config": {"ticks_per_day": 24, "treasury": 10, "artels": [{"id": "a1"}],
                    "places": [], "roads": []}},
        {"t": 1, "kind": "order_published", "created": 1,
         "order": {"id": "o1", "product": "bread", "qty": 2, "dest": "izumrudsk",
                   "created": 1, "deadline": 5}},
        {"t": 2, "kind": "contract_state", "contract": "c1", "order": "o1",
         "contractor": "a1", "state": "active"},
        {"t": 4, "kind": "contract_state", "contract": "c1", "order": "o1",
         "contractor": "a1", "state": "delivered"},
    ]
    p = tmp_path / "cs.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    ix = TraceIndex(p)
    end = ix.state_at(6)
    assert [c["state"] for c in end["contracts"]] == ["delivered"]
    o = next(o for o in end["orders"] if o["id"] == "o1")
    assert o["state"] == "delivered"
    assert [m["k"] for m in o["marks"]] == ["contract", "delivered"]


def test_events_slice_filter_by_what(idx):
    """Фильтр what — подвид action (для панелей ЛР3 и ленты ЛР4)."""
    d = idx.events_slice(kinds="action", what="sell", limit=1000)
    assert d["total"] > 0
    assert all(e.get("what") == "sell" for e in d["events"])
    assert idx.events_slice(kinds="action", what="нет_такого", limit=10)["total"] == 0


def test_invariants_report_clean(idx):
    """На чистой трассе ЛР2 инвариантов ЛР4 нет."""
    inv = idx.invariants_report()
    assert inv["total"] == 0 and inv["violations"] == []
    assert idx.invariants_report() is inv  # кэш


def test_invariants_report_broken(tmp_path):
    """Синтетическая трасса с двумя действующими грамотами на заказ ловится."""
    recs = [
        {"t": 0, "kind": "run_start", "scenario": "x", "mechanism": "cnp", "seed": 1, "t_end": 4,
         "config": {}},
        {"t": 1, "kind": "contract_signed",
         "contract": {"id": "c1", "order_id": "o1", "contractor": "a1"}},
        {"t": 2, "kind": "contract_signed",
         "contract": {"id": "c2", "order_id": "o1", "contractor": "a2"}},
    ]
    p = tmp_path / "bad.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    inv = TraceIndex(p).invariants_report()
    assert inv["total"] >= 1 and inv["by"].get("single_executor", 0) >= 1
    v = inv["violations"][0]
    assert set(v) == {"t", "invariant", "agents", "detail"}


def _conflict_recipes(t, kind, **kw):
    base = {"t": t, "kind": kind}
    base.update(kw)
    return base


def test_conflict_report_hidden_for_lr2(idx):
    """Трасса ЛР2 без конфликта: панели ЛР3 скрыты (репутация off, парома нет)."""
    c = idx.conflict_report()
    assert c["reputation"]["mode"] == "off"
    assert c["ferry"] == [] and c["sanctions"] == [] and c["norms"] == []


def test_conflict_report_reputation_series(tmp_path):
    """Ряд репутации: рост после сдачи в срок, падение после срыва; точки ряда —
    по тактам с исходами и суточным границам. E=(r+1)/(r+s+2) считается явно."""
    cfg = {"ticks_per_day": 24, "treasury": 0, "artels": [{"id": "a1"}],
           "conflict": {"reputation": {"mode": "central", "lambda": 0.0, "e_min": 0.45}}}
    recs = [
        {"t": 0, "kind": "run_start", "scenario": "x", "mechanism": "cnp", "seed": 1, "t_end": 30,
         "config": cfg},
        {"t": 2, "kind": "delivery", "contract": "c1", "order": "o1", "contractor": "a1", "late": 0},
        {"t": 5, "kind": "action", "what": "contract_failed", "order": "o2", "contractor": "a1"},
    ]
    p = tmp_path / "rep.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    ix = TraceIndex(p)
    rep = ix.conflict_report()["reputation"]
    assert rep["mode"] == "central" and rep["exact"] is True and rep["e_min"] == 0.45
    assert rep["ticks"] == [2, 5, 24]
    s = rep["series"]["a1"]
    assert s[0] == round(2 / 3, 4)          # r=1, s=0
    assert s[1] == 0.5                      # r=1, s=1
    assert s[2] == 0.5                      # забывание с lambda=0 ничего не меняет


def test_conflict_report_reputation_decay_and_gossip(tmp_path):
    """Забывание суточное: при lambda>0 E(24) считается после умножения r, s на e^-λ;
    gossip-режим помечается как приближение."""
    cfg = {"ticks_per_day": 24, "treasury": 0,
           "artels": [{"id": "a1"}],
           "conflict": {"reputation": {"mode": "gossip", "lambda": 0.1, "e_min": 0.45}}}
    recs = [
        {"t": 0, "kind": "run_start", "scenario": "x", "mechanism": "cnp", "seed": 1, "t_end": 26,
         "config": cfg},
        {"t": 2, "kind": "delivery", "contract": "c1", "order": "o1", "contractor": "a1", "late": 0},
    ]
    p = tmp_path / "g.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    rep = TraceIndex(p).conflict_report()["reputation"]
    assert rep["mode"] == "gossip" and rep["exact"] is False
    assert rep["ticks"][-1] == 24
    r1 = math.exp(-0.1)
    assert rep["series"]["a1"][-1] == round((r1 + 1) / (r1 + 2), 4)


def test_conflict_report_ferry_norms_grain(tmp_path):
    """Паром, нормы/санкции и цена зерна извлекаются из событий; не-зерно не попадает."""
    cfg = {"ticks_per_day": 24, "treasury": 0, "artels": [{"id": "a1"}],
           "places": [{"id": "zernovka", "kind": "village", "raw": "grain"},
                      {"id": "lesnoe", "kind": "village", "raw": "logs"}],
           "conflict": {"reputation": {"mode": "off"}}}
    recs = [
        {"t": 0, "kind": "run_start", "scenario": "x", "mechanism": "cnp", "seed": 1, "t_end": 10,
         "config": cfg},
        {"t": 1, "kind": "action", "agent": "ferry", "what": "ferry_grant", "cart": "a1",
         "waited": 3, "mode": "fifo"},
        {"t": 2, "kind": "action", "agent": "ferry", "what": "queue_yield", "seller": "a2",
         "buyer": "a1", "fee": 6},
        {"t": 3, "kind": "action", "agent": "ferry", "what": "toll", "cart": "a1", "amount": 4},
        {"t": 4, "kind": "violation", "norm": "n1", "agent": "a1", "detector": "registry",
         "detail": {"order": "o1"}},
        {"t": 4, "kind": "action", "agent": "judge", "what": "sanction", "subject": "a1",
         "norm": "n1", "fine": 20, "ban_until": 52},
        {"t": 5, "kind": "action", "agent": "a2", "what": "ban_block", "order": "o2"},
        {"t": 6, "kind": "action", "agent": "elder_zernovka", "what": "sell", "buyer": "a1",
         "good": "grain", "qty": 6, "price": 2},
        {"t": 7, "kind": "action", "agent": "elder_lesnoe", "what": "sell", "buyer": "a1",
         "good": "logs", "qty": 4, "price": 1},
        {"t": 8, "kind": "action", "agent": "m1", "what": "neg_deal", "seller": "elder_zernovka",
         "price": 3, "rounds": 1},
        {"t": 9, "kind": "action", "agent": "m1", "what": "neg_deal", "seller": "elder_lesnoe",
         "price": 5, "rounds": 2},
    ]
    p = tmp_path / "f.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    c = TraceIndex(p).conflict_report()
    assert c["ferry"] == [{"t": 1, "cart": "a1", "waited": 3, "mode": "fifo"}]
    assert c["ferry_yields"] == [{"t": 2, "seller": "a2", "buyer": "a1", "fee": 6}]
    assert c["ferry_tolls"] == [{"t": 3, "cart": "a1", "amount": 4}]
    assert c["norms"] == [{"t": 4, "norm": "n1", "agent": "a1", "detector": "registry",
                           "detail": {"order": "o1"}}]
    assert c["sanctions"] == [{"t": 4, "subject": "a1", "norm": "n1", "fine": 20, "ban_until": 52}]
    assert c["blocks"] == [{"t": 5, "agent": "a2", "order": "o2", "kind": "ban_block"}]
    # зерно: sell и торг у старосты зерновой деревни; брёвна и их торг не попадают
    assert c["grain"] == [
        {"t": 6, "price": 2, "qty": 6, "who": "elder_zernovka", "what": "sell"},
        {"t": 8, "price": 3, "qty": None, "who": "m1", "what": "neg_deal"},
    ]
