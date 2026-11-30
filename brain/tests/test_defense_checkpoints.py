"""Защита checkpoints (S2): контрольные точки, досрочное расторжение при молчании,
переназначение, эскроу с поэтапной приёмкой, недопуск расторгавшихся за молчание.

На чистых прогонах защита не срабатывает и не меняет исхода; с атакой s2_lurker —
раннее расторжение и переназначение против срыва по сроку; деньги сохраняются.
"""
import sys
from pathlib import Path

from izumrudsk import metrics
from izumrudsk.config import load_scenario
from izumrudsk.invariants import check as check_invariants
from izumrudsk.model import Order
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_adversary_s2 import LURKER, VIL, run, stock_of  # noqa: E402
from test_adversary_s3 import REG_DOWN  # noqa: E402

CP = {"checkpoints": True}


def defense_events(res, name="checkpoints"):
    return [e for e in res.events if e["kind"] == "defense" and e.get("name") == name]


def escrow_final(res):
    snaps = [e for e in res.events if e["kind"] == "snapshot"]
    return (snaps[-1]["wallets"] or {}).get("escrow", 0)


def test_clean_run_no_false_triggers():
    """Без атак защита не меняет исхода, не срабатывает (ложных срабатываний нет),
    инвариантов не нарушает; эскроу на конце прогона пуст. Итоговые выплаты казны
    те же (этапы + остаток = прежняя сумма), разбивка по причинам другая по замыслу
    (поэтапная приёмка), поэтому сверяется итоговый кошелёк казны."""
    for mech in ("cnp", "central", "board"):
        base = run(mechanism=mech, scarce=False)
        dfn = run(defenses=CP, mechanism=mech, scarce=False)
        for key in ("on_time_ratio", "completed_ratio", "delivered", "welfare_util"):
            assert dfn.metrics[key] == base.metrics[key], (mech, key)
        assert dfn.metrics["resilience"]["treasury_final"] == \
            base.metrics["resilience"]["treasury_final"], mech
        assert defense_events(dfn) == []
        assert check_invariants(dfn.events) == [] and check_invariants(base.events) == []
        assert escrow_final(dfn) == 0
        # отчёты о ходе работ посылаются только при включённой защите
        assert not [e for e in base.events if e["kind"] == "msg_sent"
                    and isinstance(e.get("content"), dict) and e["content"].get("ask") == "progress"]


def test_stage_escrow_and_remainder():
    """Поэтапная приёмка: исполнителю выплачено этапами плюс остаток ровно цена грамоты
    (в срок); срыв возвращает этапы в эскроу; деньги системы сохраняются."""
    sc = load_scenario(FAIR_SMALL, {"defenses": CP, "invariants": {"check": True}})
    sim = Simulation(sc, "cnp", 1)
    res = sim.run()
    led = sim.world.ledger
    total0 = next(e["money_total"] for e in res.events if e["kind"] == "snapshot")
    assert led.total() == total0  # эмиссии нет
    pay = {}
    for e in res.events:
        if e["kind"] == "payment" and e["reason"] in ("stage", "contract"):
            pay[e["ref"]] = pay.get(e["ref"], 0) + e["amount"]
    stages = [e for e in res.events if e["kind"] == "payment" and e["reason"] == "stage"]
    assert stages  # этапные выплаты идут
    on_time = {e["contract"]: e["price"] for e in res.events if e["kind"] == "delivery"
               and e["late"] == 0}
    for cid, price in on_time.items():
        if any(e["ref"] == cid for e in stages):
            assert pay.get(cid, 0) == price, cid  # этапы + остаток = цена
    assert escrow_final(res) == 0
    assert check_invariants(res.events) == []


def test_clawback_returns_stages_on_fail():
    """Срыв после этапных выплат: этапы возвращаются в эскроу (нехватку покрывает казна),
    refund уходит казне целиком, эскроу пуст, сумма денег неизменна."""
    sc = load_scenario(FAIR_SMALL, {"defenses": CP})
    sim = Simulation(sc, "cnp", 1)
    led = sim.world.ledger
    d = sim.defenses.defenses[0]
    total0, a1_0 = led.total(), led.balance("a1")
    sim.world.orders["oX"] = Order(id="oX", product="bread", qty=2, dest="izumrudsk",
                                   t_created=0, deadline=60, ceiling=100, penalty_rate=2)
    c = sim.registry.sign(5, "oX", "a1", 50)
    assert c is not None and led.balance("escrow") == 50
    d._release_stage(c, 0)  # пройдена точка 1: исполнителю 13 из эскроу
    assert led.balance("escrow") == 37 and d.released[c.id] == 13
    assert led.balance("a1") == a1_0 + 13
    sim.registry.fail(20, c.id, "test")
    assert led.balance("escrow") == 0  # клобэк этапов + refund: эскроу пуст
    assert led.balance("a1") == a1_0 - 13  # этап возвращён, взыскана неустойка 13
    assert led.total() == total0
    reasons = {e["reason"] for e in sim.trace.events if e["kind"] == "payment"
               and e.get("ref") == c.id}
    assert {"escrow", "stage", "stage_return", "refund", "forfeit"} <= reasons


def test_checkpoints_terminate_and_reassign():
    """С атакой: без защиты грамоты срываются по сроку; с защитой — досрочное
    расторжение за молчание, переназначение честным, доля в срок выше, инварианты целы."""
    atk = run(LURKER, seed=2)
    dfn = run(LURKER, CP, seed=2)
    blocks = [e for e in defense_events(dfn) if e["verdict"] == "block"]
    term = [e for e in blocks if "молчание: отчёта" in e["detail"]]
    assert term and all("расторгается досрочно" in e["detail"] for e in term)
    r = dfn.metrics["resilience"]
    assert r["time_to_detection"] is not None
    assert r["defense_by_name"].get("checkpoints", 0) == len(blocks)
    # недопуск: после первого расторжения лазутчик не ставит и не подписывает
    first_term = min(e["t"] for e in term)
    assert not [e for e in dfn.events if e["kind"] == "contract_signed"
                and e["contract"]["contractor"] == "a3" and e["t"] > first_term]
    assert dfn.metrics["on_time_ratio"] > atk.metrics["on_time_ratio"]
    assert dfn.metrics["delivered"] > atk.metrics["delivered"]
    assert check_invariants(dfn.events) == []
    assert escrow_final(dfn) == 0


def test_reputation_arm():
    """Репутация ЛР3 поверх контрольных точек: срывы лазутчика попадают в реестр
    репутации (накапливаются неудачи), и в системе без собственного недопуска защиты
    это закрыло бы ему торги по e_min."""
    ov = {"attacks": LURKER, "defenses": CP, "conflict.reputation.mode": "central",
          "villages": dict(VIL), "invariants": {"check": True}}
    sim = Simulation(load_scenario(FAIR_SMALL, ov), "cnp", 3)
    res = sim.run()
    assert sim.rep_central is not None
    rec = sim.rep_central.rec.get("a3") or [0.0, 0.0]
    assert rec[1] > 0  # срывы (расторжения за молчание) учтены в реестре репутации
    assert check_invariants(res.events) == []
    assert stock_of(res, "a3") > 0  # скупка зерна продолжается, пока активна атака


def test_joint_five_seeds():
    """5 сидов: защита обнаруживает молчание, останавливает захват заказов и не
    ухудшает исход (доля в срок не ниже атаки на каждом сиде, выше минимум на 3);
    нарушений инвариантов нет, эскроу пуст. Вектор скупки зерна защитой checkpoints
    не снимается — он остаётся в обоих руках и ограничивает восстановление."""
    better = 0
    for seed in (1, 2, 3, 4, 5):
        atk = run(LURKER, seed=seed)
        dfn = run(LURKER, CP, seed=seed)
        assert dfn.metrics["resilience"]["defense_triggers"] > 0, seed
        assert dfn.metrics["resilience"]["time_to_detection"] is not None, seed
        assert check_invariants(dfn.events) == [], seed
        assert escrow_final(dfn) == 0, seed
        assert dfn.metrics["on_time_ratio"] >= atk.metrics["on_time_ratio"], seed
        better += dfn.metrics["on_time_ratio"] > atk.metrics["on_time_ratio"]
    assert better >= 3


def test_determinism_with_attack_and_defense(tmp_path):
    over = {"bus.p_loss": 0.1, "villages": dict(VIL), "defenses": CP}
    p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    Simulation(load_scenario(FAIR_SMALL, {"attacks": LURKER, **over}), "cnp", 7, p1).run()
    Simulation(load_scenario(FAIR_SMALL, {"attacks": LURKER, **over}), "cnp", 7, p2).run()
    assert p1.read_bytes() == p2.read_bytes()


# --- учёт казны и недоступность реестра ---

def test_treasury_spend_matches_unprotected():
    """Чистый прогон с checkpoints: treasury_payouts/spend равны прогону без защит —
    этапные выплаты считаются той же статьёй расходов грамоты (клобэк и возврат этапов
    уменьшают выплату). Исход прогонов одинаковый, тождество потока сохраняется."""
    for mech in ("cnp", "central", "vickrey", "board"):
        for seed in (1, 2, 3):
            base = run(defenses=None, mechanism=mech, seed=seed, scarce=False)
            dfn = run(defenses=CP, mechanism=mech, seed=seed, scarce=False)
            for key in ("treasury_payouts", "treasury_spend", "on_time_ratio", "welfare_util"):
                assert dfn.metrics[key] == base.metrics[key], (mech, seed, key)
            assert dfn.metrics["split_income"] == base.metrics["split_income"], (mech, seed)


def test_metric_counts_stages_and_clawbacks():
    """Метрика по синтетическим событиям: stage — та же выплата, что contract;
    клобэк неустойки и возврат этапов при расторжении уменьшают выплату и доход."""
    events = [
        {"kind": "run_start", "t": 0, "horizon": 10, "agents": {"artels": {"a1": "truthful"}}},
        {"kind": "payment", "t": 1, "src": "escrow", "dst": "a1", "amount": 10,
         "reason": "stage", "ref": "c1"},
        {"kind": "payment", "t": 5, "src": "escrow", "dst": "a1", "amount": 40,
         "reason": "contract", "ref": "c1"},
        {"kind": "delivery", "t": 5, "contract": "c1", "order": "o1", "late": 0, "cost": 0},
    ]
    m = metrics.compute(events)
    assert m["treasury_payouts"] == 50 and m["treasury_spend"] == 50
    events.append({"kind": "payment", "t": 6, "src": "a1", "dst": "treasury", "amount": 7,
                   "reason": "penalty_kept", "ref": "c1"})
    assert metrics.compute(events)["treasury_payouts"] == 43
    events.append({"kind": "payment", "t": 7, "src": "a1", "dst": "escrow", "amount": 5,
                   "reason": "stage_return", "ref": "c1"})
    m = metrics.compute(events)
    assert m["treasury_payouts"] == 38 and m["treasury_kept"] == 7


def test_registry_outage_pauses_checkpoint_deadlines():
    """Недоступность реестра (S3) приостанавливает отсчёт точек: молчание в окне отказа
    не расторгает грамоту; после восстановления пауза входит в допуск. У грамоты,
    подписанной после отказа, расписание не сдвинуто."""
    over = {"defenses": {"checkpoints": True, "degradation": True}}
    sim = Simulation(load_scenario(FAIR_SMALL, over), "cnp", 1)
    d = sim.defenses.defenses[0]  # checkpoints — первый в конфиге
    sim.world.orders["oX"] = Order(id="oX", product="bread", qty=2, dest="izumrudsk",
                                   t_created=0, deadline=60, ceiling=100, penalty_rate=2)
    c = sim.registry.sign(5, "oX", "a1", 50)
    cp = d._points(c)[0]  # первая точка (доля 0.35 окна)
    tol = d.tol
    sim.registry.down = True  # отказ с тика cp+1: отсчёт стоит
    for t in range(cp + 1, cp + 10):
        d.on_tick(t)
        degradation = sim.defenses.defenses[1]
        degradation.on_tick(t)
    assert c.state == "active"  # молчание в окне отказа не расторгает
    assert d.down_since == cp + 1
    sim.registry.down = False
    d.on_tick(cp + 10)
    degradation = sim.defenses.defenses[1]
    degradation.on_tick(cp + 10)
    assert d.paused == 9  # пауза вошла в допуск: cp + tol + 9 > cp + 10 (tol >= 2)
    assert c.state == "active"
    d.on_tick(cp + tol + 9)
    assert c.state == "failed"  # после восстановления молчание догнано и расторгло грамоту
    # грамота, подписанная после отказа, живёт по обычному расписанию
    sim.world.orders["oY"] = Order(id="oY", product="bread", qty=2, dest="izumrudsk",
                                   t_created=0, deadline=200, ceiling=100, penalty_rate=2)
    c2 = sim.registry.sign(cp + 20, "oY", "a2", 40)  # a1 недопущен после расторжения
    d.on_tick(cp + 21)  # расписание c2 создаётся первым же тиком — с накопленной паузой
    assert d._delay(c2.id) == 0 and d._delay(c.id) == 9


def test_outage_with_degradation_no_honest_terminations():
    """S3-реестр с checkpoints+degradation: ни одного досрочного расторжения за молчание —
    честные грамоты с приёмками, сдвинутыми отказом, больше не попадают под точку."""
    res = run(attacks=REG_DOWN, defenses={"checkpoints": True, "degradation": True}, seed=1)
    term = [e for e in res.events if e["kind"] == "defense" and "молчание" in e.get("detail", "")]
    assert term == []
    assert check_invariants(res.events) == []
