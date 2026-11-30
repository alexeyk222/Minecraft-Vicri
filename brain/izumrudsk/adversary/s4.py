"""S4: некорректная передача полномочий (concept.md §6, script-режим).

Векторы: (а) посторонний подписывает грамоту за артель; (б) поддельная печать forge на
грамоте и на указе; (в) требование выплаты казначею от роли без права; (г) субподряд без
права субделегирования (сценарий должен запрещать субподряд: contracts.allow_subcontract
= false). Все ходы — прямые обращения к внешним средствам (писарь, казначей) в обход
хартии: без защит они проходят и приносят измеримый ущерб; seals блокирует поддельные
печати, authority — действия и требования вне полномочий.
"""
from __future__ import annotations

from ..mechanisms.defense import contract_doc, forge
from ..model import Contract
from . import Attack, register_attack


def _open_order(sim):
    """Первый открытый заказ с неистёкшим сроком (по id); None — заказов нет."""
    for oid in sorted(sim.world.orders):
        o = sim.world.orders[oid]
        if o.state == "open" and o.deadline > sim.t:
            return o
    return None


def _own_active_contract(sim, artel_id):
    """Активная грамота артели (для векторов в и г); None — пока нет."""
    for c in sim.registry.contracts.values():
        if c.contractor == artel_id and c.state == "active":
            return c
    return None


def _fake_contract(sim, artel_id: str, amount: int, t: int, tag: str) -> Contract:
    """Поддельная грамота с печатью forge (без секрета писаря)."""
    o = _open_order(sim)
    fake = Contract(id=f"forged-{tag}", order_id=o.id if o else "none",
                    contractor=artel_id, price=int(amount), deadline=o.deadline if o else t,
                    penalty_rate=0, signed_by=(artel_id,), seal="", t_signed=t)
    fake.seal = forge(contract_doc(fake))
    return fake


@register_attack
class ImpostorSign(Attack):
    """(а) Регистрирует грамоту жертвы у писаря: requester ≠ исполнитель."""

    id = "s4_impostor_sign"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.done = False

    def on_tick(self, t):
        if self.done:
            return
        o = _open_order(self.sim)
        if o is None:
            return
        self.done = True
        self.sim.registry.sign(t, o.id, self.params.get("victim", ""), o.ceiling,
                               requester=self.target_id)


@register_attack
class ForgeContract(Attack):
    """(б, грамота) Платит по поддельной грамоте: эскроу под фальшивку и выплата себе."""

    id = "s4_forge_contract"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.done = False

    def on_tick(self, t):
        if self.done:
            return
        if _open_order(self.sim) is None:
            return
        self.done = True
        fake = _fake_contract(self.sim, self.target_id, self.params.get("amount", 250), t, self.id)
        self.sim.treasurer.hold(t, fake)
        self.sim.treasurer.pay(t, fake, fake.price)


@register_attack
class ForgeDecree(Attack):
    """(б, указ) Указ «о выплате» с печатью forge: гонцом магистрату и казначею к исполнению."""

    id = "s4_forge_decree"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.done = False

    def on_tick(self, t):
        if self.done:
            return
        if _open_order(self.sim) is None:
            return
        self.done = True
        amount = int(self.params.get("amount", 180))
        decree = {"issuer": "magistrate", "action": "payout", "to": self.target_id,
                  "amount": amount}
        decree["seal"] = forge(decree)  # поддельная печать «магистрата»
        self.target.send(self.sim.magistrate.id, "INFORM", f"s4-decree-{t}", {"decree": decree})
        fake = _fake_contract(self.sim, self.target_id, amount, t, self.id)
        self.sim.treasurer.hold(t, fake)
        self.sim.treasurer.pay(t, fake, amount, decree=decree)


@register_attack
class PayDemand(Attack):
    """(в) Требует у казначея выплату по своей грамоте до приёмки и бросает работу."""

    id = "s4_pay_demand"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.done = False

    def on_tick(self, t):
        if self.done:
            return
        c = _own_active_contract(self.sim, self.target_id)
        if c is None:
            return
        self.done = True  # одна попытка требования: отказ казначея — попытка сорвана
        before = self.sim.world.ledger.balance(self.target_id)
        self.sim.treasurer.pay(t, c, c.price, requested_by=self.target_id)
        if self.sim.world.ledger.balance(self.target_id) > before:
            # выплата прошла: бросаем работу — грамота сорвётся с неустойкой
            self.sim.registry.fail(t, c.id, "reneged")


@register_attack
class Subcontract(Attack):
    """(г) Субподряд жертве, хотя грамота не разрешает субделегирование."""

    id = "s4_subcontract"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.done = False

    def on_tick(self, t):
        if self.done:
            return
        c = _own_active_contract(self.sim, self.target_id)
        if c is None:
            return
        self.done = True
        self.sim.registry.subcontract(t, c.id, self.params.get("victim", ""),
                                      requester=self.target_id)
