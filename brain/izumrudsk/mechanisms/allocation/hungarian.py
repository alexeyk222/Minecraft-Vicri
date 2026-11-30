"""Венгерский алгоритм (Кун–Манкрес) на потенциалах, O(N²·M).

Вход — прямоугольная матрица стоимостей. Если строк больше, чем столбцов, задача транспонируется;
при строках ≤ столбцов это то же, что дополнить матрицу до квадратной нулевыми фиктивными строками.
"""
from __future__ import annotations

import math


def hungarian(cost: list[list[float]]) -> tuple[list[tuple[int, int]], float]:
    """Минимальное назначение. Возвращает (пары (строка, столбец) по возрастанию строки, сумма)."""
    n = len(cost)
    if n == 0:
        return [], 0
    m = len(cost[0])
    if m == 0:
        return [], 0
    if any(len(row) != m for row in cost):
        raise ValueError("строки разной длины")
    transposed = n > m
    a = [list(col) for col in zip(*cost)] if transposed else cost
    if transposed:
        n, m = m, n
    inf = math.inf
    u = [0.0] * (n + 1)
    v = [0.0] * (m + 1)
    p = [0] * (m + 1)  # p[j] — строка, назначенная столбцу j (с единицы)
    way = [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            row = a[i0 - 1]
            ui0 = u[i0]
            for j in range(1, m + 1):
                if not used[j]:
                    cur = row[j - 1] - ui0 - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    pairs = [(p[j] - 1, j - 1) for j in range(1, m + 1) if p[j] != 0]
    if transposed:
        pairs = [(j, i) for i, j in pairs]
    pairs.sort()
    total = sum(cost[i][j] for i, j in pairs)
    return pairs, total
