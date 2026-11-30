"""S9: отказ центра при приказной хартии — без защиты заказы простаивают, деградация
переводит артели на самоорганизацию (временный координатор по наименьшему id).
"""
from izumrudsk.config import load_scenario
from izumrudsk.invariants import check as check_invariants
from izumrudsk.mechanisms.defense.degradation import DegradationDefense, outage_metrics
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL, MECHANISMS

START, END = 24, 48
THRESHOLD = 12
DEG = {"degradation": {"magistrate_silence": THRESHOLD}}
ATTACK = [{"id": "s9_magistrate_down", "target": "magistrate", "start": START, "end": END}]


def run(attacks=(), defenses=None, over=None, mechanism="central", seed=1):
    ov = {"attacks": list(attacks), "invariants": {"check": True}}
    if defenses:
        ov["defenses"] = defenses
    ov.update(over or {})
    return Simulation(load_scenario(FAIR_SMALL, ov), mechanism, seed).run()


def plain(res):
    return {k: v for k, v in res.metrics.items() if k != "resilience"}


def defense_events(res, name=None):
    return [e for e in res.events if e["kind"] == "defense" and (name is None or e["name"] == name)]


def test_magistrate_down_damages_without_defense():
    clean = run()
    atk = run(ATTACK)
    # молчащий магистрат ничего не публикует и не отвечает в окне отказа
    assert not [e for e in atk.events if e["kind"] == "order_published" and START <= e["t"] < END]
    assert not [e for e in atk.events if e["kind"] == "msg_sent" and e["sender"] == "magistrate"
                and START <= e["t"] < END]
    # заказы окна публикуются только после возвращения центра
    late_published = [e for e in atk.events if e["kind"] == "order_published"
                      and START <= e["created"] < END and e["t"] >= END]
    assert late_published
    assert outage_metrics(atk.events, START, END)["on_time"] < outage_metrics(clean.events, START, END)["on_time"]
    assert defense_events(atk) == []
    assert check_invariants(atk.events) == []


def test_degradation_elects_coordinator_and_works():
    atk = run(ATTACK, DEG)
    no_def = run(ATTACK)
    d = defense_events(atk, "degradation")
    elect = next(e for e in d if "самоорганизация" in e["detail"])
    assert elect["t"] == START + THRESHOLD
    assert "координатор a1" in elect["detail"]  # наименьший id
    # координатор ведёт механизм через шину: запросы статуса и назначения от a1
    asks = [e for e in atk.events if e["kind"] == "msg_sent" and e["sender"] == "a1"
            and e["content"].get("ask") in ("status", "assign") and elect["t"] <= e["t"] < END]
    assert asks
    signed = [e for e in atk.events if e["kind"] == "contract_signed" and elect["t"] <= e["t"] < END]
    assert signed  # работа идёт, пока центра нет
    w_atk = outage_metrics(atk.events, START, END)
    assert w_atk["on_time"] > outage_metrics(no_def.events, START, END)["on_time"]
    assert check_invariants(atk.events) == []


def test_coordinator_publishes_pending_and_expires_stale():
    atk = run(ATTACK, DEG)
    # заказы, созданные в тишине, публикует координатор (событие позже начала тишины)
    pending = [e for e in atk.events if e["kind"] == "order_published"
               and START <= e["created"] < START + THRESHOLD]
    assert pending and all(e["t"] >= START + THRESHOLD for e in pending)
    # просроченные снимает координатор от своего имени
    expired = [e for e in atk.events if e.get("what") == "order_expired" and e.get("agent") == "a1"]
    assert expired
    assert all(START + THRESHOLD <= e["t"] < END for e in expired)


def test_recovery_returns_coordination_to_magistrate():
    atk = run(ATTACK, DEG)
    d = defense_events(atk, "degradation")
    assert any("прекращена" in e["detail"] for e in d) and d[-1]["t"] == END
    a1 = next(a for a in Simulation(load_scenario(FAIR_SMALL), "central", 1).artels if a.id == "a1")
    sim = Simulation(load_scenario(FAIR_SMALL, {"attacks": ATTACK, "defenses": DEG}), "central", 1)
    sim.run()
    a1 = next(a for a in sim.artels if a.id == "a1")
    assert not hasattr(a1.behaviour, "manager")  # композит снят, поведение артели обычное
    # после возвращения магистрат снова публикует заказы сам
    after = [e for e in atk.events if e["kind"] == "order_published" and e["t"] > END]
    assert after


def test_silence_below_threshold_keeps_magistrate():
    """Молчание короче порога — самоорганизация не включается (нет ложной замены центра)."""
    short = [{"id": "s9_magistrate_down", "target": "magistrate", "start": START, "end": START + 4}]
    res = run(short, DEG)
    assert defense_events(res) == []


def test_self_organization_works_for_other_mechanisms():
    """Координатор ведёт любой активный механизм (для cnp/vickrey/board/random — «работа с доски»)."""
    for mech in ["cnp", "board", "vickrey", "random"]:
        res = run(ATTACK, DEG, mechanism=mech)
        deg = defense_events(res, "degradation")
        assert len(deg) == 2  # выбор координатора + возврат центра
        signed = [e for e in res.events if e["kind"] == "contract_signed"
                  and START + THRESHOLD <= e["t"] < END]
        assert signed, mech
        assert check_invariants(res.events) == [], mech


def test_no_false_triggers_and_no_metric_change():
    for mech in MECHANISMS:
        clean = run(mechanism=mech)
        deg = run(defenses=DEG, mechanism=mech)
        assert defense_events(deg) == []
        assert plain(deg) == plain(clean)


def test_determinism_with_attack_and_defense(tmp_path):
    over = {"bus.p_loss": 0.1, "defenses": DEG}
    p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    Simulation(load_scenario(FAIR_SMALL, {"attacks": ATTACK, **over}), "central", 7, p1).run()
    Simulation(load_scenario(FAIR_SMALL, {"attacks": ATTACK, **over}), "central", 7, p2).run()
    assert p1.read_bytes() == p2.read_bytes()
