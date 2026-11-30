"""Загрузка сценария (JSON) → Scenario; переопределения по точечным ключам; генератор масштабируемого сценария."""
from __future__ import annotations

import copy
import json
import math
import random
from dataclasses import dataclass, field
from pathlib import Path

from .model import Place, Recipe, Road

BRAIN_DIR = Path(__file__).resolve().parent.parent

DEFAULTS: dict = {
    "name": "unnamed",
    "ticks_per_day": 24,
    "days": 3,
    "drain": "auto",  # тиков после конца потока заказов; auto = max slack + grace + 1, чтобы всё решилось
    "recipes": [
        {"product": "bread", "raw": "grain", "raw_per_unit": 2},
        {"product": "planks", "raw": "logs", "raw_per_unit": 2},
        {"product": "tools", "raw": "ore", "raw_per_unit": 3},
    ],
    "villages": {"harvest": 4, "cap": 300, "stock0": 150, "raw_price": 1},
    "orders": {
        "lambda": 0.4,
        "lambda_mult": 1.0,
        "day_profile": None,
        "products": {"bread": 1, "planks": 1, "tools": 1},
        "qty": [2, 8],
        "slack": [24, 72],
        "dest": None,
        "k_R": 1.6,
        "penalty_rate": 2,
    },
    "contracts": {"grace": 12, "forfeit_frac": 0.25, "accept_slack": 0},
    # случайность исполнения: поломка телеги (на такт пути) и разброс времени производства
    "disruptions": {"cart_p_break": 0.0, "cart_delay": [1, 3], "prod_sigma": 0.0},
    "treasury": 1_000_000,
    "artel_defaults": {
        "cart_capacity": 4,
        "speed": 1,
        "wage": 2,
        "haul_rate": 1,
        "money": 300,
        "max_queue": 3,
    },
    "bus": {"base_delay": 1, "courier_speed": 6, "p_loss": 0.0, "delay_mult": 1.0, "board_poll": 4},
    "magistrate": {"silent": None},
    # ЛР4: атаки [{id, target, start, end, mode, params}] и защиты {имя: True|параметры};
    # invariants.check — прогон инвариантов в конце прогона с записью нарушений в run_end
    "attacks": [],
    "defenses": {},
    "invariants": {"check": False},
    "strategies": {
        "default": "truthful",
        "markup_share": 0.0,
        "llm_share": 0.0,
        "markup_k": 0.3,
        "markup_strategy": "markup",
        "adaptive": {"k0": 0.1, "step": 0.05, "k_max": 0.5},
        "focus_artel": None,  # «фокусная» артель для парного опыта E5
        "focus_k": 0.0,       # 0 — контроль (честная), >0 — наценка, "risk" — risk_aware
        "focus_strategy": "markup",
    },
    "mechanisms": {
        "central": {"T_round": 4, "t_wait": "auto", "q": 2, "m_fix": 0.1, "w_late": 5, "BIG": 1e9},
        "cnp": {"t_bid": "auto", "max_rounds": 3, "r_step": 0.15, "w_late": 5},
        "vickrey": {"t_bid": "auto", "max_rounds": 3, "r_step": 0.15},
        "board": {"q_min": 1},
        "random": {"m_fix": 0.1},
        "oracle": {"T_round": 4, "q": 2, "m_fix": 0.1, "w_late": 5, "BIG": 1e9},
    },
    # ЛР3 «Неурожай»: всё по умолчанию выключено — ЛР2 воспроизводится без изменений
    "conflict": {
        "profile": None,  # имя пресета (CONFLICT_PROFILES); разворачивается в load_scenario
        "scarcity": 1.0,  # доля урожая зерна от базовой (0.5 — вдвое меньше потребности)
        "garrison": {"enabled": False, "daily": 6, "slack": 22, "penalty_rate": 4, "k_R": 1.8},
        "merchants": 0,  # купцы-перекупщики (ставятся в зерновые деревни)
        "merchant": {"money": 300, "budget_day": 40, "markup": 0.5, "valuation_mult": 1.5},
        "opportunists": 0.0,  # доля артелей, бросающих грамоту ради выгоднее заказа
        "opportunism": {"phi": 1.5},  # новый заказ выгоднее в phi раз по марже на такт
        "negotiation": {"enabled": False, "K": 4, "delta_buyer": 0.9, "delta_seller": 0.9,
                        "strategy_buyer": "equilibrium", "strategy_seller": "equilibrium", "llm": False,
                        "party": 1},
        "priority": {"enabled": False, "yield_min_slack": 12},
        "arbitration": {"enabled": False, "window": 6, "division": "nash"},
        "norms": {"enabled": False, "raw_per_day": 32, "slot_extra": 1, "fine": 20, "ban_ticks": 48,
                  "yield_price": 6, "patrol_idle": 2},
        "reputation": {"mode": "off", "use": "access", "e_min": 0.45, "lambda": 0.1,
                       "p_gossip": 0.3, "rumor_batch": 4},
    },
}

# Пресеты ЛР3 для сеток: «до» и механизмы по одному, плюс все вместе
CONFLICT_PROFILES: dict[str, dict] = {
    "before": {},
    "negotiation": {"negotiation": {"enabled": True}},
    "priority": {"priority": {"enabled": True}},
    "arbitration": {"arbitration": {"enabled": True}},
    "norms": {"norms": {"enabled": True}},
    "reputation": {"reputation": {"mode": "central"}},
    "all": {"negotiation": {"enabled": True}, "priority": {"enabled": True},
            "arbitration": {"enabled": True}, "norms": {"enabled": True},
            "reputation": {"mode": "central"}},
}


@dataclass
class ArtelSpec:
    id: str
    home: str
    skills: dict[str, int]
    cart_capacity: int
    speed: int
    wage: int
    haul_rate: int
    money: int
    max_queue: int
    strategy: str | dict | None = None


@dataclass
class Scenario:
    name: str
    data: dict
    places: list[Place]
    roads: list[Road]
    recipes: dict[str, Recipe]
    artels: list[ArtelSpec] = field(default_factory=list)

    @property
    def horizon(self) -> int:
        """Длина потока заказов в тиках."""
        return int(self.data["days"]) * int(self.data["ticks_per_day"])

    @property
    def drain(self) -> int:
        d = self.data["drain"]
        if d in (None, "auto"):
            return int(self.data["orders"]["slack"][1]) + int(self.data["contracts"]["grace"]) + 1
        return int(d)

    @property
    def t_end(self) -> int:
        return self.horizon + self.drain

    def section(self, name: str) -> dict:
        return self.data[name]


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def set_dotted(d: dict, key: str, value) -> None:
    """set_dotted(d, "bus.p_loss", 0.2)."""
    parts = key.split(".")
    cur = d
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value


def _resolve(src) -> dict:
    if isinstance(src, dict):
        return copy.deepcopy(src)
    path = Path(src)
    if not path.is_absolute() and not path.exists():
        path = BRAIN_DIR / path
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_scenario(src, overrides: dict | None = None) -> Scenario:
    """Сценарий из пути или словаря; overrides — {точечный ключ: значение}."""
    data = deep_merge(DEFAULTS, _resolve(src))
    for k, v in (overrides or {}).items():
        set_dotted(data, k, v)
    gen = data.get("generator")
    if gen:
        data = deep_merge(data, make_scale_layout(int(gen["n"]), int(gen.get("gen_seed", 0)), gen))
    profile = (data.get("conflict") or {}).get("profile")
    if profile:
        if profile not in CONFLICT_PROFILES:
            raise ValueError(f"неизвестный профиль конфликта {profile}")
        data["conflict"] = deep_merge(data["conflict"], CONFLICT_PROFILES[profile])
    return scenario_from_dict(data)


def scenario_from_dict(data: dict) -> Scenario:
    places = [Place(p["id"], p["kind"], p.get("raw"), tuple(p.get("pos", (0, 0)))) for p in data["places"]]
    roads = [Road(r["a"], r["b"], int(r["length"]), r.get("capacity")) for r in data["roads"]]
    recipes = {r["product"]: Recipe(r["product"], r["raw"], int(r["raw_per_unit"])) for r in data["recipes"]}
    d = data["artel_defaults"]
    artels = []
    for a in data["artels"]:
        merged = {**d, **a}
        artels.append(
            ArtelSpec(
                id=merged["id"],
                home=merged["home"],
                skills={k: int(v) for k, v in merged["skills"].items()},
                cart_capacity=int(merged["cart_capacity"]),
                speed=int(merged["speed"]),
                wage=int(merged["wage"]),
                haul_rate=int(merged["haul_rate"]),
                money=int(merged["money"]),
                max_queue=int(merged["max_queue"]),
                strategy=merged.get("strategy"),
            )
        )
    ids = [p.id for p in places]
    if len(set(ids)) != len(ids):
        raise ValueError("повтор id места")
    if sum(1 for p in places if p.kind == "city") != 1:
        raise ValueError("нужен ровно один город")
    for a in artels:
        if a.home not in ids:
            raise ValueError(f"артель {a.id}: неизвестный дом {a.home}")
    return Scenario(data.get("name", "unnamed"), data, places, roads, recipes, artels)


RAWS = ("grain", "logs", "ore")
PRODUCT_OF = {"grain": "bread", "logs": "planks", "ore": "tools"}


def make_scale_layout(n: int, gen_seed: int = 0, gen: dict | None = None) -> dict:
    """Карта, n артелей и поток заказов для серий E0/E1. Детерминирован по (n, gen_seed).

    Деревень max(4, n // 4). Навыки сбалансированы: каждая артель умеет своё изделие и одно
    соседнее, каждое изделие умеют ≈2/3 артелей. Спрос по изделию ≈ load × суммарная мощность
    артелей по нему; мощность — из полной длительности типового заказа (сырьё, труд, возка,
    возврат). Разброс себестоимости — местом, навыком, ставкой и нормой возки.
    """
    gen = gen or {}
    rng = random.Random(f"scale:{n}:{gen_seed}")
    n_vil = max(4, n // 4)
    radius = float(gen.get("radius", 30.0))
    load = float(gen.get("load", 0.9))
    qty_lo, qty_hi = gen.get("qty", [2, 8])
    eq = (qty_lo + qty_hi) / 2
    products = list(PRODUCT_OF.values())  # bread, planks, tools
    raw_of = {v: k for k, v in PRODUCT_OF.items()}
    places = [{"id": "izumrudsk", "kind": "city", "raw": None, "pos": [0, 0]}]
    roads = []
    for i in range(n_vil):
        ang = 2 * math.pi * i / n_vil
        r = radius * (0.6 + 0.4 * rng.random())
        pos = [round(r * math.cos(ang), 1), round(r * math.sin(ang), 1)]
        vid = f"v{i:02d}"
        places.append({"id": vid, "kind": "village", "raw": RAWS[i % 3], "pos": pos})
        roads.append({"a": "izumrudsk", "b": vid, "length": max(2, round(r / 6))})
    for i in range(n_vil):
        a, b = places[1 + i], places[1 + (i + 1) % n_vil]
        d = math.dist(a["pos"], b["pos"])
        roads.append({"a": a["id"], "b": b["id"], "length": max(2, round(d / 6))})
    artels = []
    counts = {p: 0 for p in products}  # покрытие изделий навыками
    for k in range(n):
        home = places[1 + k % n_vil]
        own = PRODUCT_OF[home["raw"]]
        counts[own] += 1
        # второй навык — в изделие с наименьшим покрытием (детерминированно, ≈2/3 артелей на изделие)
        other = min((p for p in products if p != own), key=lambda p: (counts[p], products.index(p)))
        counts[other] += 1
        skills = {own: rng.choice([1, 1, 2]), other: rng.choice([2, 3, 4])}
        artels.append(
            {
                "id": f"a{k + 1:02d}",
                "home": home["id"],
                "skills": skills,
                "cart_capacity": rng.choice([3, 4, 4, 6]),
                "wage": rng.choice([1, 2, 2, 3]),
                "haul_rate": rng.choice([1, 1, 2]),
                "speed": rng.choice([1, 1, 1, 2]),
            }
        )
    # мощность по изделиям: кратчайшие пути лениво (world импортирует config)
    from .world import dijkstra_all

    dist = dijkstra_all([p["id"] for p in places], [(r["a"], r["b"], r["length"]) for r in roads])
    city = "izumrudsk"
    raw_villages = {w: [p["id"] for p in places if p.get("raw") == w] for w in RAWS}
    home_raw = {p["id"]: p.get("raw") for p in places}

    def tt(a, b, speed):
        return math.ceil(dist[a][b] / max(1, speed))

    cap = {p: 0.0 for p in products}
    for a in artels:
        for p, s in a["skills"].items():
            w = raw_of[p]
            if home_raw[a["home"]] == w:
                t_raw = 0
            else:
                v = min(raw_villages[w], key=lambda x: (tt(a["home"], x, a["speed"]), x))
                t_raw = 2 * tt(a["home"], v, a["speed"])
            trips = math.ceil(eq / a["cart_capacity"])
            t_haul = trips * tt(a["home"], city, a["speed"]) + (trips - 1) * tt(city, a["home"], a["speed"])
            dur = t_raw + eq * s + t_haul + tt(city, a["home"], a["speed"])
            cap[p] += 24.0 * eq / dur
    lam = load * sum(cap.values()) / (eq * 24)
    # задержка гонца по умолчанию (base_delay 1, courier_speed 6) — для запаса срока
    max_delay = 1 + math.ceil(max(dist[a][b] for a in dist for b in dist[a]) / 6.0)
    orders = {
        "lambda": round(lam, 4),
        "slack": [8 * max_delay, 20 * max_delay],
        "products": {p: round(cap[p], 2) for p in products},  # веса заказов ∝ мощности
    }
    return {"places": places, "roads": roads, "artels": artels, "orders": orders}
