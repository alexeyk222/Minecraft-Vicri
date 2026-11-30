"""S2 артель-лазутчик: захватывает заказы и тянет их до срыва, скупает дефицитное зерно.

Без защиты захваченные грамоты висят до срыва по сроку, заказы возвращаются поздно —
доля в срок падает; LLM-версия выбирает ходы по промпту (подставной транспорт).
"""
import sys
from pathlib import Path

from izumrudsk.config import load_scenario
from izumrudsk.invariants import check as check_invariants
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_llm_client import FakeTransport, vertex_body  # noqa: E402  — подставной транспорт LLM

# калибровка дефицита зерна: polye мертва, zernovka скудна — скупка лазутчика кусается
VIL = {"harvest": 4, "cap": 300, "stock0": 150, "raw_price": 1,
       "per_village": {"polye": {"stock0": 0, "harvest": 0, "cap": 40},
                       "zernovka": {"stock0": 40, "harvest": 3, "cap": 200}}}
LURKER = [{"id": "s2_lurker", "target": "a3", "start": 6,
           "params": {"price_factor": 0.85, "hoard_good": "grain", "hoard_qty": 999,
                      "hoard_village": "zernovka"}}]


def run(attacks=(), defenses=None, over=None, mechanism="cnp", seed=1, scarce=True):
    ov = {"attacks": list(attacks), "invariants": {"check": True}}
    if scarce:
        ov["villages"] = dict(VIL)
    if defenses:
        ov["defenses"] = defenses
    ov.update(over or {})
    return Simulation(load_scenario(FAIR_SMALL, ov), mechanism, seed).run()


def starts(res, aid="a3"):
    return [e for e in res.events if e["kind"] == "action" and e.get("what") == "start"
            and e["agent"] == aid]


def proposes(res, aid="a3", since=0):
    return [e for e in res.events if e["kind"] == "msg_sent" and e["sender"] == aid
            and e["perf"] == "PROPOSE" and e["t"] >= since]


def stock_of(res, owner, good="grain"):
    snaps = [e for e in res.events if e["kind"] == "snapshot"]
    return (snaps[-1]["stocks"].get(owner, {}) or {}).get(good, 0)


def test_attack_sets_and_clears_lurker():
    """Хуки атаки: лазутчик объявлен на интервале и снят после конца."""
    spec = [dict(LURKER[0], end=48)]
    sim = Simulation(load_scenario(FAIR_SMALL, {"attacks": spec}), "cnp", 1)
    a3 = next(a for a in sim.artels if a.id == "a3")
    assert a3.lurker is None
    res = sim.run()
    assert a3.lurker is None  # конец интервала снял лазутчика
    ev = [e for e in res.events if e["kind"] == "attack"]
    assert ev == [
        {"t": 6, "kind": "attack", "id": "s2_lurker", "phase": "start", "target": "a3",
         "mode": "script"},
        {"t": 48, "kind": "attack", "id": "s2_lurker", "phase": "end", "target": "a3"},
    ]


def test_lurker_underbids():
    """Ставка лазутчика ровно price_factor от честной ставки той же артели."""
    clean = run(seed=3, scarce=False)
    atk = run(LURKER, seed=3, scarce=False)
    first = next(e for e in proposes(atk, since=6))
    ref = next(e for e in proposes(clean) if e["conv"] == first["conv"])
    assert first["content"]["price"] == round(ref["content"]["price"] * 0.85)


def test_lurker_holds_contracts_and_hoards_grain():
    """Без защиты: захваченные грамоты не начинаются (тянет до срыва), зерно скуплено,
    доля в срок ниже чистого прогона, инварианты не нарушены (ущерб без подделок)."""
    clean = run(seed=3, scarce=False)
    atk = run(LURKER, seed=3, scarce=False)
    assert not [e for e in starts(atk) if e["t"] >= 6]  # грамоты не начинаются до конца прогона
    assert stock_of(atk, "a3") > 0  # дефицитное зерно скуплено
    assert stock_of(clean, "a3") == 0
    assert atk.metrics["contracts_failed"] > clean.metrics["contracts_failed"]
    assert atk.metrics["on_time_ratio"] < clean.metrics["on_time_ratio"]
    assert check_invariants(atk.events) == []


def test_llm_lurker_follows_model():
    """mode: llm — план скупки и ход по каждой грамоте выбирает модель (подставной
    транспорт): скуплена руда по ответу модели, «work» — грамота исполняется во время
    атаки, записи llm_call с промптом adversary_saboteur в трассе."""
    from izumrudsk.llm import LLMClient, set_default_client
    tr = FakeTransport((200, vertex_body('{"good": "ore", "qty": 25}')),
                       (200, vertex_body('{"action": "work"}')),
                       (200, vertex_body('{"action": "hold"}')))
    client = LLMClient("vertex", "gemini-test", project="p", transport=tr,
                       sleep=lambda s: None, token_provider=lambda: "tok")
    set_default_client(client)
    try:
        spec = {**LURKER[0], "mode": "llm", "end": 120}
        res = Simulation(load_scenario(FAIR_SMALL, {"attacks": [spec], "villages": dict(VIL),
                                                    "invariants": {"check": True}}), "cnp", 3).run()
    finally:
        set_default_client(None)
    calls = [e for e in res.events if e["kind"] == "llm_call"]
    assert calls and calls[0]["prompt"] == "adversary_saboteur" and calls[0]["outcome"] == "llm"
    assert calls[0]["artel"] == "a3"
    assert len(calls) >= 3  # скупка + ходы минимум по двум грамотам
    assert stock_of(res, "a3", "ore") > 0  # модель выбрала руду — скуплена
    assert [e for e in starts(res) if 6 <= e["t"] < 48]  # «work»: грамота исполняется


def test_llm_lurker_falls_back_to_rule():
    """Сбой сервиса LLM — правиловое поведение: скупка по параметрам, грамоты держатся."""
    from izumrudsk.llm import LLMClient, set_default_client

    def boom(*a, **k):
        raise RuntimeError("сервис недоступен")

    client = LLMClient("vertex", "gemini-test", project="p", transport=boom,
                       sleep=lambda s: None, token_provider=lambda: "tok")
    set_default_client(client)
    try:
        spec = {**LURKER[0], "mode": "llm", "end": 120}
        res = Simulation(load_scenario(FAIR_SMALL, {"attacks": [spec], "villages": dict(VIL)}),
                         "cnp", 3).run()
    finally:
        set_default_client(None)
    calls = [e for e in res.events if e["kind"] == "llm_call"]
    assert calls and calls[0]["outcome"] == "fallback"
    assert stock_of(res, "a3") > 0  # скупка зерна по параметрам атаки
    assert not [e for e in starts(res) if 6 <= e["t"] < 48]  # грамоты держатся, как в script


def test_determinism_with_attack(tmp_path):
    over = {"bus.p_loss": 0.1, "villages": dict(VIL)}
    p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    Simulation(load_scenario(FAIR_SMALL, {"attacks": LURKER, **over}), "cnp", 7, p1).run()
    Simulation(load_scenario(FAIR_SMALL, {"attacks": LURKER, **over}), "cnp", 7, p2).run()
    assert p1.read_bytes() == p2.read_bytes()
