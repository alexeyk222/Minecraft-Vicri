"""Режиссёр сцены: события трассы JSONL → ванильные команды Minecraft через админку mob-talk (этап A).

Истина о мире — в симуляторе; Minecraft только показывает. Все сущности сцены несут тег izum,
поэтому `kill @e[tag=izum]` убирает сцену целиком, и перезапуск режиссёра идемпотентен.
Клиенту нужен только метод command(str) (см. admin_client.AdminClient).
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

from .layout import GOODS_RU, Layout

TAG = "izum"  # общий тег труппы: kill @e[tag=izum] чистит сцену
BAR = "izum:scene"  # босбар с тактом и метриками

# цвет реплик шины в чате — по перформативу
CHAT_COLORS = {
    "CFP": "gold", "PROPOSE": "aqua", "ACCEPT": "green", "REJECT": "red",
    "AGREE": "dark_green", "REFUSE": "dark_red", "REQUEST": "yellow",
    "INFORM": "white", "FAILURE": "dark_red", "CANCEL": "gray",
    "OFFER": "blue", "COUNTER": "light_purple", "COMPLAIN": "red",
    "VERDICT": "dark_purple", "RUMOR": "gray",
}
DEFAULT_COLOR = "white"

# кто попадает в чат при лимите: важное — раньше (меньше число — выше приоритет)
CHAT_PRIORITY = {
    "FAILURE": 0, "ACCEPT": 0, "AGREE": 0, "VERDICT": 0,
    "REJECT": 1, "COMPLAIN": 1,
    "REFUSE": 2, "CFP": 2, "PROPOSE": 2, "REQUEST": 2, "OFFER": 2, "COUNTER": 2,
    "INFORM": 3, "RUMOR": 3, "CANCEL": 3,
}

JOB_RU = {"idle": "свободен", "travel": "в пути", "produce": "мастерит", "repair": "чинит телегу"}


# --- сборка текстов в команды (SNBT + JSON text component) ---

def fmt(v: float) -> str:
    s = f"{round(float(v), 2):.2f}".rstrip("0").rstrip(".")
    return s if s else "0"


def nbt_text(s: str) -> str:
    """Строка-компонент текста внутри SNBT: '{text:...}' — одинарные кавычки NBT, внутри JSON-строка."""
    j = json.dumps(str(s), ensure_ascii=False)  # двойные кавычки, \n и \" экранированы по правилам JSON
    return "'" + j.replace("\\", "\\\\").replace("'", "\\'") + "'"


def merge_text_cmd(entity_tag: str, text: str) -> str:
    return f"data merge entity @e[tag={entity_tag},limit=1] {{text:{nbt_text(text)}}}"


def parse_nbt_text(cmd: str) -> str:
    """Обратная операция для тестов и отладки: text:'...' из команды → обычная строка."""
    key = "text:'"
    i = cmd.index(key) + len(key)
    j = cmd.rindex("'}")
    raw = cmd[i:j].replace("\\'", "'").replace("\\\\", "\\")
    return json.loads(raw)


def json_component(s: str) -> str:
    """Плоский JSON-компонент (для bossbar name, tellraw)."""
    return json.dumps({"text": str(s)}, ensure_ascii=False)


class Director:
    """Состояние сцены + перевод событий в команды. pace=True — вести сцену в темпе speed тиков/с."""

    def __init__(self, layout: Layout, client=None, *, speed: float = 4.0, pace: bool = False,
                 sleep=time.sleep, poll: float = 0.2, idle_timeout: float = 120.0, sink=None):
        self.layout = layout
        self.client = client  # None → только собирать команды (тесты, dry-просмотр)
        self.speed = float(speed)
        self.pace = bool(pace)
        self._sleep = sleep
        self.poll = float(poll)
        self.idle_timeout = float(idle_timeout)
        self.sink = sink
        self.chat_per_tick = int(layout.cfg["chat_per_tick"])
        self.board_max = int(layout.cfg["board_max_lines"])
        self.commands: list[str] = []  # всё, что отправлено (для проверки и отчёта)
        self.t_prev: int | None = None
        self._reset()

    # --- состояние сцены ---

    def _reset(self) -> None:
        # t_prev не сбрасываем: run_start в середине follow-проигрывания не должен ломать темп
        self.chat_dropped = 0
        self._chat_buf: list[tuple[int, int, str, str]] = []  # (приоритет, порядок, текст, цвет)
        self._chat_seq = 0
        self.orders: dict[str, dict] = {}
        self.order_state: dict[str, str] = {}
        self.jobs: dict[str, str] = {}
        self.wallets: dict[str, int] = {}
        self.t_end: int | None = None
        self.metrics: dict = {}
        self._failed_seen: set[str] = set()

    # --- проигрывание ---

    def run(self, trace_path: str | Path, follow: bool = False) -> None:
        if follow:
            for event in self._follow_events(Path(trace_path)):
                self._handle(event)
        else:
            with open(trace_path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        self._handle(json.loads(line))

    def _handle(self, event: dict) -> None:
        self._pace_to(event.get("t"))
        for cmd, delay in self.on_event(event):
            self.commands.append(cmd)
            if self.pace and delay > 0.0:
                self._sleep(delay)
            if self.client is not None:
                self.client.command(cmd)

    def _pace_to(self, t) -> None:
        """Реальное время между тактами симуляции: скорость speed тиков/с; смена тика сбрасывает буфер чата."""
        t = int(t or 0)
        if self.t_prev is not None and t > self.t_prev and self.pace:
            self._sleep((t - self.t_prev) / self.speed)
        if t != self.t_prev:
            for cmd, delay in self._flush_chat():
                self.commands.append(cmd)
                if self.client is not None:
                    self.client.command(cmd)
        self.t_prev = t

    def _follow_events(self, path: Path):
        """Читает дописываемую трассу; останавливается после run_end или когда запись заглохла."""
        pos = 0
        last_growth = time.monotonic()
        with open(path, encoding="utf-8") as fh:
            while True:
                line = fh.readline()
                if line and not line.endswith("\n"):  # строка ещё пишется
                    fh.seek(pos)
                    line = ""
                if not line:
                    if self.metrics:  # run_end уже обработан
                        return
                    if time.monotonic() - last_growth > self.idle_timeout:
                        self._warn("трасса не дополняется — останавливаюсь")
                        return
                    self._sleep(self.poll)
                    fh.seek(pos)
                    continue
                pos = fh.tell()
                line = line.strip()
                if not line:
                    continue
                last_growth = time.monotonic()
                event = json.loads(line)
                yield event
                if event.get("kind") == "run_end":
                    return

    def _warn(self, text: str) -> None:
        print(f"[stage] {text}", file=self.sink)

    # --- события → команды; каждая команда несёт паузу (с) для плавной интерполяции ---

    def on_event(self, e: dict) -> list[tuple[str, float]]:
        kind = e.get("kind")
        if kind == "run_start":
            return self._start_cmds(e)
        if kind == "order_published":
            o = e.get("order") or {}
            if o.get("id"):
                self.orders[o["id"]] = o
                self.order_state[o["id"]] = "open"
                return [(cmd, 0.0) for cmd in self._board_cmds()]
            return []
        if kind == "msg_sent":
            return self._chat_cmds(e)
        if kind == "msg_lost":
            self._chat_buf.append((3, self._chat_seq,
                                   f"[{e.get('t')}] гонец погиб: {e.get('sender')} → {e.get('receiver')}", "dark_gray"))
            self._chat_seq += 1
            return []
        if kind == "contract_signed":
            return self._contract_cmds(e)
        if kind == "delivery":
            return self._delivery_cmds(e)
        if kind == "contract_state" and e.get("state") == "failed":
            return self._fail_cmds(e)
        if kind == "action":
            return self._action_cmds(e)
        if kind == "move":
            return self._move_cmds(e)
        if kind == "produce":
            return self._produce_cmds(e)
        if kind == "snapshot":
            return self._snapshot_cmds(e)
        if kind == "attack":
            return self._attack_cmds(e)
        if kind == "defense":
            return self._defense_cmds(e)
        if kind == "violation":
            return self._violation_cmds(e)
        if kind == "run_end":
            return self._finish_cmds(e)
        return []

    # --- расстановка и очистка ---

    def _start_cmds(self, e: dict) -> list[tuple[str, float]]:
        self._reset()
        self.t_end = int(e.get("t_end") or 0)
        plain: list[str] = [
            # идемпотентный старт: снести прошлую сцену и босбар
            f"kill @e[tag={TAG}]",
            f"bossbar remove {BAR}",
            f"bossbar add {BAR}",
            f"bossbar set {BAR} players @a",
            f"bossbar set {BAR} color green",
            f"bossbar set {BAR} max 100",
            f"bossbar set {BAR} value 0",
            f"bossbar set {BAR} name {json_component('Изумрудск · такт 0/' + str(self.t_end))}",
        ]
        # подписи над местами: название и склад
        for pid in sorted(self.layout.places):
            x, y, z = self.layout.label_xyz(pid)
            plain.append(f"summon minecraft:text_display {fmt(x)} {fmt(y)} {fmt(z)} "
                         f"{{Tags:[\"{TAG}\",\"izum_p_{pid}\"],text:{nbt_text(self.layout.place_title(pid))},billboard:\"center\"}}")
        # доска заказов над городом
        bx, by, bz = self.layout.board_xyz()
        plain.append(f"summon minecraft:text_display {fmt(bx)} {fmt(by)} {fmt(bz)} "
                     f"{{Tags:[\"{TAG}\",\"izum_board\"],text:{nbt_text('Доска заказов')},billboard:\"center\"}}")
        plain.extend(self._board_cmds())
        # паром — табличка на переправе
        if self.layout.ferry is not None:
            fx, fy, fz = self.layout.ferry_xyz()
            plain.append(f"summon minecraft:text_display {fmt(fx)} {fmt(fy + 1.5)} {fmt(fz)} "
                         f"{{Tags:[\"{TAG}\",\"izum_ferry\"],text:{nbt_text('Паром')},billboard:\"center\"}}")
        # труппа: артель = житель/стойка + подпись-пассажир (едет вместе с телегой)
        for aid in sorted(self.layout.artels):
            x, y, z = self.layout.artel_anchor(aid)
            label_tag = f"izum_lbl_{aid}"
            body = (f"Tags:[\"{TAG}\",\"izum_artel_{aid}\"],NoAI:1b,PersistenceRequired:1b,"
                    f"Passengers:[{{id:\"minecraft:text_display\",Tags:[\"{TAG}\",\"{label_tag}\"],"
                    f"text:{nbt_text(aid)},billboard:\"center\"}}]")
            plain.append(f"summon minecraft:{self.layout.entity} {fmt(x)} {fmt(y)} {fmt(z)} {{{body}}}")
        return [(cmd, 0.0) for cmd in plain]

    def _finish_cmds(self, e: dict) -> list[tuple[str, float]]:
        self.metrics = e.get("metrics") or {}
        m = self.metrics
        out: list[tuple[str, float]] = list(self._flush_chat())
        out += [
            (f"bossbar set {BAR} value 100", 0.0),
            (f"bossbar set {BAR} name {json_component(self._metrics_title())}", 0.0),
            *self._chat_line(f"Прогон завершён: {self._metrics_short()}", "green"),
            # очистка: сцена целиком под тегом izum
            (f"kill @e[tag={TAG}]", 0.0),
            (f"bossbar remove {BAR}", 0.0),
        ]
        return out

    def _metrics_title(self) -> str:
        m = self.metrics
        return (f"Готово · в срок {self._pct(m.get('on_time_ratio'))} · сдано {self._pct(m.get('completed_ratio'))} "
                f"· казна {m.get('treasury_spend', '?')}э")

    def _metrics_short(self) -> str:
        m = self.metrics
        return (f"в срок {self._pct(m.get('on_time_ratio'))}, сдано {self._pct(m.get('completed_ratio'))}, "
                f"сообщений {m.get('messages_total', '?')}, казна {m.get('treasury_spend', '?')}э")

    @staticmethod
    def _pct(v) -> str:
        try:
            return f"{100.0 * float(v):.0f}%"
        except (TypeError, ValueError):
            return "?"

    # --- доска заказов ---

    def _board_cmds(self) -> list[str]:
        open_ids = sorted(oid for oid, st in self.order_state.items() if st == "open")
        lines = ["Доска заказов"]
        for oid in open_ids[: self.board_max]:
            o = self.orders[oid]
            product = GOODS_RU.get(o.get("product"), o.get("product", "?"))
            lines.append(f"{oid}: {product} ×{o.get('qty', '?')} → {o.get('dest', '?')}"
                         f" · до {o.get('deadline', '?')} · ≤{o.get('R', '?')}э")
        if len(open_ids) > self.board_max:
            lines.append(f"… ещё {len(open_ids) - self.board_max}")
        if len(lines) == 1:
            lines.append("(пусто)")
        return [merge_text_cmd("izum_board", "\n".join(lines))]

    # --- шина: реплики в чате с ограничением потока ---

    def _chat_cmds(self, e: dict) -> list[tuple[str, float]]:
        perf = str(e.get("perf", "?"))
        color = CHAT_COLORS.get(perf, DEFAULT_COLOR)
        head = f"[{e.get('t')}] {perf} {e.get('sender')} → {e.get('receiver')}"
        tail = self._content_short(e.get("content") or {})
        self._chat_buf.append((CHAT_PRIORITY.get(perf, 3), self._chat_seq, f"{head} · {tail}", color))
        self._chat_seq += 1
        return []

    def _chat_line(self, text: str, color: str) -> list[tuple[str, float]]:
        """Важная реплика — сразу в чат (грамоты, сдача, атаки, итог)."""
        payload = [{"text": text, "color": color}]
        return [(f"tellraw @a {json.dumps(payload, ensure_ascii=False)}", 0.0)]

    def _flush_chat(self) -> list[tuple[str, float]]:
        """Лимит потока: из накопленного за тик — только chat_per_tick самых важных реплик."""
        buf, self._chat_buf = self._chat_buf, []
        if not buf:
            return []
        buf.sort(key=lambda item: (item[0], item[1]))
        out = []
        for prio, _, text, color in buf[: self.chat_per_tick]:
            out.extend(self._chat_line(text, color))
        self.chat_dropped += len(buf) - min(len(buf), self.chat_per_tick)
        return out

    @staticmethod
    def _content_short(content: dict) -> str:
        for key in ("order", "contract", "good", "target", "rule"):
            if key in content:
                value = content[key]
                if isinstance(value, dict):  # вложенный заказ — только его id
                    value = value.get("id", "?")
                parts = [f"{key} {value}"]
                for extra in ("price", "qty", "eta"):
                    if extra in content:
                        parts.append(f"{extra} {content[extra]}")
                return ", ".join(str(p) for p in parts)
        raw = json.dumps(content, ensure_ascii=False)
        return raw if len(raw) <= 48 else raw[:45] + "…"

    # --- грамоты, работа, сдача ---

    def _contract_cmds(self, e: dict) -> list[tuple[str, float]]:
        c = e.get("contract") or {}
        cid, oid = str(c.get("id", "?")), str(c.get("order_id", "?"))
        who = str(c.get("contractor", "?"))
        if who in self.layout.artels:
            self.jobs[who] = f"грамота {cid} · заказ {oid}"
        cmds = self._chat_line(f"[{e.get('t')}] грамота {cid}: {who} берёт заказ {oid} за {c.get('price', '?')}э",
                               CHAT_COLORS["AGREE"])
        cmds.extend((cmd, 0.0) for cmd in self._artel_label_cmds(who))
        return cmds

    def _delivery_cmds(self, e: dict) -> list[tuple[str, float]]:
        oid = str(e.get("order", "?"))
        who = str(e.get("contractor", "?"))
        if who in self.layout.artels:
            self.jobs[who] = "свободен"
        order = self.orders.get(oid) or {}
        dest = order.get("dest")
        self.order_state[oid] = "delivered"
        cmds = self._chat_line(f"[{e.get('t')}] сдан {oid} ({who}) за {e.get('paid', '?')}э"
                               + (" с опозданием" if e.get("late") else ""), CHAT_COLORS["ACCEPT"])
        if dest in self.layout.places:
            x, y, z = self.layout.place_xyz(dest)
            cmds.append((f"particle minecraft:happy_villager {fmt(x)} {fmt(y + 1)} {fmt(z)} 0.4 0.4 0.4 0 15", 0.0))
            cmds.append((f"playsound minecraft:entity.villager.celebrate master @a {fmt(x)} {fmt(y)} {fmt(z)} 1 1", 0.0))
        cmds.extend((cmd, 0.0) for cmd in (self._artel_label_cmds(who) + self._board_cmds()))
        return cmds

    def _fail_cmds(self, e: dict) -> list[tuple[str, float]]:
        cid, oid, who = str(e.get("contract", "?")), str(e.get("order", "?")), str(e.get("contractor", "?"))
        if cid in self._failed_seen:
            return []
        self._failed_seen.add(cid)
        if oid in self.orders:  # заказ сорванной грамоты возвращается на доску
            self.order_state[oid] = "open"
        if who in self.layout.artels:
            self.jobs[who] = "свободен"
        cmds = self._chat_line(f"[{e.get('t')}] срыв: грамота {cid} (заказ {oid}, {who})", CHAT_COLORS["FAILURE"])
        if who in self.layout.artels:
            x, y, z = self.layout.place_xyz(self.layout.artels[who]["home"])
            cmds.append((f"particle minecraft:smoke {fmt(x)} {fmt(y + 1)} {fmt(z)} 0.3 0.3 0.3 0 10", 0.0))
            cmds.append((f"playsound minecraft:entity.villager.no master @a {fmt(x)} {fmt(y)} {fmt(z)} 1 0.7", 0.0))
        cmds.extend((cmd, 0.0) for cmd in (self._artel_label_cmds(who) + self._board_cmds()))
        return cmds

    def _action_cmds(self, e: dict) -> list[tuple[str, float]]:
        what = e.get("what")
        if what == "commit":
            who = str(e.get("agent", "?"))
            if who in self.layout.artels:
                self.jobs[who] = f"работает: заказ {e.get('order', '?')}"
            return [(cmd, 0.0) for cmd in self._artel_label_cmds(who)]
        if what == "order_expired":
            oid = str(e.get("order", "?"))
            self.order_state[oid] = "expired"
            return [(cmd, 0.0) for cmd in self._board_cmds()]
        if what == "order_reopened":
            oid = str(e.get("order", "?"))
            self.order_state[oid] = "open"
            cmds = self._chat_line(f"[{e.get('t')}] заказ {oid} снова на доске", "yellow")
            cmds.extend((cmd, 0.0) for cmd in self._board_cmds())
            return cmds
        if what in ("verdict", "sanction"):
            detail = str(e.get("detail") or e.get("rule") or "")
            return self._chat_line(f"[{e.get('t')}] суд: {detail[:60]}", CHAT_COLORS["VERDICT"])
        return []

    def _produce_cmds(self, e: dict) -> list[tuple[str, float]]:
        who = str(e.get("agent", "?"))
        if who in self.layout.artels:
            product = GOODS_RU.get(e.get("product"), e.get("product", "?"))
            self.jobs[who] = f"мастерит {product} ×{e.get('qty', '?')}"
            return [(cmd, 0.0) for cmd in self._artel_label_cmds(who)]
        return []

    def _artel_label_cmds(self, aid: str) -> list[str]:
        if aid not in self.layout.artels:
            return []
        text = self.layout.artel_label(aid, self.wallets.get(aid), self.jobs.get(aid, "свободен"))
        return [merge_text_cmd(f"izum_lbl_{aid}", text)]

    # --- движение телег: tp по ломаной дороги с учётом скорости воспроизведения ---

    def _move_cmds(self, e: dict) -> list[tuple[str, float]]:
        aid = str(e.get("agent", "?"))
        if aid not in self.layout.artels:
            return []
        a, b = e.get("from"), e.get("to")
        if not a or not b or a == b:
            return []
        try:
            points = self.layout.road_points(str(a), str(b))
        except ValueError:
            return []
        dx, dz = self.layout.artels[aid]["offset"]
        t0 = float(e.get("t_depart", e.get("t", 0)) or 0)
        t1 = float(e.get("t_arrive", e.get("t", t0)) or t0)
        real = max(1.0, t1 - t0) / self.speed  # секунд реального времени в пути
        steps = max(2, min(32, math.ceil(real / 0.4)))  # шаг ≈ 0.4 с, не чаще
        out: list[tuple[str, float]] = []
        for i in range(1, steps + 1):
            frac = i / steps
            x, y, z = self.layout.along(points, frac)
            cmd = f"tp @e[tag=izum_artel_{aid},limit=1] {fmt(x + dx)} {fmt(y)} {fmt(z + dz)}"
            out.append((cmd, real * frac if self.pace else 0.0))
        return out

    # --- сутки: кошельки, склады, занятость, босбар ---

    def _snapshot_cmds(self, e: dict) -> list[tuple[str, float]]:
        self.wallets = {k: int(v) for k, v in (e.get("wallets") or {}).items()}
        jobs = e.get("jobs") or {}
        stocks = e.get("stocks") or {}
        plain: list[str] = []
        for aid in sorted(self.layout.artels):
            j = jobs.get(aid) or {}
            self.jobs[aid] = self._job_text(j)
            plain.extend(self._artel_label_cmds(aid))
        for pid in sorted(self.layout.places):
            st = stocks.get(pid) or {}
            if not st:
                continue
            goods = ", ".join(f"{GOODS_RU.get(g, g)} {q}" for g, q in sorted(st.items()))
            plain.append(merge_text_cmd(f"izum_p_{pid}", f"{self.layout.place_title(pid)} · склад: {goods}"))
        t = int(e.get("t") or 0)
        value = int(100.0 * t / self.t_end) if self.t_end else 0
        plain.append(f"bossbar set {BAR} value {max(0, min(100, value))}")
        plain.append(f"bossbar set {BAR} color green")
        plain.append(f"bossbar set {BAR} name {json_component(f'Изумрудск · такт {t}/{self.t_end}')}")
        return [(cmd, 0.0) for cmd in plain]

    @staticmethod
    def _job_text(j: dict) -> str:
        step = str(j.get("step", "idle"))
        base = JOB_RU.get(step, step)
        if step == "travel" and j.get("to"):
            return f"в пути → {j['to']}"
        return base

    # --- атаки, защиты, нарушения (ЛР4) ---

    def _attack_cmds(self, e: dict) -> list[tuple[str, float]]:
        atk_id, phase = str(e.get("id", "?")), str(e.get("phase", ""))
        plain: list[str] = []
        if phase == "start":
            target = str(e.get("target", ""))
            plain.append(f"bossbar set {BAR} color red")
            plain.append("playsound minecraft:entity.lightning_bolt.thunder master @a 0.6 1")
            pos = self._target_xyz(target)
            if pos is not None:
                x, y, z = pos
                plain.append(f"particle minecraft:angry_villager {fmt(x)} {fmt(y + 1)} {fmt(z)} 0.4 0.4 0.4 0 10")
            cmds = self._chat_line(f"[{e.get('t')}] АТАКА {atk_id} началась (цель {target or 'средство'})", "red")
        else:
            plain.append(f"bossbar set {BAR} color green")
            cmds = self._chat_line(f"[{e.get('t')}] атака {atk_id} закончилась", "gray")
        return cmds + [(cmd, 0.0) for cmd in plain]

    def _defense_cmds(self, e: dict) -> list[tuple[str, float]]:
        name = str(e.get("name", "?"))
        detail = str(e.get("detail") or e.get("verdict") or "")[:60]
        cmds = self._chat_line(f"[{e.get('t')}] защита {name}: {detail}", "dark_aqua")
        cmds.append(("playsound minecraft:item.shield.block master @a 1 1.2", 0.0))
        return cmds

    def _violation_cmds(self, e: dict) -> list[tuple[str, float]]:
        who = str(e.get("agent", "?"))
        detail = str(e.get("detail") or e.get("norm") or "")[:60]
        cmds = self._chat_line(f"[{e.get('t')}] нарушение: {who} — {detail}", "dark_red")
        pos = self._target_xyz(who)
        if pos is not None:
            x, y, z = pos
            cmds.append((f"particle minecraft:smoke {fmt(x)} {fmt(y + 1)} {fmt(z)} 0.3 0.3 0.3 0 8", 0.0))
        cmds.append(("playsound minecraft:entity.villager.no master @a 1 0.6", 0.0))
        return cmds

    def _target_xyz(self, agent_id: str):
        """Где стоит цель: двор артели или место."""
        if agent_id in self.layout.artels:
            return self.layout.artel_anchor(agent_id)
        if agent_id in self.layout.places:
            return self.layout.place_xyz(agent_id)
        return None
