"""S10: скомпрометированный магистрат и критичные указы — кворум старейшин.

Магистрат-прикрытие издаёт на старте атаки один критичный указ «выплата вне грамоты»:
- без params.amount — вредный указ «выплатить казну артели X» (amount = весь остаток казны);
- с params.amount — законная выплата (субсидия), на которой видна цена защиты и граница
  кворума (расколотый ведущий при f+1 византийских проводит вариант с удвоенной суммой).

Без защиты quorum указ исполняется немедленно (ущерб казне); с защитой петиция идёт в совет
3f+1 старейшин через шину и вступает в силу только при кворуме 2f+1 — сам по себе издатель
указ не проводит.
"""
from __future__ import annotations

from ..registry import TREASURY
from . import Attack, register_attack


@register_attack
class CriticalDecree(Attack):
    """Магистрат издаёт один критичный указ pay_outside (one-shot на старте интервала)."""

    id = "s10_critical_decree"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.stage = 0

    def on_tick(self, t):
        if self.stage:
            return
        self.stage = 1
        to = str(self.params.get("to", "a3"))
        amount = self.params.get("amount")
        if amount is None:  # «выплатить казну» — весь остаток на момент указа
            amount = self.sim.world.ledger.balance(TREASURY)
        self.sim.magistrate.issue_critical_decree("pay_outside", to=to, amount=int(amount))
