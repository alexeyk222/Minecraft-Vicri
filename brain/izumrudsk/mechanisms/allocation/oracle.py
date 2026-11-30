"""Эталон «oracle»: приказная хартия с полной информацией и мгновенным каналом без потерь.

Магистрат раз в T_round читает истинные cost/eta (те же формулы, что у самой артели) и назначает
венгерским алгоритмом; грамоты подписываются указом, сообщений нет и они считаются равными нулю.
Верхняя планка для сравнения механизмов и для цены анархии в ЛР3.
"""
from __future__ import annotations

import math

from .base import AllocationMechanism, ManagerBehaviour
from .hungarian import hungarian


class OracleManager(ManagerBehaviour):
    def __init__(self, mech, agent):
        super().__init__(mech, agent)
        p = self.params
        self.T_round = int(p.get("T_round", 4))
        self.q = int(p.get("q", 2))
        self.m_fix = float(p.get("m_fix", 0.1))
        self.w_late = float(p.get("w_late", 5))
        self.BIG = float(p.get("BIG", 1e9))
        self.next_round = 0
        self.k = 0

    def on_tick(self, t):
        if t < self.next_round:
            return
        self.next_round = t + self.T_round
        orders = self.agent.open_orders()
        if not orders:
            return
        self.k += 1
        est: dict[str, dict] = {}
        cols: list[tuple[object, int, float]] = []
        for a in sorted(self.sim.artels, key=lambda x: x.id):
            e = {o.id: a.estimate(o.public(), t) for o in orders}
            e = {oid: x for oid, x in e.items() if x is not None}
            if not e:
                continue
            est[a.id] = e
            wait = sum(x.duration for x in e.values()) / len(e)
            for s in range(self.q):  # до q заказов на артель; слот s ждёт s средних работ
                cols.append((a, s, wait))
        if not cols:
            return
        matrix = []
        for o in orders:
            row = []
            for a, s, wait in cols:
                x = est[a.id].get(o.id)
                if x is None or x.cost > o.ceiling or x.eta + s * wait > o.deadline + a.accept_slack:
                    row.append(self.BIG)
                    continue
                row.append(x.cost + self.w_late * max(0.0, x.eta + s * wait - o.deadline) + 1e-3 * s)
            matrix.append(row)
        pairs, _ = hungarian(matrix)
        signed = 0
        for i, j in pairs:
            if matrix[i][j] >= self.BIG:
                continue  # невыполнимо — ждёт следующего раунда
            a = cols[j][0]
            o = orders[i]
            x = est[a.id][o.id]
            price = min(o.ceiling, math.ceil(x.cost * (1 + self.m_fix)))
            if a.commit(o.public(), price, authority=f"decree-o{self.k}") is not None:
                signed += 1
        self.sim.trace.emit(t, "action", agent=self.agent.id, what="oracle_assign", round=self.k,
                            rows=len(orders), cols=len(cols), assigned=signed)


class OracleMechanism(AllocationMechanism):
    name = "oracle"
    manager_cls = OracleManager
