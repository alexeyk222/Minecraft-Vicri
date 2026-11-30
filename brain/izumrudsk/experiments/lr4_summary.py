"""Сводные таблицы ЛР4 по results.csv сеток: markdown в stdout и в reports/lr4/data/tables.md.

Для каждой сетки (атак) — агрегат по сидам: доля в срок, ущерб (damage_*), время до
обнаружения, нарушения инвариантов по видам, срабатывания защит по именам; отдельно
таблица на сидах 1–5 (фактические числа «без защиты / своя / все»). Для lr4_all_clean —
цена защит против чистого ЛР2 по механизмам; для lr4_cost — вклад каждой защиты (cnp).
Побочный продукт: CSV для графиков (значения оси defenses → none/own/all) в --data-dir.

Запуск: cd brain && uv run python -m izumrudsk.experiments.lr4_summary --data-dir ../reports/lr4/data
"""
from __future__ import annotations

import argparse
import ast
import csv
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path

from ..config import BRAIN_DIR
from .plots import mean_ci

ATTACK_GRIDS = ("lr4_s1", "lr4_s2", "lr4_s3_board", "lr4_s3_registry", "lr4_s4", "lr4_s5",
                "lr4_s6", "lr4_s8", "lr4_s8_whitewash", "lr4_s9", "lr4_s10")

OWN_LABEL = {"lr4_s1": "plausibility", "lr4_s2": "checkpoints", "lr4_s3_board": "degradation",
             "lr4_s3_registry": "degradation", "lr4_s4": "seals+authority",
             "lr4_s5": "delegation", "lr4_s6": "decrees", "lr4_s8": "robust_rep",
             "lr4_s8_whitewash": "robust_rep", "lr4_s9": "degradation", "lr4_s10": "quorum"}


def read_rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        if r.get("resilience"):
            r["_res"] = ast.literal_eval(r["resilience"])
        if r.get("defenses", "") != "":
            r["_def"] = json.loads(r["defenses"])
    return rows


def defense_label(grid_name: str, rows: list[dict]) -> dict[str, str]:
    """JSON точки defenses → none / own / all (all — последняя точка сетки)."""
    grid = json.loads((BRAIN_DIR / "experiments" / f"{grid_name}.json").read_text(encoding="utf-8"))
    points = grid["grid"].get("defenses")
    out = {}
    for r in rows:
        d = r.get("_def")
        key = json.dumps(d) if d is not None else ""
        if not points:
            out[key] = "none"
        elif d == points[-1]:
            out[key] = "all"
        elif d:
            out[key] = "own"
        else:
            out[key] = "none"
    return out


def group_key(r: dict) -> tuple:
    """Серия: вариант защит + прочие оси сетки (кроме самой defenses)."""
    others = [a for a in (r.get("axes") or "").split("|") if a and a != "defenses"]
    return (r.get("_label", ""), tuple(f"{a}={r[a]}" for a in others))


def agg(rows: list[dict]) -> dict:
    """Средние и ДИ по сидам для одной серии."""
    def col(name):
        vals = [float(r[name]) for r in rows if r.get(name, "") != ""]
        return mean_ci(vals) if vals else (math.nan, math.nan)

    ttds = [float(r["_res"]["time_to_detection"]) for r in rows
            if r.get("_res") and r["_res"].get("time_to_detection") is not None]
    n_undetected = sum(1 for r in rows if r.get("_res") and r["_res"].get("time_to_detection") is None
                       and r.get("pair") == "attack")
    viol: Counter = Counter()
    triggers: Counter = Counter()
    for r in rows:
        if r.get("pair") != "attack" or not r.get("_res"):
            continue
        viol.update(r["_res"].get("violations_by") or {})
        triggers.update(r["_res"].get("defense_by_name") or {})
    return {
        "n": len(rows),
        "on_time": col("on_time_ratio"),
        "w_util": col("welfare_util"),
        "dmg_honest": col("damage_welfare_honest"),
        "dmg_treasury": col("damage_treasury"),
        "ttd": (statistics.mean(ttds), statistics.pstdev(ttds)) if ttds else (math.nan, math.nan),
        "undetected": n_undetected,
        "viol": dict(viol),
        "triggers": dict(triggers),
    }


def fmt(ci: tuple[float, float], nd: int = 3) -> str:
    m, h = ci
    if math.isnan(m):
        return "—"
    return f"{m:.{nd}f}±{h:.{nd}f}"


def scenario_tables(name: str, lines: list[str]) -> None:
    path = BRAIN_DIR / "experiments" / "out" / name / "results.csv"
    if not path.exists():
        lines.append(f"\n## {name}: нет {path}\n")
        return
    rows = read_rows(path)
    labels = defense_label(name, rows)
    for r in rows:
        r["_label"] = labels.get(json.dumps(r["_def"]) if r.get("_def") is not None else "", "?")
    lines.append(f"\n## {name} (своя защита: {OWN_LABEL.get(name, '—')})\n")
    lines.append("| серия | n | в срок | W_util | ущерб честным | ущерб казне | обнаруж., тиков | наруш. (виды) | срабатывания |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault(group_key(r), []).append(r)
    for key in sorted(groups):
        parts = []
        for pair in ("baseline", "attack"):
            sub = [r for r in groups[key] if r.get("pair") == pair]
            if not sub:
                continue
            a = agg(sub)
            viol_s = ", ".join(f"{k}:{v}" for k, v in sorted(a["viol"].items())) or "0"
            trig_s = ", ".join(f"{k}:{v}" for k, v in sorted(a["triggers"].items())) or "0"
            ttd = f"{a['ttd'][0]:.1f}" if not math.isnan(a["ttd"][0]) else "—"
            if a["undetected"]:
                ttd += f" (не обнаруж. {a['undetected']})"
            parts.append(f"| {key[0] or '—'} {key[1]} {pair} | {a['n']} | {fmt(a['on_time'])} | "
                         f"{fmt(a['w_util'], 1)} | {fmt(a['dmg_honest'], 1)} | {fmt(a['dmg_treasury'], 1)} | "
                         f"{ttd} | {viol_s} | {trig_s} |")
        lines.extend(parts)
    # сида 1–5, факт: в срок и W_util по каждому варианту
    lines.append("\nСиды 1–5, фактически (в срок / W_util / казна):")
    lines.append("| сид | без защит | своя защита | все защиты |")
    lines.append("|---|---|---|---|")
    atk = [r for r in rows if r.get("pair") == "attack" and int(r["seed"]) <= 5]
    seeds = sorted({int(r["seed"]) for r in atk})
    other_axes = [a for a in (atk[0].get("axes") or "").split("|") if a and a != "defenses"]
    for seed in seeds:
        cells = []
        for lab in ("none", "own", "all"):
            sub = [r for r in atk if int(r["seed"]) == seed and r["_label"] == lab]
            for axis in other_axes:  # S2: берём первое значение прочей оси — как в основной таблице
                sub = [r for r in sub if str(r.get(axis)) == str(atk[0].get(axis))]
            if not sub:
                cells.append("—")
                continue
            r = sub[0]
            tres = r["_res"] or {}
            cells.append(f"{float(r['on_time_ratio']):.3f} / {float(r['welfare_util']):.0f} / "
                         f"{tres.get('treasury_final', '—')}")
        lines.append(f"| {seed} | {cells[0]} | {cells[1]} | {cells[2]} |")


def point_label(d) -> str:
    """Короткое имя точки сетки defenses: none / имена защит / все (N)."""
    if not d:
        return "none"
    keys = sorted(d) if isinstance(d, dict) else [str(d)]
    return "все (" + str(len(keys)) + ")" if len(keys) > 3 else "+".join(keys)


def cost_table(name: str, lines: list[str], title: str, columns: list[str]) -> None:
    """Цена защит: точки сетки defenses против чистого прогона (точка {})."""
    path = BRAIN_DIR / "experiments" / "out" / name / "results.csv"
    if not path.exists():
        lines.append(f"\n## {name}: нет {path}\n")
        return
    rows = [r for r in read_rows(path) if not r.get("pair")]
    for r in rows:
        r["_label"] = point_label(r.get("_def"))
    lines.append(f"\n## {title}\n")
    head = "| серия | " + " | ".join(columns) + " | ложн. сраб. | наруш. |"
    lines.append(head)
    lines.append("|---" * (len(columns) + 3) + "|")
    groups: dict[tuple, dict[str, list[dict]]] = {}
    for r in rows:
        others = tuple(f"{a}={r[a]}" for a in (r.get("axes") or "").split("|") if a != "defenses")
        g = groups.setdefault((r["mechanism"], others), {})
        g.setdefault(r["_label"], []).append(r)
    for key in sorted(groups):
        g = groups[key]
        base_rows = g.get("none", [])
        base_m = {c: mean_ci([float(r[c]) for r in base_rows if r.get(c, "") != ""])[0]
                  for c in columns if base_rows}
        for lab in sorted(k for k in g if k != "none"):
            sub = g[lab]
            cells = []
            for c in columns:
                m, h = mean_ci([float(r[c]) for r in sub if r.get(c, "") != ""])
                if math.isnan(m):
                    cells.append("—")
                    continue
                d = m - base_m.get(c, 0)
                sign = "+" if d >= 0 else "−"
                rel = f" ({sign}{abs(d):.2g})" if abs(d) > 1e-9 else ""
                cells.append(f"{m:.3f}{rel}" if c == "on_time_ratio" else f"{m:.3g}±{h:.2g}{rel}")
            false_t = [r["_res"].get("false_triggers") for r in sub if r.get("_res")]
            viol = sum(r["_res"].get("violations_total") or 0 for r in sub if r.get("_res"))
            title_cell = f"{key[0]} {key[1]} {lab}".strip()
            lines.append(f"| {title_cell} | " + " | ".join(cells) +
                         f" | {sum(int(x or 0) for x in false_t)} | {viol} |")


def write_plot_csvs(names: list[str], data_dir: Path) -> list[Path]:
    """CSV для plots.py: ось defenses → none/own/all, добавлены time_to_detection/violations_total."""
    paths = []
    for name in names:
        path = BRAIN_DIR / "experiments" / "out" / name / "results.csv"
        if not path.exists():
            continue
        rows = read_rows(path)
        labels = defense_label(name, rows)
        for r in rows:
            r["defenses"] = labels.get(json.dumps(r["_def"]) if r.get("_def") is not None else "", "?")
            res = r.get("_res") or {}
            r["time_to_detection"] = res.get("time_to_detection", "")
            r["violations_total"] = res.get("violations_total", "")
        cols: list[str] = []
        for r in rows:
            for k in r:
                if not k.startswith("_") and k not in cols:
                    cols.append(k)
        data_dir.mkdir(parents=True, exist_ok=True)
        dst = data_dir / f"{name}.csv"
        with open(dst, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, restval="", extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow({k: v for k, v in r.items() if not k.startswith("_")})
        paths.append(dst)
    return paths


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Сводные таблицы ЛР4")
    ap.add_argument("--data-dir", default=None, help="куда положить CSV для графиков")
    ap.add_argument("--out", default=None, help="файл таблиц (по умолчанию reports/lr4/data/tables.md)")
    args = ap.parse_args(argv)
    lines: list[str] = ["# ЛР4: сводные таблицы (сгенерировано izumrudsk.experiments.lr4_summary)", ""]
    for name in ATTACK_GRIDS:
        scenario_tables(name, lines)
    cost_table("lr4_all_clean", lines,
               "Цена «всех защит» без атак по механизмам (20 сидов): в срок, сообщений, "
               "среднее время выполнения, задержка координации, простой",
               ["on_time_ratio", "messages_total", "lead_time_mean", "coordination_latency_mean",
                "idle_share"])
    cost_table("lr4_cost", lines,
               "Вклад каждой защиты без атак (cnp, 20 сидов): те же колонки относительно чистого прогона",
               ["on_time_ratio", "messages_total", "lead_time_mean", "coordination_latency_mean",
                "idle_share"])
    text = "\n".join(lines) + "\n"
    print(text)
    out = Path(args.out) if args.out else BRAIN_DIR.parent / "reports" / "lr4" / "data" / "tables.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"таблицы → {out}", file=sys.stderr)
    if args.data_dir:
        paths = write_plot_csvs([*ATTACK_GRIDS, "lr4_all_clean", "lr4_cost"], Path(args.data_dir))
        for p in paths:
            print(f"csv для графиков → {p}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
