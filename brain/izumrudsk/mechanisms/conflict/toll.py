"""Плата за паром (ЛР3, по желанию; налог Пигу, лекция 5).

Переправа в час пик: проезжающий платит за задержку, которую создаёт остальным в
очереди, по цене такта ожидания (wait_price, изумрудов за тик):
toll = wait_price · |очередь без него| · тактов перехода. Выручка идёт в казну.
Артель с запасом времени может отложить поездку (toll_defer) и прийти, когда
очередь короче, — так плата сдвигает «час пик». Плата не отменяет дисциплину
очереди: FIFO или приоритет остаются как настроено.
"""
from __future__ import annotations


def toll_amount(cfg: dict, queued_others: int, ticks: int) -> int:
    """Плата в целых изумрудах за проезд при очереди queued_others и переходе ticks тактов."""
    return int(round(float(cfg["wait_price"]) * queued_others * ticks))


def summarize_toll(events: list[dict]) -> dict:
    """Сводка по трассе: выручка парома и число отложенных поездок (для опытов C7)."""
    revenue, payments, defers, deferred_ticks = 0, 0, 0, 0
    for e in events:
        if e.get("what") == "toll":
            revenue += int(e.get("amount", 0))
            payments += 1
        elif e.get("what") == "toll_defer":
            defers += 1
            deferred_ticks += int(e.get("defer", 0))
    return {"toll_revenue": revenue, "toll_payments": payments,
            "toll_defers": defers, "toll_defer_ticks": deferred_ticks}
