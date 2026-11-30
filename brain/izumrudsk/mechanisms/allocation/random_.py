"""Случайное назначение — настоящая нижняя планка: заказ уходит случайной артели, владеющей навыком.

Назначенная артель обязана принять заказ, если физически может (навык и сырьё доступны), даже если
не успевает к сроку; опоздания и срывы — на её совести. Навыки артелей публичны (устав города).
"""
from __future__ import annotations

import math

from ...model import AGREE, REFUSE, REQUEST
from .base import AllocationMechanism, ContractorBehaviour, ManagerBehaviour, auto_wait


class RandomManager(ManagerBehaviour):
    def __init__(self, mech, agent):
        super().__init__(mech, agent)
        self.rng = self.sim.rng_mechanism
        self.tried: dict[str, list[str]] = {}
        self.awaiting: dict[str, tuple[str, int]] = {}
        self.wait = auto_wait("auto", self.sim)
        self.owners: dict[str, list[str]] = {}
        for spec in self.sim.scenario.artels:
            for p in spec.skills:
                self.owners.setdefault(p, []).append(spec.id)
        for lst in self.owners.values():
            lst.sort()

    def on_order_returned(self, order):
        self.tried.pop(order.id, None)

    def on_message(self, msg):
        if msg.performative in (AGREE, REFUSE):
            oid = msg.content.get("order_id")
            if oid in self.awaiting and self.awaiting[oid][0] == msg.sender:
                del self.awaiting[oid]

    def on_tick(self, t):
        for oid, (_, until) in list(self.awaiting.items()):
            if t >= until:
                del self.awaiting[oid]
        for o in self.agent.open_orders():
            if o.id in self.awaiting:
                continue
            tried = self.tried.setdefault(o.id, [])
            cand = [a for a in self.owners.get(o.product, []) if a not in tried]
            if not cand:
                continue
            a = self.rng.choice(cand)
            tried.append(a)
            self.send(a, REQUEST, f"random-{o.id}-{len(tried)}", {"ask": "assign", "order": o.public()})
            self.awaiting[o.id] = (a, t + self.wait)


class RandomContractor(ContractorBehaviour):
    def on_message(self, msg):
        if msg.performative != REQUEST or msg.content.get("ask") != "assign":
            return
        art = self.agent
        o = msg.content["order"]
        e = art.estimate(o, self.now)
        ok = False
        if e is not None and art.load() < art.max_queue:
            # обязана принять: force обходит проверку срока, цена по-прежнему не выше R
            price = min(o["R"], math.ceil(e.cost * (1 + float(self.params.get("m_fix", 0.1)))))
            ok = art.commit(o, price, msg.id, force=True) is not None
        self.send(msg.sender, AGREE if ok else REFUSE, msg.conversation_id, {"order_id": o["id"]})


class RandomMechanism(AllocationMechanism):
    name = "random"
    manager_cls = RandomManager
    contractor_cls = RandomContractor
