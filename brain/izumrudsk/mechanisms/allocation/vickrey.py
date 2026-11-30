"""Торги (обратный аукцион Викри): закрытые ставки, побеждает меньшая, платят вторую (одна ставка — R)."""
from __future__ import annotations

from ...model import INFORM
from ..conflict.reputation import price_factor
from .base import AllocationMechanism
from .cnp import AuctionContractor, AuctionManager


def vickrey_outcome(bids: dict[str, int], ceiling: int) -> tuple[str, int] | None:
    """Победитель и цена: минимальная ставка (при равенстве — меньший id), платят вторую ставку.

    Ставки выше потолка R не участвуют; при единственном участнике платят R.
    """
    valid = sorted((int(b), a) for a, b in bids.items() if int(b) <= int(ceiling))
    if not valid:
        return None
    winner = valid[0][1]
    price = valid[1][0] if len(valid) > 1 else int(ceiling)
    return winner, price


class VickreyManager(AuctionManager):
    sealed = True
    loser_perf = INFORM

    def choose(self, st):
        """Викри: побеждает минимальная ставка (при use='price' — ставка/E репутации);
        платят вторую заявку; в режиме цены/E выплата не выше ставки победителя."""
        bids = {a: int(b["bid"]) for a, b in st["bids"].items() if int(b["bid"]) <= int(st["R"])}
        if not bids:
            return None
        winner = min(bids, key=lambda a: (bids[a] * price_factor(self.sim, a), bids[a], a))
        if len(bids) == 1:
            price = int(st["R"])
        else:
            price = min(b for a, b in bids.items() if a != winner)
        if price > bids[winner] and price_factor(self.sim, winner) != 1.0:
            price = bids[winner]  # деление на E могло выбрать не самую дешёвую ставку
        return winner, price


class VickreyContractor(AuctionContractor):
    reply_refuse = False  # невыполнимые молчат

    def make_bid(self, order, e):
        ctx = {"mechanism": "vickrey", "order": order, "eta": e.eta, "duration": e.duration, "t": self.now}
        return {"bid": int(self.agent.strategy.bid(e.cost, order["R"], ctx))}


class VickreyMechanism(AllocationMechanism):
    name = "vickrey"
    manager_cls = VickreyManager
    contractor_cls = VickreyContractor
