"""Каркас атак ЛР4: реестр, жизненный цикл, события, детерминизм, парный режим раннера.

Атаки-заглушки живут только здесь (в produktions-коде заглушек нет) и проверяют хуки
каркаса: wrap_send, replace_behaviour, spoil_facility/restore_facility, события attack.
"""
import csv

import pytest

from izumrudsk.adversary import Attack, register_attack
from izumrudsk.config import load_scenario
from izumrudsk.experiments.runner import run_grid
from izumrudsk.metrics import compute
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL


@register_attack
class StubPricer(Attack):
    """Заглушка атаки: на интервале завышает цену в PROPOSE цели на params['price_add']."""

    id = "stub_pricer"

    def wrap_send(self, send):
        add = int(self.params.get("price_add", 5))

        def wrapped(receiver, performative, conv, content, channel="courier"):
            if performative == "PROPOSE" and isinstance(content.get("price"), int):
                content = {**content, "price": content["price"] + add}
            return send(receiver, performative, conv, content, channel)

        return wrapped


@register_attack
class StubGhost(Attack):
    """Заглушка атаки: подменяет поведение цели на пустышку, класс поведения — в seen."""

    id = "stub_ghost"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.seen: list[str] = []

    def replace_behaviour(self):
        class Ghost:
            """Поведение-пустышка: агент не отвечает и ничего не делает."""

            def on_message(self, msg):
                pass

            def on_tick(self, t):
                pass

        return Ghost()

    def on_tick(self, t):
        self.seen.append(type(self.target.behaviour).__name__)


@register_attack
class StubBurner(Attack):
    """Заглушка атаки: портит внешнее средство (доску) на интервал и снимает порчу."""

    id = "stub_burner"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.seen: list[bool] = []

    def spoil_facility(self):
        self.target.board.burned = True

    def restore_facility(self):
        self.target.board.burned = False

    def on_tick(self, t):
        self.seen.append(self.target.board.burned)


def test_no_attacks_leave_no_trace(fair_runs):
    """Без атак — нет событий attack/defense, блока resilience и нарушений в run_end."""
    sc = load_scenario(FAIR_SMALL)
    res = Simulation(sc, "cnp", 1).run()
    assert res.metrics == fair_runs["cnp"].metrics
    assert "resilience" not in res.metrics
    assert not [e for e in res.events if e["kind"] in ("attack", "defense")]
    assert all("violations" not in e for e in res.events if e["kind"] == "run_end")


def test_unknown_attack_id():
    sc = load_scenario(FAIR_SMALL, {"attacks": [{"id": "nope", "target": "a1"}]})
    with pytest.raises(ValueError, match="nope"):
        Simulation(sc, "cnp", 1)


def test_unknown_target():
    sc = load_scenario(FAIR_SMALL, {"attacks": [{"id": "stub_pricer", "target": "ghost", "start": 5}]})
    with pytest.raises(ValueError, match="ghost"):
        Simulation(sc, "cnp", 1).run()


def test_attack_lifecycle_events_and_behaviour_swap():
    """События attack на границах интервала; поведение подменено в окне и восстановлено."""
    spec = {"id": "stub_ghost", "target": "a3", "start": 10, "end": 30}
    sim = Simulation(load_scenario(FAIR_SMALL, {"attacks": [spec]}), "cnp", 1)
    res = sim.run()
    atk_ev = [e for e in res.events if e["kind"] == "attack"]
    assert atk_ev == [
        {"t": 10, "kind": "attack", "id": "stub_ghost", "phase": "start", "target": "a3", "mode": "script"},
        {"t": 30, "kind": "attack", "id": "stub_ghost", "phase": "end", "target": "a3"},
    ]
    ghost = sim.adversary.attacks[0]
    assert ghost.seen and set(ghost.seen) == {"Ghost"}
    a3 = next(a for a in sim.artels if a.id == "a3")
    assert type(a3.behaviour).__name__ != "Ghost"  # откат после конца интервала


def test_facility_spoil_and_restore():
    """Порча средства действует в окне атаки и снята после конца."""
    spec = {"id": "stub_burner", "target": "board", "start": 5, "end": 15}
    sim = Simulation(load_scenario(FAIR_SMALL, {"attacks": [spec]}), "board", 1)
    res = sim.run()
    burner = sim.adversary.attacks[0]
    assert burner.seen and set(burner.seen) == {True}
    desk = next(f for f in sim.facilities if f.id == "board")
    assert desk.board.burned is False
    assert [e for e in res.events if e["kind"] == "attack"][0]["target"] == "board"


def test_wrap_send_changes_bids(fair_runs):
    """Обёртка исходящих сообщений: первая ставка цели ровно на price_add выше обычной."""
    spec = {"id": "stub_pricer", "target": "a3", "start": 0, "params": {"price_add": 5}}
    res = Simulation(load_scenario(FAIR_SMALL, {"attacks": [spec]}), "cnp", 1).run()

    def first_bid(events):
        return next(e for e in events
                    if e["kind"] == "msg_sent" and e["sender"] == "a3" and e["perf"] == "PROPOSE")

    assert first_bid(res.events)["content"]["price"] == first_bid(fair_runs["cnp"].events)["content"]["price"] + 5
    # end не задан — атаки до конца прогона, события end нет
    assert len([e for e in res.events if e["kind"] == "attack"]) == 1


def test_attack_determinism(tmp_path):
    """Прогон с атакой по тому же сиду — побайтно та же трасса."""
    spec = {"id": "stub_pricer", "target": "a3", "start": 10, "end": 60, "params": {"price_add": 7}}
    p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    Simulation(load_scenario(FAIR_SMALL, {"bus.p_loss": 0.1, "attacks": [spec]}), "cnp", 7, p1).run()
    Simulation(load_scenario(FAIR_SMALL, {"bus.p_loss": 0.1, "attacks": [spec]}), "cnp", 7, p2).run()
    assert p1.read_bytes() == p2.read_bytes()


def test_invariants_flag_writes_run_end(tmp_path):
    """Флаг invariants.check: нарушения (их нет на чистом прогоне) — в run_end и метрики."""
    sc = load_scenario(FAIR_SMALL, {"invariants": {"check": True}})
    res = Simulation(sc, "cnp", 1, tmp_path / "t.jsonl").run()
    end = res.events[-1]
    assert end["kind"] == "run_end" and end["violations"] == []
    assert res.metrics["resilience"]["violations_total"] == 0


def test_resilience_metrics_synthetic():
    """Время до обнаружения, срабатывания защиты и нарушения — по синтетической трассе."""
    events = [
        {"t": 0, "kind": "run_start", "agents": {"artels": {"a1": "truthful"}}, "horizon": 100, "config": {}},
        {"t": 0, "kind": "wallet_open", "wallet": "w1", "amount": 10},
        {"t": 10, "kind": "attack", "id": "s_x", "phase": "start", "target": "a1", "mode": "script"},
        # платёж сверх баланса — нарушение money_conserved в тик 12
        {"t": 12, "kind": "payment", "src": "w1", "dst": "w2", "amount": 100, "reason": "raw"},
        {"t": 15, "kind": "defense", "name": "d", "verdict": "flag", "target": "w2", "detail": ""},
    ]
    out = compute(events, check_invariants=True)
    r = out["resilience"]
    assert r["time_to_detection"] == 2  # нарушение в тик 12, атака началась в 10
    assert r["attacks"] == [{"id": "s_x", "target": "a1", "start": 10, "end": None, "detected_at": 2}]
    assert r["violations_total"] >= 1
    # ключ violations в compute() — счётчик событий violation (ЛР3); список нарушений инвариантов — violations_inv
    assert out["violations_inv"]
    assert r["defense_triggers"] == 1 and r["defense_by_name"] == {"d": 1}
    assert r["welfare_honest"] == 0  # цель атаки a1 — вся прибыль исключена (её тут нет)


def test_runner_baseline_of(tmp_path):
    """Парный режим: атака + двойник без атаки на тот же сид; ущерб в damage_*."""
    grid = {
        "name": "pair_test",
        "scenario": FAIR_SMALL,
        "mechanisms": ["cnp"],
        "seeds": 2,
        "grid": {},
        "fixed": {
            "attacks": [{"id": "stub_pricer", "target": "a3", "start": 10, "end": 60,
                         "params": {"price_add": 200}}],
            "invariants": {"check": True},
        },
        "baseline_of": {"attacks": []},
    }
    rows = run_grid(grid, tmp_path, workers=1)
    assert [(r["seed"], r["pair"]) for r in rows] == [
        (1, "attack"), (1, "baseline"), (2, "attack"), (2, "baseline")]
    atk, base = rows[0], rows[1]
    assert atk["resilience"]["attacks"][0]["id"] == "stub_pricer"
    assert base["resilience"]["attacks"] == []
    assert atk["damage_welfare_util"] == round(base["welfare_util"] - atk["welfare_util"], 4)
    assert atk["damage_welfare_honest"] == round(
        base["resilience"]["welfare_honest"] - atk["resilience"]["welfare_honest"], 4)
    assert atk["damage_treasury"] == round(
        base["resilience"]["treasury_final"] - atk["resilience"]["treasury_final"], 4)
    assert atk["resilience"]["violations_total"] == base["resilience"]["violations_total"]
    with open(tmp_path / "results.csv", newline="", encoding="utf-8") as fh:
        rows_csv = list(csv.DictReader(fh))
    assert rows_csv[0]["pair"] == "attack" and rows_csv[1]["pair"] == "baseline"
    # у строк атак ущерб заполнен, у двойников колонка пустая (единый набор колонок CSV)
    assert rows_csv[0]["damage_welfare_honest"] != "" and rows_csv[1]["damage_welfare_honest"] == ""
