"""Арбитраж (ЛР3): раздел дефицитного сырья между заявителями по правилам.

Единый интерфейс: divide(rule, claims, stock) → {buyer: (qty, price_per_unit)}.
Заявка: {buyer, qty, cls, deadline, seq, v} — v есть оценка ценности единицы покупателю.
Точки несогласия d_i = 0 (без сделки покупатель не получает ничего).
"""
from __future__ import annotations

import math

from .priority import sort_requests

RULES = ("fcfs", "proportional", "priority", "nash", "auction")


def nash_waterfilling(v: list[float], need: list[float], g: float, d: list[float] | None = None) -> list[float]:
    """Решение Нэша max Σ log(v_i·x_i − d_i) при Σx ≤ G, 0 ≤ x ≤ need.

    Условие ККТ: v_i/(v_i·x_i − d_i) = λ, откуда x_i = w + d_i/v_i (уровень воды w
    поднимает каждого на его порог несогласия). Сумма монотонна по w, поэтому w
    ищется бисекцией (свой алгоритм «наполнения водой»).
    """
    d = d or [0.0] * len(v)
    lo = [di / vi if vi > 0 else 0.0 for di, vi in zip(d, v)]

    def total(w: float) -> float:
        return sum(min(n, max(0.0, w + l)) for n, l in zip(need, lo))

    if g <= 0:
        return [0.0] * len(v)
    hi = max(lo) + max(need) if need else 0.0
    if total(hi) <= g:
        return list(need)  # воды хватает всем под потребность
    a, b = -max(lo) if lo else 0.0, hi  # total(a) = 0 < g ≤ total(b)
    for _ in range(200):  # бисекция до машинной точности
        m = (a + b) / 2
        if total(m) < g:
            a = m
        else:
            b = m
    return [min(n, max(0.0, (a + b) / 2 + l)) for n, l in zip(need, lo)]


def divide_nash(claims: list[dict], stock: int) -> dict[str, tuple[int, float]]:
    """Целочисленное решение Нэша: дробные доли округляются вниз, остаток —
    заявке с наибольшей дробной частью (при равенстве — меньший seq)."""
    xs = nash_waterfilling([c["v"] for c in claims], [float(c["qty"]) for c in claims], float(stock))
    grants: dict[str, tuple[int, float]] = {}
    rest = []
    for c, x in zip(claims, xs):
        q = int(math.floor(x + 1e-9))
        grants[c["buyer"]] = [q, x - q]
        rest.append((x - q, -c["seq"], c["buyer"]))
    left = stock - sum(g[0] for g in grants.values())
    for _, _, buyer in sorted(rest, reverse=True):
        if left <= 0:
            break
        if grants[buyer][0] < next(c["qty"] for c in claims if c["buyer"] == buyer):
            grants[buyer][0] += 1
            left -= 1
    return {b: (q, 0.0) for b, (q, _) in grants.items()}


def divide_fcfs(claims: list[dict], stock: int) -> dict[str, tuple[int, float]]:
    """Кто первый заявился (seq), тот и получил — поведение «до»."""
    left, out = stock, {}
    for c in sorted(claims, key=lambda c: c["seq"]):
        q = min(c["qty"], left)
        out[c["buyer"]] = (q, 0.0)
        left -= q
    return out


def divide_proportional(claims: list[dict], stock: int) -> dict[str, tuple[int, float]]:
    """Пропорционально заявкам; остаток — наибольшей дробной части."""
    total = sum(c["qty"] for c in claims)
    if total <= 0:
        return {}
    frac = []
    out = {}
    for c in claims:
        x = stock * c["qty"] / total
        q = int(math.floor(x + 1e-9))
        out[c["buyer"]] = [q, x - q]
        frac.append((x - q, -c["seq"], c["buyer"]))
    left = stock - sum(v[0] for v in out.values())
    for _, _, buyer in sorted(frac, reverse=True):
        if left <= 0:
            break
        out[buyer][0] += 1
        left -= 1
    return {b: (q, 0.0) for b, (q, _) in out.items()}


def divide_priority(claims: list[dict], stock: int) -> dict[str, tuple[int, float]]:
    """Гарнизон раньше коммерческих, внутри класса — по срочности, затем FCFS."""
    left, out = stock, {}
    for c in sort_requests(claims):
        q = min(c["qty"], left)
        out[c["buyer"]] = (q, 0.0)
        left -= q
    return out


def divide_auction(claims: list[dict], stock: int) -> dict[str, tuple[int, float]]:
    """k-единичный аукцион Викри на продажу: заявки по единице, побеждают самые
    высокие G ставок; все победители платят цену (G+1)-й ставки, а если заявок
    меньше G+1 — цену самой низкой победившей ставки. Равенство — меньший seq."""
    units = sorted(((c["v"], -c["seq"], c["buyer"]) for c in claims for _ in range(c["qty"])), reverse=True)
    winners = units[:stock]
    if not winners:
        return {}
    price = units[stock][0] if len(units) > stock else min(w[0] for w in winners)
    out: dict[str, list[int]] = {}
    for _, _, buyer in winners:
        out[buyer] = out.get(buyer, [0, 0])
        out[buyer][0] += 1
    return {b: (q, float(price)) for b, (q, _) in out.items()}


def divide(rule: str, claims: list[dict], stock: int) -> dict[str, tuple[int, float]]:
    """Диспетчер правил раздела. Цена 0 означает «по базовой цене старосты»."""
    if rule not in RULES:
        raise ValueError(f"неизвестное правило раздела {rule}")
    fn = {"fcfs": divide_fcfs, "proportional": divide_proportional, "priority": divide_priority,
          "nash": divide_nash, "auction": divide_auction}[rule]
    return fn(claims, stock)
