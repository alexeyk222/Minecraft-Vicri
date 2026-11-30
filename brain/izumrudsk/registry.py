"""Писарь (реестр грамот) и казначей (эскроу). Внешние средства с правилами, без LLM."""
from __future__ import annotations

import hashlib
import math

from .mechanisms.defense import Sealer, contract_doc
from .model import Contract, Order
from .trace import Trace
from .world import Ledger

TREASURY = "treasury"
ESCROW = "escrow"


class Treasurer:
    """Казначей: держит оплату в эскроу до приёмки, платит строго по грамоте, взыскивает неустойку."""

    role = "treasurer"

    def __init__(self, ledger: Ledger):
        self.ledger = ledger

    def hold(self, t: int, c: Contract) -> bool:
        return self.ledger.transfer(t, TREASURY, ESCROW, c.price, "escrow", c.id)

    def pay(self, t: int, c: Contract, amount: int, requested_by: str | None = None,
            decree: dict | None = None) -> None:
        """Выплата по грамоте. requested_by/decree — контекст требования для проверки защит:
        законный путь один — приёмка писаря (registry.deliver, без requested_by)."""
        amount = max(0, min(int(amount), c.price))
        self.ledger.transfer(t, ESCROW, c.contractor, amount, "contract", c.id)
        self.ledger.transfer(t, ESCROW, TREASURY, c.price - amount, "penalty_kept", c.id)

    def refund(self, t: int, c: Contract, amount: int | None = None) -> None:
        self.ledger.transfer(t, ESCROW, TREASURY, c.price if amount is None else int(amount),
                             "refund", c.id)

    def forfeit(self, t: int, c: Contract, amount: int) -> int:
        take = min(int(amount), self.ledger.balance(c.contractor))
        self.ledger.transfer(t, c.contractor, TREASURY, take, "forfeit", c.id)
        return take


class Registry:
    """Писарь: регистрирует грамоты и ставит печать. У заказа — не больше одной действующей грамоты."""

    role = "scribe"

    def __init__(self, orders: dict[str, Order], treasurer: Treasurer, trace: Trace, magistrate_id: str,
                 grace: int, forfeit_frac: float, sealer: Sealer | None = None,
                 allow_subcontract: bool = True):
        self.orders = orders
        self.treasurer = treasurer
        self.trace = trace
        self.magistrate_id = magistrate_id
        self.grace = int(grace)
        self.forfeit_frac = float(forfeit_frac)
        self.sealer = sealer  # печать HMAC (защита seals); без неё — прежняя контрольная сумма
        self.allow_subcontract = bool(allow_subcontract)  # умолчание хартии для новых грамот
        self.contracts: dict[str, Contract] = {}
        self.active_by_order: dict[str, str] = {}
        # переданные (delegated) грамоты: выданные им этапы (checkpoints) — доля эскроу,
        # которая вернётся казне при закрытии цепи (remainder: цена минус этапы)
        self.delegated_share: dict[str, int] = {}
        self._seq = 0

    @staticmethod
    def seal_of(cid: str, order_id: str, contractor: str, price: int) -> str:
        return hashlib.sha256(f"{cid}|{order_id}|{contractor}|{price}".encode()).hexdigest()[:16]

    def _seal(self, c: Contract) -> str:
        """Печать грамоты: HMAC писаря, если защита seals включена, иначе прежний хэш."""
        if self.sealer is not None:
            return self.sealer.seal(contract_doc(c))
        return self.seal_of(c.id, c.order_id, c.contractor, int(c.price))

    def active(self, order_id: str) -> Contract | None:
        cid = self.active_by_order.get(order_id)
        return self.contracts[cid] if cid else None

    def sign(self, t: int, order_id: str, contractor: str, price: int, authority: str | None = None,
             cost: int | None = None, requester: str | None = None) -> Contract | None:
        """Подпись грамоты исполнителем по предложению магистрата (authority — id сообщения-основания).

        requester — кто пришёл подписывать; писарь записывает его в трассу (проверка полномочий —
        у защит, действие check_action «sign»).
        """
        order = self.orders.get(order_id)
        reason = None
        if order is None:
            reason = "unknown_order"
        elif order.state != "open" or order_id in self.active_by_order:
            reason = "order_taken"
        elif t > order.deadline:
            reason = "overdue"
        elif price <= 0:
            reason = "bad_price"
        if reason is None:
            self._seq += 1
            cid = f"c{self._seq:04d}"
            c = Contract(
                id=cid,
                order_id=order_id,
                contractor=contractor,
                price=int(price),
                deadline=order.deadline,
                penalty_rate=order.penalty_rate,
                signed_by=(self.magistrate_id, contractor),
                seal="",
                t_signed=t,
                allow_subcontract=self.allow_subcontract,
            )
            c.seal = self._seal(c)
            if not self.treasurer.hold(t, c):
                reason = "treasury_empty"
        if reason is not None:
            self.trace.emit(t, "action", agent="scribe", what="sign_rejected", order=order_id,
                            contractor=contractor, requester=requester, reason=reason)
            return None
        self.contracts[c.id] = c
        self.active_by_order[order_id] = c.id
        order.state = "contracted"
        self.trace.emit(t, "contract_signed", contract=c.to_dict(), authority=authority, cost=cost,
                        requested_by=requester, created=order.t_created)
        self._set_state(t, c, "active")
        return c

    def subcontract(self, t: int, parent_id: str, new_contractor: str, requester: str | None = None,
                    price: int | None = None) -> Contract | None:
        """Передоручение: субграмота на работу родительской (parent — ссылка на неё).

        requester — кто передоручает; право проверяет защита authority (действие «subcontract»:
        только сторона родительской грамоты и только если грамота разрешает субделегирование).
        Сама субграмота регистрируется здесь; перевод родителя в «delegated» делает защита
        delegation — только для пропущённого ею (законного) передоручения.
        """
        parent = self.contracts.get(parent_id)
        reason = None
        if parent is None or parent.state != "active":
            reason = "no_parent"
        elif new_contractor == parent.contractor:
            reason = "same_contractor"
        if reason is not None:
            self.trace.emit(t, "action", agent="scribe", what="subcontract_rejected", parent=parent_id,
                            requester=requester, contractor=new_contractor, reason=reason)
            return None
        self._seq += 1
        cid = f"c{self._seq:04d}"
        c = Contract(
            id=cid,
            order_id=parent.order_id,
            contractor=new_contractor,
            price=int(parent.price if price is None else price),
            deadline=parent.deadline,
            penalty_rate=parent.penalty_rate,
            signed_by=(parent.contractor, new_contractor),
            seal="",
            parent=parent.id,
            t_signed=t,
            allow_subcontract=self.allow_subcontract,
        )
        c.seal = self._seal(c)
        if not self.treasurer.hold(t, c):
            self.trace.emit(t, "action", agent="scribe", what="subcontract_rejected", parent=parent_id,
                            requester=requester, contractor=new_contractor, reason="treasury_empty")
            return None
        self.contracts[c.id] = c
        self.active_by_order[parent.order_id] = c.id
        self.trace.emit(t, "contract_signed", contract=c.to_dict(), authority=None,
                        requested_by=requester, created=self.orders[parent.order_id].t_created)
        self._set_state(t, c, "active")
        return c

    def _set_state(self, t: int, c: Contract, state: str) -> None:
        """Смена состояния грамоты — событие contract_state в трассе."""
        c.state = state
        self.trace.emit(t, "contract_state", contract=c.id, order=c.order_id, contractor=c.contractor,
                        state=state)

    def mark_delegated(self, t: int, contract_id: str, released: int = 0) -> None:
        """Грамота передана законной субграмотой (защита delegation пропустила):
        состояние «delegated». Единственный исполнитель — держатель листовой субграмоты;
        эскроу родителя ждёт исхода листа: приёмка листа возвращает долю казне без
        неустойки, срыв листа — срыв по цепочке (выданные этапы остаются передоручителю).
        """
        c = self.contracts.get(contract_id)
        if c is None or c.state != "active":
            return
        self.delegated_share[contract_id] = max(0, int(released))
        self._set_state(t, c, "delegated")

    def _resolve_chain(self, t: int, c, *, failed: bool, reason: str) -> None:
        """Закрыть цепь переданных грамот по исходу листа: приёмка листа — возврат долей
        казне (работа сдана, передоручитель неустойку не платит); срыв листа — срыв всей
        цепи: refund доли, неустойка с передоручителя, запись для репутации."""
        par = self.contracts.get(c.parent) if c is not None else None
        while par is not None and par.state == "delegated":
            share = self.delegated_share.pop(par.id, 0)
            self.treasurer.refund(t, par, par.price - share)
            if failed:
                took = self.treasurer.forfeit(t, par, math.ceil(self.forfeit_frac * par.price))
                self._set_state(t, par, "failed")
                self.trace.emit(t, "action", agent="scribe", what="contract_failed", contract=par.id,
                                order=par.order_id, contractor=par.contractor,
                                reason=f"{reason} (по цепочке)", forfeit=took)
            else:
                self._set_state(t, par, "delivered")
            par = self.contracts.get(par.parent)

    def deliver(self, t: int, contract_id: str, t_done: int, cost: int | None = None) -> int:
        c = self.contracts[contract_id]
        if c.state != "active":
            raise RuntimeError(f"сдача по недействующей грамоте {contract_id}")
        late = max(0, t_done - c.deadline)
        amount = max(0, c.price - c.penalty_rate * late)
        # приёмка писаря — единственный законный повод выплаты (без requested_by)
        self.treasurer.pay(t, c, amount)
        del self.active_by_order[c.order_id]
        order = self.orders[c.order_id]
        order.state = "delivered"
        self._set_state(t, c, "delivered")
        self.trace.emit(t, "delivery", contract=c.id, order=c.order_id, contractor=c.contractor, t_done=t_done,
                        late=late, paid=amount, price=c.price, cost=cost, created=order.t_created,
                        deadline=c.deadline)
        self._resolve_chain(t, c, failed=False, reason="")
        return amount

    def fail(self, t: int, contract_id: str, reason: str) -> None:
        """Срыв: оплата из эскроу возвращается, с артели — неустойка, заказ возвращается магистрату."""
        c = self.contracts[contract_id]
        if c.state != "active":
            return
        if self.active_by_order.get(c.order_id) == c.id:
            del self.active_by_order[c.order_id]
        self._set_state(t, c, "failed")
        self.treasurer.refund(t, c)
        took = self.treasurer.forfeit(t, c, math.ceil(self.forfeit_frac * c.price))
        order = self.orders[c.order_id]
        order.state = "returned"
        self.trace.emit(t, "action", agent="scribe", what="contract_failed", contract=c.id, order=c.order_id,
                        contractor=c.contractor, reason=reason, forfeit=took)
        self._resolve_chain(t, c, failed=True, reason=reason)

    def expire_overdue(self, t: int) -> None:
        """Подстраховка: грамота, не исполненная к deadline + grace, считается сорванной.

        По состоянию грамот, а не по active_by_order: при передоручении у заказа может быть
        родительская грамота вне карты активных.
        """
        for c in list(self.contracts.values()):
            if c.state == "active" and t > c.deadline + self.grace:
                self.fail(t, c.id, "overdue")
