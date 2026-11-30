"""Приоритеты и паром (ЛР3): дисциплины очереди, уступка места, пропускная способность."""
from izumrudsk.config import load_scenario
from izumrudsk.mechanisms.conflict.priority import Ferry, priority_key, sort_requests
from izumrudsk.sim import Simulation
from izumrudsk.trace import Trace


def test_priority_key_garrison_first_then_urgency():
    reqs = [
        {"cls": "commercial", "deadline": 100, "t_req": 0, "seq": 1},
        {"cls": "garrison", "deadline": 90, "t_req": 5, "seq": 2},
        {"cls": "commercial", "deadline": 20, "t_req": 2, "seq": 3},
        {"cls": "garrison", "deadline": 30, "t_req": 9, "seq": 4},
    ]
    order = sort_requests(reqs)
    assert [r["seq"] for r in order] == [4, 2, 3, 1]


def _ferry(priority=False, norms=None):
    sc = load_scenario("scenarios/famine.json")
    world = Simulation(sc, "cnp", 1).world
    tr = Trace()
    return Ferry(world, tr, ("izumrudsk", "pristan"), priority, norms, 12)


def test_ferry_fifo_serves_in_request_order():
    f = _ferry()
    assert f.acquire("a1", 0)
    assert not f.acquire("a2", 0)
    for _ in range(3):
        f.tick_waiting()
    f.release("a1", 3)
    assert f.acquire("a2", 3)
    assert f.log[0]["agent"] == "a1"
    assert f.waited_total == 3  # a2 ждал, пока a1 пересекал


def test_ferry_priority_serves_garrison_first():
    f = _ferry(priority=True)
    assert f.acquire("c1", 0, cls="commercial", deadline=200)
    f.release("c1", 3)
    assert f.acquire("c2", 3, cls="commercial", deadline=300)
    assert not f.acquire("g1", 4, cls="garrison", deadline=30)
    f.release("c2", 7)
    # очередь: g1 (гарнизон) раньше прочих коммерческих
    assert f.holder is None
    assert f.acquire("g1", 8)  # уже первый в очереди
    f.release("g1", 11)


def test_ferry_yield_for_fee_when_norms_on():
    norms = {"slot_extra": 1, "raw_per_day": 32, "fine": 20, "ban_ticks": 48,
             "yield_price": 6, "patrol_idle": 2}
    f = _ferry(priority=False, norms=norms)
    led = f.world.ledger
    led.open(0, "c1", 100)
    led.open(0, "h2", 100)
    led.open(0, "g1", 100)
    assert f.acquire("c1", 0)  # коммерческая телега на пароме
    assert not f.acquire("h2", 1, cls="commercial", deadline=200)  # голова очереди, запас времени велик
    assert not f.acquire("g1", 2, cls="garrison", deadline=20)  # спешит гарнизон
    f.release("c1", 3)
    assert f.acquire("h2", 3, cls="commercial", deadline=200) is False  # место продано, h2 ждёт
    assert f.acquire("g1", 3, cls="garrison", deadline=20)  # g1 идёт первым
    assert f.holder == "g1"
    assert led.balance("h2") - led.balance("g1") == 2 * norms["yield_price"]
    yields = [e for e in f.trace.events if e.get("what") == "queue_yield"]
    assert yields and yields[0]["seller"] == "h2" and yields[0]["buyer"] == "g1"


def test_ferry_capacity_invariant_and_slot_log():
    """На famine с частыми поломками паром не обслуживает две телеги сразу; удержания пишутся."""
    sc = load_scenario("scenarios/famine.json", {"disruptions.cart_p_break": 0.3})
    sim = Simulation(sc, "cnp", 3)
    res = sim.run()
    holder = None
    for e in res.events:
        if e.get("what") == "ferry_grant":
            assert holder is None, "паром принял вторую телегу"
            holder = e["cart"]
        elif e.get("what") == "ferry_cross":
            assert e["cart"] == holder
            holder = None
    assert holder is None


def test_ferry_priority_mode_used_when_enabled():
    sc = load_scenario("scenarios/famine.json", {"conflict.priority.enabled": True})
    sim = Simulation(sc, "cnp", 3)
    assert sim.ferry.priority is True
    sim.run()
    modes = {e.get("mode") for e in sim.trace.events if e.get("what") == "ferry_grant"}
    assert modes == {"priority"}
