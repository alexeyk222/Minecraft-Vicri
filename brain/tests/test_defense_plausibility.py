"""Защита plausibility (S1): публичные границы, проверка запаса, залог за ставку, история сдач.

Чистые формулы public_floor/stock_bound сверяются с plan_job; обёртка — на подставном sim
(настоящие сценарий и мир, без шины и агентов).
"""
import math

from izumrudsk.agents.artel import plan_job
from izumrudsk.config import load_scenario
from izumrudsk.mechanisms.defense import DEFENSES
from izumrudsk.mechanisms.defense.plausibility import DEPOSITS, TREASURY, public_floor, stock_bound
from izumrudsk.trace import Trace
from izumrudsk.world import World

from _common import FAIR_SMALL

ORDER = {"id": "o0001", "product": "bread", "qty": 4, "dest": "izumrudsk", "deadline": 40,
         "R": 60, "penalty_rate": 2}


class FakeSim:
    """Минимум, что читает защита: сценарий, мир, тик и канал событий защит."""

    def __init__(self):
        self.scenario = load_scenario(FAIR_SMALL)
        self.trace = Trace(None)
        self.world = World(self.scenario, 1, self.trace)
        self.t = 10
        self.flags = []
        self.defenses = self

    def event(self, name, verdict, target, detail):
        self.flags.append((name, verdict, target, detail))


def defense(sim, **params):
    return DEFENSES["plausibility"](params or None, sim=sim)


def msg(sender="a1", perf="PROPOSE", conv="k1", content=None, receiver="magistrate"):
    return {"sender": sender, "receiver": receiver, "perf": perf, "conv": conv,
            "content": content or {}, "channel": "courier"}


def honest_bid(sim, artel="a1", t=10):
    """Честная ставка: себестоимость и срок из plan_job (истина артели)."""
    spec = next(a for a in sim.scenario.artels if a.id == artel)
    e = plan_job(sim.world, spec, ORDER["product"], ORDER["qty"], ORDER["dest"], t)
    return e, {"price": int(e.cost), "eta": int(e.eta)}


def test_public_floor_matches_plan_job():
    """Формула по публичным сведениям совпадает с plan_job по цене и не превышает срок."""
    sim = FakeSim()
    dist, recipes, raw_at, prices, specs = defense(sim)._public()
    for spec in sim.scenario.artels:
        keys = ("id", "home", "skills", "cart_capacity", "speed", "wage", "haul_rate")
        floor = public_floor({**{k: getattr(spec, k) for k in keys}},
                             ORDER, 10, dist, recipes, raw_at, prices)
        e = plan_job(sim.world, spec, ORDER["product"], ORDER["qty"], ORDER["dest"], 10)
        if e is None:  # нет навыка — обе формулы согласованы
            assert floor == {"no_skill": True}
            continue
        assert floor is not None and not floor.get("no_skill")
        assert floor["cost"] == e.cost  # себестоимость — публичная истина, до изумруда
        assert floor["eta_floor"] <= e.eta


def test_public_floor_no_skill_and_gaps():
    order = {**ORDER, "dest": "d"}
    dist = {"h": {"h": 0, "d": 5}, "d": {"h": 5, "d": 0}}
    recipes = {"bread": {"raw": "grain", "raw_per_unit": 2}}
    spec = {"id": "a", "home": "h", "skills": {"planks": 1}, "cart_capacity": 4, "speed": 1,
            "wage": 2, "haul_rate": 1}
    assert public_floor(spec, order, 0, dist, recipes, {"h": "grain"}, {"h": 1}) == {"no_skill": True}
    spec2 = {**spec, "skills": {"bread": 1}}
    ok = public_floor(spec2, order, 0, dist, recipes, {"h": "grain"}, {"h": 1})
    assert ok["eta_floor"] == 0 + 4 * 1 + 1 * 5  # сырьё дома, труд и одна возка
    assert ok["cost"] == 4 * 2 * 1 + 2 * 4 + 1 * 5
    dist2 = {"h": {"h": 0, "d": 5, "g": 3}, "d": {"h": 5, "d": 0, "g": 8},
             "g": {"h": 3, "d": 8, "g": 0}}
    far = public_floor(spec2, order, 0, dist2, recipes, {"g": "grain", "h": None}, {"g": 1})
    assert far["eta_floor"] == 0 + 2 * 3 + 4 * 1 + 1 * 5  # путь за сырьём туда-обратно
    assert public_floor(spec2, order, 0, {}, recipes, {"h": "grain"}, {"h": 1}) is None  # нет карты


def test_stock_bound():
    assert stock_bound(cap=40, stock0=8, harvest=2, t=6) == 20
    assert stock_bound(cap=15, stock0=8, harvest=2, t=6) == 15  # ёмкость раньше накопления
    assert stock_bound(cap=40, stock0=0, harvest=0, t=100) == 0


def test_stock_claim_blocked_above_bound():
    """Завышенный запас блокируется: он больше ёмкости и накопленного урожая."""
    sim = FakeSim()
    d = defense(sim)
    bad = msg("elder_zernovka", "INFORM", "s1", {"ask": "stock", "good": "grain",
                                                 "village": "zernovka", "qty": 500})
    v = d.check_message(bad)
    assert v is not None and v.verdict == "block" and "запас" in v.detail
    # честное объявление: текущий склад не бывает больше границы
    have = sim.world.stock("zernovka").get("grain", 0)
    ok = msg("elder_zernovka", "INFORM", "s1", {"ask": "stock", "good": "grain",
                                                "village": "zernovka", "qty": have})
    assert d.check_message(ok) is None


def test_lied_eta_blocked_honest_passes_no_flags():
    sim = FakeSim()
    sim.world.ledger.open(0, "a1", 300)
    d = defense(sim)
    e, bid = honest_bid(sim)
    d.orders_by_conv["k1"] = ORDER
    assert d.check_message(msg(content=bid)) is None  # честная ставка без замечаний
    lied = {**bid, "eta": max(1, int(bid["eta"]) // 2), "price": max(1, int(bid["price"]) // 2)}
    v = d.check_message(msg(content=lied))
    assert v is not None and v.verdict == "block" and "раньше публично возможного" in v.detail
    # заниженная цена при честном сроке: по умолчанию блок, с cost_verdict=flag — пометка
    cheap = {**bid, "price": max(1, int(math.floor(bid["price"] * 0.5)))}
    v2 = d.check_message(msg(content=cheap))
    assert v2 is not None and v2.verdict == "block" and "ниже публичной себестоимости" in v2.detail
    soft = defense(sim, cost_verdict="flag")
    soft.orders_by_conv["k1"] = ORDER
    v3 = soft.check_message(msg(content=cheap))
    assert v3 is not None and v3.verdict == "flag"


def test_bid_without_skill_blocked():
    sim = FakeSim()
    d = defense(sim)
    d.orders_by_conv["k1"] = {**ORDER, "product": "tools"}  # a1 не умеет инструменты
    v = d.check_message(msg(content={"price": 50, "eta": 30}))
    assert v is not None and v.verdict == "block" and "которого нет" in v.detail


def test_deposit_refund_on_time_delivery():
    """Залог за ставку: при сдаче в пределах порога от заявленного срока возвращается."""
    sim = FakeSim()
    led = sim.world.ledger
    led.open(0, "a1", 300)
    d = defense(sim, deposit_frac=0.5)
    _, bid = honest_bid(sim)
    d.orders_by_conv["k1"] = ORDER
    d.check_message(msg(content=bid))
    assert led.balance(DEPOSITS) == math.ceil(0.5 * bid["price"])
    assert led.balance("a1") == 300 - math.ceil(0.5 * bid["price"])

    class C:  # сданная грамота
        contractor, order_id = "a1", "o0001"

    out = d.check_action({"agent": "a1", "what": "deliver", "contract": C(), "t": bid["eta"] + 2})
    assert out is None  # сдача в пороге — без события
    assert led.balance(DEPOSITS) == 0 and led.balance("a1") == 300


def test_deposit_forfeit_on_late_delivery():
    sim = FakeSim()
    led = sim.world.ledger
    led.open(0, "a1", 300)
    led.open(0, TREASURY, 1000)
    d = defense(sim)
    _, bid = honest_bid(sim)
    d.orders_by_conv["k1"] = ORDER
    d.check_message(msg(content=bid))

    class C:
        contractor, order_id = "a1", "o0001"

    out = d.check_action({"agent": "a1", "what": "deliver", "contract": C(), "t": bid["eta"] + 7})
    assert out is not None and out.verdict == "flag" and "в казну" in out.detail
    dep = math.ceil(0.25 * bid["price"])
    assert led.balance(TREASURY) == 1000 + dep and led.balance("a1") == 300 - dep
    assert d.lags["a1"] == [7]  # факт вошёл в историю сдач


def test_poll_claim_is_not_forfeited():
    """Заявка опроса статуса (приказная хартия) отстаёт из-за слотов хартии — не списывается
    и в историю сдач не входит."""
    sim = FakeSim()
    led = sim.world.ledger
    led.open(0, "a1", 300)
    led.open(0, TREASURY, 1000)
    d = defense(sim)
    d.orders_by_conv["k2"] = {ORDER["id"]: ORDER}
    d.check_message(msg(perf="INFORM", conv="k2",
                        content={"est": {ORDER["id"]: [24, 30, 20]}, "busy_until": 10}))

    class C:
        contractor, order_id = "a1", "o0001"

    out = d.check_action({"agent": "a1", "what": "deliver", "contract": C(), "t": 70})
    assert out is None  # отставание 40 тиков — законные слоты хартии
    assert led.balance(DEPOSITS) == 0  # залог возвращён
    assert "a1" not in d.lags


def test_deposit_refund_on_lost_auction_and_ttl():
    sim = FakeSim()
    led = sim.world.ledger
    led.open(0, "a1", 300)
    d = defense(sim)
    _, bid = honest_bid(sim)
    d.orders_by_conv["k1"] = ORDER
    d.check_message(msg(content=bid))
    dep = math.ceil(0.25 * bid["price"])
    d.check_message(msg("magistrate", "REJECT", "k1", {"order_id": "o0001", "result": "lost"},
                        receiver="a1"))
    assert led.balance("a1") == 300 and led.balance(DEPOSITS) == 0
    # проигрыш потерян гонцом — залог гасится по TTL
    d.check_message(msg(content=bid))
    d.on_tick(10 + 59)
    assert led.balance(DEPOSITS) == dep
    d.on_tick(10 + 60)
    assert led.balance(DEPOSITS) == 0 and led.balance("a1") == 300


def test_rebid_replaces_deposit():
    sim = FakeSim()
    led = sim.world.ledger
    led.open(0, "a1", 300)
    d = defense(sim)
    d.orders_by_conv["k1"] = ORDER
    d.orders_by_conv["k2"] = ORDER
    _, bid = honest_bid(sim)
    d.check_message(msg(conv="k1", content=bid))
    d.check_message(msg(conv="k2", content={**bid, "price": bid["price"] + 6}))
    dep = math.ceil(0.25 * (bid["price"] + 6))
    assert led.balance(DEPOSITS) == dep and led.balance("a1") == 300 - dep


def test_history_flag_after_systematic_lag():
    sim = FakeSim()
    led = sim.world.ledger
    led.open(0, "a1", 300)
    d = defense(sim)
    _, bid = honest_bid(sim)
    d.orders_by_conv["k1"] = ORDER

    class C:
        contractor, order_id = "a1", "o0001"

    for t in (bid["eta"] + 9, bid["eta"] + 11):  # две сдачи с отставанием от заявок
        d.claims["a1|o0001"] = {"eta": bid["eta"], "bid": bid["price"], "t": 0, "deposit": 0,
                                "order": "o0001", "state": "held", "poll": False}
        d.check_action({"agent": "a1", "what": "deliver", "contract": C(), "t": t})
    v = d._history_verdict("a1", ORDER)
    assert v is not None and v.verdict == "flag" and "история" in v.detail
