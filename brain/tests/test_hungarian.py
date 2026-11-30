"""Венгерский алгоритм: пример 3×3, сверка с полным перебором, вырожденные случаи."""
import itertools
import random

import pytest

from izumrudsk.mechanisms.allocation.hungarian import hungarian

BIG = 1e9


def brute(cost):
    """Полный перебор назначений: min(n, m) пар, разные строки и столбцы."""
    n, m = len(cost), len(cost[0])
    best = None
    if n <= m:
        for cols in itertools.permutations(range(m), n):
            s = sum(cost[i][c] for i, c in enumerate(cols))
            best = s if best is None or s < best else best
    else:
        for rows in itertools.permutations(range(n), m):
            s = sum(cost[r][j] for j, r in enumerate(rows))
            best = s if best is None or s < best else best
    return best


def check_valid(cost, pairs, total):
    n, m = len(cost), len(cost[0])
    assert len(pairs) == min(n, m)
    assert len({i for i, _ in pairs}) == len(pairs)
    assert len({j for _, j in pairs}) == len(pairs)
    assert total == pytest.approx(sum(cost[i][j] for i, j in pairs))


def test_example_3x3_answer_9():
    # оптимум 2 + 6 + 1 = 9, как в разборе лекции 4
    cost = [[5, 2, 7], [8, 7, 6], [1, 4, 9]]
    pairs, total = hungarian(cost)
    assert total == 9
    assert pairs == [(0, 1), (1, 2), (2, 0)]
    assert brute(cost) == 9


@pytest.mark.parametrize("seed", range(300))
def test_random_rectangular_vs_brute(seed):
    rng = random.Random(seed)
    n, m = rng.randint(1, 7), rng.randint(1, 7)
    if seed % 3 == 0:
        cost = [[rng.randint(0, 9) for _ in range(m)] for _ in range(n)]  # много равных
    else:
        cost = [[round(rng.uniform(0, 100), 3) for _ in range(m)] for _ in range(n)]
    pairs, total = hungarian(cost)
    check_valid(cost, pairs, total)
    assert total == pytest.approx(brute(cost))


def test_equal_costs():
    cost = [[3] * 5 for _ in range(4)]
    pairs, total = hungarian(cost)
    check_valid(cost, pairs, total)
    assert total == 12


@pytest.mark.parametrize("seed", range(50))
def test_big_entries(seed):
    rng = random.Random(1000 + seed)
    n, m = rng.randint(1, 6), rng.randint(1, 6)
    cost = [[BIG if rng.random() < 0.4 else rng.randint(1, 20) for _ in range(m)] for _ in range(n)]
    pairs, total = hungarian(cost)
    check_valid(cost, pairs, total)
    assert total == pytest.approx(brute(cost))
    # число пар без BIG — максимально возможное (BIG «дороже» любой суммы обычных)
    real = sum(1 for i, j in pairs if cost[i][j] < BIG)
    assert real == round(len(pairs) - brute(cost) // BIG)


def test_all_big_and_empty():
    pairs, total = hungarian([[BIG, BIG], [BIG, BIG]])
    assert len(pairs) == 2 and total == 2 * BIG
    assert hungarian([]) == ([], 0)
