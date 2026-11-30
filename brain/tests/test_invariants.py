"""Инварианты ядра на прогоне каждого механизма (в том числе с потерями и молчанием магистрата)."""
import pytest

from izumrudsk.config import load_scenario
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL, MECHANISMS

VARIANTS = {
    "base": {},
    "noise": {"disruptions.cart_p_break": 0.05, "disruptions.prod_sigma": 0.25},
    "lossy": {"bus.p_loss": 0.2, "bus.delay_mult": 3},
    "silent": {"magistrate.silent": [20, 40], "orders.lambda": 0.6},
    # мало сырья: ожидание у старосты, опоздания, срывы, неустойки, возврат заказов
    "scarce": {"villages.stock0": 30, "villages.harvest": 1, "villages.cap": 30},
    "dry": {"villages.stock0": 40, "villages.harvest": 0},
}


def check_tick(sim, money0):
    w = sim.world
    assert w.ledger.total() == money0, "деньги не сохраняются"
    assert all(v >= 0 for v in w.ledger.wallets.values()), "отрицательный кошелёк"
    for owner, stock in w.stocks.items():
        for good, q in stock.items():
            assert q >= 0, f"склад {owner}/{good} < 0"
    active = {}
    for c in sim.registry.contracts.values():
        if c.state == "active":
            assert c.order_id not in active, f"у {c.order_id} два исполнителя"
            active[c.order_id] = c.contractor
    assert w.ledger.balance("escrow") == sum(
        c.price for c in sim.registry.contracts.values() if c.state == "active"), "эскроу ≠ сумме действующих грамот"


def check_trace(events, money0):
    holder = {}
    for e in events:
        if e["kind"] == "contract_signed":
            oid = e["contract"]["order_id"]
            assert oid not in holder, f"второй исполнитель у {oid}"
            holder[oid] = e["contract"]["id"]
        elif e["kind"] == "delivery":
            assert holder.pop(e["order"]) == e["contract"]
        elif e["kind"] == "action" and e.get("what") == "contract_failed":
            assert holder.pop(e["order"]) == e["contract"]
        elif e["kind"] == "snapshot":
            assert e["money_total"] == money0
            assert sum(e["wallets"].values()) == money0
            for stock in e["stocks"].values():
                assert all(q >= 0 for q in stock.values())


@pytest.mark.parametrize("variant", list(VARIANTS))
@pytest.mark.parametrize("mechanism", MECHANISMS)
def test_invariants(mechanism, variant):
    sim = Simulation(load_scenario(FAIR_SMALL, VARIANTS[variant]), mechanism, 11)
    money0 = sim.world.ledger.total()
    while sim.t < sim.scenario.t_end:
        sim.step()
        check_tick(sim, money0)
    res = sim.run()
    check_trace(res.events, money0)
    assert res.metrics["orders"] > 0
    if variant == "dry":
        assert res.metrics["contracts_failed"] > 0  # путь срыва и неустойки действительно пройден


def test_scarce_gives_late_delivery():
    res = Simulation(load_scenario(FAIR_SMALL, VARIANTS["scarce"]), "central", 11).run()
    lates = [e for e in res.events if e["kind"] == "delivery" and e["late"] > 0]
    assert lates
    for e in lates:
        assert e["paid"] == max(0, e["price"] - 2 * e["late"])
