"""Раскладка мира Изумрудска на карту Minecraft: места → координаты блоков, дороги → ломаные, артели → сущности.

Координаты симуляции (условные единицы карты) переводятся в блоки: блок = карта × масштаб + начало координат.
Масштаб, начало и прочее — в конфигурации сцены (scenarios/stage_*.json); мир сценария читается как есть.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from ..config import BRAIN_DIR

# Название по умолчанию и подписи особых мест; остальное — id места
TITLES = {"izumrudsk": "Изумрудск", "garrison": "Гарнизон"}
GOODS_RU = {"grain": "зерно", "logs": "брёвна", "ore": "руда",
            "bread": "хлеб", "planks": "доски", "tools": "инструмент"}

# Значения конфигурации сцены по умолчанию
STAGE_DEFAULTS = {
    "scale": 24.0,       # блоков на единицу карты симуляции
    "origin": [0, 0],    # блок карты Minecraft, куда встаёт (0, 0) симуляции
    "y": 64.0,           # уровень земли
    "entity": "villager",  # кто изображает артель: villager | armor_stand
    "label_dy": 3.0,     # высота подписей над землёй
    "chat_per_tick": 3,  # максимум tellraw за тик симуляции (остальное отбрасывается)
    "board_max_lines": 6,  # заказов на доске не больше
    "board_place": "izumrudsk",
    "place_titles": {},
    "road_waypoints": {},  # "a-b": [[x, z], ...] точки ломаной в единицах карты симуляции
}


def load_layout(path: str | Path) -> "Layout":
    """Конфиг сцены + мир сценария → Layout. Путь сценария — относительно brain/."""
    cfg_path = Path(path)
    if not cfg_path.is_absolute() and not cfg_path.exists():
        cfg_path = BRAIN_DIR / cfg_path
    with open(cfg_path, encoding="utf-8") as fh:
        cfg = json.load(fh)
    scenario_path = BRAIN_DIR / cfg["scenario"]
    with open(scenario_path, encoding="utf-8") as fh:
        scenario = json.load(fh)
    return Layout(cfg, scenario)


class Layout:
    """Переводит места/дороги/артели сценария в координаты блоков и имена сущностей."""

    def __init__(self, cfg: dict, scenario: dict):
        self.cfg = {**STAGE_DEFAULTS, **cfg}
        self.scenario = scenario
        self.scale = float(self.cfg["scale"])
        self.ox, self.oz = float(self.cfg["origin"][0]), float(self.cfg["origin"][1])
        self.y = float(self.cfg["y"])
        self.entity = str(self.cfg["entity"])
        if self.entity not in ("villager", "armor_stand"):
            raise ValueError(f"entity должен быть villager или armor_stand, а не {self.entity!r}")

        # места: id → {x, z} в блоках
        self.places: dict[str, dict] = {}
        for p in scenario.get("places", []):
            x, z = p["pos"]
            self.places[p["id"]] = {"x": self.ox + x * self.scale, "z": self.oz + z * self.scale,
                                    "kind": p.get("kind", "village"), "raw": p.get("raw")}

        # дороги: (a, b) по алфавиту → {length, capacity}; ломаные из конфига сцены
        self.roads: dict[tuple[str, str], dict] = {}
        for r in scenario.get("roads", []):
            self.roads[self._key(r["a"], r["b"])] = r
        self.waypoints: dict[tuple[str, str], list] = {}
        for k, pts in (self.cfg["road_waypoints"] or {}).items():
            a, b = k.split("-", 1)
            if not pts:
                raise ValueError(f"ломаная {k}: пустая")
            self.waypoints[self._key(a, b)] = [list(p) for p in pts]

        # паром — ребро с capacity == 1
        self.ferry: tuple[str, str] | None = next(
            (k for k, r in self.roads.items() if r.get("capacity") == 1), None)

        # артели: у артелей с общим домом — разные устойчивые сдвиги, чтобы не сливались в одну точку
        self.artels: dict[str, dict] = {}
        per_home: dict[str, int] = {}
        for spec in scenario.get("artels", []):
            i = per_home.get(spec["home"], 0)
            per_home[spec["home"]] = i + 1
            self.artels[spec["id"]] = {"home": spec["home"], "offset": self._spread(i)}

    # --- координаты ---

    def place_xyz(self, place_id: str, dy: float = 0.0) -> tuple[float, float, float]:
        p = self.places.get(place_id)
        if p is None:
            raise ValueError(f"место {place_id!r} нет в сценарии")
        return p["x"], self.y + dy, p["z"]

    def label_xyz(self, place_id: str) -> tuple[float, float, float]:
        return self.place_xyz(place_id, self.cfg["label_dy"])

    def board_xyz(self) -> tuple[float, float, float]:
        x, y, _ = self.label_xyz(self.cfg["board_place"])
        return x + 2.0, y + 1.0, 0.0

    def ferry_xyz(self) -> tuple[float, float, float]:
        if self.ferry is None:
            raise ValueError("в сценарии нет парома (ребра с capacity=1)")
        a, b = self.ferry
        pts = self.road_points(a, b)
        return self.along(pts, 0.5)

    def artel_anchor(self, artel_id: str) -> tuple[float, float, float]:
        home = self.artels[artel_id]["home"]
        dx, dz = self.artels[artel_id]["offset"]
        x, y, z = self.place_xyz(home)
        return x + dx, y, z + dz

    def road_points(self, a: str, b: str) -> list[tuple[float, float, float]]:
        """Ломаная дороги a→b: [A, промежуточные, B]; для несмежных мест — прямая."""
        pts = [self.place_xyz(a)]
        for w in self.waypoints.get(self._key(a, b), []):
            pts.append((self.ox + w[0] * self.scale, self.y, self.oz + w[1] * self.scale))
        pts.append(self.place_xyz(b))
        return pts

    @staticmethod
    def along(points: list[tuple[float, float, float]], frac: float) -> tuple[float, float, float]:
        """Точка на ломаной по доле длины frac ∈ [0, 1]."""
        if not 0.0 <= frac <= 1.0:
            raise ValueError("доля должна быть в [0, 1]")
        segs = []
        total = 0.0
        for p, q in zip(points, points[1:]):
            d = math.dist(p, q)
            segs.append(d)
            total += d
        if total == 0.0:
            return points[0]
        rest = frac * total
        for i, d in enumerate(segs):
            if rest <= d or i == len(segs) - 1:
                f = 0.0 if d == 0.0 else min(1.0, rest / d)
                p, q = points[i], points[i + 1]
                return (p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f, p[2] + (q[2] - p[2]) * f)
            rest -= d
        return points[-1]

    # --- подписи ---

    def place_title(self, place_id: str) -> str:
        custom = self.cfg["place_titles"].get(place_id)
        if custom:
            return str(custom)
        meta = self.places.get(place_id, {})
        if place_id in TITLES:
            return TITLES[place_id]
        raw = meta.get("raw")
        if raw:
            return f"{place_id} · {GOODS_RU.get(raw, raw)}"
        return place_id

    def artel_label(self, artel_id: str, money, job: str = "свободен") -> str:
        m = "—" if money is None else f"{money}э"
        return f"{artel_id} · {m} · {job}"

    # --- внутреннее ---

    @staticmethod
    def _key(a: str, b: str) -> tuple[str, str]:
        return (a, b) if a <= b else (b, a)

    @staticmethod
    def _spread(i: int) -> tuple[float, float]:
        """Сдвиг i-й сущности на одном месте: по кругу радиуса 2 блока."""
        angle = 2.0 * math.pi * (i % 6) / 6.0
        return 2.0 * math.cos(angle), 2.0 * math.sin(angle)
