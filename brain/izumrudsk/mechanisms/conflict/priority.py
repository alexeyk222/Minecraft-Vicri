"""Правила приоритета (ЛР3): порядок заявок на сырьё и дисциплина очереди парома.

Класс заказа (garrison > commercial), затем срочность (меньший запас времени — раньше).
"""
from __future__ import annotations

from ...registry import TREASURY
from . import is_garrison
from .toll import toll_amount

GARRISON, GUARD, COMMERCIAL = 0, 1, 2  # ранги: гарнизон, стража, остальные


def class_rank(owner_class: str) -> int:
    return {"garrison": GARRISON, "guard": GUARD}.get(owner_class, COMMERCIAL)


def order_class(order_id: str) -> str:
    return "garrison" if is_garrison(order_id) else "commercial"


def priority_key(req: dict) -> tuple:
    """Ключ очереди: (класс, срочность, время заявки, номер). req: {cls, deadline, t_req, seq}."""
    deadline = req.get("deadline")
    t_req = req.get("t_req", 0)
    urgency = (deadline - t_req) if isinstance(deadline, int) else 10 ** 9
    return (class_rank(req.get("cls", "commercial")), urgency, t_req, req["seq"])


def sort_requests(reqs: list[dict]) -> list[dict]:
    return sorted(reqs, key=priority_key)


class Ferry:
    """Паром: ребро capacity=1, одну телегу переводит за length тактов.

    Режим «до» — строго FIFO. С механизмом приоритета очередь упорядочена по
    priority_key. Норма P (уступить очередь за плату) при включённых нормах:
    головной коммерческой очереди может продать место телеге гарнизона.
    Плата за проезд (toll, налог Пигу) включается разделом conflict.toll:
    выручка — в казну, дисциплина очереди не меняется.
    """

    def __init__(self, world, trace, edge: tuple[str, str], priority: bool, norms_cfg: dict | None,
                 yield_min_slack: int):
        self.world = world
        self.trace = trace
        self.edge = edge
        self.length = world.dist(*edge)
        self.priority = priority
        self.norms_cfg = norms_cfg
        self.yield_min_slack = int(yield_min_slack)
        # toll (по желанию, ЛР3): конфиг читается из сценария; по умолчанию выключен
        toll_cfg = world.scenario.section("conflict").get("toll") or {}
        self.toll = toll_cfg if toll_cfg.get("enabled") else None
        self.toll_revenue = 0
        self.holder: str | None = None
        self.t_grant = 0
        self.queue: dict[str, dict] = {}  # agent → заявка {cls, deadline, t_req, seq, waited}
        self.seq = 0
        self.log: list[dict] = []  # завершённые переходы {agent, t0, ticks, held}
        self.grants = 0
        self.waited_total = 0

    def _slot(self) -> int:
        """Сколько тактов паром занят переходом (для платы: задержка каждому в очереди)."""
        return self.length + (int(self.norms_cfg["slot_extra"]) if self.norms_cfg else 0)

    def toll_quote(self) -> int:
        """Текущая плата за проезд (за задержку тем, кто уже стоит в очереди)."""
        if self.toll is None:
            return 0
        return toll_amount(self.toll, len(self.queue), self._slot())

    def _charge_toll(self, agent_id: str) -> None:
        """Выдача парома: с проезжающего — плата за задержку очереди, в казну."""
        if self.toll is None:
            return
        if agent_id not in self.world.ledger.wallets:
            return  # институты (стража, судья) без кошелька паром не оплачивают
        t = self.world.t
        asked = toll_amount(self.toll, len(self.queue), self._slot())
        pay = min(asked, self.world.ledger.balance(agent_id))
        if pay > 0:
            self.world.ledger.transfer(t, agent_id, TREASURY, pay, "toll", "ferry")
        self.toll_revenue += pay
        self.trace.emit(t, "action", agent="ferry", what="toll", cart=agent_id,
                        amount=pay, asked=asked, queued=len(self.queue), slot=self._slot())

    def owns(self, a: str, b: str) -> bool:
        return {a, b} == set(self.edge)

    def acquire(self, agent_id: str, t: int, cls: str = "commercial", deadline: int | None = None) -> bool:
        """Запросить паром. True — можно идти (и уже шли). False — стоять в очереди."""
        if self.holder == agent_id:
            return True
        req = self.queue.get(agent_id)
        if req is None:
            self.seq += 1
            req = {"cls": cls, "deadline": deadline, "t_req": t, "seq": self.seq, "waited": 0}
            self.queue[agent_id] = req
        req["cls"], req["deadline"] = cls, deadline
        if self.holder is None:
            nxt = self._pick()
            if nxt is not None and nxt[0] == agent_id:
                waited = req["waited"]
                self.queue.pop(agent_id, None)
                self.holder = agent_id
                self.t_grant = t
                self.grants += 1
                self.waited_total += waited
                self._charge_toll(agent_id)
                self.trace.emit(t, "action", agent="ferry", what="ferry_grant", cart=agent_id,
                                waited=waited, mode="priority" if self.priority else "fifo")
                return True
        return False

    def tick_waiting(self) -> None:
        """Такт ожидания для всех, кто стоит в очереди."""
        for req in self.queue.values():
            req["waited"] += 1

    def _pick(self) -> tuple[str, dict] | None:
        """Очередной по дисциплине; при нормах — возможность уступки места за плату."""
        if not self.queue:
            return None
        if self.priority:
            items = sorted(self.queue.items(), key=lambda kv: priority_key(kv[1]))
        else:
            items = sorted(self.queue.items(), key=lambda kv: (kv[1]["t_req"], kv[1]["seq"]))
        head_id, head = items[0]
        if not self.priority and self.norms_cfg:
            # P: телега гарнизона может купить место у головы, если той спешить некуда
            for aid, req in items[1:]:
                if req["cls"] != "garrison" or head["cls"] == "garrison":
                    continue
                slack = head.get("deadline")
                if isinstance(slack, int) and slack - head["t_req"] >= self.yield_min_slack:
                    self._yield(head_id, aid)
                    return aid, req
        return head_id, head

    def _yield(self, seller_id: str, buyer_id: str) -> None:
        """Уступка места за плату: перевод изумрудов, запись в трассу."""
        t = self.world.t
        fee = int(self.norms_cfg["yield_price"])
        led = self.world.ledger
        led.transfer(t, buyer_id, seller_id, fee, "queue_yield", "ferry")
        self.queue[buyer_id]["t_req"], self.queue[seller_id]["t_req"] = \
            self.queue[seller_id]["t_req"], self.queue[buyer_id]["t_req"]
        self.trace.emit(t, "action", agent="ferry", what="queue_yield", seller=seller_id,
                        buyer=buyer_id, fee=fee)

    def release(self, agent_id: str, t: int) -> None:
        """Телега сошла с парома: время удержания — от выдачи до схода (включая ремонт)."""
        if self.holder != agent_id:
            return
        held = t - self.t_grant
        self.log.append({"agent": agent_id, "t0": self.t_grant, "ticks": held})
        self.trace.emit(t, "action", agent="ferry", what="ferry_cross", cart=agent_id,
                        held=held, slot=self.length + int(self.norms_cfg["slot_extra"]) if self.norms_cfg else None)
        self.holder = None
