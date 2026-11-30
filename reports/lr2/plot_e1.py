"""Рис. E1: масштабируемость — сообщения на заказ и доля в срок от числа артелей. Запуск из brain/:
uv run --group plots python ../reports/lr2/plot_e1.py"""
import csv, collections, math, statistics as st
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

here = Path(__file__).resolve().parent
rows = list(csv.DictReader(open(here / "data" / "E1_scale.csv")))
names = {"oracle": "оракул", "cnp": "подрядная сеть", "vickrey": "торги", "central": "приказная палата",
         "random": "случайное", "board": "доска"}
for metric, ylabel, logy in (("messages_per_order", "сообщений на заказ", True),
                             ("on_time_ratio", "доля заказов в срок", False)):
    g = collections.defaultdict(list)
    for r in rows:
        g[(r["mechanism"], int(float(r["generator.n"])))].append(float(r[metric]))
    ns = sorted({k[1] for k in g})
    fig, ax = plt.subplots(figsize=(7.2, 4.0))
    for m, label in names.items():
        if metric == "messages_per_order" and m == "oracle":
            continue  # оракул сообщений не шлёт
        ys = [st.mean(g[(m, n)]) for n in ns]
        es = [2.093 * st.stdev(g[(m, n)]) / math.sqrt(len(g[(m, n)])) for n in ns]
        ax.errorbar(ns, ys, yerr=es, marker="o", ms=4, capsize=3, lw=1.5, label=label)
    ax.set_xscale("log", base=2)
    if logy:
        ax.set_yscale("log", base=2)
    ax.set_xticks(ns)
    ax.set_xticklabels([str(n) for n in ns])
    ax.set_xlabel("число артелей n")
    ax.set_ylabel(ylabel)
    ax.grid(alpha=0.3, which="both")
    ax.legend(loc="center left", bbox_to_anchor=(1.02, 0.5), frameon=False)
    fig.tight_layout()
    fig.savefig(here / "fig" / f"E1_scale_{metric}_n.png", dpi=150, bbox_inches="tight")
