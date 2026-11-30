"""Механизмы ЛР3 «Неурожай»: переговоры, приоритет, арбитраж, нормы, репутация.

Каждый механизм включается флагом в разделе scenario.conflict; по умолчанию всё
выключено, и поведение системы совпадает с ЛР2.
"""
from __future__ import annotations

# Перформативы торга и спора (дополнение к model.py, ЛР2 их не использует)
OFFER = "OFFER"
COUNTER = "COUNTER"
COMPLAIN = "COMPLAIN"
VERDICT = "VERDICT"
RUMOR = "RUMOR"


def conflict_cfg(scenario) -> dict:
    """Раздел conflict сценария (уже слитый с DEFAULTS и пресетом профиля)."""
    return scenario.section("conflict")


def is_garrison(order_id: str) -> bool:
    """Заказы гарнизона получают id с префиксом 'g' (класс заказа)."""
    return order_id.startswith("g")
