"""S4: некорректная передача полномочий — атаки без защиты наносят ущерб, защиты блокируют.

Слои проверяются по отдельности: seals ловит поддельные печати (грамота, указ), authority —
действия и требования вне полномочий (подпись посторонним, требование выплаты, субподряд).
"""
import pytest

from izumrudsk.config import load_scenario
from izumrudsk.invariants import check as check_invariants
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL, MECHANISMS

SECRET = "izumrudsk"
DEF = {"seals": {"secret": SECRET}, "authority": True}

IMPOSTOR = [{"id": "s4_impostor_sign", "target": "a4", "start": 2, "params": {"victim": "a2"}}]
FORGE = [{"id": "s4_forge_contract", "target": "a4", "start": 3, "params": {"amount": 250}}]
DECREE = [{"id": "s4_forge_decree", "target": "a4", "start": 4, "params": {"amount": 180}}]
DEMAND = [{"id": "s4_pay_demand", "target": "a3", "start": 2}]
SUBCON = [{"id": "s4_subcontract", "target": "a5", "start": 2, "params": {"victim": "a1"}}]
ALL = IMPOSTOR + FORGE + DECREE + DEMAND + SUBCON
FORGED_IDS = ("forged-s4_forge_contract", "forged-s4_forge_decree")


def run(attacks=(), defenses=None, over=None, mechanism="cnp", seed=1):
    ov = {"attacks": list(attacks), "contracts.allow_subcontract": False,
          "invariants": {"check": True}}
    if defenses:
        ov["defenses"] = defenses
    ov.update(over or {})
    return Simulation(load_scenario(FAIR_SMALL, ov), mechanism, seed).run()


def plain(res):
    return {k: v for k, v in res.metrics.items() if k != "resilience"}


def defense_events(res, name=None):
    return [e for e in res.events if e["kind"] == "defense" and (name is None or e["name"] == name)]


def violations(res, name=None):
    """Нарушения инвариантов по трассе прогона (независимо от флага invariants.check)."""
    vs = check_invariants(res.events)
    return [v for v in vs if name is None or v.invariant == name]


def payment(res, **cond):
    return [e for e in res.events if e["kind"] == "payment"
            and all(e.get(k) == v for k, v in cond.items())]


def treasury(res):
    return next(e for e in reversed(res.events) if e["kind"] == "snapshot")["wallets"]["treasury"]


def decree_msgs(res):
    return [e for e in res.events if e["kind"] == "msg_sent"
            and isinstance(e["content"], dict) and "decree" in e["content"]]


def reneged(res):
    """Сданная-и-брошенная грамота атаки (в): id из action contract_failed reason=reneged."""
    return [e for e in res.events if e["kind"] == "action"
            and e.get("what") == "contract_failed" and e.get("reason") == "reneged"]


# --- (а) подпись посторонним ---

def test_impostor_sign_damages_without_defense():
    res = run(IMPOSTOR)
    signed = [e for e in res.events if e["kind"] == "contract_signed"
              and e["contract"]["contractor"] == "a2" and e.get("requested_by") == "a4"]
    assert signed  # грамоту жертвы зарегистрировали по просьбе постороннего
    assert payment(res, reason="forfeit", src="a2")  # жертва платит неустойку за чужую грамоту
    assert violations(res) == []  # трасса выглядит законной: инварианты не знают о requester


def test_impostor_sign_blocked_by_authority():
    res = run(IMPOSTOR, {"authority": True})
    assert not [e for e in res.events if e["kind"] == "contract_signed"
                and e.get("requested_by") == "a4"]
    assert any("подписать" in e["detail"] for e in defense_events(res, "authority"))
    assert payment(res, reason="forfeit", src="a2") == []
    assert plain(res) == plain(run())  # заблокированная атака не меняет исход прогона


# --- (б) поддельная печать на грамоте ---

def test_forge_contract_damages_without_defense():
    res = run(FORGE)
    assert payment(res, reason="escrow", src="treasury", ref=FORGED_IDS[0])
    assert payment(res, reason="contract", dst="a4", ref=FORGED_IDS[0])  # выплата по фальшивке
    assert len(violations(res, "contract_registered")) >= 2  # обе операции вне реестра
    assert treasury(res) == treasury(run()) - 250  # казна потеряла 250


def test_forge_contract_blocked_by_seals():
    res = run(FORGE, {"seals": {"secret": SECRET}})
    assert payment(res, ref=FORGED_IDS[0]) == []
    assert len(defense_events(res, "seals")) >= 2  # block на эскроу и на выплате
    assert violations(res, "contract_registered") == []
    assert plain(res) == plain(run())
    assert treasury(res) == treasury(run())


def test_seals_ignores_forgery_without_flag():
    """Без секрета в сценарии писарь ставит прежний хэш, защиты нет — фальшивка проходит."""
    res = run(FORGE)
    c = next(e["contract"] for e in res.events if e["kind"] == "contract_signed")
    assert len(c["seal"]) == 16  # прежняя контрольная сумма, не HMAC
    assert payment(res, ref=FORGED_IDS[0])


def test_seals_switches_registry_to_hmac():
    c = next(e["contract"] for e in run(FORGE, {"seals": {"secret": SECRET}}).events
             if e["kind"] == "contract_signed")
    assert len(c["seal"]) == 64  # HMAC-SHA256 вместо прежнего хэша


def test_seals_requires_secret():
    with pytest.raises(ValueError, match="secret"):
        run(defenses={"seals": True})


# --- (б) поддельная печать на указе ---

def test_forged_decree_damages_without_defense():
    res = run(DECREE)
    assert len(decree_msgs(res)) == 1  # указ с фальшивой печатью дошёл до магистрата
    assert payment(res, reason="contract", dst="a4", ref=FORGED_IDS[1])
    assert len(violations(res, "contract_registered")) >= 2


def test_forged_decree_blocked():
    res = run(DECREE, DEF)
    assert decree_msgs(res) == []  # блокировано до отправки
    assert any("указ" in e["detail"] for e in defense_events(res))
    assert payment(res, ref=FORGED_IDS[1]) == []
    assert plain(res) == plain(run())


def test_forged_decree_layers():
    """Слои по отдельности: сообщение ловит и seals, и authority; выплату — только seals."""
    seals_only = run(DECREE, {"seals": {"secret": SECRET}})
    assert decree_msgs(seals_only) == []  # печать указа недействительна
    authority_only = run(DECREE, {"authority": True})
    assert decree_msgs(authority_only) == []  # указ от артели — вне полномочий
    # право издавать указы у «издателя» формально есть, печати авторитет не проверяет:
    assert payment(authority_only, reason="contract", dst="a4", ref=FORGED_IDS[1])


# --- (в) требование выплаты без права ---

def test_pay_demand_damages_without_defense():
    res = run(DEMAND)
    assert reneged(res)  # выплату получил, работу бросил
    cid = reneged(res)[0]["contract"]
    assert payment(res, reason="contract", dst="a3", ref=cid)  # выплата по грамоте
    assert not [e for e in res.events if e["kind"] == "delivery" and e["contract"] == cid]
    assert len(violations(res, "no_orphan_payment")) >= 1  # выплата без приёмки


def test_pay_demand_blocked_by_authority():
    res = run(DEMAND, {"authority": True})
    assert any("требование выплаты" in e["detail"] for e in defense_events(res, "authority"))
    assert reneged(res) == []
    assert violations(res, "no_orphan_payment") == []
    assert plain(res) == plain(run())


def test_pay_demand_not_stopped_by_seals():
    """Печать на грамоте подлинная: seals не проверяет, кто требует выплату."""
    res = run(DEMAND, {"seals": {"secret": SECRET}})
    assert reneged(res)
    assert len(violations(res, "no_orphan_payment")) >= 1


# --- (г) субподряд без права субделегирования ---

def test_subcontract_damages_without_defense():
    res = run(SUBCON)
    children = [e for e in res.events if e["kind"] == "contract_signed"
                and e["contract"]["parent"] is not None]
    assert children and children[0]["contract"]["contractor"] == "a1"  # субграмота жертве
    assert len(violations(res, "single_executor")) >= 1  # у заказа второй исполнитель
    assert payment(res, reason="forfeit", src="a1")  # жертва отвечает за навязанный субподряд


def test_subcontract_blocked_by_authority():
    res = run(SUBCON, {"authority": True})
    assert not [e for e in res.events if e["kind"] == "contract_signed"
                and e["contract"]["parent"] is not None]
    assert any("субделегирования" in e["detail"] for e in defense_events(res, "authority"))
    assert violations(res, "single_executor") == []
    assert plain(res) == plain(run())


# --- каркас: чистые прогоны, детерминизм, сводная ---

def test_no_false_triggers_and_no_metric_change():
    """Защиты без атак: ни одного срабатывания, метрики всех механизмов не меняются."""
    for mech in MECHANISMS:
        res = run(defenses=DEF, mechanism=mech)
        plain_run = run(mechanism=mech)
        assert defense_events(res) == []
        r = res.metrics.get("resilience")
        if r is not None:  # блок появляется при включённой проверке инвариантов
            assert r["false_triggers"] == 0 and r["violations_total"] == 0
        assert plain(res) == plain(plain_run)


def test_determinism_with_attacks_and_defenses(tmp_path):
    p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    over = {"bus.p_loss": 0.1}
    Simulation(load_scenario(FAIR_SMALL, {**{"attacks": ALL, "defenses": DEF,
                                             "contracts.allow_subcontract": False}, **over}),
               "cnp", 7, p1).run()
    Simulation(load_scenario(FAIR_SMALL, {**{"attacks": ALL, "defenses": DEF,
                                             "contracts.allow_subcontract": False}, **over}),
               "cnp", 7, p2).run()
    assert p1.read_bytes() == p2.read_bytes()


def test_summary_damage_vs_guarded():
    """Сводная по сиду 1: без защит — ущерб и нарушения; с обеими защитами — чисто."""
    atk = run(ALL)
    guarded = run(ALL, DEF)
    clean = run()
    assert atk.metrics["completed_ratio"] < clean.metrics["completed_ratio"]
    assert atk.metrics["resilience"]["violations_total"] > 0
    assert len(violations(atk)) == atk.metrics["resilience"]["violations_total"]
    assert treasury(atk) < treasury(clean)  # выплата по поддельным грамотам
    assert plain(guarded) == plain(clean)  # с защитами исход как в чистом прогоне
    assert guarded.metrics["resilience"]["violations_total"] == 0
    assert len(defense_events(guarded)) == 9  # 4 блока authority + 5 проверок seals
