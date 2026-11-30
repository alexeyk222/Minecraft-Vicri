"""Графики по results.csv: среднее и 95 % доверительный интервал (t-распределение) по сидам.

Подписи на русском, PNG 150 dpi; для числовой оси — линии, для механизмов/категорий — столбики.
Имя файла: <опыт>_<метрика>.png (опыт — имя results-файла). Кириллица — DejaVu Sans (проверяется тестом).
matplotlib — необязательная зависимость: uv run --group plots python -m izumrudsk.experiments.plots ...
"""
from __future__ import annotations

import argparse
import csv
import math
from pathlib import Path

# t_{0.975} для df = 1..30; дальше 1.96
T975 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145,
        2.131, 2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048,
        2.045, 2.042]

DEFAULT_METRICS = ["on_time_ratio", "completed_ratio", "lead_time_mean", "messages_per_order",
                   "coordination_latency_mean", "social_cost", "overpay_ratio", "welfare_util",
                   "idle_share", "comm_efficiency", "treasury_payouts", "treasury_kept"]

METRIC_RU = {
    "on_time_ratio": "Доля заказов в срок",
    "completed_ratio": "Доля выполненных заказов",
    "lead_time_mean": "Среднее время выполнения, тиков",
    "lead_time_p95": "Время выполнения p95, тиков",
    "coordination_latency_mean": "Задержка координации (среднее), тиков",
    "coordination_latency_p95": "Задержка координации p95, тиков",
    "social_cost": "Истинная себестоимость, изумрудов",
    "treasury_spend": "Нетто-расход казны, изумрудов",
    "treasury_payouts": "Выплаты казны артелям, изумрудов",
    "treasury_kept": "Удержано неустоек, изумрудов",
    "overpay_ratio": "Переплата (выплаты / себестоимость)",
    "welfare_util": "Суммарная прибыль артелей, изумрудов",
    "welfare_min": "Прибыль беднейшей артели, изумрудов",
    "gini_income": "Джини доходов",
    "jain_income": "Джейна доходов",
    "messages_total": "Сообщений за прогон",
    "messages_per_order": "Сообщений на заказ",
    "bytes_total": "Объём сообщений, байт",
    "comm_efficiency": "Заказов на сообщение",
    "idle_share": "Доля простоя дворов",
    "llm_tokens_per_order": "Токенов LLM на заказ",
    "llm_calls": "Вызовов LLM за прогон",
    "llm_fallback_share": "Доля fallback у LLM-ставок",
    "orders": "Заказов за прогон",
    "delivered": "Сдано заказов",
    "contracts_failed": "Срывов грамот",
    "focus_profit": "Прибыль фокусной артели, изумрудов",
    "focus_income": "Выручка фокусной артели, изумрудов",
    "focus_wins": "Побед фокусной артели",
    "focus_win_share": "Доля побед фокусной артели",
    "profit_truthful": "Средняя прибыль честной артели, изумрудов",
    "profit_markup": "Средняя прибыль артели с наценкой, изумрудов",
    "profit_llm": "Средняя прибыль LLM-артели, изумрудов",
    "profit_adaptive": "Средняя прибыль адаптивной артели, изумрудов",
    "split_income": "Выручка артелей, изумрудов",
    "split_raw": "Закупки сырья, изумрудов",
    "split_wage": "Оплата труда, изумрудов",
    "split_haul": "Оплата пути, изумрудов",
    "split_forfeit": "Взысканные неустойки, изумрудов",
}

AXIS_RU = {
    "generator.n": "Артелей, n",
    "generator.load": "Нагрузка",
    "orders.lambda_mult": "Множитель потока λ",
    "bus.p_loss": "Вероятность потери гонца",
    "bus.delay_mult": "Задержка гонца, ×",
    "magistrate.silent": "Окно молчания магистрата",
    "strategies.focus_k": "Ставка фокусной артели",
    "strategies.llm_share": "Доля LLM-артелей",
    "defenses": "Защиты",
}

MECH_RU = {"central": "приказная", "cnp": "подрядная (CNP)", "vickrey": "торги (Викри)",
           "board": "доска", "random": "случайная", "oracle": "оракул"}


def mean_ci(xs: list[float]) -> tuple[float, float]:
    """Среднее и полуширина 95 % ДИ."""
    n = len(xs)
    if n == 0:
        return math.nan, math.nan
    m = sum(xs) / n
    if n == 1:
        return m, 0.0
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    t = T975[n - 2] if n - 1 <= len(T975) else 1.96
    return m, t * sd / math.sqrt(n)


def paired_t(xs: list[float], ys: list[float]) -> dict:
    """Парный t-критерий по сидам (формула своя): значимо ли различие двух серий."""
    d = [x - y for x, y in zip(xs, ys)]
    n = len(d)
    if n < 2:
        return {"n": n, "mean_diff": math.nan, "t": math.nan, "crit": math.nan, "significant": False}
    m = sum(d) / n
    sd = math.sqrt(sum((di - m) ** 2 for di in d) / (n - 1))
    t = m / (sd / math.sqrt(n)) if sd > 1e-12 else (math.inf if m > 0 else (-math.inf if m < 0 else 0.0))
    crit = T975[n - 2] if n - 1 <= len(T975) else 1.96
    return {"n": n, "mean_diff": m, "t": t, "crit": crit, "significant": abs(t) > crit}


def read_rows(path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def _label(series: str) -> str:
    """Легенда: механизм по-русски + прочие оси."""
    parts = series.split(" ")
    head = MECH_RU.get(parts[0], parts[0])
    rest = []
    for a in parts[1:]:
        key, _, val = a.rpartition("=")
        rest.append(f"{AXIS_RU.get(key, key)}={val}")
    return " ".join([head, *rest])


def summarize(rows: list[dict], x: str | None, metric: str) -> dict:
    """{серия: [(x, среднее, полуширина ДИ)]}; серия — механизм и значения прочих осей."""
    axes = rows[0]["axes"].split("|") if rows and rows[0].get("axes") else []
    others = [a for a in axes if a != x]
    groups: dict[tuple, dict] = {}
    for r in rows:
        if r.get(metric, "") == "":
            continue
        series = (r["mechanism"],) + tuple(f"{a.split('.')[-1]}={r[a]}" for a in others)
        xv = _num(r[x]) if x else 0
        groups.setdefault(series, {}).setdefault(xv, []).append(float(r[metric]))
    out = {}
    for s, by_x in groups.items():
        pts = []
        for xv in sorted(by_x, key=lambda v: (isinstance(v, str), str(v))):
            m, h = mean_ci(by_x[xv])
            pts.append((xv, m, h))
        out[" ".join(s)] = pts
    return dict(sorted(out.items()))


def table(rows: list[dict], metrics: list[str], x: str | None = None) -> str:
    """Текстовая таблица «серия × x: среднее ± ДИ»."""
    lines = []
    for metric in metrics:
        lines.append(f"## {METRIC_RU.get(metric, metric)} ({metric})")
        for s, pts in summarize(rows, x, metric).items():
            cells = ", ".join(f"{xv}: {m:.4g}±{h:.2g}" if x else f"{m:.4g}±{h:.2g}" for xv, m, h in pts)
            lines.append(f"{_label(s):38s} {cells}")
    return "\n".join(lines)


def _mpl():
    """matplotlib с Agg-бэкендом; отсутствие пакета — внятная ошибка."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        plt.rcParams["font.size"] = 9
        return plt
    except ImportError as exc:
        raise SystemExit("нужен matplotlib: uv run --group plots ...") from exc


def _draw_series(ax, s: str, pts, x: str | None, label: bool, j: int = 0, n_series: int = 1):
    """Одна серия: столбики для категориальной оси (со смещением по серии), линия с ДИ — для числовой."""
    xs = [p[0] for p in pts]
    categorical = x is None or any(isinstance(v, str) for v in xs)
    lab = _label(s) if label else None
    if categorical:
        width = 0.8 / max(1, n_series)
        offset = (j - (n_series - 1) / 2) * width
        pos = [i + offset for i in range(len(pts))]
        ax.bar(pos, [p[1] for p in pts], yerr=[p[2] for p in pts], capsize=3, width=width, label=lab)
        ax.set_xticks(range(len(pts)), [str(v) for v in xs], fontsize=7)
    else:
        ax.errorbar(xs, [p[1] for p in pts], yerr=[p[2] for p in pts], marker="o", capsize=3, label=lab)
    ax.set_xlabel(AXIS_RU.get(x, x or ""), fontsize=8)
    ax.grid(alpha=0.3)


def plot(rows: list[dict], x: str | None, metrics: list[str], out_dir: Path, prefix: str = "") -> list[Path]:
    """Отдельный PNG на метрику: <prefix><метрика>.png, 150 dpi."""
    plt = _mpl()
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for metric in metrics:
        fig, ax = plt.subplots(figsize=(6, 4))
        data = summarize(rows, x, metric)
        for j, (s, pts) in enumerate(data.items()):
            _draw_series(ax, s, pts, x, label=True, j=j, n_series=len(data))
        ax.set_ylabel(METRIC_RU.get(metric, metric), fontsize=9)
        ax.legend(fontsize=7)
        fig.tight_layout()
        p = out_dir / f"{prefix}{metric}.png"
        fig.savefig(p, dpi=150)
        plt.close(fig)
        paths.append(p)
    return paths


def plot_summary(rows: list[dict], x: str | None, metrics: list[str], out_dir: Path, prefix: str = "") -> Path:
    """Сводный лист опыта: сетка подграфов по метрикам, один PNG."""
    plt = _mpl()
    cols = 3
    nrows = math.ceil(len(metrics) / cols)
    fig, axes = plt.subplots(nrows, cols, figsize=(cols * 4.2, nrows * 3.0), squeeze=False)
    for i, metric in enumerate(metrics):
        ax = axes[i // cols][i % cols]
        data = summarize(rows, x, metric)
        for j, (s, pts) in enumerate(data.items()):
            _draw_series(ax, s, pts, x, label=(i == 0), j=j, n_series=len(data))
        ax.set_ylabel(METRIC_RU.get(metric, metric), fontsize=8)
    for j in range(len(metrics), nrows * cols):
        fig.delaxes(axes[j // cols][j % cols])
    handles, labels = axes[0][0].get_legend_handles_labels()
    if handles:
        fig.legend(handles, labels, loc="lower center", ncol=min(6, len(labels)), fontsize=7)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    p = out_dir / f"{prefix}summary.png"
    fig.savefig(p, dpi=150)
    plt.close(fig)
    return p


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Графики и таблица по results.csv")
    ap.add_argument("--results", required=True)
    ap.add_argument("--x", default=None, help="ось X (по умолчанию первая ось сетки)")
    ap.add_argument("--metrics", default=",".join(DEFAULT_METRICS))
    ap.add_argument("--out", default=None)
    ap.add_argument("--prefix", default=None, help="префикс имени PNG (по умолчанию <опыт>_)")
    ap.add_argument("--table", action="store_true", help="только текстовая таблица, без matplotlib")
    args = ap.parse_args(argv)
    rows = read_rows(args.results)
    metrics = args.metrics.split(",")
    x = args.x
    if x is None and rows and rows[0].get("axes"):
        x = rows[0]["axes"].split("|")[0]
    if args.table:
        print(table(rows, metrics, x))
        return 0
    out = Path(args.out) if args.out else Path(args.results).parent / "plots"
    prefix = args.prefix if args.prefix is not None else f"{Path(args.results).stem}_"
    paths = plot(rows, x, metrics, out, prefix)
    paths.append(plot_summary(rows, x, metrics, out, prefix))
    for p in paths:
        print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
