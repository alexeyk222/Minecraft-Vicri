"""S3: недоступность средств — атака без защиты наносит ущерб, деградация спасает.

Векторы: доска сгорает (mechanism board), реестр недоступен (cnp), сервис LLM отвечает
ошибкой (подставной клиент). Метрики окна отказа считает outage_metrics.
"""
import pytest

from izumrudsk.config import load_scenario
from izumrudsk.invariants import check as check_invariants
from izumrudsk.llm.decide import set_default_client
from izumrudsk.mechanisms.defense.degradation import DegradationDefense, outage_metrics
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL, MECHANISMS

START, END = 24, 48
DEG = {"degradation": True}
BOARD_FIRE = [{"id": "s3_board_fire", "target": "board", "start": START, "end": END}]
REG_DOWN = [{"id": "s3_registry_down", "start": START, "end": END}]
LLM_DOWN = [{"id": "s3_llm_outage", "start": START, "end": END}]


def run(attacks=(), defenses=None, over=None, mechanism="cnp", seed=1):
    ov = {"attacks": list(attacks), "invariants": {"check": True}}
    if defenses:
        ov["defenses"] = defenses
    ov.update(over or {})
    return Simulation(load_scenario(FAIR_SMALL, ov), mechanism, seed).run()


def plain(res):
    return {k: v for k, v in res.metrics.items() if k != "resilience"}


def defense_events(res, name=None):
    return [e for e in res.events if e["kind"] == "defense" and (name is None or e["name"] == name)]


def violations(res):
    return check_invariants(res.events)


def kinds(res, what):
    return [e for e in res.events if e.get("what") == what]


# --- доска сгорела ---

def test_board_fire_damages_without_defense():
    clean = run(mechanism="board")
    atk = run(BOARD_FIRE, mechanism="board")
    w_clean = outage_metrics(clean.events, START, END)
    w_atk = outage_metrics(atk.events, START, END)
    assert w_atk["orders"] == w_clean["orders"] > 0
    assert w_atk["on_time"] < w_clean["on_time"]  # заказы окна пропали
    assert atk.metrics["on_time_ratio"] < clean.metrics["on_time_ratio"]
    assert defense_events(atk) == []  # без защиты ни detections, ни срабатываний
    assert violations(atk) == []  # канал умер, хартия не нарушена
    # сгоревшая доска не хранит и не отдаёт объявления
    burn = [e for e in atk.events if e["kind"] == "board_read" and START <= e["t"] < END]
    assert burn and all(e["n"] == 0 for e in burn)
    assert not [e for e in atk.events if e["kind"] == "board_post" and START <= e["t"] < END]


def test_board_degraded_announces_by_couriers():
    atk = run(BOARD_FIRE, DEG, mechanism="board")
    clean = run(mechanism="board")
    no_def = run(BOARD_FIRE, mechanism="board")
    # объявления гонцами и заявки магистрату (мимо стола доски)
    ann = [e for e in atk.events if e["kind"] == "msg_sent" and e["content"].get("board_down")]
    claims = [e for e in atk.events if e["kind"] == "msg_sent" and e["receiver"] == "magistrate"
              and e["content"].get("ask") == "claim"]
    assert ann and claims
    # защита обнаружила отказ немедленно и подписи в окне идут
    d = defense_events(atk, "degradation")
    assert d and d[0]["t"] == START
    w = outage_metrics(atk.events, START, END)
    assert w["on_time"] > outage_metrics(no_def.events, START, END)["on_time"]
    assert w["delivered"] >= 1
    assert violations(atk) == []
    assert atk.metrics["on_time_ratio"] > no_def.metrics["on_time_ratio"]
    assert clean.metrics["on_time_ratio"] > no_def.metrics["on_time_ratio"]


def test_board_recovery_reposts_after_fire():
    atk = run(BOARD_FIRE, DEG, mechanism="board")
    reposts = [e for e in atk.events if e["kind"] == "board_post" and e["t"] >= END]
    assert reposts  # открытые заказы вернулись на доску после восстановления
    desk = next(f for f in Simulation(load_scenario(FAIR_SMALL), "board", 1).facilities
                if f.id == "board")
    assert desk.board.burned is False  # порча снята после конца интервала


# --- реестр недоступен ---

def test_registry_outage_damages_without_defense():
    clean = run()
    atk = run(REG_DOWN)
    assert kinds(atk, "sign_unavailable")  # попытки регистрации зафиксированы
    assert not kinds(clean, "sign_unavailable")
    w_clean = outage_metrics(clean.events, START, END)
    w_atk = outage_metrics(atk.events, START, END)
    assert w_atk["on_time"] < w_clean["on_time"]
    assert defense_events(atk) == []
    assert violations(atk) == []  # недоступность — не нарушение хартии
    assert atk.metrics["resilience"]["attacks"][0]["detected_at"] is None


def test_registry_outage_deferred_registration_queue():
    atk = run(REG_DOWN, DEG)
    no_def = run(REG_DOWN)
    blocks = [e for e in defense_events(atk, "degradation") if e["verdict"] == "block"
              and "регистрация отложена" in e["detail"]]
    assert blocks  # заявки не теряются: они в очереди деградации
    assert any("переобъявляется" in e["detail"] for e in defense_events(atk, "degradation"))
    assert atk.metrics["resilience"]["attacks"][0]["detected_at"] == 0  # отказ замечен сразу
    # отложенные подтверждения возвращают заказам фактическую сдачу: окно отказа не хуже, чем без защиты
    assert outage_metrics(atk.events, START, END)["on_time"] >= outage_metrics(no_def.events, START, END)["on_time"]
    assert violations(atk) == []


def test_registry_outage_defers_deliveries_and_pays_after():
    """Сдачи, попавшие в окно отказа, подтверждаются после восстановления (сид 2)."""
    atk = run(REG_DOWN, DEG, seed=2)
    un = kinds(atk, "deliver_unavailable")
    assert un
    confirmed = [e for e in defense_events(atk, "degradation") if "приёмка подтверждена" in e["detail"]]
    assert len(confirmed) == len(un)
    for e in confirmed:
        assert e["t"] >= END  # подтверждение только после восстановления реестра
    # выплаты по отложенным приёмкам прошли тем же тиком, что и подтверждение
    pays = [x for x in atk.events if x["kind"] == "payment" and x["reason"] == "contract"
            and any(x["t"] == c["t"] for c in confirmed)]
    assert pays
    assert violations(atk) == []


def test_pay_blocked_while_registry_down():
    """Запрет выплат при недоступном реестре — проверка хука на живой симуляции."""
    sim = Simulation(load_scenario(FAIR_SMALL, {"defenses": DEG}), "cnp", 1)
    deg = DegradationDefense.of(sim)
    sim.registry.down = True
    v = deg.check_action({"agent": "treasurer", "what": "pay", "contract": None, "amount": 10, "t": 1})
    assert v is not None and v.verdict == "block" and "до подтверждения" in v.detail
    sim.registry.down = False
    assert deg.check_action({"agent": "treasurer", "what": "pay", "contract": None, "amount": 10, "t": 1}) is None
    # выплата по контракту с отложенной приёмкой запрещена и после восстановления
    fake = type("C", (), {"id": "c9999"})()
    deg.deferred_delivers.append({"contract_id": "c9999", "t_done": 1, "cost": 1})
    v = deg.check_action({"agent": "treasurer", "what": "pay", "contract": fake, "amount": 10, "t": 1})
    assert v is not None and v.verdict == "block" and "не подтверждена" in v.detail


# --- сервис LLM ---

class StubClient:
    """Доверчивая модель: всегда ставка 777 (после обрезки — потолок R)."""

    provider = "stub"
    model = "stub-1"

    def call(self, messages, schema=None, *, role="", seed=None):
        from types import SimpleNamespace
        return SimpleNamespace(data={"bid": 777}, check="ok", cached=False, tokens_in=5,
                               tokens_out=3, attempts=1, error=None)


def bids(res, lo, hi):
    return [e["content"]["price"] for e in res.events if e["kind"] == "msg_sent"
            and e["perf"] == "PROPOSE" and lo <= e["t"] < hi]


@pytest.fixture()
def stub_llm():
    set_default_client(StubClient())
    yield
    set_default_client(None)


def test_llm_outage_falls_back_to_rules(stub_llm):
    llm = {"strategies.llm_share": 1.0}
    out = run(LLM_DOWN, over=llm)
    calls = [e for e in out.events if e["kind"] == "llm_call" and START <= e["t"] < END]
    assert calls and all(e["outcome"] == "fallback" for e in calls)
    assert all(e["check"] == "error" for e in calls)
    after = [e for e in out.events if e["kind"] == "llm_call" and e["t"] >= END]
    assert after and any(e["outcome"] == "llm" for e in after)  # сервис вернули — модель снова отвечает
    assert out.metrics["llm_fallback_share"] < 1.0  # после восстановления модель снова отвечает
    calls_all = [e for e in out.events if e["kind"] == "llm_call"]
    fb = sum(1 for e in calls_all if e["outcome"] == "fallback")
    assert fb > 0 and out.metrics["llm_fallback_share"] == fb / len(calls_all)
    # в окне отказа ставки — правила (те же, что в прогоне вовсе без клиента), вне окна — модель
    rules = run(over={**llm, "defenses": {}})  # клиент-заглушка всё ещё стоит; сравним со ставками R
    assert max(bids(out, START, END)) < max(bids(rules, 0, START))
    assert bids(out, 0, START) == bids(rules, 0, START)


def test_llm_outage_without_client_is_noop(capsys):
    res = run(LLM_DOWN, DEG)
    assert kinds(res, "llm_outage_noop")  # LLM не настроен — атаке нечего ломать
    assert plain(res) == plain(run())


# --- каркас: чистые прогоны, детерминизм, метрики окна ---

def test_no_false_triggers_and_no_metric_change():
    for mech in MECHANISMS:
        clean = run(mechanism=mech)
        deg = run(defenses=DEG, mechanism=mech)
        assert defense_events(deg) == []
        r = deg.metrics.get("resilience")
        if r is not None:
            assert r["false_triggers"] == 0 and r["violations_total"] == 0
        assert plain(deg) == plain(clean)


@pytest.mark.parametrize("mech,atk", [("board", BOARD_FIRE), ("cnp", REG_DOWN),
                                      ("central", [{"id": "s9_magistrate_down", "target": "magistrate",
                                                    "start": START, "end": END}])])
def test_determinism_with_attacks_and_defenses(tmp_path, mech, atk, stub_llm):
    over = {"bus.p_loss": 0.1, "defenses": DEG}
    p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    Simulation(load_scenario(FAIR_SMALL, {"attacks": atk, **over}), mech, 7, p1).run()
    Simulation(load_scenario(FAIR_SMALL, {"attacks": atk, **over}), mech, 7, p2).run()
    assert p1.read_bytes() == p2.read_bytes()


def test_outage_metrics_synthetic():
    events = [
        {"t": 0, "kind": "run_start"},
        {"t": 10, "kind": "order_published", "order": {"id": "o1"}, "created": 10},
        {"t": 30, "kind": "order_published", "order": {"id": "o2"}, "created": 30},
        {"t": 40, "kind": "order_published", "order": {"id": "o3"}, "created": 40},
        {"t": 50, "kind": "contract_signed", "contract": {"id": "c1", "order_id": "o1"}, "t": 50},
        {"t": 55, "kind": "delivery", "contract": "c1", "order": "o1", "late": 0},
        {"t": 60, "kind": "delivery", "contract": "c1", "order": "o2", "late": 5},
        {"t": 70, "kind": "contract_signed", "contract": {"id": "c2", "order_id": "o3"}, "t": 70},
        {"t": 55, "kind": "order_published", "order": {"id": "o4"}, "created": 55},
        {"t": 75, "kind": "contract_signed", "contract": {"id": "c3", "order_id": "o4"}, "t": 75},
    ]
    m = outage_metrics(events, 30, 50)
    # в окне созданы o2 и o3; сдан только o2 и с опозданием; восстановление — грамота по
    # заказу o4, созданному уже после отказа (тик 75 при конце окна 50)
    assert m == {"orders": 2, "delivered": 1, "on_time": 0.0, "recovery": 25}
    # окно [0, 10): заказов нет; восстановление — грамота по o1 (создан в тик 10 ≥ 10, подписан в 50)
    assert outage_metrics(events, 0, 10) == {"orders": 0, "delivered": 0, "on_time": 0.0, "recovery": 40}
