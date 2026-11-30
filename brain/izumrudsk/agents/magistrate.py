"""Магистрат: публикует заказы, ведёт механизм распределения (поведение менеджера), сверяется с реестром."""
from __future__ import annotations

from ..mechanisms.conflict.coalition import CoalitionManager
from ..model import INFORM
from .base import Agent


class Magistrate(Agent):
    role = "magistrate"

    def __init__(self, sim, silent=None):
        super().__init__("magistrate", sim, sim.world.city)
        self.orders = sim.world.orders
        self.incoming: list = []  # заказы, ещё не опубликованные
        self.behaviour = None
        self.silent = tuple(silent) if silent else None
        self.artel_ids: list[str] = []
        self.decree_no = 0  # порядковые номера указов (защита decrees отбрасывает устаревшие)
        # коалиция на составной заказ (ЛР3, по желанию): включается разделом conflict.coalition
        cfc = sim.scenario.section("conflict").get("coalition") or {}
        self.coalition = CoalitionManager(self, cfc) if cfc.get("enabled") else None

    def issue_decree(self, kind: str, *, product: str | None = None, order: str | None = None,
                     valid_until: int | None = None) -> dict:
        """Указ артелям (приоритет, запрет, отмена): номер, срок действия, издатель; рассылка INFORM.

        При защите seals указ печатачей писаря (поддельные указы отсекает seals, противоречия — decrees).
        """
        t = self.now
        self.decree_no += 1
        d = {"issuer": self.id, "no": self.decree_no, "kind": kind, "valid_until": valid_until}
        if product is not None:
            d["product"] = product
        if order is not None:
            d["order"] = order
        sealer = getattr(self.sim.registry, "sealer", None)
        if sealer is not None:
            d["seal"] = sealer.seal(d)
        self.trace.emit(t, "decree_issued", decree=d)
        for aid in self.artel_ids:
            self.send(aid, INFORM, f"decree-{d['no']}", {"decree": d})
        return d

    def is_silent(self, t: int) -> bool:
        return self.silent is not None and self.silent[0] <= t < self.silent[1]

    def issue_critical_decree(self, action: str, **params) -> dict:
        """Критичный указ (ЛР4): выплата вне грамоты, аннулирование грамоты, смена правила.

        С защитой quorum — петиция в совет старейшин (вступает в силу только после раунда
        кворума 2f+1 из 3f+1); без неё — немедленное исполнение (apply_critical_decree).
        """
        t = self.now
        self.decree_no += 1
        d = {"issuer": self.id, "no": self.decree_no, "kind": "critical", "action": action, **params}
        sealer = getattr(self.sim.registry, "sealer", None)
        if sealer is not None:  # та же печать писаря, что на обычных указах (защита seals)
            d["seal"] = sealer.seal(d)
        self.trace.emit(t, "decree_issued", decree=d, critical=True)
        council = getattr(self.sim, "council", None)
        if council is not None:
            council.petition(d, self)
        else:
            self.sim.apply_critical_decree(d, via="direct")
        return d

    def open_orders(self) -> list:
        return [o for o in self.orders.values() if o.state == "open"]

    def step(self, t: int) -> None:
        inbox = self.take_inbox()
        if self.is_silent(t):
            if inbox:
                self.trace.emit(t, "action", agent=self.id, what="ignored", n=len(inbox))
            return
        # коалиция: свои сообщения и, при фолбэке/baseline, заказы в обычный поток
        if self.coalition is not None:
            flow, inbox = self.coalition.tick(t, inbox)
        else:
            flow = []
        b = self.behaviour
        for o in self.incoming:
            self.orders[o.id] = o
            self.trace.emit(t, "order_published", order=o.public(), created=o.t_created)
            b.on_order(o)
        self.incoming = []
        for o in flow:
            self.orders[o.id] = o
            self.trace.emit(t, "order_published", order=o.public(), created=o.t_created)
            b.on_order(o)
        for o in list(self.orders.values()):
            if o.state == "returned":
                o.state = "open"
                self.trace.emit(t, "action", agent=self.id, what="order_reopened", order=o.id)
                if t <= o.deadline:
                    b.on_order_returned(o)
        for msg in inbox:
            b.on_message(msg)
        for o in list(self.orders.values()):
            if o.state == "open" and t > o.deadline:
                o.state = "expired"
                self.trace.emit(t, "action", agent=self.id, what="order_expired", order=o.id)
                b.on_order_expired(o)
        b.on_tick(t)
