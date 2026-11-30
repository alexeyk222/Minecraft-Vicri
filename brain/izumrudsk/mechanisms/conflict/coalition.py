"""Коалиции (ЛР3, по желанию): составной заказ, v(S), вектор Шепли, ядро, делёжка.

Составной заказ («мост») — подзаказы со своими ценами, сроками и частичным порядком:
инструмент ≺ доски (доски не сдаются раньше инструмента и без него цены не имеют).
v(S) — максимальная прибыль коалиции S по исполнимой раскладке подзаказов внутри неё
(свой перебор назначений с частичной сдачей; чистое разделение «по одному подзаказу»
сверяется с венгерским алгоритмом в тестах). Шепли — точно по формуле при n ≤ 8,
иначе Монте-Карло по перестановкам. Правила дележа прибыли: поровну /
пропорционально вкладу в затраты / по Шепли; устойчивость — проверка ядра
(нет ли подкоалиции, которой вместе выгоднее выйти).
Протокол через шину: REQUEST(оценки) → INFORM → PROPOSE(coalition) → ACCEPT/REJECT
→ AGREE → грамоты; сдача предшественника открывает гейт преемнику.
События трассы: coalition_estimates/attempt/formed/broken/failed/done, coalition_gate.
"""
from __future__ import annotations

import itertools
import math
import random

from ...model import ACCEPT, FAILURE, INFORM, Order, PROPOSE, REJECT, REQUEST, AGREE
from ...metrics import gini, jain

# Правила дележа прибыли коалиции (surplus): поровну, по затратам, по Шепли;
# "cnp" — коалиции нет, подзаказы уходят в обычный поток распределения.
RULES = ("cnp", "equal", "proportional", "shapley")
COAL_CONV = "coal|bridge"  # префикс разговоров коалиции
EXACT_LIMIT = 8  # при n ≤ 8 Шепли считается точно


def val(v: dict[frozenset, float], S) -> float:
    """v(S) по словарю на frozenset'ах; v(∅) = 0 и неизвестные коалиции — 0."""
    S = frozenset(S)
    return float(v.get(S, 0.0)) if S else 0.0


def shapley_exact(v: dict[frozenset, float], players) -> dict[str, float]:
    """Точный вектор Шепли перебором подмножеств по формуле
    φ_i = Σ_{S⊆N\\{i}} |S|!(n−|S|−1)!/n! · [v(S∪i) − v(S)]."""
    players = sorted(players)
    n = len(players)
    fact = math.factorial
    phi = {}
    for p in players:
        others = [q for q in players if q != p]
        s = 0.0
        for r in range(n):
            w = fact(r) * fact(n - r - 1) / fact(n)
            for S in itertools.combinations(others, r):
                s += w * (val(v, S + (p,)) - val(v, S))
        phi[p] = s
    return phi


def shapley_mc(v: dict[frozenset, float], players, samples: int, rng: random.Random) -> dict[str, float]:
    """Монте-Карло по случайным перестановкам: средний предельный вклад на префиксе.
    Эффективность (Σφ = v(N)) выполняется при любом числе выборок."""
    players = sorted(players)
    acc = {p: 0.0 for p in players}
    for _ in range(samples):
        perm = players[:]
        rng.shuffle(perm)
        seen: set = set()
        prev = 0.0
        for p in perm:
            seen.add(p)
            cur = val(v, seen)
            acc[p] += cur - prev
            prev = cur
    return {p: a / samples for p, a in acc.items()}


def shapley(v: dict[frozenset, float], players, rng: random.Random, mc_samples: int = 4000) -> dict[str, float]:
    if len(players) <= EXACT_LIMIT:
        return shapley_exact(v, players)
    return shapley_mc(v, players, mc_samples, rng)


def core_check(v: dict[frozenset, float], members, profits: dict[str, float]) -> tuple[bool, float, list]:
    """Ядро: для каждой собственной подкоалиции T margin = Σ_{i∈T} x_i − v(T).
    Возвращает (устойчиво, минимальный запас, блокирующие коалиции)."""
    members = sorted(members)
    worst, blocking = math.inf, []
    for r in range(1, len(members)):
        for T in itertools.combinations(members, r):
            m = sum(profits[p] for p in T) - val(v, T)
            worst = min(worst, m)
            if m < -1e-9:
                blocking.append(list(T))
    return not blocking, worst, blocking


# --- характеристическая функция по расписанию ---

def _topo_seq(lst: list[str], pre: dict) -> list[str]:
    """Порядок работ двора: предшественники раньше (глубина по цепочке pre, затем id)."""
    return sorted(lst, key=lambda oid: (pre[oid] is not None, pre[oid] or "", oid))


def _simulate(est: dict, seqs: dict, pre: dict, coord_delay: int, deadlines: dict[str, int],
              prices: dict[str, int]):
    """Прогон раскладки {двор: [подзаказы]}: работы двора идут последовательно от его
    старта; сдача подзаказа с предшественником не раньше сдачи предшественника плюс
    пауза координации («инструмент раньше досок»: доски держим готовыми до сдачи
    инструмента). Возвращает (прибыль, {oid: двор}, {oid: t_done}) или None."""
    clock = {a: int(est[a]["start"]) for a in seqs}
    done: dict[str, int] = {}
    pending = {a: list(q) for a, q in seqs.items()}
    progress = True
    while progress and any(pending.values()):
        progress = False
        for a in sorted(pending):
            q = pending[a]
            while q:
                oid = q[0]
                p = pre[oid]
                if p is not None and p not in done:
                    break  # сдача предшественника (другой двор) ещё не рассчитана
                dur = int(est[a][oid]["dur"])
                fin = clock[a] + dur
                if p is not None:
                    fin = max(fin, done[p] + coord_delay)
                if fin > deadlines[oid]:
                    return None
                done[oid] = fin
                clock[a] += dur  # ожидание чужой сдачи двор не занимает
                q.pop(0)
                progress = True
    if any(pending.values()):
        return None  # предшествование не разрешается (цикл) — раскладка неисполнима
    cost = sum(int(est[a][oid]["cost"]) for a, q in seqs.items() for oid in q)
    value = sum(prices[oid] for a, q in seqs.items() for oid in q)
    assign = {oid: a for a, q in seqs.items() for oid in q}
    return value - cost, assign, done


def best_plan(est: dict, subs: list[dict], coord_delay: int, allow_same: bool = True):
    """Оптимальная раскладка подзаказов в коалиции: перебор назначений (кто какой
    подзаказ берёт), максимум прибыли (цена сданных подзаказов минус себестоимость)
    при исполнимости (сдача ≤ своему сроку, pre ≺ oid с паузой coord_delay).
    Частичная сдача: можно отказаться от подзаказа, от которого ничего не зависит
    (например, сдать инструмент без досок), — он не тянет остальных вниз.
    None — исполнимой раскладки нет; случай «каждому по одному подзаказу» сверяется
    с венгерским алгоритмом в тестах."""
    subs = sorted(subs, key=lambda s: s["id"])
    oids = [s["id"] for s in subs]
    pre = {s["id"]: s.get("pre") for s in subs}
    deadlines = {s["id"]: int(s["deadline"]) for s in subs}
    prices = {s["id"]: int(s["price"]) for s in subs}
    droppable = [oid for oid in oids if oid not in set(pre.values())]
    pools = [[a for a in sorted(est) if oid in est[a]] for oid in oids]
    if any(not pool for pool in pools):
        return None
    best = None
    for assign in itertools.product(*pools):
        if not allow_same and len(set(assign)) != len(oids):
            continue
        by: dict[str, list[str]] = {}
        for oid, a in zip(oids, assign):
            by.setdefault(a, []).append(oid)
        drops = itertools.chain.from_iterable(
            itertools.combinations(droppable, r) for r in range(len(droppable) + 1))
        for drop in drops:
            seqs = {a: _topo_seq([x for x in lst if x not in drop], pre)
                    for a, lst in by.items() if any(x not in drop for x in lst)}
            if not seqs:
                continue
            res = _simulate(est, seqs, pre, coord_delay, deadlines, prices)
            if res is not None and (best is None or res[0] > best[0]):
                best = res
    return best


def build_game(est: dict, subs: list[dict], coord_delay: int) -> dict[frozenset, float]:
    """v(S) для всех непустых S ⊆ кандидатов: максимальная прибыль коалиции
    (частичная сдача разрешена); неисполнимая коалиция — 0. v монотонна."""
    game: dict[frozenset, float] = {}
    ids = sorted(est)
    for r in range(1, len(ids) + 1):
        for S in itertools.combinations(ids, r):
            plan = best_plan({a: est[a] for a in S}, subs, coord_delay)
            game[frozenset(S)] = float(plan[0]) if plan else 0.0
    return game


def split_profits(rule: str, v_total: float, costs: dict[str, int], phi: dict[str, float]) -> dict[str, float]:
    """Дележ прибыли v_total между членами: поровну / пропорционально затратам / по Шепли."""
    members = sorted(costs)
    if rule == "equal":
        return {p: v_total / len(members) for p in members}
    if rule == "proportional":
        total = sum(costs.values())
        return {p: v_total * costs[p] / total for p in members}
    if rule == "shapley":
        return {p: phi[p] for p in members}
    raise ValueError(f"неизвестное правило дележа {rule}")


def int_split(profits: dict[str, float], costs: dict[str, int]) -> dict[str, int]:
    """Целые выплаты: себестоимость + округлённая доля прибыли; остаток единиц —
    по убыванию дробной части, при равенстве — по id."""
    pay = {p: costs[p] + int(math.floor(profits[p] + 1e-9)) for p in profits}
    left = int(round(sum(profits.values()))) - sum(pay[p] - costs[p] for p in profits)
    order = sorted(profits, key=lambda p: (-(profits[p] - math.floor(profits[p] + 1e-9)), p))
    for p in order[:max(0, left)]:
        pay[p] += 1
    return pay


def summarize_trace(events: list[dict]) -> dict:
    """Сводка коалиционного опыта по трассе (для CSV опытов C6)."""
    start = next(e for e in events if e["kind"] == "run_start")
    cfg = (start.get("config", {}).get("conflict", {}) or {}).get("coalition", {}) or {}
    out = {
        "rule": cfg.get("sharing", "off"),
        "formed": 0, "tries": 0, "members": 0, "coalition_profit": 0.0,
        "core_ok": "", "min_margin": "", "gini_profit": "", "jain_profit": "",
        "bridge_ok": 0, "bridge_ontime": 0, "precedence_ok": "", "t_bridge": "",
        "coal_msgs": 0, "broken": 0,
    }
    done = None
    bridge: dict[str, dict] = {}
    for e in events:
        k = e["kind"]
        if k == "order_published" and e["order"]["id"].startswith("b"):
            bridge[e["order"]["id"]] = {"t_done": None, "late": None}
        elif k == "msg_sent" and e.get("conv", "").startswith("coal|"):
            out["coal_msgs"] += 1
        elif k == "action" and e.get("what") == "coalition_attempt":
            out["tries"] = max(out["tries"], e["try"] + 1)
        elif k == "action" and e.get("what") == "coalition_broken":
            out["broken"] = 1
        elif k == "action" and e.get("what") == "coalition_formed":
            out["formed"] = 1
            out["members"] = len(e["members"])
            out["coalition_profit"] = round(float(e["profit"]), 2)
            out["core_ok"] = int(bool(e["core_ok"]))
            out["min_margin"] = round(float(e["min_margin"]), 2)
            prof = [float(x) for x in e["profits"].values()]
            out["gini_profit"] = round(gini(prof), 3)
            out["jain_profit"] = round(jain(prof), 3)
        elif k == "delivery" and e["order"] in bridge:
            bridge[e["order"]] = {"t_done": e["t_done"], "late": e["late"]}
        elif k == "action" and e.get("what") == "coalition_done":
            done = e
    if done:
        out["bridge_ok"] = int(bool(done.get("ok")))
        out["bridge_ontime"] = int(bool(done.get("ontime")))
        if done.get("precedence_ok") is not None:
            out["precedence_ok"] = int(bool(done["precedence_ok"]))
        out["t_bridge"] = done.get("t_done", "")
    return out


DEFAULT_COALITION = {
    "sharing": "shapley", "t_publish": 12, "tools_qty": 16, "planks_qty": 8,
    "deadline": 118, "planks_slack": 6, "tools_price": 260, "planks_price": 120,
    "coord_delay": 2, "t_wait": "auto", "accept_margin": "auto",
    "max_attempts": 6, "mc_samples": 4000,
}


class CoalitionManager:
    """Сторона магистрата: публикует составной заказ, собирает оценки, подбирает
    коалицию с максимальной v(S), предлагает делёж (PROPOSE/AGREE), следит за мостом."""

    def __init__(self, magistrate, cfg: dict):
        self.mag = magistrate
        self.sim = magistrate.sim
        self.cfg = {**DEFAULT_COALITION, **(cfg or {})}
        self.rule = str(self.cfg["sharing"])
        if self.rule not in RULES:
            raise ValueError(f"неизвестное правило дележа {self.rule}")
        self.conv = COAL_CONV
        self.state = "idle"  # idle | wait_est | propose | formed | broken | flow
        self.subs: list[dict] = []
        self.est: dict[str, dict] = {}  # артель → {start, oid: {cost, dur}}
        self.game: dict[frozenset, float] | None = None
        self.attempts: list[frozenset] = []
        self.try_idx = 0
        self.pending: set[str] = set()
        self.replies: dict[str, str] = {}
        self.accept_deadline = 0
        self.est_deadline = 0
        self.t_wait = int(self.cfg["t_wait"]) if self.cfg["t_wait"] != "auto" \
            else 2 * self.sim.bus.max_delay + 1
        # запас на дрейф оценки между PROPOSE и AGREE (round trip гонца)
        m = self.cfg.get("accept_margin", "auto")
        self.margin = 2 * self.sim.bus.max_delay + 2 if m in ("auto", None) else int(m)
        self.flow: list[Order] = []
        self._attempt: tuple[dict, dict, dict] = ({}, {}, {})
        self.formed_members: list[str] = []
        self._t: dict[str, int | None] = {}  # oid → t_done (из трассы)
        self._poll_idx = 0
        self.done_emitted = False

    # --- служебное ---
    def _oids(self) -> tuple[str, str]:
        return "b1-tools", "b1-planks"

    def _make_orders(self, t: int) -> list[Order]:
        tool_oid, planks_oid = self._oids()
        pen = int(self.sim.scenario.section("orders")["penalty_rate"])
        d_tools = int(self.cfg["deadline"])
        d_planks = d_tools + int(self.cfg["planks_slack"])
        common = dict(t_created=t, penalty_rate=pen)
        return [
            Order(id=tool_oid, product="tools", qty=int(self.cfg["tools_qty"]),
                  dest=self.sim.world.city, deadline=d_tools,
                  ceiling=int(self.cfg["tools_price"]), **common),
            Order(id=planks_oid, product="planks", qty=int(self.cfg["planks_qty"]),
                  dest=self.sim.world.city, deadline=d_planks,
                  ceiling=int(self.cfg["planks_price"]), **common),
        ]

    def _subs(self) -> list[dict]:
        tool_oid, planks_oid = self._oids()
        return [{"id": tool_oid, "pre": None, "deadline": int(self.cfg["deadline"]),
                 "price": int(self.cfg["tools_price"])},
                {"id": planks_oid, "pre": tool_oid,
                 "deadline": int(self.cfg["deadline"]) + int(self.cfg["planks_slack"]),
                 "price": int(self.cfg["planks_price"])}]

    def _send(self, t: int, receiver: str, perf: str, content: dict) -> None:
        self.sim.bus.send(t, self.mag.id, receiver, perf, self.conv, content)

    def tick(self, t: int, inbox: list) -> tuple[list[Order], list]:
        """Шаг за тик: возвращает (заказы в обычный поток, остальные сообщения)."""
        rest = []
        for msg in inbox:
            if msg.conversation_id == self.conv:
                self._on_msg(t, msg)
            else:
                rest.append(msg)
        if self.state == "idle" and t >= int(self.cfg["t_publish"]):
            self._publish(t)
        if self.state == "wait_est" and t >= self.est_deadline:
            self._plan_attempts(t)
        if self.state == "propose" and (not self.pending or t >= self.accept_deadline):
            self._resolve_attempt(t)
        self._poll_done(t)
        flow, self.flow = self.flow, []
        return flow, rest

    # --- этапы ---
    def _publish(self, t: int) -> None:
        orders = self._make_orders(t)
        if self.rule == "cnp":  # «до»: подзаказы — обычные заказы, коалиции нет
            self.state = "flow"
            self.flow = orders
            return
        for o in orders:
            self.sim.world.orders[o.id] = o
            self.trace_order(t, o)
        self.subs = self._subs()
        self.state = "wait_est"
        self.est_deadline = t + self.t_wait
        for aid in sorted(a.id for a in self.sim.artels):
            self._send(t, aid, REQUEST, {"type": "estimates", "run": 1,
                                         "suborders": [o.public() for o in orders]})

    def trace_order(self, t: int, o: Order) -> None:
        self.sim.trace.emit(t, "order_published", order=o.public(), created=o.t_created)

    def _on_msg(self, t: int, msg) -> None:
        perf, c = msg.performative, msg.content
        if perf == INFORM and c.get("type") == "estimates":
            if self.state != "wait_est":
                return  # поздние оценки не меняют уже посчитанную игру
            self.est[msg.sender] = {"start": int(c["start"]),
                                    **{oid: {"cost": int(e["cost"]), "dur": int(e["dur"])}
                                       for oid, e in c["est"].items()}}
        elif perf in (ACCEPT, REJECT):
            self.replies[msg.sender] = perf
        elif perf == FAILURE:
            if self.state == "propose":
                self.replies[msg.sender] = "FAILURE"
            elif self.state == "formed":  # обещалось, но грамоту подписать не удалось
                self.sim.trace.emit(t, "action", agent=self.mag.id, what="coalition_broken",
                                    reason="commit", member=msg.sender, rule=self.rule)
                self.state = "broken"

    def _plan_attempts(self, t: int) -> None:
        self.sim.trace.emit(t, "action", agent=self.mag.id, what="coalition_estimates",
                            n=len(self.est))
        if not self.est:
            self._fail(t, "no_estimates")
            return
        self.game = build_game(self.est, self.subs, int(self.cfg["coord_delay"]))
        ranked = sorted(((val(self.game, S) - 1e-9, -len(S), list(S)) for S in self.game),
                        reverse=True)
        # попытки: только прибыльные коалиции, где каждый член реально занят подзаказом
        self.attempts = []
        for v_s, _, S in ranked:
            if v_s <= 0 or len(self.attempts) >= int(self.cfg["max_attempts"]):
                break
            plan = best_plan({a: self.est[a] for a in S}, self.subs, int(self.cfg["coord_delay"]))
            if plan is not None and len(set(plan[1].values())) == len(S):
                self.attempts.append(frozenset(S))
        if not self.attempts:
            self._fail(t, "no_profitable_coalition")
            return
        self.try_idx = 0
        self._send_attempt(t)

    def _shares(self, t: int, S: frozenset) -> tuple[dict[str, int], dict[str, float], dict, float]:
        plan = best_plan({a: self.est[a] for a in S}, self.subs, int(self.cfg["coord_delay"]))
        value, assign, _done = plan
        costs = {a: int(self.est[a][oid]["cost"]) for oid, a in assign.items()}
        v_total = float(value)
        phi: dict[str, float] = {}
        if self.rule == "shapley":
            phi = shapley(self.game, sorted(S), self.sim.rng_mechanism,
                          int(self.cfg["mc_samples"]))
        profits = split_profits(self.rule, v_total, costs, phi)
        return int_split(profits, costs), profits, assign, v_total

    def _send_attempt(self, t: int) -> None:
        S = self.attempts[self.try_idx]
        pay, profits, assign, v_total = self._shares(t, S)
        tool_oid, planks_oid = self._oids()
        pre_of = {planks_oid: tool_oid, tool_oid: None}
        succ_of: dict[str, str | None] = {}
        for oid in assign:
            other_oid = next((o2 for o2 in assign if o2 != oid), None)
            # о своей сдаче извещает тот, чей подзаказ — предшественник чужого
            succ_of[oid] = assign.get(other_oid) if other_oid is not None and pre_of.get(other_oid) == oid else None
        self.sim.trace.emit(t, "action", agent=self.mag.id, what="coalition_attempt",
                            **{"try": self.try_idx, "rule": self.rule, "members": sorted(S),
                               "shares": {a: int(pay[a]) for a in S},
                               "profit": round(v_total, 2)})
        self._attempt = (pay, profits, assign)
        for a in sorted(S):
            oid = next(o for o, b in assign.items() if b == a)
            self._send(t, a, PROPOSE, {
                "type": "coalition", "run": 1, "try": self.try_idx, "oid": oid,
                "share": int(pay[a]), "profit": round(profits[a], 2),
                "pre": pre_of.get(oid), "succ": succ_of.get(oid),
                "deadline": int(self.cfg["deadline"]), "rule": self.rule,
                "margin": self.margin, "members": sorted(S),
            })
        self.pending = set(S)
        self.replies = {}
        self.accept_deadline = t + self.t_wait
        self.state = "propose"

    def _resolve_attempt(self, t: int) -> None:
        S = self.attempts[self.try_idx]
        if all(self.replies.get(a) == ACCEPT for a in S):
            pay, profits, _assign = self._attempt
            core_ok, margin, blocking = core_check(self.game, S, profits)
            self.sim.trace.emit(t, "action", agent=self.mag.id, what="coalition_formed",
                                **{"try": self.try_idx, "rule": self.rule,
                                   "members": sorted(S),
                                   "shares": {a: int(pay[a]) for a in S},
                                   "profits": {a: round(profits[a], 2) for a in S},
                                   "profit": round(float(self.game[frozenset(S)]), 2),
                                   "core_ok": core_ok, "min_margin": round(margin, 2),
                                   "blocking": blocking})
            for a in sorted(S):
                self._send(t, a, AGREE, {"type": "coalition", "run": 1, "try": self.try_idx,
                                         "ok": True})
            self.state = "formed"
            self.formed_members = sorted(S)
            self.pending = set()
            return
        self.try_idx += 1
        if self.try_idx < len(self.attempts):
            self._send_attempt(t)
            return
        self._fail(t, "rejected")

    def _fail(self, t: int, reason: str) -> None:
        self.sim.trace.emit(t, "action", agent=self.mag.id, what="coalition_failed",
                            reason=reason, tries=self.try_idx)
        # фолбэк: подзаказы — в обычный поток распределения
        self.state = "flow"
        self.flow = [self.sim.world.orders[oid] for oid in self._oids()]
        for o in self.flow:
            o.state = "open"

    def _poll_done(self, t: int) -> None:
        if self.state == "idle" or self.done_emitted:
            return
        events = self.sim.trace.events
        tool_oid, planks_oid = self._oids()
        while self._poll_idx < len(events):
            e = events[self._poll_idx]
            self._poll_idx += 1
            if e["kind"] == "delivery" and e["order"] in self._oids():
                self._t[e["order"]] = int(e["t_done"])
        oids = self._oids()
        if all(self._t.get(o) is not None for o in oids):
            tt, tp = self._t[oids[0]], self._t[oids[1]]
            prec = tt <= tp  # «инструмент раньше досок»: иначе мост собран неправильно
            ontime = tt <= int(self.cfg["deadline"]) and tp <= int(self.cfg["deadline"]) + int(self.cfg["planks_slack"])
            self.sim.trace.emit(t, "action", agent=self.mag.id, what="coalition_done",
                                ok=prec, ontime=ontime, precedence_ok=prec,
                                t_done=max(tt, tp), rule=self.rule,
                                members=self.formed_members)
            self.done_emitted = True
        elif t > int(self.cfg["deadline"]) + int(self.cfg["planks_slack"]) + self.sim.scenario.data["contracts"]["grace"]:
            self.sim.trace.emit(t, "action", agent=self.mag.id, what="coalition_done",
                                ok=False, ontime=False, precedence_ok=None,
                                t_done=None, rule=self.rule, members=[])
            self.done_emitted = True


class CoalitionMemberState:
    """Состояние артели — участника коалиции: назначение, делёж, гейт предшествования."""

    def __init__(self):
        self.conv = COAL_CONV
        self.orders: dict[str, dict] = {}  # oid → публичный заказ (из REQUEST)
        self.pending: dict = {}  # предложение: {try, oid, share, order, margin, latest_start, t}
        self.gates: dict[str, str] = {}  # мой oid → oid предшественника: сдача после его сдачи
        self.gate_open: set[str] = set()
        self.notify: dict[str, str] = {}  # мой oid → преемник (сообщить о своей сдаче)
