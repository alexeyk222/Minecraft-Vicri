#!/usr/bin/env python3
"""Граф коммуникаций ЛР2 по трассам E0: 2x3 панели по механизмам + таблица метрик.

Запуск: cd brain && uv run python ../reports/lr2/plot_comm.py
Вход — каталог JSONL-трасс (--traces), выход — PNG 300 dpi шириной 16 см (--out)
и таблица «механизм / всего сообщений / сообщений на заказ / различных рёбер».
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Circle, Rectangle, RegularPolygon

REPO = Path(__file__).resolve().parents[2]

# порядок панелей и русские названия механизмов
MECHS = [
    ("central", "Приказная"),
    ("cnp", "Подрядная сеть"),
    ("vickrey", "Торги Викри"),
    ("board", "Доска"),
    ("random", "Случайная"),
    ("oracle", "Оракул"),
]

# группы перформативов для цвета рёбер (порядок = приоритет при равном счёте)
GROUPS = [
    ("вызов/предложение", {"CFP", "PROPOSE", "REFUSE", "REJECT", "ACCEPT"}, "#0072B2"),
    ("поручение", {"REQUEST", "AGREE"}, "#E69F00"),
    ("отчёт", {"INFORM", "FAILURE"}, "#009E73"),
]
OTHER_COLOR = "#9A9A9A"  # ребро без известных перформативов (теоретический случай)

GRAY_ROAD = "#DCDCDC"
GRAY_VILL = "#C6C6C6"
DARK = "#3A3A3A"

# геометрия сцены, в координатах мира
ORBIT_R = 5.0  # радиус малой окружности артелей вокруг деревни
ART_R = 3.6  # радиус кружка артели
MAG_HALF = 4.0  # половина стороны квадрата магистрата
BOARD_OFF = (0.0, -6.0)  # смещение доски от города
BOARD_R = 4.0  # радиус (полудиагональ) ромба доски
VILL_R = 1.7  # точка деревни
LW_MAX = 4.2  # толщина самого жирного ребра, pt
LW_MIN = 0.7  # минимальная толщина ребра, pt


def resolve(p: str) -> Path:
    """Абсолютный путь — как есть; относительный — от cwd, иначе от корня репозитория."""
    path = Path(p)
    if path.is_absolute():
        return path
    if (Path.cwd() / path).exists():
        return Path.cwd() / path
    return REPO / path


def read_trace(path: Path) -> dict:
    """Трасса → мир (config из run_start), веса рёбер по неориентированным парам, счётчики."""
    world = None
    edges: dict[tuple[str, str], Counter] = {}
    total = 0
    orders = 0
    with path.open(encoding="utf-8") as f:
        for line in f:
            e = json.loads(line)
            kind = e.get("kind")
            if kind == "run_start":
                world = e["config"]
            elif kind == "msg_sent":
                total += 1
                pair = tuple(sorted((str(e["sender"]), str(e["receiver"]))))
                edges.setdefault(pair, Counter())[e["perf"]] += 1
            elif kind == "order_published":
                orders += 1
    if world is None:
        raise ValueError(f"в {path} нет события run_start")
    return {"world": world, "edges": edges, "total": total, "orders": orders}


def build_layout(world: dict) -> dict:
    """Позиции узлов и фон (деревни, дороги) из конфига прогона.

    Магистрат — в городе; артели — равномерно на окружности радиуса ORBIT_R
    вокруг своей деревни (сдвиг фазы 0.9 рад на номер деревни, детерминированно).
    """
    places = {p["id"]: p for p in world["places"]}
    city = next(p["id"] for p in world["places"] if p["kind"] == "city")
    cx, cy = places[city]["pos"]

    pos: dict[str, tuple[float, float]] = {"magistrate": (cx, cy), "board": (cx + BOARD_OFF[0], cy + BOARD_OFF[1])}
    by_home: dict[str, list[str]] = {}
    for a in world["artels"]:
        by_home.setdefault(a["home"], []).append(a["id"])
    for vi, (home, artels) in enumerate(sorted(by_home.items())):
        hx, hy = places[home]["pos"]
        k = len(artels)
        for j, aid in enumerate(sorted(artels)):
            ang = j * 2.0 * math.pi / k + 0.9 * vi
            pos[aid] = (hx + ORBIT_R * math.cos(ang), hy + ORBIT_R * math.sin(ang))

    return {
        "pos": pos,
        "city_pos": (cx, cy),
        "villages": [tuple(p["pos"]) for p in world["places"] if p["kind"] == "village"],
        "roads": [
            (tuple(places[r["a"]]["pos"]), tuple(places[r["b"]]["pos"])) for r in world["roads"]
        ],
    }


def limits(layout: dict) -> tuple[float, float, float, float]:
    """Общие пределы осей по всем узлам (артели — с учётом радиуса кружка)."""
    xs: list[float] = []
    ys: list[float] = []
    for name, (x, y) in layout["pos"].items():
        r = MAG_HALF if name == "magistrate" else BOARD_R if name == "board" else ART_R
        xs += [x - r, x + r]
        ys += [y - r, y + r]
    pad = 2.5
    return min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad


def lw_of(w: float, w_max: float) -> float:
    """Толщина ребра пропорциональна sqrt(веса); одна шкала на все панели."""
    return max(LW_MIN, LW_MAX * math.sqrt(w / w_max))


def dominant_group(perfs: Counter) -> str:
    """Цвет ребра по преобладающей группе перформативов; при равенстве — приоритет GROUPS."""
    best_n, best_color = 0, OTHER_COLOR
    for _, perfs_in, color in GROUPS:
        n = sum(cnt for p, cnt in perfs.items() if p in perfs_in)
        if n > best_n:
            best_n, best_color = n, color
    return best_color


def draw_panel(ax, trace: dict, layout: dict, lim, w_max: float, has_board: bool) -> None:
    x0, y0, x1, y1 = lim
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    ax.set_aspect("equal", adjustable="box")
    ax.set_axis_off()

    # фон: дороги и деревни — светло-серым, без подписей
    for (ax_, ay_), (bx, by) in layout["roads"]:
        ax.plot([ax_, bx], [ay_, by], color=GRAY_ROAD, lw=1.0, zorder=1)
    for vx, vy in layout["villages"]:
        ax.add_patch(Circle((vx, vy), VILL_R, facecolor=GRAY_VILL, edgecolor="none", zorder=2))

    # рёбра: цвет по преобладающей группе, толщина по sqrt(веса)
    pos = layout["pos"]
    for (u, v), perfs in trace["edges"].items():
        (ux, uy), (vx, vy) = pos[u], pos[v]
        w = sum(perfs.values())
        ax.plot(
            [ux, vx],
            [uy, vy],
            color=dominant_group(perfs),
            lw=lw_of(w, w_max),
            alpha=0.6,
            solid_capstyle="round",
            zorder=3,
        )

    # узлы
    ax.add_patch(
        Rectangle(
            (pos["magistrate"][0] - MAG_HALF, pos["magistrate"][1] - MAG_HALF),
            2 * MAG_HALF,
            2 * MAG_HALF,
            facecolor=DARK,
            edgecolor="none",
            zorder=4,
        )
    )
    if has_board:
        bx, by = pos["board"]
        ax.add_patch(
            RegularPolygon((bx, by), 4, radius=BOARD_R, orientation=0.0, facecolor=DARK, edgecolor="none", zorder=4)
        )
    for aid, (x, y) in pos.items():
        if aid in ("magistrate", "board"):
            continue
        ax.add_patch(Circle((x, y), ART_R, facecolor="white", edgecolor=DARK, lw=0.8, zorder=4))
        ax.text(x, y, str(int(aid[1:])) if aid.startswith("a") else aid, ha="center", va="center",
                fontsize=7, color=DARK, zorder=6)

    # подпись города — единственная подпись места
    cx, cy = layout["city_pos"]
    ax.text(cx, cy + MAG_HALF + 1.4, "город", ha="center", va="bottom", fontsize=7, color="#666666",
            zorder=6, bbox=dict(boxstyle="round,pad=0.12", facecolor="white", edgecolor="none", alpha=0.75))


def add_legend(fig, w_max: float, has_board: bool) -> None:
    """Одна общая легенда под фигурой: узлы, цвета групп и образцы толщины."""
    handles: list[Line2D] = []
    labels: list[str] = []
    dark_marker = dict(markeredgecolor=DARK, markerfacecolor=DARK, linestyle="none", markersize=6)
    handles.append(Line2D([], [], marker="s", **dark_marker))
    labels.append("магистрат")
    handles.append(Line2D([], [], marker="o", markeredgecolor=DARK, markerfacecolor="white",
                          linestyle="none", markersize=6))
    labels.append("артель")
    if has_board:
        handles.append(Line2D([], [], marker="D", **dark_marker))
        labels.append("доска")
    handles.append(Line2D([], [], marker="o", markerfacecolor=GRAY_VILL, markeredgecolor="none",
                          linestyle="none", markersize=5))
    labels.append("деревня")
    for label, _, color in GROUPS:
        handles.append(Line2D([], [], color=color, lw=2.4, alpha=0.85))
        labels.append(label)
    for w in (10, 100, 300):
        handles.append(Line2D([], [], color=DARK, lw=lw_of(w, w_max), alpha=0.9))
        labels.append(f"{w} сообщ.")
    # легенда заполняется по столбцам: узлы | цвета | образцы толщины
    fig.legend(handles, labels, loc="outside lower center", ncol=5, fontsize=7, frameon=False,
               columnspacing=1.4, handletextpad=0.5, handlelength=1.8)


def fmt_ru(x: float) -> str:
    """Число с одним знаком после запятой, десятичная запятая."""
    return f"{x:.1f}".replace(".", ",")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Граф коммуникаций ЛР2 по трассам E0")
    ap.add_argument("--traces", default="brain/experiments/out/E0_baseline/traces",
                    help="каталог с трассами (load=0.9_<механизм>_s1.jsonl)")
    ap.add_argument("--out", default="reports/lr2/fig", help="каталог для comm_graphs.png")
    args = ap.parse_args(argv)

    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 7})

    traces_dir = resolve(args.traces)
    out_dir = resolve(args.out)
    traces = {}
    layouts = {}
    for mech, _ in MECHS:
        path = traces_dir / f"load=0.9_{mech}_s1.jsonl"
        traces[mech] = read_trace(path)
        layouts[mech] = build_layout(traces[mech]["world"])

    lim = limits(layouts[MECHS[0][0]])  # мир одинаков во всех прогонах E0
    w_max = max((sum(p.values()) for t in traces.values() for p in t["edges"].values()), default=1)
    has_board_any = any("board" in pair for t in traces.values() for pair in t["edges"])

    fig, axes = plt.subplots(2, 3, figsize=(6.3, 4.9), constrained_layout=True)
    for ax, (mech, ru) in zip(axes.flat, MECHS):
        t = traces[mech]
        has_board = any("board" in pair for pair in t["edges"])
        draw_panel(ax, t, layouts[mech], lim, w_max, has_board)
        per_order = t["total"] / t["orders"] if t["orders"] else float("nan")
        ax.set_title(f"{ru}\n{t['total']} сообщ., {fmt_ru(per_order)} на заказ",
                     fontsize=7.5, fontweight="bold", linespacing=1.3)
    add_legend(fig, w_max, has_board_any)

    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "comm_graphs.png"
    fig.savefig(out_path, dpi=300)
    plt.close(fig)

    # таблица метрик
    print(f"{'механизм':<16}{'сообщений':>10}{'на заказ':>10}{'рёбер':>7}")
    for mech, ru in MECHS:
        t = traces[mech]
        per_order = t["total"] / t["orders"] if t["orders"] else float("nan")
        print(f"{ru:<16}{t['total']:>10}{fmt_ru(per_order):>10}{len(t['edges']):>7}")
    print(f"\nФайл: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
