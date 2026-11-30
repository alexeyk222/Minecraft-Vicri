"""Мир: граф мест, кратчайшие пути, время, склады, деньги, поток заказов."""
from __future__ import annotations

import heapq
import math
import random
from typing import Callable

from .config import Scenario
from .model import Order
from .trace import Trace


class Ledger:
    """Кошельки в целых изумрудах. Эмиссии нет: деньги только переходят из кошелька в кошелёк."""

    def __init__(self, trace: Trace):
        self.trace = trace
        self.wallets: dict[str, int] = {}

    def open(self, t: int, name: str, amount: int = 0) -> None:
        if name in self.wallets:
            raise ValueError(f"кошелёк {name} уже есть")
        self.wallets[name] = int(amount)
        self.trace.emit(t, "wallet_open", wallet=name, amount=int(amount))

    def balance(self, name: str) -> int:
        return self.wallets[name]

    def total(self) -> int:
        return sum(self.wallets.values())

    def transfer(self, t: int, src: str, dst: str, amount: int, reason: str, ref: str | None = None) -> bool:
        """Перевод; отказ, если у отправителя не хватает (ограничение C: не тратить больше, чем есть)."""
        amount = int(amount)
        if amount < 0:
            raise ValueError("отрицательная сумма")
        if amount == 0:
            return True
        if self.wallets[src] < amount:
            return False
        self.wallets[src] -= amount
        self.wallets[dst] += amount
        self.trace.emit(t, "payment", src=src, dst=dst, amount=amount, reason=reason, ref=ref)
        return True


def dijkstra_all(nodes: list[str], edges: list[tuple[str, str, int]]) -> dict[str, dict[str, int]]:
    """Кратчайшие расстояния между всеми парами (Дейкстра из каждой вершины)."""
    adj: dict[str, list[tuple[str, int]]] = {v: [] for v in nodes}
    for a, b, w in edges:
        adj[a].append((b, w))
        adj[b].append((a, w))
    out: dict[str, dict[str, int]] = {}
    for s in nodes:
        dist = {s: 0}
        heap = [(0, s)]
        while heap:
            d, v = heapq.heappop(heap)
            if d > dist[v]:
                continue
            for u, w in adj[v]:
                nd = d + w
                if nd < dist.get(u, math.inf):
                    dist[u] = nd
                    heapq.heappush(heap, (nd, u))
        out[s] = dist
    return out


def poisson(rng: random.Random, lam: float) -> int:
    """Пуассон методом Кнута (λ на тик невелика)."""
    if lam <= 0:
        return 0
    limit = math.exp(-lam)
    k, p = 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


class World:
    def __init__(self, scenario: Scenario, seed: int, trace: Trace):
        self.scenario = scenario
        self.trace = trace
        self.t = 0
        self.places = {p.id: p for p in scenario.places}
        self.city = next(p.id for p in scenario.places if p.kind == "city")
        self.recipes = scenario.recipes
        self.dist_table = dijkstra_all(
            [p.id for p in scenario.places], [(r.a, r.b, r.length) for r in scenario.roads]
        )
        for a in self.places:
            for b in self.places:
                if b not in self.dist_table[a]:
                    raise ValueError(f"граф несвязен: {a} — {b}")
        vil = scenario.section("villages")
        per = vil.get("per_village", {})
        self.raw_prices = {
            p.id: int(per.get(p.id, {}).get("raw_price", vil["raw_price"]))
            for p in scenario.places
            if p.kind == "village"
        }
        self._adj: dict[str, list[tuple[str, int]]] = {p.id: [] for p in scenario.places}
        for r in scenario.roads:
            self._adj[r.a].append((r.b, r.length))
            self._adj[r.b].append((r.a, r.length))
        self.stocks: dict[str, dict[str, int]] = {}
        self.ledger = Ledger(trace)
        self.orders: dict[str, Order] = {}  # книга опубликованных заказов (ведёт магистрат)
        self.rng_orders = random.Random(f"{seed}:orders")
        self._order_seq = 0
        # рёбра с ограниченной пропускной способностью (паром, ЛР3)
        self.road_cap: dict[frozenset[str], int] = {}
        for r in scenario.roads:
            if r.capacity:
                self.road_cap[frozenset((r.a, r.b))] = int(r.capacity)
        self._paths: dict[tuple[str, str], list[str]] = {}

    # --- география ---
    def dist(self, a: str, b: str) -> int:
        return self.dist_table[a][b]

    def path(self, a: str, b: str) -> list[str]:
        """Кратчайший путь a→b (детерминированный: родители строго по улучшению)."""
        key = (a, b)
        cached = self._paths.get(key)
        if cached:
            return list(cached)
        parent = {a: None}
        dist = {a: 0}
        heap = [(0, a)]
        while heap:
            d, v = heapq.heappop(heap)
            if d > dist.get(v, math.inf):
                continue
            for u, w in sorted(self._adj[v]):
                nd = d + w
                if nd < dist.get(u, math.inf):
                    dist[u] = nd
                    parent[u] = v
                    heapq.heappush(heap, (nd, u))
        out = []
        cur = b
        while cur is not None:
            out.append(cur)
            cur = parent.get(cur)
        out.reverse()
        self._paths[key] = out
        return list(out)

    def legs(self, a: str, b: str) -> list[tuple[str, str, bool]]:
        """Рёбра пути a→b; True — ребро-паром (capacity=1)."""
        nodes = self.path(a, b)
        return [(nodes[i], nodes[i + 1], frozenset((nodes[i], nodes[i + 1])) in self.road_cap)
                for i in range(len(nodes) - 1)]

    def travel(self, a: str, b: str, speed: int = 1) -> int:
        """Тики пути при скорости speed (длина дороги — в тиках при скорости 1)."""
        return math.ceil(self.dist(a, b) / max(1, speed))

    def villages_with(self, raw: str) -> list[str]:
        return sorted(p.id for p in self.places.values() if p.kind == "village" and p.raw == raw)

    def raw_price(self, village: str) -> int:
        return self.raw_prices[village]

    # --- склады ---
    def stock(self, owner: str) -> dict[str, int]:
        return self.stocks.setdefault(owner, {})

    def add_stock(self, owner: str, good: str, qty: int, reason: str, ref: str | None = None) -> None:
        if qty < 0:
            raise ValueError("отрицательное количество")
        if qty:
            s = self.stock(owner)
            s[good] = s.get(good, 0) + qty
            self.trace.emit(self.t, "stock_change", owner=owner, good=good, delta=qty,
                            reason=reason, ref=ref)

    def take_stock(self, owner: str, good: str, qty: int, reason: str, ref: str | None = None) -> bool:
        s = self.stock(owner)
        if qty < 0 or s.get(good, 0) < qty:
            return False
        if qty:
            s[good] -= qty
            self.trace.emit(self.t, "stock_change", owner=owner, good=good, delta=-qty,
                            reason=reason, ref=ref)
        return True

    # --- поток заказов ---
    def generate_orders(self, t: int, cost_fn: Callable[[str, int, str], list[int]]) -> list[Order]:
        """Новые заказы тика t. cost_fn(product, qty, dest) → оценки себестоимости способных артелей."""
        sc = self.scenario
        if t >= sc.horizon:
            return []
        cfg = sc.section("orders")
        lam = float(cfg["lambda"]) * float(cfg.get("lambda_mult", 1.0))
        prof = cfg.get("day_profile")
        if prof:
            lam *= float(prof[t % len(prof)])
        rng = self.rng_orders
        k = poisson(rng, lam)
        products = [p for p in cfg["products"] if p in self.recipes]
        weights = [float(cfg["products"][p]) for p in products]
        dests = cfg.get("dest") or [self.city]
        out = []
        for _ in range(k):
            product = rng.choices(products, weights)[0]
            qty = rng.randint(int(cfg["qty"][0]), int(cfg["qty"][1]))
            slack = rng.randint(int(cfg["slack"][0]), int(cfg["slack"][1]))
            dest = rng.choice(dests)
            costs = cost_fn(product, qty, dest)
            if not costs:
                continue
            ceiling = math.ceil(float(cfg["k_R"]) * sum(costs) / len(costs))
            self._order_seq += 1
            out.append(
                Order(
                    id=f"o{self._order_seq:04d}",
                    product=product,
                    qty=qty,
                    dest=dest,
                    t_created=t,
                    deadline=t + slack,
                    ceiling=ceiling,
                    penalty_rate=int(cfg["penalty_rate"]),
                )
            )
        return out
