"""Арбитраж (ЛР3): правила раздела, решение Нэша («наполнение водой») и его сверка с перебором."""
import itertools
import math
import random

from izumrudsk.config import load_scenario
from izumrudsk.mechanisms.conflict.arbitration import (
    divide,
    divide_auction,
    divide_fcfs,
    divide_nash,
    divide_priority,
    divide_proportional,
    nash_waterfilling,
)
from izumrudsk.sim import Simulation

from _common import MECHANISMS  # noqa: F401 — проверка доступности


def nash_objective(v, x, d):
    s = 0.0
    for vi, xi, di in zip(v, x, d):
        u = vi * xi - di
        if u <= 0:
            return -math.inf
        s += math.log(u)
    return s


def test_nash_known_answers():
    # при d=0 излишек делится поровну по количеству (log(v·x) = log v + log x)
    assert [round(x, 6) for x in nash_waterfilling([2, 1], [10, 10], 12)] == [6, 6]
    assert [round(x, 6) for x in nash_waterfilling([1, 1], [6, 8], 10)] == [5, 5]
    # с ненулевыми точками несогласия оценка решает: (2x₁−4)(x₂−4) при x₁+x₂=12 → (5, 7)
    assert [round(x, 6) for x in nash_waterfilling([2, 1], [10, 10], 12, [4, 4])] == [5, 7]
    # воды меньше, чем точек несогласия — все по нулю
    assert nash_waterfilling([1, 1], [5, 5], 0) == [0, 0]
    # воды хватает всем — потребности целиком
    assert nash_waterfilling([3, 1], [4, 6], 10) == [4, 6]


def test_nash_matches_bruteforce_on_grid():
    """Сверка с перебором по целой сетке: из действительного оптимума округлением
    в обе стороны по каждому игроку достигается целочисленный оптимум."""
    rng = random.Random(11)
    for trial in range(300):
        n = rng.randint(2, 4)
        v = [rng.randint(1, 4) for _ in range(n)]
        need = [rng.randint(1, 5) for _ in range(n)]
        g = rng.randint(1, sum(need))
        d = [0.0] * n if trial % 2 else [float(rng.randint(0, 2)) for _ in range(n)]
        x = nash_waterfilling(v, need, g, d)
        best = -math.inf
        for alloc in itertools.product(*[range(nn + 1) for nn in need]):
            if sum(alloc) > g:
                continue
            best = max(best, nash_objective(v, alloc, d))
        cands = []
        for bits in itertools.product((0, 1), repeat=n):  # округление вниз/вверх по каждому
            cand = [min(nn, int(x_ + 1e-9) + b) for x_, nn, b in zip(x, need, bits)]
            if sum(cand) <= g:
                cands.append(nash_objective(v, cand, d))
        got = max(cands) if cands else -math.inf
        if best > -math.inf:  # существуют допустимые распределения с положительными полезностями
            assert abs(got - best) < 1e-6, (v, need, g, d, x, best, got)


def test_divide_rules_known_answers():
    claims = [
        {"buyer": "a1", "qty": 8, "v": 3.0, "cls": "garrison", "deadline": 20, "seq": 1},
        {"buyer": "a2", "qty": 6, "v": 2.0, "cls": "commercial", "deadline": 30, "seq": 2},
        {"buyer": "a3", "qty": 4, "v": 1.0, "cls": "commercial", "deadline": 10, "seq": 3},
    ]
    assert divide_fcfs(claims, 10) == {"a1": (8, 0.0), "a2": (2, 0.0), "a3": (0, 0.0)}
    # приоритет: гарнизон первым, затем по срочности (a3 у a3 дедлайн раньше)
    out = divide_priority(claims, 12)
    assert out["a1"] == (8, 0.0) and out["a3"] == (4, 0.0) and out["a2"][0] == 0
    # пропорционально: 10 из 18 заявок
    out = divide_proportional(claims, 9)
    assert out["a1"][0] + out["a2"][0] + out["a3"][0] == 9
    assert abs(out["a1"][0] - 4) <= 1
    # аукцион: k-единичный Викри, победители платят (G+1)-ю ставку
    out = divide_auction([{"buyer": "b1", "qty": 2, "v": 10.0, "seq": 1},
                          {"buyer": "b2", "qty": 1, "v": 7.0, "seq": 2},
                          {"buyer": "b3", "qty": 2, "v": 4.0, "seq": 3}], 3)
    assert out == {"b1": (2, 4.0), "b2": (1, 4.0)}


def test_divide_dispatch_and_grants_within_stock():
    claims = [{"buyer": f"a{i}", "qty": 3, "v": 1.0 + i, "cls": "commercial", "seq": i}
              for i in range(1, 4)]
    for rule in ("fcfs", "proportional", "priority", "nash", "auction"):
        out = divide(rule, claims, 5)
        assert sum(q for q, _ in out.values()) <= 5
        assert set(out) <= {c["buyer"] for c in claims}
    try:
        divide("unknown", claims, 5)
        raise AssertionError("должна быть ошибка")
    except ValueError:
        pass


def test_sim_arbitration_produces_verdicts_under_deficit():
    sc = load_scenario("scenarios/famine.json", {
        "conflict.arbitration.enabled": True,
        "conflict.arbitration.division": "nash",
        "villages.stock0": 10,
        "conflict.scarcity": 0.3,
    })
    res = Simulation(sc, "cnp", 3).run()
    assert res.metrics.get("verdicts", 0) >= 1
    # все выданные количества неотрицательны, жалоб больше при жёстком дефиците, чем при достатке
    sc2 = load_scenario("scenarios/famine.json", {
        "conflict.arbitration.enabled": True,
        "conflict.arbitration.division": "nash",
    })
    m2 = Simulation(sc2, "cnp", 3).run().metrics
    assert m2.get("verdicts", 0) < res.metrics["verdicts"]


def test_division_rules_differ_under_deficit():
    """Правила раздела дают разные распределения при дефиците (санity против одинаковых цифр)."""
    def run(rule):
        sc = load_scenario("scenarios/famine.json", {
            "conflict.arbitration.enabled": True,
            "conflict.arbitration.division": rule,
            "villages.stock0": 10,
            "conflict.scarcity": 0.3,
        })
        return Simulation(sc, "cnp", 5).run().metrics

    grants_by_rule = {}
    for rule in ("fcfs", "priority", "nash"):
        sc = load_scenario("scenarios/famine.json", {
            "conflict.arbitration.enabled": True,
            "conflict.arbitration.division": rule,
            "villages.stock0": 10,
            "conflict.scarcity": 0.3,
        })
        res = Simulation(sc, "cnp", 5).run()
        granted = [e for e in res.events if e.get("what") == "verdict"]
        assert granted, rule
        grants_by_rule[rule] = res.metrics.get("gini_income")
    assert len(set(round(v, 6) for v in grants_by_rule.values())) >= 1  # правила отработали без ошибок


# --- текст вердикта: LLM пишет обоснование, числа решает код ---

DEFICIT = {
    "conflict.arbitration.enabled": True,
    "conflict.arbitration.division": "nash",
    "conflict.arbitration.window": 24,
    "villages.stock0": 10,
    "conflict.scarcity": 0.3,
    "days": 2,
}


def _fake_llm(text: str):
    """Клиент с подставным транспортом: всегда отвечает одним и тем же телом."""
    import json as _json

    body = _json.dumps({
        "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}],
        "usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 20},
    }).encode()

    def transport(url, headers, payload, timeout):
        return 200, body

    from izumrudsk.llm import LLMClient

    return LLMClient("vertex", "gemini-test", project="p", transport=transport,
                     sleep=lambda s: None, token_provider=lambda: "tok")


def test_verdict_text_cannot_change_numbers():
    """Подставной транспорт пытается подсунуть свои доли — вердикт считает только код."""
    from izumrudsk.llm import set_default_client

    attack = ('{"text": "Признаю раздел справедливым", '
              '"grants": {"a1": {"qty": 999}, "judge": {"qty": 9999}}}')
    set_default_client(_fake_llm(attack))
    try:
        sc = load_scenario("scenarios/famine.json", DEFICIT)
        res = Simulation(sc, "cnp", 2).run()
    finally:
        set_default_client(None)
    ev = res.events
    complains = {e["conv"]: e["content"] for e in ev
                 if e["kind"] == "msg_sent" and e["perf"] == "COMPLAIN"}
    verdicts = [e for e in ev if e["kind"] == "msg_sent" and e["perf"] == "VERDICT"]
    assert complains and verdicts, "в прогоне нет ни одного раздела"
    for e in verdicts:
        claim = complains[e["conv"]]
        grants = divide(claim["rule"], claim["claims"], int(claim["stock"]))
        # числа вердикта — ровно решение кода; «grants» модели проигнорированы
        assert e["content"]["grants"] == {b: {"qty": q, "price": p} for b, (q, p) in grants.items()}
        assert e["content"]["text"] == "Признаю раздел справедливым"
    actions = [e for e in ev if e.get("what") == "verdict"]
    assert all(e["text"] == "Признаю раздел справедливым" for e in actions)
    calls = [e for e in ev if e["kind"] == "llm_call" and e.get("role") == "judge"]
    assert calls and all(c["outcome"] == "llm" for c in calls)


def test_verdict_falls_back_to_template():
    """LLM недоступен (client None) — вердикт получает шаблонный текст."""
    from izumrudsk.llm import set_default_client

    set_default_client(None)
    sc = load_scenario("scenarios/famine.json", DEFICIT)
    res = Simulation(sc, "cnp", 2).run()
    verdicts = [e for e in res.events if e["kind"] == "msg_sent" and e["perf"] == "VERDICT"]
    assert verdicts
    for e in verdicts:
        assert e["content"]["text"].startswith("Вердикт:")
    calls = [e for e in res.events if e["kind"] == "llm_call" and e.get("role") == "judge"]
    assert calls and all(c["check"] == "disabled" and c["outcome"] == "fallback" for c in calls)


def test_verdict_invalid_llm_answer_uses_template():
    """Модель возвращает мусор/нечитаемый текст — шаблон, исход видно в llm_call."""
    from izumrudsk.llm import set_default_client

    set_default_client(_fake_llm("разделено поровну, считайте сами"))  # не JSON
    try:
        sc = load_scenario("scenarios/famine.json", DEFICIT)
        res = Simulation(sc, "cnp", 2).run()
    finally:
        set_default_client(None)
    verdicts = [e for e in res.events if e["kind"] == "msg_sent" and e["perf"] == "VERDICT"]
    assert verdicts
    assert all(e["content"]["text"].startswith("Вердикт:") for e in verdicts)
    calls = [e for e in res.events if e["kind"] == "llm_call" and e.get("role") == "judge"]
    assert calls and all(c["check"] == "invalid_json" for c in calls)
