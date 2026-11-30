"""Маркдаун-таблицы для findings.md: среднее ± 95 % ДИ по сидам и парный t-критерий между механизмами.

Запуск: uv run python -m izumrudsk.experiments.findings --results reports/lr2/data/E0_baseline.csv \
    --metrics on_time_ratio,overpay_ratio --baseline central --compare cnp,vickrey
"""
from __future__ import annotations

import argparse

from .plots import AXIS_RU, METRIC_RU, paired_t, read_rows, summarize


def _fmt(v: float) -> str:
    return f"{v:.3g}"


def series_table(rows: list[dict], x: str | None, metric: str) -> list[str]:
    """Таблица «серия × точка оси: среднее ± ДИ»."""
    data = summarize(rows, x, metric)
    if not data:
        return []
    xs = sorted({p[0] for pts in data.values() for p in pts}, key=lambda v: (isinstance(v, str), v))
    head = ["серия"] + [str(v) for v in xs]
    out = [f"**{METRIC_RU.get(metric, metric)}** (`{metric}`)", "",
           "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for s, pts in data.items():
        by_x = {p[0]: p for p in pts}
        cells = [_fmt(by_x[v][1]) + "±" + _fmt(by_x[v][2]) if v in by_x else "—" for v in xs]
        out.append("| " + s + " | " + " | ".join(cells) + " |")
    return out


def compare_table(rows: list[dict], x: str | None, metric: str, mechs: list[str]) -> list[str]:
    """Парный t-критерий по сидам: каждый механизм против первого (baseline).

    Ячейка: Δ средних, t, «*» — различие значимо (|t| > t_{0.975}).
    """
    data = summarize(rows, x, metric)
    base = next((m for m in mechs if any(s.split(" ")[0] == m for s in data)), None)
    if base is None or len(mechs) < 2:
        return []
    base_series = next(s for s in data if s.split(" ")[0] == base)
    xs = sorted({p[0] for pts in data.values() for p in pts}, key=lambda v: (isinstance(v, str), v))
    head = ["пара"] + [str(v) for v in xs]
    out = [f"*Парный t-критерий по сидам, база — {base}*", "",
           "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for mech in mechs:
        if mech == base:
            continue
        ser = next((s for s in data if s.split(" ")[0] == mech), None)
        if ser is None:
            continue
        cells = []
        for v in xs:
            base_vals = _seed_values(rows, base, x, v, metric)
            other_vals = _seed_values(rows, mech, x, v, metric)
            common = sorted(set(base_vals) & set(other_vals))
            if len(common) < 2:
                cells.append("—")
                continue
            r = paired_t([other_vals[s] for s in common], [base_vals[s] for s in common])
            mark = "*" if r["significant"] else ""
            cells.append(f"{r['mean_diff']:+.3g} (t={r['t']:.2f}{mark})")
        out.append("| " + mech + " − " + base + " | " + " | ".join(cells) + " |")
    out.append("")
    out.append("«*» — |t| > t₀.₉₇₅, различие значимо; Δ — разность средних (механизм − база) по общим сидам.")
    return out


def _seed_values(rows: list[dict], mech: str, x: str | None, xv, metric: str) -> dict:
    """{(сид, прочие оси): значение} механизма mech в точке xv — пары для критерия."""
    axes = rows[0]["axes"].split("|") if rows and rows[0].get("axes") else []
    others = [a for a in axes if a != x]
    out = {}
    for r in rows:
        if r["mechanism"] != mech or r.get(metric, "") == "":
            continue
        if (_num(r[x]) if x else 0) != xv:
            continue
        out[(r["seed"], tuple(r[a] for a in others))] = float(r[metric])
    return out


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Маркдаун-таблицы для findings.md")
    ap.add_argument("--results", required=True)
    ap.add_argument("--metrics", required=True)
    ap.add_argument("--x", default=None, help="ось X (по умолчанию первая ось сетки)")
    ap.add_argument("--baseline", default=None, help="механизм-база для парного критерия")
    ap.add_argument("--compare", default=None, help="механизмы через запятую (включая базу)")
    args = ap.parse_args(argv)
    rows = read_rows(args.results)
    x = args.x or (rows[0]["axes"].split("|")[0] if rows and rows[0].get("axes") else None)
    mechs = [m.strip() for m in args.compare.split(",")] if args.compare else []
    lines = [f"### {args.results}", ""]
    for metric in [m.strip() for m in args.metrics.split(",")]:
        lines += series_table(rows, x, metric)
        lines.append("")
        if len(mechs) >= 2:
            lines += compare_table(rows, x, metric, mechs)
            lines.append("")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
