"""Видео ЛР2: один и тот же поток заказов, три способа раздать работу (приказная, подрядная сеть, доска).

Скрипт сам прогоняет симулятор (fair_scale, 12 артелей, нагрузка 0,9, сид 1), читает трассы и рисует по ним
анимацию: карта города и деревень, летящие сообщения, телеги артелей, счётчики. Всё, что видно, взято из трасс.

    cd brain && uv run --group plots python ../reports/lr2/make_video.py            # → reports/lr2/video/lr2.mp4
    cd brain && uv run --group plots python ../reports/lr2/make_video.py --preview 30  # один кадр на тике 30 (png)
"""

import argparse
import bisect
import json
import math
import subprocess
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.animation import FFMpegWriter  # noqa: E402
from matplotlib.collections import LineCollection  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402

HERE = Path(__file__).resolve().parent
BRAIN = HERE.parent.parent / "brain"

MECHS = [
    ("central", "Приказная", "центр сам назначает исполнителя"),
    ("cnp", "Подрядная сеть (Contract Net)", "запрос всем → ставки → выбор лучшей"),
    ("board", "Доска объявлений", "заказ висит на доске, берёт первый"),
]
# Средние по 20 сидам из серии E0 (нагрузка 0,9), reports/lr2/findings.md
E0 = {
    "central": {"on_time": "0,54", "mpo": "6,5", "welfare": "−116"},
    "cnp": {"on_time": "0,62", "mpo": "41,0", "welfare": "−240"},
    "board": {"on_time": "0,41", "mpo": "6,0", "welfare": "+1\u202f658"},
}

FPS = 30
TPS_DAY = 2.5  # тиков в секунду, пока идут заказы
TPS_TAIL = 6.0  # после окончания потока заказов — быстрее
INTRO_S, OUTRO_S = 9.0, 11.0

BG = "#f7f5f0"
INK = "#1f2933"
MUTED = "#7b8794"
ROAD = "#d9d4c7"
GROUPS = {  # группа перформативов → (подпись, цвет)
    "call": ("запрос / ставка / выбор", "#2b6cb0"),
    "refuse": ("отказ", "#b8c2cc"),
    "order": ("поручение / согласие", "#dd6b20"),
    "report": ("отчёт о сдаче", "#2f855a"),
    "board": ("доска: объявление / взятие", "#805ad5"),
}
PERF_GROUP = {
    "CFP": "call", "PROPOSE": "call", "ACCEPT": "call", "REJECT": "call",
    "REFUSE": "refuse",
    "REQUEST": "order", "AGREE": "order",
    "INFORM": "report", "FAILURE": "report",
}
RAW_COLOR = {"grain": "#d69e2e", "logs": "#8c5a2b", "ore": "#52606d"}
RAW_NAME = {"grain": "зерно", "logs": "лес", "ore": "руда"}
LOAD_COLORS = ["#ffffff", "#c6f6d5", "#68d391", "#2f855a"]  # 0, 1, 2, 3+ заказов в работе
BOARD_POS = (8.0, -8.0)


# ---------------------------------------------------------------- данные


def run_sim(mech: str, out: Path) -> None:
    cmd = [sys.executable, "-m", "izumrudsk.sim", "--scenario", "scenarios/fair_scale.json", "--mechanism", mech,
           "--seed", "1", "--set", "generator.load=0.9", "--trace", str(out)]
    subprocess.run(cmd, cwd=BRAIN, check=True, stdout=subprocess.DEVNULL)


class Run:
    """Всё, что нужно для кадра, извлечённое из одной трассы."""

    def __init__(self, path: Path):
        events = [json.loads(line) for line in path.open(encoding="utf-8")]
        start = next(e for e in events if e["kind"] == "run_start")
        cfg = start["config"]
        self.t_end = start["t_end"]
        self.horizon = start["horizon"]
        self.roads = [(r["a"], r["b"]) for r in cfg["roads"]]
        self.places = {p["id"]: p for p in cfg["places"]}
        self.city = next(p["id"] for p in cfg["places"] if p["kind"] == "city")
        self.artels = [a["id"] for a in cfg["artels"]]
        self.home = {a["id"]: a["home"] for a in cfg["artels"]}
        self._slots()

        sent, delay = {}, {}
        self.moves = {a: [] for a in self.artels}
        self.load_ev = {a: [] for a in self.artels}  # (t, +1/−1)
        self.money_ev = []  # (t, delta) по всем артелям
        self.published, self.signed, self.expired = [], [], []
        self.done = []  # (t, late)
        active = {}
        for e in events:
            k = e["kind"]
            if k == "msg_sent":
                sent[e["id"]] = e
            elif k == "msg_delivered":
                delay[e["id"]] = e["delay"]
            elif k == "move" and e["agent"] in self.moves:
                self.moves[e["agent"]].append((e["t_depart"], e["t_arrive"], e["from"], e["to"]))
            elif k == "contract_state":
                c, a = e["contract"], e["contractor"]
                if a not in self.load_ev:
                    continue
                if e["state"] == "active" and c not in active:
                    active[c] = a
                    self.load_ev[a].append((e["t"], 1))
                elif e["state"] in ("delivered", "failed", "breached", "cancelled") and c in active:
                    self.load_ev[active.pop(c)].append((e["t"], -1))
            elif k == "payment":
                if e["dst"] in self.home:
                    self.money_ev.append((e["t"], e["amount"]))
                if e["src"] in self.home:
                    self.money_ev.append((e["t"], -e["amount"]))
            elif k == "order_published":
                self.published.append(e["t"])
            elif k == "contract_signed":
                self.signed.append(e["t"])
            elif k == "action" and e.get("what") == "order_expired":
                self.expired.append(e["t"])
            elif k == "delivery":
                self.done.append((e["t_done"], e["late"] > 0))

        self.msgs = []  # (t0, t1, sender, receiver, group)
        for mid, m in sent.items():
            if mid not in delay:
                continue  # потеряно
            group = "board" if m["channel"] == "board" or "board" in (m["sender"], m["receiver"]) else \
                PERF_GROUP.get(m["perf"], "call")
            t0 = m["t"]
            t1 = t0 + max(delay[mid], 0.8)
            self.msgs.append((t0, t1, m["sender"], m["receiver"], group))
        self.msgs.sort()
        self.msg_t = [m[0] for m in self.msgs]
        self.money_ev.sort()
        self.money_t = [x[0] for x in self.money_ev]
        self.money_cum = []
        s = 0
        for _, d in self.money_ev:
            s += d
            self.money_cum.append(s)
        for lst in (self.published, self.signed, self.expired):
            lst.sort()
        self.done.sort()
        self.done_t = [d[0] for d in self.done]
        self.late_cum = []
        s = 0
        for _, late in self.done:
            s += late
            self.late_cum.append(s)
        for a in self.artels:
            self.moves[a].sort()
            self.load_ev[a].sort()
        self.uses_board = any(m[4] == "board" for m in self.msgs)

    def _slots(self) -> None:
        """Место кружка артели у своей деревни и у города (чтобы не налезали друг на друга)."""
        self.slot = {}
        by_home = {}
        for a in self.artels:
            by_home.setdefault(self.home[a], []).append(a)
        for v, group in by_home.items():
            vx, vy = self.places[v]["pos"]
            base = math.atan2(vy, vx)  # раскладываем «наружу» от города
            for i, a in enumerate(group):
                ang = base + (i - (len(group) - 1) / 2) * 0.75
                self.slot[(a, v)] = (vx + 5.2 * math.cos(ang), vy + 5.2 * math.sin(ang))
        n = len(self.artels)
        cx, cy = self.places[self.city]["pos"]
        for i, a in enumerate(self.artels):
            ang = 2 * math.pi * i / n + math.pi / n
            self.slot[(a, self.city)] = (cx + 4.2 * math.cos(ang), cy + 4.2 * math.sin(ang))

    def at_place(self, a: str, place: str) -> tuple[float, float]:
        if (a, place) in self.slot:
            return self.slot[(a, place)]
        return tuple(self.places[place]["pos"])

    def artel_pos(self, a: str, t: float) -> tuple[tuple[float, float], bool]:
        where = self.home[a]
        for t0, t1, src, dst in self.moves[a]:
            if t < t0:
                break
            if t < t1:
                f = (t - t0) / max(t1 - t0, 1e-9)
                f = f * f * (3 - 2 * f)
                (x0, y0), (x1, y1) = self.at_place(a, src), self.at_place(a, dst)
                return (x0 + (x1 - x0) * f, y0 + (y1 - y0) * f), True
            where = dst
        return self.at_place(a, where), False

    def agent_pos(self, who: str, t: float) -> tuple[float, float]:
        if who == "magistrate":
            return tuple(self.places[self.city]["pos"])
        if who == "board":
            return BOARD_POS
        if who in self.home:
            return self.artel_pos(who, t)[0]
        return tuple(self.places.get(who, self.places[self.city])["pos"])

    def load(self, a: str, t: float) -> int:
        return sum(d for tt, d in self.load_ev[a] if tt <= t)

    def counters(self, t: float) -> dict:
        n_msg = bisect.bisect_right(self.msg_t, t)
        i = bisect.bisect_right(self.done_t, t)
        late = self.late_cum[i - 1] if i else 0
        j = bisect.bisect_right(self.money_t, t)
        pub = bisect.bisect_right(self.published, t)
        waiting = pub - bisect.bisect_right(self.signed, t) - bisect.bisect_right(self.expired, t)
        return {
            "msgs": n_msg, "done": i, "on_time": i - late, "late": late, "pub": pub,
            "waiting": max(waiting, 0), "money": self.money_cum[j - 1] if j else 0,
        }


# ---------------------------------------------------------------- рисование


def fmt_int(x: int) -> str:
    s = f"{abs(x):,}".replace(",", " ")
    return ("−" if x < 0 else "+" if x > 0 else "") + s


class Panel:
    def __init__(self, fig, rect_map, rect_info, run: Run, mech: str, title: str, sub: str, msg_max: int):
        self.run, self.mech, self.msg_max = run, mech, msg_max
        ax = fig.add_axes(rect_map)
        ax.set_xlim(-37, 37)
        ax.set_ylim(-31, 31)
        ax.set_aspect("equal")
        ax.axis("off")
        self.ax = ax
        fig.text(rect_map[0] + rect_map[2] / 2, rect_map[1] + rect_map[3] + 0.045, title, ha="center",
                 va="bottom", fontsize=19, weight="bold", color=INK)
        fig.text(rect_map[0] + rect_map[2] / 2, rect_map[1] + rect_map[3] + 0.018, sub, ha="center", va="bottom",
                 fontsize=13, color=MUTED)

        ax.add_patch(FancyBboxPatch((-36, -30), 72, 60, boxstyle="round,pad=0,rounding_size=3", fc="#fffdf8",
                                    ec="#e4dfd3", lw=1.2, zorder=0))
        P = run.places
        for (a, b) in run.roads:
            (x0, y0), (x1, y1) = P[a]["pos"], P[b]["pos"]
            ax.plot([x0, x1], [y0, y1], color=ROAD, lw=3.2, solid_capstyle="round", zorder=1)
        for p in P.values():
            x, y = p["pos"]
            if p["kind"] == "city":
                ax.scatter([x], [y], s=900, marker="s", c="#fefcbf", edgecolors=INK, linewidths=1.6, zorder=3)
                ax.text(x, y, "М", ha="center", va="center", fontsize=14, weight="bold", color=INK, zorder=4)
                ax.text(x, y + 2.9, "город", ha="center", va="bottom", fontsize=11, color=INK, zorder=4)
            else:
                c = RAW_COLOR.get(p["raw"], MUTED)
                ax.scatter([x], [y], s=520, marker="h", c=c, alpha=0.85, edgecolors="white", linewidths=1.5,
                           zorder=3)
                r = math.hypot(x, y) or 1.0
                ax.text(x - 5.0 * x / r, y - 5.0 * y / r, RAW_NAME.get(p["raw"], ""), ha="center", va="center",
                        fontsize=11, color=c, weight="bold", zorder=4)
        if run.uses_board:
            bx, by = BOARD_POS
            ax.scatter([bx], [by], s=520, marker="D", c="#e9d8fd", edgecolors="#553c9a", linewidths=1.5, zorder=3)
            ax.text(bx, by - 2.4, "доска", ha="center", va="top", fontsize=10, color="#553c9a", zorder=4)

        self.trails = LineCollection([], linewidths=1.6, zorder=5, capstyle="round")
        ax.add_collection(self.trails)
        self.dots = ax.scatter([], [], s=42, zorder=6, linewidths=0)
        self.artel_sc = ax.scatter([], [], s=260, zorder=7, edgecolors=INK, linewidths=1.3)
        self.flash = ax.scatter([], [], s=[], zorder=2, facecolors="none", linewidths=2.5)
        self.labels = []
        for a in run.artels:
            self.labels.append(ax.text(0, 0, a[1:].lstrip("0"), ha="center", va="center", fontsize=8.5,
                                       color=INK, zorder=8))
        self.waiting = ax.text(0, -4.2, "", ha="center", va="top", fontsize=10.5, color="#9c4221", zorder=4)

        # блок счётчиков под картой
        x0, y0, w, h = rect_info
        self.ix = fig.add_axes(rect_info)
        self.ix.set_xlim(0, 1)
        self.ix.set_ylim(0, 1)
        self.ix.axis("off")
        self.ix.text(0.0, 1.0, "сообщений", fontsize=13, color=MUTED, va="top")
        self.msg_txt = self.ix.text(1.0, 1.0, "", fontsize=15, weight="bold", color=INK, va="top", ha="right")
        self.ix.text(0.0, 0.62, "сдано заказов: в срок / с опозданием", fontsize=13, color=MUTED, va="top")
        self.done_txt = self.ix.text(1.0, 0.62, "", fontsize=15, weight="bold", color=INK, va="top", ha="right")
        for y in (0.74, 0.36):
            self.ix.add_patch(plt.Rectangle((0, y), 1, 0.08, fc="#ebe6da", ec="none"))
        self.msg_bar = self.ix.add_patch(plt.Rectangle((0, 0.74), 0, 0.08, fc="#2b6cb0", ec="none"))
        self.ok_bar = self.ix.add_patch(plt.Rectangle((0, 0.36), 0, 0.08, fc="#38a169", ec="none"))
        self.late_bar = self.ix.add_patch(plt.Rectangle((0, 0.36), 0, 0.08, fc="#e53e3e", ec="none"))
        self.ix.text(0.0, 0.22, "прибыль всех артелей", fontsize=13, color=MUTED, va="top")
        self.money_txt = self.ix.text(1.0, 0.22, "", fontsize=15, weight="bold", color=INK, va="top", ha="right")

    def update(self, t: float) -> None:
        run = self.run
        # сообщения: точка летит от отправителя к получателю, за ней короткий хвост
        lo = bisect.bisect_left(run.msg_t, t - 6)
        hi = bisect.bisect_right(run.msg_t, t)
        pts, cols, segs = [], [], []
        for t0, t1, s, r, g in run.msgs[lo:hi]:
            if t >= t1:
                continue
            f = (t - t0) / (t1 - t0)
            (x0, y0), (x1, y1) = run.agent_pos(s, t), run.agent_pos(r, t)
            x, y = x0 + (x1 - x0) * f, y0 + (y1 - y0) * f
            fb = max(f - 0.22, 0)
            segs.append([(x0 + (x1 - x0) * fb, y0 + (y1 - y0) * fb), (x, y)])
            c = GROUPS[g][1]
            pts.append((x, y))
            cols.append(c)
        self.dots.set_offsets(pts if pts else [[math.nan, math.nan]])
        self.dots.set_color(cols if cols else ["none"])
        self.trails.set_segments(segs)
        self.trails.set_color([c + "88" for c in cols])

        pos, fills = [], []
        for a, lab in zip(run.artels, self.labels):
            (x, y), moving = run.artel_pos(a, t)
            pos.append((x, y))
            fills.append(LOAD_COLORS[min(run.load(a, t), 3)])
            lab.set_position((x, y))
        self.artel_sc.set_offsets(pos)
        self.artel_sc.set_facecolor(fills)

        # вспышка у города при сдаче заказа: зелёная — в срок, красная — с опозданием
        cx, cy = run.places[run.city]["pos"]
        i0 = bisect.bisect_left(run.done_t, t - 1.2)
        i1 = bisect.bisect_right(run.done_t, t)
        fl = run.done[i0:i1]
        if fl:
            self.flash.set_offsets([(cx, cy)] * len(fl))
            self.flash.set_sizes([900 + 2600 * (t - td) for td, _ in fl])
            self.flash.set_edgecolors([("#e53e3e" if late else "#38a169") + "cc" for _, late in fl])
        else:
            self.flash.set_offsets([[math.nan, math.nan]])
            self.flash.set_sizes([1])

        c = run.counters(t)
        self.waiting.set_text(f"ждут исполнителя: {c['waiting']}" if c["waiting"] else "")
        self.msg_txt.set_text(f"{c['msgs']:,}".replace(",", " "))
        self.msg_bar.set_width(c["msgs"] / self.msg_max)
        self.done_txt.set_text(f"{c['on_time']} / {c['late']}  из {c['pub']}")
        pub = max(len(run.published), 1)
        self.ok_bar.set_width(c["on_time"] / pub)
        self.late_bar.set_x(c["on_time"] / pub)
        self.late_bar.set_width(c["late"] / pub)
        self.money_txt.set_text(f"{fmt_int(c['money'])} изумр.")
        self.money_txt.set_color("#276749" if c["money"] > 0 else "#c53030" if c["money"] < 0 else INK)


def build_scene(runs: dict):
    fig = plt.figure(figsize=(19.2, 10.8), dpi=100, facecolor=BG)
    msg_max = max(len(r.msgs) for r in runs.values())
    panels = []
    w, gap, x0 = 0.305, 0.022, 0.0255
    for i, (mech, title, sub) in enumerate(MECHS):
        x = x0 + i * (w + gap)
        panels.append(Panel(fig, (x, 0.29, w, 0.55), (x + 0.01, 0.085, w - 0.02, 0.17), runs[mech], mech, title,
                            sub, msg_max))
    fig.text(0.0255, 0.955, "Изумрудск · один и тот же поток заказов, три способа раздать работу", fontsize=24,
             weight="bold", color=INK, va="center")
    clock = fig.text(0.975, 0.955, "", fontsize=22, color=INK, va="center", ha="right", family="DejaVu Sans Mono")
    phase = fig.text(0.975, 0.918, "", fontsize=13, color=MUTED, va="center", ha="right")

    # легенда внизу
    lx = 0.0255
    items = [(GROUPS[g][1], GROUPS[g][0], "o") for g in ("call", "refuse", "order", "report", "board")]
    handles = [plt.Line2D([], [], marker=m, ls="", color=c, markersize=9) for c, _, m in items]
    labels = [lab for _, lab, _ in items]
    for k, txt in ((1, "артель: 1 заказ в работе"), (3, "3 заказа")):
        handles.append(plt.Line2D([], [], marker="o", ls="", markerfacecolor=LOAD_COLORS[k], markeredgecolor=INK,
                                  markersize=13))
        labels.append(txt)
    handles.append(plt.Line2D([], [], marker="o", ls="", markerfacecolor="none", markeredgecolor="#38a169",
                              markersize=13, markeredgewidth=2))
    labels.append("заказ сдан в срок")
    fig.legend(handles, labels, loc="lower left", bbox_to_anchor=(lx, 0.005), ncol=8, frameon=False, fontsize=12,
               handletextpad=0.3, columnspacing=1.4, labelcolor=INK)
    return fig, panels, clock, phase


def clock_text(t: float) -> str:
    day = int(t // 24) + 1
    h = t % 24
    return f"день {day} · {int(h):02d}:{int((h % 1) * 60):02d}"


def card(fig, title: str, draw):
    """Карточка поверх сцены (вступление и итоги); draw(ax) рисует содержимое в координатах 0..1."""
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_zorder(100)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    ax.add_patch(plt.Rectangle((0, 0), 1, 1, fc=BG, ec="none"))
    ax.text(0.08, 0.87, title, fontsize=36, weight="bold", color=INK, va="top")
    draw(ax)
    return ax


def draw_intro(ax):
    paras = [
        "12 артелей-подрядчиков живут в четырёх деревнях (зерно, лес, руда).\nВ городе — казна (магистрат, «М»).",
        "Казна получает заказы: хлеб, доски, инструменты — с количеством и сроком. Каждый заказ\n"
        "нужно отдать одной артели: та купит сырьё, сделает изделие и отвезёт в город.\n"
        "Себестоимость у каждой артели своя, и знает её только сама артель.",
        "Три панели — один и тот же поток из 85 заказов за трое суток (сид 1), но разные правила,\n"
        "по которым казна и артели договариваются. Точки — сообщения между агентами,\n"
        "кружки — артели и их телеги.",
    ]
    y = 0.73
    for txt in paras:
        ax.text(0.08, y, txt, fontsize=20, color=INK, va="top", linespacing=1.5)
        y -= 0.05 * (txt.count("\n") + 1) + 0.05
    ax.text(0.08, y - 0.02, "Смотрите на три вещи: сколько сообщений уходит, сколько заказов сдано в срок\n"
            "и кто остаётся в плюсе — казна или артели.", fontsize=19, color=MUTED, va="top", linespacing=1.5)


def draw_outro(runs):
    def draw(ax):
        cols = [0.08, 0.50, 0.63, 0.80]
        heads = ["", "в срок", "сообщений\nна заказ", "прибыль артелей,\nизумрудов"]
        for x, h in zip(cols[1:], heads[1:]):
            ax.text(x, 0.765, h, fontsize=16, color=MUTED, va="bottom", ha="center", linespacing=1.3)
        y = 0.75
        for caption, kind in (("этот прогон (сид 1)", "run"), ("среднее по 20 сидам, серия E0", "e0")):
            ax.text(cols[0], y, caption, fontsize=15, color=MUTED, va="top", style="italic")
            y -= 0.045
            for mech, title, _ in MECHS:
                if kind == "run":
                    c = runs[mech].counters(runs[mech].t_end)
                    pub = max(c["pub"], 1)
                    vals = [f"{c['on_time'] / pub:.2f}".replace(".", ","),
                            f"{c['msgs'] / pub:.1f}".replace(".", ","), fmt_int(c["money"])]
                else:
                    e = E0[mech]
                    vals = [e["on_time"], e["mpo"], e["welfare"]]
                ax.text(cols[0], y, title, fontsize=20, color=INK, va="top")
                for x, v in zip(cols[1:], vals):
                    ax.text(x, y, v, fontsize=20, color=INK, va="top", ha="center", weight="bold")
                y -= 0.05
            y -= 0.03
        ax.text(0.08, y - 0.01,
                "Центр дёшев по сообщениям, но решает только по своим сведениям о загрузке артелей. Подрядная сеть в среднем\n"
                "назначает лучше, зато шлёт в 6–7 раз больше сообщений: запрос уходит всем, и большинство отвечает отказом.\n"
                "Доска самая экономная,"
                " но заказ достаётся тому, кто первым пришёл, а не тому, кто лучше подходит; артелям она\n"
                "выгодна — на доске казна платит свой потолок цены. Один прогон шумный: выводы — по средним за 20 сидов.",
                fontsize=17, color=INK, va="top", linespacing=1.5)
    return draw


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE / "video" / "lr2.mp4"))
    ap.add_argument("--preview", type=float, default=None, help="сохранить один кадр на этом тике и выйти")
    args = ap.parse_args()

    work = HERE / "video" / "traces"
    work.mkdir(parents=True, exist_ok=True)
    runs = {}
    for mech, _, _ in MECHS:
        p = work / f"{mech}.jsonl"
        if not p.exists():
            run_sim(mech, p)
        runs[mech] = Run(p)

    plt.rcParams["font.family"] = "DejaVu Sans"
    fig, panels, clock, phase = build_scene(runs)
    horizon = max(r.horizon for r in runs.values())
    t_last = max(max(r.done_t[-1] if r.done_t else 0 for r in runs.values()), horizon) + 3

    def frame_at(t):
        for p in panels:
            p.update(t)
        clock.set_text(clock_text(t))
        phase.set_text("заказы поступают" if t < horizon else "новых заказов нет, достраивают взятые")

    if args.preview is not None and args.preview < 0:  # −1 — вступление, −2 — итоги
        frame_at(0)
        if args.preview == -1:
            card(fig, "ЛР2. Как раздать заказы артелям", draw_intro)
        else:
            card(fig, "Что видно", draw_outro(runs))
        out = Path(args.out).with_suffix(f".card{int(-args.preview)}.png")
        fig.savefig(out, dpi=60, facecolor=BG)
        print(out)
        return
    if args.preview is not None:
        frame_at(args.preview)
        out = Path(args.out).with_suffix(f".t{int(args.preview)}.png")
        fig.savefig(out, dpi=60, facecolor=BG)
        print(out)
        return

    times = []
    t = 0.0
    while t <= t_last:
        times.append(t)
        t += (TPS_DAY if t < horizon else TPS_TAIL) / FPS

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    writer = FFMpegWriter(fps=FPS, codec="libx264", bitrate=6000,
                          extra_args=["-pix_fmt", "yuv420p", "-preset", "slow", "-crf", "20"])
    with writer.saving(fig, args.out, dpi=100):
        frame_at(0)
        intro = card(fig, "ЛР2. Как раздать заказы артелям", draw_intro)
        for _ in range(int(INTRO_S * FPS)):
            writer.grab_frame(facecolor=BG)
        intro.remove()
        for k, t in enumerate(times):
            frame_at(t)
            writer.grab_frame(facecolor=BG)
            if k % 300 == 0:
                print(f"кадр {k}/{len(times)}, тик {t:.1f}", flush=True)
        for _ in range(int(1.5 * FPS)):
            writer.grab_frame(facecolor=BG)
        card(fig, "Что видно", draw_outro(runs))
        for _ in range(int(OUTRO_S * FPS)):
            writer.grab_frame(facecolor=BG)
    print(args.out)


if __name__ == "__main__":
    main()
