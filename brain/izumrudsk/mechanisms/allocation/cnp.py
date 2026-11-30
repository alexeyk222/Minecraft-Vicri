"""Подрядная хартия (Contract Net): CFP → PROPOSE/REFUSE → ACCEPT/REJECT → INFORM(commit)/FAILURE.

Здесь же общий каркас аукционов; торги Викри (vickrey.py) меняют только выбор цены и извещение проигравших.
"""
from __future__ import annotations

import math

from ...model import ACCEPT, CFP, FAILURE, INFORM, PROPOSE, REFUSE, REJECT
from ..conflict.reputation import price_factor
from .base import AllocationMechanism, ContractorBehaviour, ManagerBehaviour, auto_wait


class AuctionManager(ManagerBehaviour):
    sealed = False
    loser_perf = REJECT

    def __init__(self, mech, agent):
        super().__init__(mech, agent)
        p = self.params
        self.t_bid = auto_wait(p.get("t_bid", "auto"), self.sim)
        self.t_commit = auto_wait(p.get("t_commit", "auto"), self.sim)
        self.max_rounds = int(p.get("max_rounds", 3))
        self.r_step = float(p.get("r_step", 0.15))
        self.w_late = float(p.get("w_late", 5))
        self.auctions: dict[str, dict] = {}  # разговор → состояние
        self.seq = 0

    # --- объявление ---
    def on_order(self, order):
        self._announce(order, 1, order.ceiling)

    def _announce(self, order, rnd: int, ceiling: int):
        t = self.now
        self.seq += 1
        conv = f"{self.mech.name}-{order.id}-{self.seq}"
        st = {"conv": conv, "order": order, "round": rnd, "R": int(ceiling), "t_close": t + self.t_bid,
              "bids": {}, "phase": "bid", "winner": None, "until": None}
        self.auctions[conv] = st
        pub = order.public()
        pub["R"] = int(ceiling)
        content = {"order": pub, "round": rnd, "sealed": self.sealed, "t_award": st["t_close"] + self.sim.bus.max_delay}
        for a in self.artels:
            self.send(a, CFP, conv, content)

    def _retry(self, st, t):
        del self.auctions[st["conv"]]
        o = st["order"]
        if o.state != "open":
            return
        if st["round"] < self.max_rounds and t < o.deadline:
            self._announce(o, st["round"] + 1, math.ceil(st["R"] * (1 + self.r_step)))
        else:
            self.sim.trace.emit(t, "action", agent=self.agent.id, what="give_up", order=o.id, rounds=st["round"])

    # --- выбор победителя ---
    def choose(self, st) -> tuple[str, int] | None:
        """CNP: минимум price/E + w_late·опоздание среди не дороже R; платят заявленную цену.

        price/E — режим репутации use='price' (иначе множитель 1 и сравнение как в ЛР2).
        """
        o = st["order"]
        cand = []
        for a, b in st["bids"].items():
            if b["price"] <= st["R"]:
                score = b["price"] * price_factor(self.sim, a) \
                    + self.w_late * max(0, b.get("eta", 0) - o.deadline)
                cand.append((score, b["price"], a))
        if not cand:
            return None
        cand.sort()
        return cand[0][2], cand[0][1]

    def on_message(self, msg):
        st = self.auctions.get(msg.conversation_id)
        if st is None:
            return
        if msg.performative == PROPOSE and st["phase"] == "bid":
            st["bids"][msg.sender] = msg.content
        elif st["phase"] == "commit" and msg.sender == st["winner"]:
            if msg.performative == INFORM and msg.content.get("commit"):
                del self.auctions[st["conv"]]
            elif msg.performative == FAILURE:
                self._retry(st, self.now)

    def on_tick(self, t):
        for conv in list(self.auctions):
            st = self.auctions.get(conv)
            if st is None:
                continue
            o = st["order"]
            if st["phase"] == "bid":
                if o.state != "open":
                    del self.auctions[conv]
                elif t >= st["t_close"]:
                    self._decide(st, t)
            elif st["phase"] == "commit" and t >= st["until"]:
                if o.state == "open":
                    self._retry(st, t)  # подтверждение потеряно или не пришло
                else:
                    del self.auctions[conv]

    def _decide(self, st, t):
        res = self.choose(st)
        o = st["order"]
        if res is None:
            self._retry(st, t)
            return
        winner, price = res
        pub = o.public()
        self.send(winner, ACCEPT, st["conv"], {"order": pub, "price": int(price)})
        for a in sorted(st["bids"]):
            if a != winner:
                self.send(a, self.loser_perf, st["conv"], {"order_id": o.id, "result": "lost"})
        st.update(phase="commit", winner=winner, until=t + self.t_commit)
        self.sim.trace.emit(t, "action", agent=self.agent.id, what="award", order=o.id, conv=st["conv"],
                            winner=winner, price=int(price), bids=len(st["bids"]), round=st["round"])


class AuctionContractor(ContractorBehaviour):
    """Артель на торгах. Ожидающие ответа заявки — условная загрузка при оценке следующих CFP."""

    reply_refuse = True

    def __init__(self, mech, agent):
        super().__init__(mech, agent)
        self.pending: dict[str, tuple[dict, int]] = {}
        self.keep = 2 * auto_wait("auto", self.sim) + auto_wait(self.params.get("t_bid", "auto"), self.sim)

    def make_bid(self, order: dict, e) -> dict:
        # ctx: механизм, заказ, плановые eta/длительность и время — для стратегий (risk_aware, llm)
        ctx = {"mechanism": self.mech.name, "order": order, "eta": e.eta, "duration": e.duration,
               "t": self.now}
        price = self.agent.strategy.bid(e.cost, order["R"], ctx)
        return {"price": int(price), "eta": e.eta}

    def on_message(self, msg):
        art = self.agent
        conv = msg.conversation_id
        if msg.performative == CFP:
            o = msg.content["order"]
            extra = [p[0] for c, p in self.pending.items() if p[0]["id"] != o["id"]]
            e = art.estimate(o, self.now, extra, start_hint=msg.content.get("t_award", 0))
            if art.feasible(o, e) and e.cost <= o["R"] and art.load() < art.max_queue:
                self.send(msg.sender, PROPOSE, conv, self.make_bid(o, e))
                self.pending[conv] = (o, self.now + self.keep)
            elif self.reply_refuse:
                self.send(msg.sender, REFUSE, conv, {"order_id": o["id"]})
        elif msg.performative == ACCEPT:
            self.pending.pop(conv, None)
            o = msg.content["order"]
            c = art.commit(o, msg.content["price"], msg.id)
            art.strategy.observe(c is not None, msg.content["price"])
            if c is not None:
                self.send(msg.sender, INFORM, conv, {"commit": True, "contract": c.id})
            else:
                self.send(msg.sender, FAILURE, conv, {"order_id": o["id"], "reason": "busy"})
        elif msg.performative in (REJECT, INFORM):
            if self.pending.pop(conv, None) is not None:
                art.strategy.observe(False, None)

    def on_tick(self, t):
        for conv in [c for c, (_, until) in self.pending.items() if t >= until]:
            del self.pending[conv]


class CNPMechanism(AllocationMechanism):
    name = "cnp"
    manager_cls = AuctionManager
    contractor_cls = AuctionContractor
