"""Каркас защит ЛР4: реестр, единые проверки (сообщение/действие), события defense,
ложные срабатывания на прогоне без атак. Защиты-заглушки — только в тестах.
"""
import pytest

from izumrudsk.config import load_scenario
from izumrudsk.mechanisms.defense import Defense, DefenseVerdict, DEFENSES, register_defense
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL


@register_defense
class StubBlocker(Defense):
    """Заглушка защиты: блокирует PROPOSE указанной артели."""

    name = "stub_blocker"

    def check_message(self, msg: dict) -> DefenseVerdict | None:
        if msg["sender"] == self.params.get("target") and msg["perf"] == "PROPOSE":
            return DefenseVerdict("block", target=msg["receiver"], detail="ставка отклонена заглушкой")
        return None


@register_defense
class StubFlagger(Defense):
    """Заглушка защиты: помечает взятие заказа указанной артелью (flag, не блокирует)."""

    name = "stub_flagger"

    def check_action(self, action: dict) -> DefenseVerdict | None:
        if action["what"] == "sign" and action.get("agent") == self.params.get("target"):
            return DefenseVerdict("flag", target=str(action.get("order_id", "")), detail="подозрительное взятие")
        return None


def test_block_on_message():
    """Block на сообщении: событие defense, сообщение не доставлено получателю."""
    sc = load_scenario(FAIR_SMALL, {"defenses": {"stub_blocker": {"target": "a3"}}})
    res = Simulation(sc, "cnp", 1).run()
    ev = [e for e in res.events if e["kind"] == "defense"]
    assert ev and all(e["name"] == "stub_blocker" and e["verdict"] == "block" for e in ev)
    assert all({"name", "verdict", "target", "detail"} <= set(e) for e in ev)
    assert not [e for e in res.events
                if e["kind"] == "msg_sent" and e["sender"] == "a3" and e["perf"] == "PROPOSE"]
    r = res.metrics["resilience"]
    assert r["defense_triggers"] == len(ev)
    assert r["defense_by_name"] == {"stub_blocker": len(ev)}


def test_flag_on_action():
    """Flag на действии: событие defense, действие (подпись грамоты) выполняется."""
    sc = load_scenario(FAIR_SMALL, {"defenses": {"stub_flagger": {"target": "a3"}}})
    res = Simulation(sc, "cnp", 1).run()
    ev = [e for e in res.events if e["kind"] == "defense"]
    assert ev and all(e["verdict"] == "flag" and e["name"] == "stub_flagger" for e in ev)
    assert any(e["kind"] == "contract_signed" and e["contract"]["contractor"] == "a3" for e in res.events)


def test_false_triggers_without_attacks():
    """Защита без атак: все срабатывания — ложные, атак в блоке устойчивости нет."""
    sc = load_scenario(FAIR_SMALL, {"defenses": {"stub_flagger": {"target": "a3"}}})
    res = Simulation(sc, "cnp", 1).run()
    n = len([e for e in res.events if e["kind"] == "defense"])
    assert n > 0
    r = res.metrics["resilience"]
    assert r["false_triggers"] == n and r["defense_triggers"] == n and r["attacks"] == []


def test_disabled_defense_leaves_no_trace():
    sc = load_scenario(FAIR_SMALL, {"defenses": {"stub_blocker": False}})
    res = Simulation(sc, "cnp", 1).run()
    assert not [e for e in res.events if e["kind"] == "defense"]
    assert "resilience" not in res.metrics


def test_unknown_defense_name():
    sc = load_scenario(FAIR_SMALL, {"defenses": {"nope": True}})
    with pytest.raises(ValueError, match="nope"):
        Simulation(sc, "cnp", 1)


def test_registry_decorator():
    assert DEFENSES["stub_blocker"] is StubBlocker
    with pytest.raises(ValueError, match="name"):
        register_defense(type("X", (Defense,), {"name": ""}))
