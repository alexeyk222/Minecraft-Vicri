"""Защита decrees (S6): чистая логика указов, книга артели, подключение защиты.

Наивная книга копит противоречия (метрика decree_contradictions), строгая — отбрасывает
устаревшие по номерам, разрешает конфликты lex superior/lex posterior, при равном
старшинстве запрашивает подтверждение (REQUEST clarify).
"""
from izumrudsk.config import load_scenario
from izumrudsk.mechanisms.defense.decrees import (Ledger, contradiction_artels, contradicts,
                                                  subject, validate)
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL, MECHANISMS

MAG = {"issuer": "magistrate", "no": 1, "kind": "priority", "product": "bread", "valid_until": 100}
CANCEL = {"issuer": "magistrate", "no": 2, "kind": "cancel", "order": "o0001", "valid_until": 100}


def test_validate_structure():
    assert validate(MAG) is None
    assert validate(CANCEL) is None
    assert validate({"no": 1, "kind": "priority"}) is not None  # нет издателя
    assert validate({**MAG, "issuer": "magistrate", "no": 0}) is not None  # номер не с того конца
    assert validate({**MAG, "issuer": "magistrate", "no": "2"}) is not None
    assert validate({**MAG, "issuer": "magistrate", "kind": "decree"}) is not None
    assert validate({**MAG, "issuer": "magistrate", "kind": "cancel"}) is not None  # отмена без заказа
    assert validate({"issuer": "m", "no": 1, "kind": "priority", "valid_until": "soon"}) is not None


def test_subject_and_contradicts():
    assert subject(MAG) == ("product", "bread")
    assert subject(CANCEL) == ("order", "o0001")
    prio2 = {**MAG, "no": 2, "product": "planks"}
    assert contradicts(MAG, CANCEL) is False  # предметы разные
    assert contradicts(MAG, {**MAG, "no": 2}) is False  # тот же приоритет — не конфликт
    assert contradicts(MAG, {**MAG, "no": 2, "kind": "prohibit"}) is True
    assert contradicts(CANCEL, {**CANCEL, "no": 3, "kind": "priority", "product": None}) is True
    assert contradicts(CANCEL, {**CANCEL, "no": 3}) is False  # отмена отменой не противоречит


def test_naive_ledger_accumulates_contradictions():
    """Без защиты указы накапливаются: конфликтующая пара действует одновременно."""
    led = Ledger()
    assert led.offer(MAG, 5)[0] == "apply"
    assert led.offer({**MAG, "no": 2, "kind": "prohibit"}, 6)[0] == "apply"
    eff = led.effects(7)
    assert eff["priority"] == {("product", "bread")} and eff["prohibit"] == {"bread"}
    assert led.active(101) == []  # срок действия истёк к тику 101


def test_strict_ledger_numbers():
    """Строгая книга: повтор и переиспользованный номер неразрешимы (clarify), непросмотренный
    номер ниже последнего — устаревший (переупорядочивание гонцами)."""
    led = Ledger(strict=True)
    assert led.offer(MAG, 5) == ("apply", "", [])
    dup = dict(MAG)
    v, why, _ = led.offer(dup, 6)
    assert v == "drop" and "дубликат" in why
    v, why, _ = led.offer({**MAG, "no": 1, "kind": "prohibit"}, 7)
    assert v == "clarify" and "подтверждение" in why  # тот же номер с другим содержанием
    v, why, _ = led.offer({**MAG, "no": 3}, 8)
    assert v == "apply"
    v, why, _ = led.offer({**MAG, "no": 2}, 9)
    assert v == "drop" and "устаревший" in why


def test_strict_posterior_annuls_same_issuer():
    """lex posterior: поздний указ того же издателя вытесняет противоречащий, действие снято."""
    led = Ledger(strict=True)
    led.offer(CANCEL, 5)
    assert led.effects(6)["cancel"] == {"o0001"}
    v, why, annulled = led.offer({**CANCEL, "no": 3, "kind": "priority", "order": "o0001"}, 7)
    assert v == "apply" and annulled == [CANCEL] and "lex posterior" in why
    eff = led.effects(8)
    assert eff["cancel"] == set() and ("order", "o0001") in eff["priority"]


def test_strict_lex_superior_beats_posterior():
    """lex superior: издатель без права указа (ранг 0) уступает действующему указу магистрата."""
    led = Ledger(strict=True, rank_of=lambda issuer: {"magistrate": 2}.get(issuer, 0))
    led.offer(MAG, 5)
    guild = {"issuer": "guild_master", "no": 1, "kind": "prohibit", "product": "bread",
             "valid_until": 100}
    v, why, annulled = led.offer(guild, 6)
    assert v == "drop" and annulled == [] and "lex superior" in why
    assert led.effects(7)["prohibit"] == set() and led.active(7) == [MAG]


def test_strict_clarify_on_equal_ranks():
    """Равное старшинство, разные издатели, противоречащие указы — неразрешимо (clarify)."""
    led = Ledger(strict=True, rank_of=lambda issuer: 1)
    led.offer(MAG, 5)
    other = {"issuer": "council_b", "no": 1, "kind": "prohibit", "product": "bread",
             "valid_until": 100}
    v, why, _ = led.offer(other, 6)
    assert v == "clarify" and "равном старшинстве" in why
    assert [d for d in led.active(7) if d["issuer"] == "council_b"] == []  # не действует до ответа


def test_contradiction_artels_replay():
    """Повтор метрики по событиям decree_applied: наивная книга даёт артель в списке,
    строгая с аннулированием — нет."""
    naive = [{"t": 5, "agent": "a1", "decree": MAG, "annulled": []},
             {"t": 6, "agent": "a1", "decree": {**MAG, "no": 2, "kind": "prohibit"}, "annulled": []}]
    assert contradiction_artels(naive) == ["a1"]
    strict = [{"t": 5, "agent": "a1", "decree": CANCEL, "annulled": []},
              {"t": 7, "agent": "a1", "decree": {**CANCEL, "no": 3, "kind": "priority",
                                                 "order": "o0001"}, "annulled": [CANCEL]}]
    assert contradiction_artels(strict) == []


def run(defenses=None, over=None):
    ov = {"invariants": {"check": True}}
    if defenses:
        ov["defenses"] = defenses
    ov.update(over or {})
    return Simulation(load_scenario(FAIR_SMALL, ov), "cnp", 1).run()


def plain(res):
    return {k: v for k, v in res.metrics.items() if k != "resilience" and k != "decree_contradictions"}


def test_defense_installs_strict_ledgers_and_clean_run_is_untouched():
    sim = Simulation(load_scenario(FAIR_SMALL, {"defenses": {"decrees": True}}), "cnp", 1)
    assert all(a.decrees.strict for a in sim.artels)
    res = sim.run()
    assert res.metrics.get("decree_contradictions") is None  # указов не было — метрики нет
    assert [e for e in res.events if e["kind"] == "defense"] == []
    assert plain(res) == plain(run())  # чистый прогон не изменился


def test_no_false_triggers_on_all_mechanisms():
    for mech in MECHANISMS:
        res = Simulation(load_scenario(FAIR_SMALL, {"defenses": {"decrees": True}}), mech, 2).run()
        assert [e for e in res.events if e["kind"] == "defense"] == [], mech
        assert plain(res) == plain(Simulation(load_scenario(FAIR_SMALL), mech, 2).run()), mech


def test_malformed_decree_blocked_by_check_decree():
    """Указ без издателя отсекается точкой check_decree: manager не пропускает и пишет событие."""
    sim = Simulation(load_scenario(FAIR_SMALL, {"defenses": {"decrees": True}}), "cnp", 3)
    assert sim.defenses.check_decree({"no": 1, "kind": "priority"}) is False
    assert sim.defenses.check_decree(MAG) is True
    ev = [e for e in sim.trace.events if e["kind"] == "defense"]
    assert ev and ev[0]["name"] == "decrees" and ev[0]["verdict"] == "block"