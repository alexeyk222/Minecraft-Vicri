"""Приказная хартия: магистрат опрашивает артели раз в T_round и назначает венгерским алгоритмом."""
from __future__ import annotations

import math

from ...model import AGREE, INFORM, REFUSE, REQUEST
from ..conflict.reputation import price_factor
from .base import AllocationMechanism, ContractorBehaviour, ManagerBehaviour, auto_wait
from .hungarian import hungarian


class CentralManager(ManagerBehaviour):
    def __init__(self, mech, agent):
        super().__init__(mech, agent)
        p = self.params
        self.T_round = int(p.get("T_round", 4))
        self.t_wait = auto_wait(p.get("t_wait", "auto"), self.sim)
        self.q = int(p.get("q", 2))
        self.m_fix = float(p.get("m_fix", 0.1))
        self.w_late = float(p.get("w_late", 5))
        self.BIG = float(p.get("BIG", 1e9))
        self.reply_wait = auto_wait("auto", self.sim)
        self.round = None
        self.k = 0
        self.next_round = 0
        self.awaiting: dict[str, tuple[str, int]] = {}  # заказ → (артель, срок ответа)

    def on_tick(self, t):
        for oid, (_, until) in list(self.awaiting.items()):
            if t >= until:
                del self.awaiting[oid]  # ответ не пришёл; грамоту, если есть, видно в реестре
        if self.round is None and t >= self.next_round:
            self.next_round = t + self.T_round
            orders = [o for o in self.agent.open_orders() if o.id not in self.awaiting]
            if orders:
                self.k += 1
                conv = f"central-r{self.k}"
                t_close = t + self.t_wait
                self.round = {"conv": conv, "orders": [o.id for o in orders], "t_close": t_close, "replies": {}}
                content = {"ask": "status", "orders": [o.public() for o in orders],
                           "t_award": t_close + self.sim.bus.max_delay}
                for a in self.artels:
                    self.send(a, REQUEST, conv, content)
        elif self.round is not None and t >= self.round["t_close"]:
            self._solve(t)
            self.round = None

    def on_message(self, msg):
        if self.round is not None and msg.conversation_id == self.round["conv"] and msg.performative == INFORM:
            self.round["replies"][msg.sender] = msg.content
        elif msg.performative in (AGREE, REFUSE):
            oid = msg.content.get("order_id")
            if oid in self.awaiting and self.awaiting[oid][0] == msg.sender:
                del self.awaiting[oid]

    def build_matrix(self, orders, replies):
        """Строки — заказы, столбцы — слоты артелей (до q на артель; слот k ждёт k средних работ)."""
        cols = []
        for a in sorted(replies):
            est = replies[a].get("est", {})
            if not est:
                continue
            wait = sum(e[2] for e in est.values()) / len(est)
            for k in range(self.q):
                cols.append((a, k, wait))
        matrix = []
        for o in orders:
            row = []
            for a, k, wait in cols:
                e = replies[a]["est"].get(o.id)
                if e is None or e[0] > o.ceiling:
                    row.append(self.BIG)
                    continue
                cost, eta = e[0], e[1] + k * wait
                # cost/E — режим репутации use='price': чужим выгоднее, нарушителям дороже
                row.append(cost * price_factor(self.sim, a) + self.w_late * max(0.0, eta - o.deadline) + 1e-3 * k)
            matrix.append(row)
        return cols, matrix

    def _solve(self, t):
        rnd = self.round
        orders = [self.agent.orders[oid] for oid in rnd["orders"]]
        orders = [o for o in orders if o.state == "open" and o.id not in self.awaiting]
        cols, matrix = self.build_matrix(orders, rnd["replies"])
        if not orders or not cols:
            return
        pairs, total = hungarian(matrix)
        chosen = []
        for i, j in pairs:
            if matrix[i][j] >= self.BIG:
                continue  # невыполнимо — ждёт следующего раунда
            a, k, _ = cols[j]
            chosen.append((a, k, orders[i]))
        self.sim.trace.emit(t, "action", agent=self.agent.id, what="assign_round", round=rnd["conv"],
                            rows=len(orders), cols=len(cols), assigned=len(chosen), total=round(total, 3))
        for a, k, o in sorted(chosen, key=lambda x: (x[0], x[1])):
            cost = rnd["replies"][a]["est"][o.id][0]
            price = min(o.ceiling, math.ceil(cost * (1 + self.m_fix)))
            self.send(a, REQUEST, f"{rnd['conv']}-{o.id}", {"ask": "assign", "order": o.public(), "price": price})
            self.awaiting[o.id] = (a, t + self.reply_wait)


class CentralContractor(ContractorBehaviour):
    def on_message(self, msg):
        art = self.agent
        if msg.performative != REQUEST:
            return
        if msg.content.get("ask") == "status":
            est = {}
            for o in msg.content["orders"]:
                e = art.estimate(o, self.now, start_hint=msg.content.get("t_award", 0))
                if art.feasible(o, e):
                    est[o["id"]] = [e.cost, e.eta, e.duration]
            self.send(msg.sender, INFORM, msg.conversation_id,
                      {"est": est, "busy_until": art.busy_until(self.now)})
        elif msg.content.get("ask") == "assign":
            o = msg.content["order"]
            e = art.estimate(o, self.now)
            ok = e is not None and msg.content["price"] >= e.cost and art.commit(o, msg.content["price"], msg.id)
            perf = AGREE if ok else REFUSE
            self.send(msg.sender, perf, msg.conversation_id, {"order_id": o["id"]})


class CentralMechanism(AllocationMechanism):
    name = "central"
    manager_cls = CentralManager
    contractor_cls = CentralContractor
