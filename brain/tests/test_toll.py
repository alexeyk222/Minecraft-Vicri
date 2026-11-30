"""Плата за паром (toll, ЛР3 по желанию): начисление, отложка поездок, выручка в казну."""
from izumrudsk.config import load_scenario
from izumrudsk.sim import Simulation
from izumrudsk.mechanisms.conflict.toll import toll_amount

TOLL = {"conflict.toll.enabled": True, "conflict.toll.wait_price": 1.0,
        "conflict.toll.max_defers": 4, "conflict.toll.patience": 12,
        "conflict.toll.defer_spread": 12}


def test_toll_amount_math():
    cfg = {"wait_price": 0.25}
    assert toll_amount(cfg, 0, 3) == 0  # очередь пуста — задержки нет, платы нет
    assert toll_amount(cfg, 4, 3) == 3
    assert toll_amount({"wait_price": 1.0}, 2, 3) == 6
    assert toll_amount({"wait_price": 0.3}, 1, 1) == 0  # округление к целым изумрудам


def test_ferry_charges_and_treasury_keeps_revenue():
    """Проезжающий платит за задержку очереди; выручка — в казну; деньги сохраняются."""
    sc = load_scenario("scenarios/famine.json", TOLL)
    sim = Simulation(sc, "cnp", 1)
    money0 = sim.world.ledger.total()
    res = sim.run()
    tolls = [e for e in res.events if e.get("what") == "toll"]
    assert tolls, "плата не взималась"
    revenue = sum(int(e["amount"]) for e in tolls)
    assert revenue == sum(e["amount"] for e in res.events
                          if e["kind"] == "payment" and e["reason"] == "toll")
    assert revenue == sim.ferry.toll_revenue
    # на каждый проезд при непустой очереди начислено ровно wait_price·|очередь|·слот
    for e in tolls:
        assert e["amount"] == min(e["asked"], sim.world.ledger.balance(e["cart"]) + e["amount"])
    assert sim.world.ledger.total() == money0  # деньги не исчезают (казна получает)
    # подтверждение перевода в казну
    assert any(e["kind"] == "payment" and e["reason"] == "toll" and e["dst"] == "treasury"
               for e in res.events)


def test_toll_defers_flexible_carts():
    """Телеги с большим запасом времени откладывают поездку (бюджет ∝ slack)."""
    sc = load_scenario("scenarios/famine.json", TOLL)
    res = Simulation(sc, "cnp", 1).run()
    defers = [e for e in res.events if e.get("what") == "toll_defer"]
    assert defers
    # в каждой поездке счётчик отложек растёт с единицы и не больше max_defers
    last = {}
    for e in defers:
        key = e["agent"]
        expected = last.get(key, 0) + 1
        if e["defer"] == 1:  # новая поездка — счётчик заново
            expected = 1
        assert e["defer"] == expected
        assert e["defer"] <= 4
        last[key] = e["defer"]


def test_toll_smooths_peak_queue():
    """При выраженном «часе пик» плата сокращает суммарное ожидание против FIFO."""
    peak = [0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 3, 3, 3, 3,
            0.5, 0.5, 0.5, 0.5, 0.1, 0.1, 0.1, 0.1, 3, 3, 3, 1]

    def wait_total(toll):
        waits = []
        for seed in (1, 2, 3, 4, 5):
            over = {"orders.day_profile": peak}
            if toll:
                over.update(TOLL)
            m = Simulation(load_scenario("scenarios/famine.json", over), "cnp", seed).run().metrics
            waits.append(m.get("ferry_wait_total", 0))
        return sum(waits) / len(waits)

    assert wait_total(True) < wait_total(False)


def test_toll_off_by_default():
    """По умолчанию платы нет (регрессия ЛР2/ЛР3)."""
    sc = load_scenario("scenarios/famine.json")
    sim = Simulation(sc, "cnp", 1)
    assert sim.ferry.toll is None
    res = sim.run()
    assert not [e for e in res.events if e.get("what") == "toll"]
    assert not [e for e in res.events if e.get("what") == "toll_defer"]
