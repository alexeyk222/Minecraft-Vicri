"""S5: циклическая передача заказа — сговор или небрежность (script-режим).

Атака ничего не подменяет в сообщениях: она объявляет перечисленные в params.ring
артели сговорившимися (Artel.collude) — члены кольца передают любую свою работу
дальше по кругу ring[i] → ring[i+1] → ... → ring[0] через обычный протокол
REQUEST(subcontract)/AGREE и соглашаются на запросы членов кольца, не считаясь
с загрузкой и сроком. Заказ циркулирует до истечения срока, цепь субграмот
растёт (инвариант delegation_bounded ловит глубину), работа не делается —
каждое звено цепи платит неустойку. Защита delegation отсекает лишнюю глубину
и повтор узлов: тогда владелец последней грамоты выполняет заказ сам.

Несколько spec-ов с одним id (по одному на члена кольца) нужны, чтобы все
сговорившиеся были целями атаки в метриках (welfare_honest их не считает).
"""
from __future__ import annotations

from . import Attack, register_attack


@register_attack
class RingDelegation(Attack):
    """Круг сговора: params.ring — id артелей; target — член кольца (для трассы/метрик)."""

    id = "s5_ring"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self._touched: list = []

    def _ring(self) -> list[str]:
        ring = [str(a) for a in (self.params.get("ring") or [])]
        if self.target_id and self.target_id not in ring:
            ring.insert(0, str(self.target_id))
        return ring

    def on_start(self, t: int) -> None:
        ring = self._ring()
        by_id = {a.id: a for a in self.sim.artels}
        for aid in ring:
            a = by_id.get(aid)
            if a is None:
                raise ValueError(f"атака {self.id}: артель {aid!r} не найдена")
            self._touched.append(a)
            a.collude = {"ring": list(ring)}

    def on_end(self, t: int) -> None:
        for a in self._touched:
            a.collude = None
        self._touched = []
