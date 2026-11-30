"""Интерфейс механизма распределения: пара поведений (магистрат и артель) поверх шины."""
from __future__ import annotations

import importlib


def auto_wait(value, sim) -> int:
    """'auto' — время на ответ гонца туда и обратно плюс тик."""
    if value in (None, "auto"):
        return 2 * sim.bus.max_delay + 1
    return int(value)


class ManagerBehaviour:
    """Сторона магистрата: on_order(order), on_message(msg), on_tick(t)."""

    def __init__(self, mechanism: "AllocationMechanism", agent):
        self.mech = mechanism
        self.agent = agent
        self.sim = agent.sim
        self.params = mechanism.params

    @property
    def now(self) -> int:
        return self.sim.t

    @property
    def artels(self) -> list[str]:
        return self.agent.artel_ids

    def send(self, receiver, performative, conv, content, channel="courier"):
        return self.agent.send(receiver, performative, conv, content, channel)

    def on_order(self, order) -> None:
        pass

    def on_order_returned(self, order) -> None:
        self.on_order(order)

    def on_order_expired(self, order) -> None:
        pass

    def on_message(self, msg) -> None:
        pass

    def on_tick(self, t: int) -> None:
        pass


class ContractorBehaviour:
    """Сторона артели: on_message(msg), on_tick(t)."""

    def __init__(self, mechanism: "AllocationMechanism", agent):
        self.mech = mechanism
        self.agent = agent
        self.sim = agent.sim
        self.params = mechanism.params

    @property
    def now(self) -> int:
        return self.sim.t

    def send(self, receiver, performative, conv, content, channel="courier"):
        return self.agent.send(receiver, performative, conv, content, channel)

    def on_message(self, msg) -> None:
        pass

    def on_tick(self, t: int) -> None:
        pass


class AllocationMechanism:
    name = "base"
    manager_cls = ManagerBehaviour
    contractor_cls = ContractorBehaviour

    def __init__(self, params: dict | None = None):
        self.params = dict(params or {})

    def setup(self, sim) -> None:
        """Дополнительные участники механизма (например, стол доски)."""

    def manager(self, agent) -> ManagerBehaviour:
        return self.manager_cls(self, agent)

    def contractor(self, agent) -> ContractorBehaviour:
        return self.contractor_cls(self, agent)


MECHANISMS = {
    "central": ("central", "CentralMechanism"),
    "cnp": ("cnp", "CNPMechanism"),
    "vickrey": ("vickrey", "VickreyMechanism"),
    "board": ("board", "BoardMechanism"),
    "random": ("random_", "RandomMechanism"),
    "oracle": ("oracle", "OracleMechanism"),
}


def make_mechanism(name: str, params: dict | None = None) -> AllocationMechanism:
    if name not in MECHANISMS:
        raise ValueError(f"неизвестный механизм {name}; есть: {', '.join(MECHANISMS)}")
    mod, cls = MECHANISMS[name]
    module = importlib.import_module(f"{__package__}.{mod}")
    return getattr(module, cls)(params)
