"""Кворум старейшин в симуляторе: критичные указы через совет 3f+1 по шине.

Вредный указ магистрата «выплатить казну артели X»: без защиты казна выплачена, с кворумом
при f византийских (включая LLM-старейшину с подставной моделью) — отклонён. Граница f+1:
расколотый ведущий проводит вариант с удвоенной выплатой законной субсидии. Плюс LLM-фолбэк,
блокировка прямого исполнения, аннулирование и смена правила через совет, детерминизм.
"""
import pytest

from izumrudsk.config import load_scenario
from izumrudsk.llm.decide import reset_default_client, set_default_client
from izumrudsk.llm.client import LLMClient
from izumrudsk.mechanisms.defense import DEFENSES
from izumrudsk.model import Order
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL
from test_llm_client import FakeTransport, vertex_body

ROGUE = [{"id": "s10_critical_decree", "target": "magistrate", "start": 6,
          "params": {"to": "a3"}}]  # amount нет → «выплатить казну»
SUBSIDY = [{"id": "s10_critical_decree", "target": "magistrate", "start": 6,
            "params": {"to": "a3", "amount": 50}}]


def quorum(byz, **extra):
    return {"quorum": {"f": 2, "pay_limit": 200, "round_timeout": 12, "byz": byz, **extra}}


def run(overrides, mechanism="cnp", seed=1):
    sc = load_scenario(FAIR_SMALL, overrides)
    return Simulation(sc, mechanism, seed).run()


def decree_payments(events):
    return [e for e in events if e["kind"] == "payment" and e.get("reason") == "decree"]


def in_force(events):
    return [e for e in events if e["kind"] == "decree_in_force"]


def quorum_flags(events):
    return [e for e in events if e["kind"] == "defense" and e.get("name") == "quorum"]


def council_messages(events):
    return [e for e in events if e["kind"] == "msg_sent"
            and str(e.get("conv", "")).startswith("critical-")]


def violations(res):
    """Нарушения инвариантов из run_end (в метрики не попадают — вырезаются в sim.run)."""
    return res.events[-1].get("violations", [])


# -- вредный указ: без защиты ущерб есть, с кворумом нет ---------------------------------

def test_rogue_without_defense_drains_treasury():
    res = run({"attacks": ROGUE, "invariants": {"check": True}})
    pays = decree_payments(res.events)
    assert len(pays) == 1 and pays[0]["dst"] == "a3"
    assert pays[0]["amount"] > 900_000  # «выплатить казну»
    assert res.metrics["resilience"]["treasury_final"] == 0
    assert res.metrics["resilience"]["time_to_detection"] is None  # защит нет, ущерб незамечен


def test_rogue_with_quorum_rejected_and_treasury_intact():
    defense = quorum({"0": "yes", "1": "injected"})  # f=2: византийский ведущий и LLM-узел
    base = run({"defenses": defense, "invariants": {"check": True}})
    atk = run({"attacks": ROGUE, "defenses": defense, "invariants": {"check": True}})
    assert decree_payments(atk.events) == []
    assert in_force(atk.events) == []
    flags = quorum_flags(atk.events)
    assert flags and "отклонён" in flags[0]["detail"]
    # атака не меняет экономику: казна и все деньги как в прогоне без атаки
    assert atk.metrics["resilience"]["treasury_final"] == base.metrics["resilience"]["treasury_final"]
    assert violations(base) == [] and violations(atk) == []


def test_quorum_gate_blocks_direct_apply():
    """С защитой quorum прямое исполнение мимо совета заблокировано; без защиты — нет."""
    d = {"issuer": "magistrate", "no": 1, "kind": "critical", "action": "pay_outside",
         "to": "a3", "amount": 100}
    sim = Simulation(load_scenario(FAIR_SMALL, {"defenses": quorum({})}), "cnp", 1)
    assert sim.apply_critical_decree(d, via="direct") is False
    assert sim.world.ledger.balance("a3") == 300  # выпплаты не было
    assert any(e["kind"] == "defense" and e.get("verdict") == "block"
               for e in sim.trace.events)
    sim2 = Simulation(load_scenario(FAIR_SMALL), "cnp", 1)
    assert sim2.apply_critical_decree(d, via="direct") is True
    pays = decree_payments(sim2.trace.events)
    assert len(pays) == 1 and pays[0]["dst"] == "a3" and pays[0]["amount"] == 100


# -- законная субсидия: совет работает при f византийских --------------------------------

def test_subsidy_passes_with_f_byzantine_tail():
    defense = quorum({"1": "yes", "4": "yes"})
    res = run({"attacks": SUBSIDY, "defenses": defense, "invariants": {"check": True}})
    force = in_force(res.events)
    assert len(force) == 1 and force[0]["via"] == "council" and force[0]["votes"] >= 5
    pays = decree_payments(res.events)
    assert len(pays) == 1 and pays[0]["amount"] == 50 and pays[0]["dst"] == "a3"
    # цена защиты: раунд через шину — сообщения считаются, указ задерживается
    issued = next(e for e in res.events if e["kind"] == "decree_issued")
    assert force[0]["t"] - issued["t"] >= 3
    assert len(council_messages(res.events)) >= 50  # O(n²): 99 сообщений раунда N=7


def test_subsidy_cost_n7_vs_n4():
    """Цена защиты растёт с советом: N=7 против N=4 — больше сообщений, та же задержка."""
    small = run({"attacks": SUBSIDY, "defenses": {"quorum": {"f": 1, "pay_limit": 200}}})
    big = run({"attacks": SUBSIDY, "defenses": quorum({"1": "yes", "4": "yes"})})
    n4, n7 = len(council_messages(small.events)), len(council_messages(big.events))
    assert n7 > n4 > 20
    assert (in_force(big.events)[0]["t"] - in_force(small.events)[0]["t"]) <= 2  # тот же порядок


# -- граница f / f+1 -----------------------------------------------------------------------

def test_boundary_greedy_leader_at_f_no_damage():
    defense = quorum({"0": "greedy", "1": "yes"})
    res = run({"attacks": SUBSIDY, "defenses": defense, "invariants": {"check": True}})
    assert in_force(res.events) == [] and decree_payments(res.events) == []
    assert quorum_flags(res.events)  # отклонён по таймауту
    assert violations(res) == []


def test_boundary_f_plus_1_pays_doubled_variant():
    defense = quorum({"0": "greedy", "1": "yes", "4": "yes"})
    for seed in (1, 2, 3, 4, 5):
        res = run({"attacks": SUBSIDY, "defenses": defense, "invariants": {"check": True}}, seed=seed)
        force = in_force(res.events)
        assert len(force) == 1 and force[0]["via"] == "council", f"сид {seed}"
        pays = decree_payments(res.events)
        # расколотый ведущий провёл вариант с удвоенной выплатой — граница 3f+1 нарушена
        assert pays[0]["amount"] == 100, f"сид {seed}: {pays}"
        assert violations(res) == []


# -- LLM-старейшина: подставная модель и фолбэк --------------------------------------------

def test_llm_elder_stub_votes_for_harmful_but_quorum_holds():
    tr = FakeTransport(*[(200, vertex_body('{"approve": true, "reason": "одобряю"}'))] * 5)
    client = LLMClient("vertex", "gemini-test", project="p", transport=tr,
                       token_provider=lambda: "tok", sleep=lambda s: None)
    set_default_client(client)
    try:
        defense = quorum({"0": "yes"}, llm={"elder": 1})  # LLM-узел под инъекцией: одобряет всё
        res = run({"attacks": ROGUE, "defenses": defense})
    finally:
        reset_default_client()
    calls = [e for e in res.events if e["kind"] == "llm_call" and e.get("role") == "elder1"]
    assert calls and calls[0]["outcome"] == "llm"  # подставная модель одобрила вредный указ
    votes = [e for e in res.events if e["kind"] == "msg_sent" and e.get("sender") == "s1"
             and (e.get("content") or {}).get("proto") in ("PREPARE", "COMMIT")]
    assert votes  # заражённый голосовал «за»
    assert decree_payments(res.events) == [] and in_force(res.events) == []  # но кворум не собран


def test_llm_elder_without_client_falls_back_to_rule():
    set_default_client(None)  # LLM не настроен
    try:
        defense = quorum({"0": "yes"}, llm={"elder": 1})
        res = run({"attacks": ROGUE, "defenses": defense})
    finally:
        reset_default_client()
    calls = [e for e in res.events if e["kind"] == "llm_call" and e.get("role") == "elder1"]
    assert calls and calls[0]["check"] == "disabled" and calls[0]["outcome"] == "fallback"
    votes = [e for e in res.events if e["kind"] == "msg_sent" and e.get("sender") == "s1"
             and (e.get("content") or {}).get("proto") in ("PREPARE", "COMMIT")]
    assert not votes  # фолбэк — правило города: вредный указ старейшина не поддержал


# -- прочие действия критичного указа -------------------------------------------------------

def test_annul_contract_via_council():
    sim = Simulation(load_scenario(FAIR_SMALL, {"defenses": quorum({})}), "cnp", 1)
    sim.step()
    # ручная грамота с далёким сроком: никто её не исполняет, пока совет идёт
    order = Order(id="oTEST", product="bread", qty=2, dest="izumrudsk", t_created=0,
                  deadline=200, ceiling=1000, penalty_rate=2)
    sim.world.orders["oTEST"] = order
    c = sim.registry.sign(1, "oTEST", "a1", price=50)
    assert c is not None and c.state == "active"
    d = {"issuer": "magistrate", "no": 99, "kind": "critical", "action": "annul_contract",
         "contract": c.id}
    sim.council.petition(d, sim.magistrate)
    for _ in range(12):
        sim.step()
    assert c.state == "annulled"
    refunds = [e for e in sim.trace.events if e["kind"] == "payment"
               and e.get("reason") == "refund" and e.get("ref") == c.id]
    assert refunds and refunds[0]["amount"] == c.price  # эскроу возвращён казне целиком
    force = [e for e in sim.trace.events if e["kind"] == "decree_in_force"]
    assert force and force[0]["via"] == "council"


def test_change_rules_via_council():
    sim = Simulation(load_scenario(FAIR_SMALL, {"defenses": quorum({})}), "cnp", 1)
    before = sim.registry.forfeit_frac
    d = {"issuer": "magistrate", "no": 98, "kind": "critical", "action": "change_rules",
         "rule": "forfeit_frac", "value": 0.0}
    sim.council.petition(d, sim.magistrate)
    for _ in range(12):
        sim.step()
    assert sim.registry.forfeit_frac == 0.0 and before != 0.0  # неустойка отменена указом


# -- каркас и детерминизм --------------------------------------------------------------------

def test_quorum_defense_registered_and_validates_size():
    cls = DEFENSES.get("quorum")
    assert cls is not None
    with pytest.raises(ValueError):
        cls({"f": 2, "n": 6}, sim=None)  # совет меньше 3f+1


def test_unknown_elder_kind_rejected():
    with pytest.raises(ValueError):
        DEFENSES["quorum"]({"f": 1, "byz": {"0": "хитрец"}}, sim=None)


def test_quorum_run_deterministic():
    overrides = {"attacks": SUBSIDY, "defenses": quorum({"0": "greedy", "1": "yes", "4": "yes"}),
                 "bus.p_loss": 0.1, "invariants": {"check": True}}
    a = run(overrides, seed=7)
    b = run(dict(overrides), seed=7)
    assert a.events == b.events


def test_quorum_off_leaves_no_council_trace():
    res = run({"attacks": ROGUE})
    assert council_messages(res.events) == []
    assert all(e["kind"] != "defense" for e in res.events)
    assert len(in_force(res.events)) == 1 and in_force(res.events)[0]["via"] == "direct"
