"""Рис. E3: доля в срок при потерях сообщений, две панели по задержке гонца. Запуск из brain/:
uv run --group plots python ../reports/lr2/plot_e3.py"""
import csv, collections, math, statistics as st
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

here = Path(__file__).resolve().parent
rows = list(csv.DictReader(open(here / "data" / "E3_channel.csv")))
pl = next(k for k in rows[0] if k.endswith("p_loss"))
dm = next(k for k in rows[0] if k.endswith("delay_mult"))
names = {"oracle": "оракул", "cnp": "подрядная сеть", "vickrey": "торги", "central": "приказная палата",
         "random": "случайное", "board": "доска"}
g = collections.defaultdict(list)
for r in rows:
    g[(r["mechanism"], float(r[dm]), float(r[pl]))].append(float(r["on_time_ratio"]))
delays = sorted({k[1] for k in g})
losses = sorted({k[2] for k in g})
fig, axes = plt.subplots(1, len(delays), figsize=(9.5, 3.8), sharey=True)
for ax, d in zip(axes, delays):
    for m, label in names.items():
        ys = [st.mean(g[(m, d, p)]) for p in losses]
        es = [2.093 * st.stdev(g[(m, d, p)]) / math.sqrt(len(g[(m, d, p)])) for p in losses]
        ax.errorbar(losses, ys, yerr=es, marker="o", ms=4, capsize=3, lw=1.5, label=label)
    ax.set_title(f"задержка гонца ×{d:g}")
    ax.set_xlabel("вероятность потери сообщения")
    ax.set_xticks(losses)
    ax.grid(alpha=0.3)
axes[0].set_ylabel("доля заказов в срок")
axes[-1].legend(loc="center left", bbox_to_anchor=(1.02, 0.5), frameon=False)
fig.tight_layout()
fig.savefig(here / "fig" / "E3_channel_panels.png", dpi=150, bbox_inches="tight")
