"""Модель предметной области: места, дороги, товары, рецепты, заказы, грамоты, сообщения."""
from __future__ import annotations

from dataclasses import asdict, dataclass

# Перформативы в духе FIPA-ACL
CFP = "CFP"
PROPOSE = "PROPOSE"
ACCEPT = "ACCEPT"
REJECT = "REJECT"
REQUEST = "REQUEST"
AGREE = "AGREE"
REFUSE = "REFUSE"
INFORM = "INFORM"
FAILURE = "FAILURE"
CANCEL = "CANCEL"
PERFORMATIVES = (CFP, PROPOSE, ACCEPT, REJECT, REQUEST, AGREE, REFUSE, INFORM, FAILURE, CANCEL)
CHANNELS = ("courier", "board", "rumor", "voice")


@dataclass(frozen=True)
class Place:
    id: str
    kind: str  # city | village
    raw: str | None
    pos: tuple[float, float]


@dataclass(frozen=True)
class Road:
    a: str
    b: str
    length: int
    capacity: int | None = None  # 1 — паром (ЛР3)


@dataclass(frozen=True)
class Good:
    id: str
    kind: str  # raw | product


@dataclass(frozen=True)
class Recipe:
    product: str
    raw: str
    raw_per_unit: int


@dataclass
class Order:
    """Заказ магистрата. ceiling — потолок цены R."""

    id: str
    product: str
    qty: int
    dest: str
    t_created: int
    deadline: int
    ceiling: int
    penalty_rate: int
    state: str = "open"  # open | contracted | returned | delivered | expired

    def public(self) -> dict:
        """То, что сообщается артелям."""
        return {
            "id": self.id,
            "product": self.product,
            "qty": self.qty,
            "dest": self.dest,
            "deadline": self.deadline,
            "R": self.ceiling,
            "penalty_rate": self.penalty_rate,
        }


@dataclass
class Contract:
    """Грамота: в силе только после записи в реестр писаря."""

    id: str
    order_id: str
    contractor: str
    price: int
    deadline: int
    penalty_rate: int
    signed_by: tuple[str, ...]
    seal: str
    parent: str | None = None
    state: str = "active"  # active | delivered | failed
    t_signed: int = 0
    allow_subcontract: bool = True  # право передоручать работу (грамота может запретить — S4)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["signed_by"] = list(self.signed_by)
        return d


@dataclass
class Message:
    id: str
    t_sent: int
    performative: str
    sender: str
    receiver: str
    conversation_id: str
    content: dict
    channel: str = "courier"
    seal: str | None = None
    hops: int = 0
    path: list[str] | None = None  # узлы, через которые прошло передоручаемое сообщение
