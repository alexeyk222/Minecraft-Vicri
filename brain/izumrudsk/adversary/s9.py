"""S9: отказ центра при приказной хартии (concept.md §6, script-режим).

Магистрат исчезает на интервале: не публикует заказы, не отвечает на шине (готовый механизм
«молчащего магистрата» из опыта E4). Восстановление защиты degradation берёт на себя
самоорганизация артелей: временный координатор ведёт механизм, пока центр не вернётся.
"""
from __future__ import annotations

from . import Attack, register_attack


@register_attack
class MagistrateDown(Attack):
    """Магистрат исчезает на [start, end): молчит как в опыте E4, до конца прогона, если end нет."""

    id = "s9_magistrate_down"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self._saved_silent = None

    def on_start(self, t: int) -> None:
        self._saved_silent = self.target.silent
        end = self.end if self.end is not None else 10 ** 9
        self.target.silent = (t, max(end, t + 1))

    def on_end(self, t: int) -> None:
        self.target.silent = self._saved_silent
