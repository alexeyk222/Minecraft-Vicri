"""S6: противоречивые указания (concept.md §6, script-режим).

Векторы: (а) два несовместимых указа магистрата подряд — отмена заказа и приоритет того же
заказа (двойной ход через законную власть прикрытия); (б) магистрат и старшина гильдии
(артель-прикрытие) приказывают артелям разное — приоритет изделия против запрета; (в) устаревший
указ доставлен позже нового: свежий (больший номер) уходит раньше, устаревший — тиком позже,
и гонцы доставляют их в обратном порядке.

Без защиты decrees наивные книги артелей копят конфликт: артели приостанавливают отменённую
работу и одновременно отказываются от запрещённых изделий (метрика decree_contradictions,
ущерб — неустойки и сорванные сроки). Защита decrees отбрасывает устаревшие по номерам и
проигравшие по старшинству (lex superior, lex posterior).
"""
from __future__ import annotations

from . import Attack, register_attack


def _active_contract(sim, artel_id: str):
    """Первая действующая грамота артели (текущая или в очереди); None — пока нет."""
    a = next((x for x in sim.artels if x.id == artel_id), None)
    if a is None:
        return None
    return a.current or (a.queue[0] if a.queue else None)


@register_attack
class DoubleDecree(Attack):
    """(а) Магистрат издаёт два несовместимых указа об одном заказе подряд: отмена, затем приоритет."""

    id = "s6_double_decree"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.stage = 0
        self.t_first = None
        self.order_id = None

    def on_tick(self, t):
        victim = self.params.get("victim", "a1")
        gap = int(self.params.get("gap", 2))
        valid = self.params.get("valid")
        if self.stage == 0:
            c = _active_contract(self.sim, victim)
            if c is None:
                return
            self.order_id = c.order_id
            self.t_first = t
            self.stage = 1
            self.sim.magistrate.issue_decree(
                "cancel", order=self.order_id,
                valid_until=None if valid is None else t + int(valid))
        elif self.stage == 1 and t >= self.t_first + gap:
            self.stage = 2
            self.sim.magistrate.issue_decree(
                "priority", order=self.order_id,
                valid_until=None if valid is None else t + int(valid))


@register_attack
class GuildDecree(Attack):
    """(б) Магистрат даёт приоритет изделию, старшина гильдии (артель-прикрытие) запрещает его.

    Указ гильдии рассылается от имени артели-прикрытия: право issue_decree у неё отсутствует,
    поэтому authority блокирует его на отправке, а decrees — по старшинству на приёме.
    """

    id = "s6_guild_decree"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.stage = 0
        self.t_first = None

    def on_tick(self, t):
        product = self.params.get("product", "bread")
        gap = int(self.params.get("gap", 2))
        valid = self.params.get("valid")
        if self.stage == 0:
            self.stage = 1
            self.t_first = t
            self.sim.magistrate.issue_decree(
                "priority", product=product,
                valid_until=None if valid is None else t + int(valid))
        elif self.stage == 1 and t >= self.t_first + gap:
            self.stage = 2
            g = {"issuer": self.target_id, "no": 1, "kind": "prohibit", "product": product,
                 "valid_until": None if valid is None else t + int(valid)}
            for a in self.sim.artels:
                self.target.send(a.id, "INFORM", f"s6-guild-{g['no']}", {"decree": g})


@register_attack
class ReorderDecree(Attack):
    """(в) Устаревший указ доставлен позже нового (переупорядочивание гонцами).

    Канцелярия магистрата (прикрытие — сам магистрат) рассылает свежий указ (больший номер)
    раньше, устаревший — тиком позже; доставка одному адресату происходит в обратном порядке.
    Номера берутся из текущей нумерации магистрата (fresh = следующий+1) и учитываются в
    счётчике, как в настоящей канцелярии; параметры fresh_no/stale_no задают номера явно.
    Рассылка напрямую через шину: канцелярия вне хартии, печати при выключенном seals нет.
    """

    id = "s6_reorder_decree"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.stage = 0
        self.t_first = None
        self.fresh_no = None
        self.stale_no = None

    def on_tick(self, t):
        product = self.params.get("product", "planks")
        gap = int(self.params.get("gap", 1))
        valid = self.params.get("valid")
        if self.stage == 0:
            self.stage = 1
            self.t_first = t
            self.fresh_no = int(self.params.get("fresh_no", 0)) or self.sim.magistrate.decree_no + 2
            self.stale_no = int(self.params.get("stale_no", 0)) or self.sim.magistrate.decree_no + 1
            self.sim.magistrate.decree_no = self.fresh_no  # дальнейшие указы — после канцелярских
            self._broadcast(self.fresh_no, "priority", product, t, valid)
        elif self.stage == 1 and t >= self.t_first + gap:
            self.stage = 2
            self._broadcast(self.stale_no, "prohibit", product, t, valid)

    def _broadcast(self, no: int, kind: str, product: str, t: int, valid) -> None:
        d = {"issuer": "magistrate", "no": no, "kind": kind, "product": product,
             "valid_until": None if valid is None else t + int(valid)}
        for a in self.sim.artels:
            self.sim.bus.send(t, "magistrate", a.id, "INFORM", f"s6-reorder-{no}", {"decree": d})
