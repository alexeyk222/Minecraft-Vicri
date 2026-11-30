"""Базовый агент: входящие, отправка через шину, шаг цикла BDI."""
from __future__ import annotations


class Agent:
    role = "agent"

    def __init__(self, agent_id: str, sim, pos: str):
        self.id = agent_id
        self.sim = sim
        self.world = sim.world
        self.bus = sim.bus
        self.trace = sim.trace
        self.pos = pos
        self.inbox: list = []

    @property
    def now(self) -> int:
        return self.sim.t

    def send(self, receiver: str, performative: str, conv: str, content: dict, channel: str = "courier"):
        return self.bus.send(self.now, self.id, receiver, performative, conv, content, channel)

    def take_inbox(self) -> list:
        msgs, self.inbox = self.inbox, []
        return msgs

    # Цикл BDI: revise_beliefs → options → filter (ограничения C) → plan → act
    def step(self, t: int) -> None:
        self.revise_beliefs(self.take_inbox(), None)
        opts = self.options(t)
        kept = self.filter(opts, t)
        self.plan(kept, t)
        self.act(t)

    def revise_beliefs(self, inbox: list, percepts) -> None:
        pass

    def options(self, t: int) -> list:
        return []

    def filter(self, options: list, t: int) -> list:
        return options

    def plan(self, options: list, t: int) -> None:
        pass

    def act(self, t: int) -> None:
        pass
