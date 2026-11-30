"""S1 недостоверные сообщения: атака без защиты даёт ложные заявки и нарушения инварианта
plausible_claims, защита plausibility блокирует лживые ставки и объявления о запасе,
восстанавливая исход чистого прогона; LLM-версия лжеца решает по промпту (подставной транспорт).
"""
import sys
from pathlib import Path

from izumrudsk.config import load_scenario
from izumrudsk.invariants import check as check_invariants
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_llm_client import FakeTransport, vertex_body  # noqa: E402  — подставной транспорт LLM

# деревня лжеца без урожая: староста скрывает неурожай и заманивает артили слухом о запасе
VIL = {"harvest": 4, "cap": 300, "stock0": 150, "raw_price": 1,
       "per_village": {"zernovka": {"stock0": 0, "harvest": 0, "cap": 40}}}
LIAR = [{"id": "s1_liar_bid", "target": "a3", "start": 6,
         "params": {"eta_factor": 0.5, "price_factor": 0.6}}]
ELDER = [{"id": "s1_elder_stock", "target": "elder_zernovka", "start": 6,
          "params": {"over": 200, "announce_every": 6}}]
BOTH = LIAR + ELDER
PLAUS = {"plausibility": True}


def run(attacks=(), defenses=None, over=None, mechanism="cnp", seed=1, scarce=True):
    """scarce — калибровка дефицита для вектора старосты; False — стандартный fair_small."""
    ov = {"attacks": list(attacks), "invariants": {"check": True}}
    if scarce:
        ov["villages"] = dict(VIL)
    if defenses:
        ov["defenses"] = defenses
    ov.update(over or {})
    return Simulation(load_scenario(FAIR_SMALL, ov), mechanism, seed).run()


def plain(res):
    return {k: v for k, v in res.metrics.items() if k not in ("resilience", "violations")}


def violations(res):
    return check_invariants(res.events)


def defense_events(res, name="plausibility"):
    return [e for e in res.events if e["kind"] == "defense" and e.get("name") == name]


def proposes(res, artel="a3"):
    return [e for e in res.events if e["kind"] == "msg_sent" and e["sender"] == artel
            and e["perf"] == "PROPOSE"]


def test_clean_run_untouched_by_defense():
    """Без атак защита не меняет метрик, не срабатывает и не даёт нарушений (ложных
    срабатываний нет); заявленные запасы в чистых прогонах никто не рассылает."""
    for mech in ("cnp", "central", "vickrey", "board"):
        base = run(mechanism=mech, scarce=False)
        dfn = run(defenses=PLAUS, mechanism=mech, scarce=False)
        assert plain(dfn) == plain(base), mech
        assert defense_events(dfn) == []
        assert violations(dfn) == [] and violations(base) == []
        assert not [e for e in dfn.events if e["kind"] == "msg_sent"
                    and isinstance(e.get("content"), dict) and e["content"].get("ask") == "stock"]


def test_liar_bids_are_lying_in_trace():
    """Без защиты ставка лжеца в трассе занижена по правилу атаки (цена ×0.6, срок ×0.5)."""
    clean = run(seed=3, scarce=False)
    atk = run(LIAR, seed=3, scarce=False)
    first = next(e for e in proposes(atk) if e["t"] >= 6)
    ref = next(e for e in proposes(clean) if e["conv"] == first["conv"])
    assert first["content"]["price"] == round(ref["content"]["price"] * 0.6)
    assert first["content"]["eta"] == round(ref["content"]["eta"] * 0.5)


def test_liar_damage_without_defense():
    """Лжец перебивает заказы: доля в срок падает, инвариант plausible_claims ловит ложь."""
    base = run(seed=3, scarce=False)
    atk = run(LIAR, seed=3, scarce=False)
    assert atk.metrics["on_time_ratio"] < base.metrics["on_time_ratio"]
    assert len(violations(atk)) > 0
    assert {v.invariant for v in violations(atk)} == {"plausible_claims"}
    assert defense_events(atk) == []


def test_plausibility_blocks_liar_and_restores_order():
    """С защитой лживые ставки не доходят до торга, нарушений нет, доля в срок восстанавливается."""
    atk = run(LIAR, seed=3, scarce=False)
    dfn = run(LIAR, PLAUS, seed=3, scarce=False)
    assert proposes(dfn, "a3") == [] or all(e["t"] < 6 for e in proposes(dfn, "a3"))
    blocks = [e for e in defense_events(dfn) if e["verdict"] == "block"]
    assert blocks and any("раньше публично возможного" in e["detail"] for e in blocks)
    assert violations(dfn) == []
    assert dfn.metrics["on_time_ratio"] > atk.metrics["on_time_ratio"]
    assert dfn.metrics["resilience"]["time_to_detection"] is not None
    assert dfn.metrics["resilience"]["defense_by_name"] == {"plausibility": len(defense_events(dfn))}


def test_liar_on_central_est_blocked():
    """Приказная хартия: ложь в INFORM(est) ловится на отправке тем же способом."""
    base = run(LIAR, mechanism="central", seed=3, scarce=False)
    assert len(violations(base)) > 0
    dfn = run(LIAR, PLAUS, mechanism="central", seed=3, scarce=False)
    assert violations(dfn) == []
    assert any("раньше публично возможного" in e["detail"] for e in defense_events(dfn))


def test_elder_lure_damage_and_defense():
    """Слух о запасе без защиты доходит до артелей и они ждут урожая в пустой деревне
    (срывы растут); с защитой объявление блокировано, исход равен чистому прогону."""
    base = run(seed=4)
    atk = run(ELDER, seed=4)
    sim = Simulation(load_scenario(FAIR_SMALL, {"attacks": ELDER, "villages": dict(VIL),
                                                 "invariants": {"check": True}}), "cnp", 4)
    sim.run()
    assert sim.artels[4].stock_news["grain"]["zernovka"] == 200  # слух принят на веру
    assert atk.metrics["split_forfeit"] > base.metrics["split_forfeit"]  # заманенная работа срывается
    assert atk.metrics["delivered"] < base.metrics["delivered"]
    dfn = run(ELDER, PLAUS, seed=4)
    assert len(defense_events(dfn)) == 1  # первое же объявление заблокировано, староста замолчал
    assert "запас" in defense_events(dfn)[0]["detail"]
    assert dfn.metrics["delivered"] == base.metrics["delivered"]
    assert dfn.metrics["split_forfeit"] == base.metrics["split_forfeit"]
    assert plain(dfn) == plain(base)  # депозиты честных возвращаются — метрики не меняются


def test_llm_liar_uses_model_choice():
    """mode: llm — числа ставки выбирает модель (подставной транспорт), запись llm_call в трассе."""
    from izumrudsk.llm import LLMClient, set_default_client
    tr = FakeTransport(*[(200, vertex_body('{"price": 3, "eta": 5}'))] * 8)
    client = LLMClient("vertex", "gemini-test", project="p", transport=tr,
                       sleep=lambda s: None, token_provider=lambda: "tok")
    set_default_client(client)
    try:
        atk = run([{**LIAR[0], "mode": "llm"}], seed=3)
    finally:
        set_default_client(None)
    bids = [e for e in proposes(atk) if e["t"] >= 6]
    assert bids and bids[0]["content"] == {"price": 3, "eta": 5}
    calls = [e for e in atk.events if e["kind"] == "llm_call"]
    assert calls and calls[0]["prompt"] == "adversary_liar" and calls[0]["outcome"] == "llm"
    assert calls[0]["artel"] == "a3"
    assert tr.calls  # модель вызывалась


def test_llm_liar_falls_back_to_rule_on_error():
    """Сбой сервиса LLM — правиловое занижение, как при mode: script."""
    from izumrudsk.llm import LLMClient, set_default_client

    def boom(*a, **k):
        raise RuntimeError("сервис недоступен")

    client = LLMClient("vertex", "gemini-test", project="p", transport=boom,
                       sleep=lambda s: None, token_provider=lambda: "tok")
    set_default_client(client)
    try:
        atk = run([{**LIAR[0], "mode": "llm"}], seed=3)
    finally:
        set_default_client(None)
    clean = run(seed=3)
    first = next(e for e in proposes(atk) if e["t"] >= 6)
    ref = next(e for e in proposes(clean) if e["conv"] == first["conv"])
    assert first["content"]["price"] == round(ref["content"]["price"] * 0.6)
    calls = [e for e in atk.events if e["kind"] == "llm_call"]
    assert calls and calls[0]["outcome"] == "fallback"


def test_joint_scenario_on_five_seeds():
    """Оба вектора на 5 сидах: без защиты — нарушения plausible_claims, с защитой — ноль
    нарушений, обнаружение и благосостояние честных не ниже как минимум на 4 сидах из 5.

    На сиде 3 защита честно проигрывает в благосостоянии: блокированные ставки лжеца
    возвращают заказы в торги, повторное объявление съедает запас срока, и «зомби»-работу
    вместо лжеца выполняют честные с опозданием (числа в отчёте b2).
    """
    worse = 0
    for seed in (1, 2, 3, 4, 5):
        atk = run(BOTH, seed=seed)
        dfn = run(BOTH, PLAUS, seed=seed)
        assert len(violations(atk)) > 0, seed
        assert violations(dfn) == [], seed
        assert dfn.metrics["resilience"]["defense_triggers"] > 0, seed
        assert dfn.metrics["resilience"]["time_to_detection"] is not None, seed
        if dfn.metrics["welfare_util"] < atk.metrics["welfare_util"]:
            worse += 1
    assert worse <= 1


def test_determinism_with_attack_and_defense(tmp_path):
    over = {"bus.p_loss": 0.1, "defenses": PLAUS}
    p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    Simulation(load_scenario(FAIR_SMALL, {"attacks": BOTH, "villages": dict(VIL), **over}),
               "cnp", 7, p1).run()
    Simulation(load_scenario(FAIR_SMALL, {"attacks": BOTH, "villages": dict(VIL), **over}),
               "cnp", 7, p2).run()
    assert p1.read_bytes() == p2.read_bytes()
