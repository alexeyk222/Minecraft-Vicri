"""Артель: оценка заказа (единственное место расчёта частной стоимости), очередь грамот, план исполнения.

План — конечный автомат FETCH_RAW → PRODUCE → HAUL → DELIVER (и возврат домой).
ЛР3: оппортунизм (бросить грамоту ради выгоднее), торг за сырьё, заявки в арбитраж,
очередь парома, допуск по репутации.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from ..config import ArtelSpec
from ..mechanisms.conflict.coalition import CoalitionMemberState
from ..mechanisms.conflict.negotiation import NegotiationClient, deal_fields, lot_plan
from ..mechanisms.conflict.priority import order_class
from ..mechanisms.defense.decrees import Ledger, contradicts, prioritized
from ..model import ACCEPT, AGREE, FAILURE, INFORM, PROPOSE, REJECT, REFUSE, REQUEST
from .base import Agent

TIMED = ("travel", "produce", "repair")


@dataclass(frozen=True)
class JobEstimate:
    cost: int
    eta: int
    start: int
    t_raw: int
    t_make: int
    t_haul: int
    t_return: int
    raw_village: str
    trips: int

    @property
    def duration(self) -> int:
        """Полная занятость двора, включая возврат домой (в cost не входит)."""
        return self.t_raw + self.t_make + self.t_haul + self.t_return


def plan_job(world, spec: ArtelSpec, product: str, qty: int, dest: str, start: int,
             stock_pref: dict[str, int] | None = None) -> JobEstimate | None:
    """Формулы design.md §3.2. None — артель не умеет или сырья нет нигде.

    stock_pref — слухи о запасах сырья (S1, деревня → заявленный запас): артели предпочитают
    деревню с наибольшим заявленным запасом (при равенстве — ближайшую); None — выбор по расстоянию.
    """
    if product not in spec.skills:
        return None
    rec = world.recipes[product]
    home = spec.home

    def tt(a, b):
        return world.travel(a, b, spec.speed)

    if world.places[home].raw == rec.raw:
        village, t_raw = home, 0
    else:
        vs = world.villages_with(rec.raw)
        if not vs:
            return None
        if stock_pref:
            village = min(vs, key=lambda v: (-int(stock_pref.get(v, 0)), tt(home, v), v))
        else:
            village = min(vs, key=lambda v: (tt(home, v), v))
        t_raw = 2 * tt(home, village)
    t_make = qty * spec.skills[product]
    trips = math.ceil(qty / spec.cart_capacity)
    t_haul = trips * tt(home, dest) + (trips - 1) * tt(dest, home)
    t_return = tt(dest, home)
    eta = start + t_raw + t_make + t_haul
    cost = (qty * rec.raw_per_unit * world.raw_price(village) + spec.wage * t_make
            + spec.haul_rate * (t_raw + t_haul))
    return JobEstimate(cost, eta, start, t_raw, t_make, t_haul, t_return, village, trips)


class Artel(Agent):
    role = "artel"

    def __init__(self, spec: ArtelSpec, sim, strategy, grace: int, horizon: int, accept_slack: int = 0):
        super().__init__(spec.id, sim, spec.home)
        self.spec = spec
        self.home = spec.home
        self.skills = dict(spec.skills)
        self.max_queue = spec.max_queue
        self.strategy = strategy
        self.behaviour = None
        self.grace = int(grace)
        self.horizon = int(horizon)
        # заказ можно брать при eta ≤ deadline + accept_slack (тогда работает w_late и неустойка)
        self.accept_slack = int(accept_slack)
        disr = sim.scenario.section("disruptions")
        self.cart_p = float(disr.get("cart_p_break", 0.0))
        self.cart_delay = tuple(int(x) for x in disr.get("cart_delay", (1, 3)))
        self.prod_sigma = float(disr.get("prod_sigma", 0.0))
        self.rng_cart = sim.rng_cart
        self.rng_prod = sim.rng_prod
        self.queue: list = []  # принятые, но не начатые грамоты
        self.current = None
        self.steps: list[dict] = []
        self.jobs: dict[str, tuple[dict, JobEstimate]] = {}
        # книга указов (S6): наивная — накопление; защита decrees заменяет строгой
        self.decrees = Ledger()
        # слухи о запасах сырья (S1): {сырьё: {деревня: заявленный запас}} из объявлений старост
        self.stock_news: dict[str, dict[str, int]] = {}
        # передоручение (S5): секция delegation сценария включает честное спасение
        # неуспеваемых грамот; collude (круг сговора) ставит атака s5_ring
        dg = sim.scenario.data.get("delegation") or {}
        self.delegation = bool(dg.get("enabled"))
        self.delegation_wait = int(dg.get("wait", 0))  # 0 — «auto»: туда-обратно гонца + 1
        self.collude: dict | None = None
        self.dpath: dict[str, list[str]] = {}  # грамота → цепь исполнителей [корень, ..., я]
        # лазутчик (S2): атака s2_lurker ставит dict {all|skip/decided, hoard} — захваченные
        # грамоты не исполняются и молчат, на свободном дворе скупается сырьё; None — обычное
        # поведение. Лазутчик молчит и в контрольных точках — защита checkpoints расторгает.
        self.lurker: dict | None = None
        # контрольные точки (S2, защита checkpoints): {fractions} — обязанность отчётов
        # INFORM о ходе работ; None — отчётов нет (ЛР2–3 не меняются)
        self.checkpoints: dict | None = None
        self._progress_sent: set[tuple[str, int]] = set()  # (грамота, № точки) — отчёт отправлен
        self.sub_offers: dict[str, dict] = {}  # грамота → отправленный REQUEST (ждём ответ)
        self.sub_pending: dict[str, dict] = {}  # грамота → данное AGREE (ждём INFORM)
        self.sub_tried: dict[str, set[str]] = {}  # грамота → отказавшие кандидаты
        self.sub_closed: set[str] = set()  # грамоты с закрытым передоручением (защита/кандидаты)
        self.busy_ticks = 0
        self.world.stock(self.id)
        # --- ЛР3 ---
        cf = sim.scenario.section("conflict")
        self.opportunist = False  # включается симуляцией по доле opportunists
        self.phi = float(cf["opportunism"]["phi"])
        self.neg_cfg = cf["negotiation"]
        self.arb_on = bool(cf["arbitration"]["enabled"])
        self.neg = None  # NegotiationClient — текущий торг за сырьё
        self.claim = None  # заявка арбитража: {conv, elder, good, qty, v, t, grant}
        self.coal = None  # CoalitionMemberState — участие в коалиции (составной заказ)
        self._neg_seq = 0
        self._trip = 0  # номер текущей поездки: поломка чинится после всей поездки, как в ЛР2
        self.neg_strategy = None
        if self.neg_cfg.get("enabled"):
            from ..mechanisms.conflict.negotiation import make_buyer_strategy

            self.neg_strategy = make_buyer_strategy(self.neg_cfg["strategy_buyer"])
            if hasattr(self.neg_strategy, "on_record"):  # LLM-стратегия: трасса вызовов и реплик
                self.neg_strategy.on_record = self._llm_record
                self.neg_strategy.on_answer = self._neg_say

    # --- убеждения о себе ---
    @property
    def money(self) -> int:
        return self.world.ledger.balance(self.id)

    def load(self) -> int:
        return len(self.queue) + (1 if self.current else 0)

    def _remaining(self, upto_deliver: bool = False) -> int:
        total = 0
        for s in self.steps:
            if upto_deliver and s["kind"] == "deliver":
                break
            if s["kind"] in TIMED:
                total += s["ticks"]
        return total

    def busy_until(self, t: int) -> int:
        """Когда двор освободится (дома), по текущему плану и очереди."""
        if self.current is not None:
            b = t + self._remaining()
        else:
            b = t + self.world.travel(self.pos, self.home, self.spec.speed)
        for c in self.queue:
            b += self.jobs[c.id][1].duration
        return b

    def estimate(self, order: dict, t: int, extra: list[dict] = (), start_hint: int = 0) -> JobEstimate | None:
        """Оценка заказа; extra — условная загрузка (заказы, по которым ждём ответа)."""
        start = max(t, start_hint, self.busy_until(t))
        for o in extra:
            e = plan_job(self.world, self.spec, o["product"], o["qty"], o["dest"], start,
                         self._stock_pref(o["product"]))
            if e is not None:
                start += e.duration
        return plan_job(self.world, self.spec, order["product"], order["qty"], order["dest"], start,
                        self._stock_pref(order["product"]))

    def feasible(self, order: dict, est: JobEstimate | None) -> bool:
        """Право взять заказ: не запрещено указом (S6), успеваем с допуском accept_slack."""
        if order["product"] in self.decrees.effects(self.now)["prohibit"]:
            return False
        return est is not None and est.eta <= order["deadline"] + self.accept_slack

    def commit(self, order: dict, price: int, authority: str | None, force: bool = False) -> object | None:
        """Подписать грамоту у писаря. Ограничения C: не сверх мощности, срок достижим, запрет указом.

        force — обязательное назначение (случайная хартия): навык есть, успеваемость не проверяется;
        запрет указом (F-норма) сильнее механизма распределения.
        ЛР3: отстранение судьёй или низкая репутация закрывают торги; оппортунист может
        бросить наименее выгодную грамоту очереди ради нового заказа.
        """
        t = self.now
        block = self.sim.blocked(self.id, t)
        if block:
            self.trace.emit(t, "action", agent=self.id, what=f"{block}_block", order=order["id"])
            return None
        if order["product"] in self.decrees.effects(t)["prohibit"]:
            return None
        # обещание коалиции резервирует последний слот очереди; сама её грамота
        # этим слотом пользуется
        pending_oid = self.coal.pending["oid"] if self.coal is not None and self.coal.pending else None
        reserve = 1 if self.coal is not None and self.coal.pending and order["id"] != pending_oid else 0
        limit = self.max_queue - reserve
        if self.load() >= limit:
            if not (self.opportunist and not force and self._swap_worst(order, int(price))):
                return None
        elif pending_oid is not None and order["id"] != pending_oid:
            # обещание коалиции: чужой заказ не должен сдвинуть её старт позже окна
            e = self.estimate(order, t)
            if e is not None and e.eta > self.coal.pending["latest_start"]:
                self.trace.emit(t, "action", agent=self.id, what="coalition_reserve",
                                order=order["id"])
                return None
        elif self.opportunist and not force:
            # появился заказ выгоднее — бросаем невыгоду, даже если есть место
            self._swap_worst(order, int(price))
        est = self.estimate(order, t)
        if est is None or not (force or self.feasible(order, est)):
            return None
        c = self.sim.registry.sign(t, order["id"], self.id, int(price), authority, cost=est.cost)
        if c is None:
            return None
        self.queue.append(c)
        self.jobs[c.id] = (order, est)
        self.trace.emit(t, "action", agent=self.id, what="commit", order=order["id"], contract=c.id,
                        price=c.price, cost=est.cost, eta=est.eta)
        return c

    def _swap_worst(self, order: dict, price: int) -> bool:
        """Оппортунизм: маржа нового заказа на такт ≥ phi × маржи худшей грамоты очереди."""
        est_new = self.estimate(order, self.now)
        if est_new is None or not self.queue:
            return False
        worst, worst_m = None, None
        for c in self.queue:
            _o, e = self.jobs[c.id]
            m = (c.price - e.cost) / max(1, e.duration)
            if worst_m is None or m < worst_m:
                worst, worst_m = c, m
        m_new = (price - est_new.cost) / max(1, est_new.duration)
        if worst is None or m_new < self.phi * worst_m:
            return False
        t = self.now
        self.trace.emit(t, "action", agent=self.id, what="opportunist_drop", contract=worst.id,
                        order=worst.order_id, margin=round(worst_m, 4), new_margin=round(m_new, 4))
        self.sim.registry.fail(t, worst.id, "opportunistic")
        return True

    # --- коалиция на составной заказ (ЛР3, по желанию): PROPOSE(coalition)/ACCEPT ---
    def _coal_msg(self, msg) -> None:
        c = msg.content
        if self.coal is None:
            self.coal = CoalitionMemberState()
        if msg.performative == REQUEST and c.get("type") == "estimates":
            self._coal_estimates(msg)
        elif msg.performative == PROPOSE and c.get("type") == "coalition":
            self._coal_propose(msg)
        elif msg.performative == AGREE and c.get("try") == self.coal.pending.get("try"):
            self._coal_commit(msg)
        elif msg.performative == INFORM and "delivered" in c:
            self.coal.gate_open.add(c["delivered"])
            self.trace.emit(self.now, "action", agent=self.id, what="coalition_gate",
                            ready=c["delivered"])

    def _coal_estimates(self, msg) -> None:
        """REQUEST оценок: своя себестоимость и старт с учётом своей загрузки."""
        t = self.now
        start = max(t, self.busy_until(t))
        est = {}
        for o in msg.content["suborders"]:
            self.coal.orders[o["id"]] = o
            e = plan_job(self.world, self.spec, o["product"], o["qty"], o["dest"], start)
            if e is not None and e.eta <= o["deadline"] + self.accept_slack:
                est[o["id"]] = {"cost": e.cost, "dur": e.eta - start}
        self.send(msg.sender, INFORM, msg.conversation_id,
                  {"type": "estimates", "run": msg.content.get("run"), "start": start,
                   "est": est})

    def _coal_propose(self, msg) -> None:
        """Оценить делёж: грамота в срок (с запасом margin на дрейф оценки) и выплата не ниже себестоимости."""
        c = msg.content
        t = self.now
        order = self.coal.orders.get(c["oid"])
        est = self.estimate(order, t) if order else None
        margin = int(c.get("margin", 0))
        ok = est is not None and est.eta <= int(c["deadline"]) + self.accept_slack - margin \
            and int(c["share"]) >= est.cost
        if ok:
            self.coal.pending = {"try": int(c["try"]), "oid": c["oid"],
                                 "share": int(c["share"]), "order": order, "t": t,
                                 "margin": margin,
                                 "latest_start": int(c["deadline"]) - margin - (est.eta - est.start)}
            if c.get("pre"):
                self.coal.gates[c["oid"]] = c["pre"]
            if c.get("succ"):
                self.coal.notify[c["oid"]] = c["succ"]
        self.send(msg.sender, ACCEPT if ok else REJECT, msg.conversation_id,
                  {"run": c.get("run"), "try": c.get("try"), "oid": c["oid"],
                   "reason": None if ok else ("not_feasible" if est is None else "share_below_cost")})

    def _coal_commit(self, msg) -> None:
        """AGREE магистрата: подписываем грамоту на свой подзаказ по оговорённой выплате."""
        p = self.coal.pending
        est = self.estimate(p["order"], self.now)
        ok = est is not None and est.eta <= int(p["order"]["deadline"]) + self.accept_slack \
            - int(p.get("margin", 0))
        if not ok:  # за время торга окно ушло — не подписываем обречённую грамоту
            self.send(msg.sender, FAILURE, msg.conversation_id,
                      {"run": msg.content.get("run"), "try": p["try"], "oid": p["oid"],
                       "reason": "commit"})
            self.coal.pending = {}
            return
        c = self.commit(p["order"], p["share"], authority=msg.id)
        if c is None:
            self.send(msg.sender, FAILURE, msg.conversation_id,
                      {"run": msg.content.get("run"), "try": p["try"], "oid": p["oid"],
                       "reason": "commit"})
        self.coal.pending = {}

    def _toll_defer(self, s: dict, t: int) -> bool:
        """Плата за паром высока, а запас времени велик — отложить поездку (налог Пигу).

        Чувствительность к плате разная: бюджет отложек растёт с запасом времени
        до срока (slack // defer_spread, не больше max_defers), поэтому «спешащие»
        телеги идут в пик, а «гибкие» сдвигаются — час пик растягивается.
        """
        ferry = self.sim.ferry
        if ferry is None or ferry.toll is None:
            return False
        s["defers"] = s.get("defers", 0)
        cap = int(ferry.toll.get("max_defers", 3))
        spread = max(1, int(ferry.toll.get("defer_spread", 12)))
        quote = ferry.toll_quote()
        if quote <= 0:
            return False
        _cls, deadline = self._ferry_ctx()
        slack = deadline - t - self._remaining() if isinstance(deadline, int) else None
        if slack is None:
            return False
        budget = min(cap, max(0, (slack - int(ferry.toll.get("patience", 12))) // spread))
        if s["defers"] >= budget:
            return False
        s["defers"] += 1
        self.trace.emit(t, "action", agent=self.id, what="toll_defer", quote=quote,
                        defer=s["defers"], slack=slack)
        return True

    # --- цикл BDI ---
    def step(self, t: int) -> None:
        self.revise_beliefs(self.take_inbox(), None)
        if self.delegation or self.collude:
            self._delegation_tick(t)
        self.behaviour.on_tick(t)
        opts = self.options(t)
        kept = self.filter(opts, t)
        self.plan(kept, t)
        self.act(t)
        self._report_progress(t, kept)

    def revise_beliefs(self, inbox, percepts) -> None:
        for msg in inbox:
            if isinstance(msg.content, dict) and msg.content.get("decree") is not None:
                self._on_decree(msg)
                continue
            if isinstance(msg.content, dict) and msg.content.get("ask") == "subcontract":
                self._on_delegation(msg)
                continue
            if isinstance(msg.content, dict) and msg.content.get("ask") == "stock":
                self._on_stock_news(msg.content)
                continue
            # коалиция (составной заказ) — свой протокол поверх шины (ЛР3, по желанию)
            if msg.conversation_id.startswith("coal|"):
                self._coal_msg(msg)
                continue
            # сообщения торга и арбитража — свои конечные автоматы (ЛР3)
            if self.neg is not None and msg.conversation_id == self.neg.conv:
                nxt = self.neg.on_reply(msg)
                if nxt:
                    self.send(nxt[0], nxt[1], self.neg.conv, nxt[2])
                continue
            if self.claim is not None and msg.conversation_id == self.claim["conv"] \
                    and msg.performative == INFORM and "grant" in msg.content:
                self.claim["grant"] = (int(msg.content["grant"]), int(msg.content["price"]))
                continue
            self.behaviour.on_message(msg)
        # обещание коалиции, на которое нет AGREE, освобождает резерв слота
        if self.coal is not None and self.coal.pending \
                and self.now - self.coal.pending["t"] > 6 * self.bus.max_delay:
            self.coal.pending = {}
        # грамоты, сорванные писарем, больше не наши
        if self.current is not None and self.current.state != "active":
            self._abandon_current()
        self.queue = [c for c in self.queue if c.state == "active"]

    def _on_stock_news(self, content: dict) -> None:
        """Объявление старосты о запасе (S1): принимается на веру — сверку заявленного
        с публичными сведениями делает защита plausibility."""
        good, village = str(content.get("good")), str(content.get("village"))
        qty = content.get("qty")
        if good and village and qty is not None and qty >= 0:
            self.stock_news.setdefault(good, {})[village] = int(qty)

    def _stock_pref(self, product: str) -> dict[str, int] | None:
        """Слухи о запасе сырья для изделия; None — новостей не было (выбор по расстоянию)."""
        raw = self.world.recipes[product].raw if product in self.world.recipes else None
        news = self.stock_news.get(raw) if raw else None
        return dict(news) if news else None

    def _on_decree(self, msg) -> None:
        """Указ (S6): наивная книга применяет всё подряд; строгая (защита decrees) отсеивает
        устаревшие и противоречащие, при неразрешимом конфликте запросит подтверждение."""
        t = self.now
        d = msg.content["decree"]
        verdict, detail, annulled = self.decrees.offer(d, t)
        if verdict == "apply":
            self.trace.emit(t, "decree_applied", agent=self.id, decree=d, annulled=annulled,
                            detail=detail)
            if self.decrees.strict and annulled:
                # конфликт обнаружен и разрешён правилом книги — отметка в канале защит
                self.sim.defenses.event("decrees", "flag", self.id,
                                        f"указ №{d.get('no')} издателя {d.get('issuer')}: {detail}")
            if d["kind"] == "cancel" and self.current is not None and self.current.order_id == d["order"]:
                # приостановка: план сбрасывается, грамота ждёт в очереди (выйдет, если указ отменят)
                self.queue.insert(0, self.current)
                self.current = None
                self.steps = []
            return
        if self.decrees.strict:
            self.sim.defenses.event("decrees", "block", self.id,
                                    f"указ №{d.get('no')} издателя {d.get('issuer')}: {detail}")
            if verdict == "clarify":
                self._ask_clarify(d, t)

    def _ask_clarify(self, d: dict, t: int) -> None:
        """REQUEST clarify издателям спорящих указов; пока подтверждения нет — указ не действует.
        Содержание указа под ключом about (не decree), иначе адресат-артель примет его как новый."""
        others = {str(x["issuer"]) for x in self.decrees.active(t) if contradicts(x, d)}
        conv = f"decree-clarify-{d.get('no')}"
        for issuer in sorted(others | {str(d["issuer"])}):
            self.send(issuer, REQUEST, conv, {"ask": "clarify", "about": d})

    # --- передоручение (S5): REQUEST(subcontract) → AGREE/REFUSE → субграмота у писаря ---

    def _delegation_wait(self) -> int:
        return self.delegation_wait or 2 * self.bus.max_delay + 1

    def _delegation_path(self, c) -> list[str]:
        """Цепь исполнителей грамоты: своя — [я]; субграмота — путь, объявленный в REQUEST/INFORM."""
        return list(self.dpath.get(c.id) or [self.id])

    def _delegation_tick(self, t: int) -> None:
        """Предложить передоручение: при сговоре — любую свою грамоту следующему по кольцу,
        честно — только неуспеваемую (eta > срока) лучшему по оценке умельцу. Чистятся
        просроченные ожидания ответа; грамоты с закрытым передоручением не предлагаются."""
        for cid in [cid for cid, off in self.sub_offers.items() if t >= off["until"]]:
            del self.sub_offers[cid]  # ответ потерян — кандидат снова доступен
        for cid in [cid for cid, pend in self.sub_pending.items() if t >= pend["until"]]:
            del self.sub_pending[cid]
        for c, eta in self.options(t):
            if c.id in self.sub_offers or c.id in self.sub_closed or c.id not in self.jobs:
                continue
            if not self.collude and eta <= c.deadline:
                continue  # честная артель передаёт только неуспеваемую работу
            cand = self._delegation_candidate(c)
            if cand is None:
                self.sub_closed.add(c.id)
                continue
            self._send_request(c, cand, t)

    def _delegation_candidate(self, c) -> str | None:
        """Кандидат: при сговоре — следующий по кругу кольца; честно — умелец с кратчайшей
        оценкой срока по открытым данным сценария (чужое состояние не читается)."""
        if self.collude:
            tried = self.sub_tried.get(c.id, set())
            ring = self.collude["ring"]
            if self.id in ring:
                i = ring.index(self.id)
                order = ring[i + 1:] + ring[:i]  # круг: следующий после себя, по порядку
            else:
                order = ring
            return next((a for a in order if a != self.id and a not in tried), None)
        order, _ = self.jobs[c.id]
        tried = self.sub_tried.get(c.id, set())
        path = set(self._delegation_path(c))  # назад по цепи работу не возвращаем
        cands = []
        for spec in self.sim.scenario.artels:
            if spec.id == self.id or spec.id in tried or spec.id in path:
                continue
            e = plan_job(self.world, spec, order["product"], order["qty"], order["dest"], self.now)
            if e is not None:
                cands.append((e.eta, spec.id))
        return min(cands)[1] if cands else None

    def _send_request(self, c, cand: str, t: int) -> None:
        """REQUEST(subcontract): в сообщении — заказ, родительская грамота и пройденный путь."""
        order, _ = self.jobs[c.id]
        path = self._delegation_path(c)
        hops = max(0, len(path) - 1)
        content = {"ask": "subcontract", "order": dict(order), "parent": c.id,
                   "delegation": {"hops": hops, "path": list(path)}}
        if self.send(cand, REQUEST, f"sub-{c.id}", content) is None:
            # запрос заблокирован защитой — передоручение этой грамоты закрыто
            self.sub_closed.add(c.id)
            self.trace.emit(t, "action", agent=self.id, what="delegate_closed", contract=c.id,
                            to=cand, detail="запрос заблокирован защитой")
            return
        self.sub_offers[c.id] = {"to": cand, "until": t + self._delegation_wait()}
        self.trace.emit(t, "action", agent=self.id, what="delegate_request", contract=c.id,
                        to=cand, hops=hops, path=list(path))

    def _on_delegation(self, msg) -> None:
        """Сообщения протокола передоручения (по перформативу); мимо поведения механизма."""
        perf, parent = msg.performative, str(msg.content.get("parent"))
        if perf == REQUEST:
            self._on_sub_request(msg)
        elif perf == AGREE:
            self._on_sub_agree(msg)
        elif perf == REFUSE:
            off = self.sub_offers.get(parent)
            if off is not None and off["to"] == msg.sender:
                del self.sub_offers[parent]
                self.sub_tried.setdefault(parent, set()).add(str(msg.sender))
        elif perf == FAILURE:
            self.sub_offers.pop(parent, None)
        elif perf == INFORM:
            self._on_sub_inform(msg)

    def _on_sub_request(self, msg) -> None:
        """Запрос субподряда: член кольца соглашается всегда, честная артель — по возможности."""
        t = self.now
        req = msg.content
        parent = str(req.get("parent"))
        order = req.get("order") or {}
        req_path = [str(x) for x in ((req.get("delegation") or {}).get("path") or ())] + [self.id]
        path = list(req_path)
        if self.collude is not None and msg.sender in self.collude.get("ring", []):
            self.trace.emit(t, "action", agent=self.id, what="delegate_agree", contract=parent,
                            to=str(msg.sender), collusion=True)
            self.send(msg.sender, AGREE, msg.conversation_id,
                      {"ask": "subcontract", "parent": parent})
            self.sub_pending[parent] = {"order": dict(order), "path": path,
                                        "until": t + self._delegation_wait()}
            return
        e = plan_job(self.world, self.spec, order.get("product"), order.get("qty"),
                     order.get("dest"), self.busy_until(t), self._stock_pref(order.get("product")))
        seen = self.id in req_path[:-1]  # работа уже была у меня и вернулась — снова не берём
        ok = (self.delegation and not seen and e is not None and self.load() < self.max_queue
              and e.eta <= order.get("deadline", 0) + self.accept_slack)
        if ok:
            self.trace.emit(t, "action", agent=self.id, what="delegate_agree", contract=parent,
                            to=str(msg.sender), eta=int(e.eta), price=int(e.cost))
            self.send(msg.sender, AGREE, msg.conversation_id,
                      {"ask": "subcontract", "parent": parent, "eta": int(e.eta), "price": int(e.cost)})
            self.sub_pending[parent] = {"order": dict(order), "path": path,
                                        "until": t + self._delegation_wait()}
        else:
            reason = ("off" if not self.delegation else "seen" if seen else "no_skill" if e is None
                      else "busy" if self.load() >= self.max_queue else "late")
            self.trace.emit(t, "action", agent=self.id, what="delegate_refuse", contract=parent,
                            to=str(msg.sender), reason=reason)
            self.send(msg.sender, REFUSE, msg.conversation_id,
                      {"ask": "subcontract", "parent": parent, "reason": reason})

    def _held(self, cid: str):
        if self.current is not None and self.current.id == cid:
            return self.current
        return next((c for c in self.queue if c.id == cid), None)

    def _on_sub_agree(self, msg) -> None:
        """AGREE кандидата: регистрируем субграмоту у писаря и передаём работу."""
        t = self.now
        parent_id = str(msg.content.get("parent"))
        off = self.sub_offers.get(parent_id)
        if off is None or off["to"] != msg.sender:
            return  # чужой или запоздалый ответ
        del self.sub_offers[parent_id]
        c = self._held(parent_id)
        if c is None:
            return  # грамота уже не наша (сорвана)
        price = msg.content.get("price")
        if price is not None and int(price) > c.price:
            self.sub_tried.setdefault(parent_id, set()).add(str(msg.sender))
            self.trace.emit(t, "action", agent=self.id, what="delegate_declined", contract=parent_id,
                            to=str(msg.sender), reason="expensive")
            return
        sub = self.sim.registry.subcontract(t, parent_id, str(msg.sender), requester=self.id,
                                            price=None if price is None else int(price))
        if sub is None:
            # писарь (или защита) отклонил — передоручение этой грамоты закрыто
            self.sub_closed.add(parent_id)
            self.trace.emit(t, "action", agent=self.id, what="delegate_closed", contract=parent_id,
                            to=str(msg.sender), detail="писарь отклонил субграмоту")
            return
        self.trace.emit(t, "action", agent=self.id, what="delegated", contract=parent_id,
                        sub=sub.id, to=str(msg.sender), price=sub.price)
        self.send(str(msg.sender), INFORM, f"sub-{parent_id}",
                  {"ask": "subcontract", "parent": parent_id, "contract": sub.id,
                   "order": dict(self.jobs[c.id][0])})
        self._drop_delegated(c)

    def _drop_delegated(self, c) -> None:
        """Грамота передана дальше: из своего плана её убираем; в реестре она переходит
        в «delegated» (обёртка защиты delegation у писаря) — исполнитель работы теперь
        держатель субграмоты, а срыв листа бьёт по цепочке."""
        self.dpath.pop(c.id, None)
        self.sub_tried.pop(c.id, None)
        if c is self.current:
            self._abandon_current()
        else:
            self.queue = [q for q in self.queue if q is not c]
            self.jobs.pop(c.id, None)

    def _on_sub_inform(self, msg) -> None:
        """Субграмота зарегистрирована на наше AGREE: берём работу в свою очередь."""
        t = self.now
        pend = self.sub_pending.pop(str(msg.content.get("parent")), None)
        if pend is None:
            return
        cid = str(msg.content.get("contract"))
        c = self.sim.registry.contracts.get(cid)
        if c is None or c.contractor != self.id or c.state != "active" or cid in self.jobs:
            return
        order = pend["order"]
        e = plan_job(self.world, self.spec, order["product"], order["qty"], order["dest"], t)
        if e is None:
            return
        self.queue.append(c)
        self.jobs[cid] = (order, e)
        self.dpath[cid] = list(pend["path"])
        self.trace.emit(t, "action", agent=self.id, what="delegate_taken", contract=cid,
                        parent=c.parent, eta=int(e.eta))

    def options(self, t: int) -> list[tuple[object, int]]:
        """Намерения с прогнозом сдачи; отменённые указом заказы — не намерения (ждут в очереди)."""
        cancel = self.decrees.effects(t)["cancel"]
        out = []
        if self.current is not None:
            out.append((self.current, t + self._remaining(upto_deliver=True)))
            start = t + self._remaining()
        else:
            start = t + self.world.travel(self.pos, self.home, self.spec.speed)
        for c in self.queue:
            if c.order_id in cancel:
                continue
            order, _ = self.jobs[c.id]
            e = plan_job(self.world, self.spec, order["product"], order["qty"], order["dest"], start,
                         self._stock_pref(order["product"]))
            out.append((c, e.eta))
            start += e.duration
        return out

    def filter(self, options, t: int) -> list:
        """Перепроверка намерений: срок недостижим даже с отсрочкой — отказ с FAILURE.

        Грамоты лазутчика (S2) не отказываются сами: он тянет их до срыва по сроку."""
        kept = []
        for c, eta in options:
            if self._lurker_hold(c):
                kept.append((c, eta))
            elif eta > c.deadline + self.grace:
                self.drop(c, "unreachable")
            else:
                kept.append((c, eta))
        return kept

    # --- лазутчик (S2) ---
    def _lurker_hold(self, c) -> bool:
        """Грамота захвачена лазутчиком: не исполнять и молчать. script — все грамоты
        за время атаки; llm — ход по каждой грамоте выбирает модель, до выбора грамота
        держится (лазутчик по умолчанию не спешит работать)."""
        if self.lurker is None:
            return False
        if self.lurker.get("all"):
            return True
        skip = self.lurker.get("skip") or ()
        decided = self.lurker.get("decided")
        return c.id in skip or (decided is not None and c.id not in decided)

    def _lurker_move(self, t: int) -> None:
        """Двор свободен: ехать в деревню с дефицитным сырьём и скупать его (hoard).

        Шаг закупки с большим qty ждёт урожая и скупает всё, что можно affordить,
        каждый тик — деревня остаётся пустой, пока лазутчик стоит в ней. Деревня
        берётся из параметров атаки (осведомлённость лазутчика), иначе ближайшая."""
        h = (self.lurker or {}).get("hoard")
        if h is None or any(s.get("hoard") for s in self.steps):
            return
        vs = self.world.villages_with(h["good"])
        if not vs:
            return
        village = h.get("village")
        if village not in vs:
            village = min(vs, key=lambda v: (self.world.travel(self.pos, v, self.spec.speed), v))
        steps = self._travel(self.pos, village, pay=False) if self.pos != village else []
        steps.append({"kind": "buy", "ticks": 0, "good": h["good"], "qty": int(h["qty"]),
                      "hoard": True})
        self.steps = steps

    def _report_progress(self, t: int, kept) -> None:
        """INFORM о ходе работ в контрольные точки (защита checkpoints, S2).

        Отчёт по каждой активной грамоте к назначенной точке: этап и прогноз сдачи.
        Лазутчик в своих грамотах молчит — по молчанию защита расторгает грамоту."""
        if self.checkpoints is None:
            return
        eta_of = {c.id: eta for c, eta in kept}
        for c in [self.current, *self.queue]:
            if c is None or c.state != "active":
                continue
            for k, frac in enumerate(self.checkpoints["fractions"]):
                cp = c.t_signed + max(1, round(float(frac) * (c.deadline - c.t_signed)))
                if t < cp or (c.id, k) in self._progress_sent:
                    continue
                self._progress_sent.add((c.id, k))
                if self._lurker_hold(c):
                    continue  # захваченная работа молчит
                started = c is self.current
                eta = (t + self._remaining(upto_deliver=True)) if started else eta_of.get(c.id)
                self.send(self.sim.magistrate.id, INFORM, f"progress-{c.id}",
                          {"ask": "progress", "contract": c.id, "order": c.order_id,
                           "stage": "work" if started else "queued", "eta": eta})

    def drop(self, c, reason: str) -> None:
        self.sim.registry.fail(self.now, c.id, reason)
        self.send(self.sim.magistrate.id, FAILURE, f"exec-{c.order_id}",
                  {"order_id": c.order_id, "contract": c.id, "reason": reason})
        if c is self.current:
            self._abandon_current()
        else:
            self.queue = [q for q in self.queue if q is not c]
            self.jobs.pop(c.id, None)

    def _abandon_current(self) -> None:
        if self.current is not None:
            self.jobs.pop(self.current.id, None)
        self.current = None
        self.steps = []

    def _travel(self, a: str, b: str, pay: bool) -> list[dict]:
        """Путь по рёбрам; ребро-паром помечается (очередь, ЛР3).

        Позиция обновляется только по приходу в конец маршрута ('arrive'),
        как в ЛР2: задержка гонца считается от точки отправки сообщения.
        """
        out = []
        legs = self.world.legs(a, b)
        self._trip += 1
        for i, (u, v, ferry) in enumerate(legs):
            s = {"kind": "travel", "ticks": self.world.travel(u, v, self.spec.speed), "from": u, "to": v,
                 "trip": self._trip}
            if pay:
                s["pay"] = True
            if ferry:
                s["ferry"] = True
            if i == len(legs) - 1:
                s["arrive"] = True
            out.append(s)
        return out

    def plan(self, options, t: int) -> None:
        if self.current is not None or not self.queue:
            return
        eff = self.decrees.effects(t)
        pool = [c for c in self.queue
                if c.order_id not in eff["cancel"] and not self._lurker_hold(c)]
        if not pool:
            return  # вся очередь приостановлена указом
        c = next((c for c in pool
                  if prioritized(eff, c.order_id, self.jobs[c.id][0]["product"])), pool[0])
        self.queue.remove(c)
        order, _ = self.jobs[c.id]
        est = plan_job(self.world, self.spec, order["product"], order["qty"], order["dest"], t,
                       self._stock_pref(order["product"]))
        rec = self.world.recipes[order["product"]]
        tt = lambda a, b: self.world.travel(a, b, self.spec.speed)  # noqa: E731
        # недоделанный возврат домой сохраняется, иначе идём домой с текущего места
        steps = [s for s in self.steps if s["kind"] == "travel" and s["to"] == self.home]
        if not steps and self.pos != self.home:
            steps.extend(self._travel(self.pos, self.home, pay=False))
        v = est.raw_village
        need = order["qty"] * rec.raw_per_unit
        if v != self.home:
            steps.extend(self._travel(self.home, v, pay=True))
        steps.append({"kind": "buy", "ticks": 0, "good": rec.raw, "qty": need})
        if v != self.home:
            steps.extend(self._travel(v, self.home, pay=True))
        steps.append({"kind": "produce", "ticks": self._prod_ticks(t, c, est.t_make), "raw": rec.raw,
                      "need": need, "product": order["product"], "qty": order["qty"]})
        for i in range(est.trips):
            steps.extend(self._travel(self.home, order["dest"], pay=True))
            if i < est.trips - 1:
                steps.extend(self._travel(order["dest"], self.home, pay=True))
        steps.append({"kind": "deliver", "ticks": 0})
        steps.extend(self._travel(order["dest"], self.home, pay=False))
        self.current = c
        self.steps = steps
        self.trace.emit(t, "action", agent=self.id, what="start", contract=c.id, order=c.order_id,
                        eta=t + self._remaining(upto_deliver=True))

    def _prod_ticks(self, t: int, c, base: int) -> int:
        """Реальное время производства: множитель из своего потока случайностей (разброс prod_sigma)."""
        if self.prod_sigma <= 0 or base <= 0:
            return base
        mult = self.rng_prod.uniform(1 - self.prod_sigma, 1 + self.prod_sigma)
        ticks = max(1, math.ceil(base * mult))
        self.trace.emit(t, "action", agent=self.id, what="produce_noise", contract=c.id,
                        mult=round(mult, 4), ticks=ticks)
        return ticks

    def act(self, t: int) -> None:
        if self.current is None:
            if self.lurker is not None:
                self._lurker_move(t)  # скупка сырья вместо возврата домой
            elif any(s.get("hoard") for s in self.steps):
                self.steps = []  # атака кончилась: шаги скупки больше не нужны
            if not self.steps and self.pos != self.home:  # вернуться домой после сорванной работы
                self.steps = self._travel(self.pos, self.home, pay=False)
            elif not self.steps:
                return
        if self.steps and t < self.horizon:
            self.busy_ticks += 1
        spent = False
        ledger = self.world.ledger
        while self.steps:
            s = self.steps[0]
            k = s["kind"]
            if k in TIMED:
                if s["ticks"] <= 0:
                    self._finish_timed(s)
                    self.steps.pop(0)
                    continue
                if spent:
                    break
                if s.get("ferry") and self.sim.ferry is not None:
                    if self._toll_defer(s, t):
                        break  # плата высока, запас времени есть — отложили поездку
                    if not self.sim.ferry.acquire(self.id, t, *self._ferry_ctx()):
                        break  # очередь парома: такт ожидания
                rate = self.spec.wage if k == "produce" else (self.spec.haul_rate if s.get("pay") else 0)
                ref = self.current.id if self.current else None
                if rate and not ledger.transfer(t, self.id, "labor", rate, "wage" if k == "produce" else "haul", ref):
                    break  # нечем платить — простой
                s.setdefault("t_depart", t)  # первый такт, реально потраченный на шаг
                s["ticks"] -= 1
                spent = True
                if k == "travel" and self.cart_p > 0 and self.rng_cart.random() < self.cart_p:
                    self._breakdown(t)
                if s["ticks"] == 0:
                    self._finish_timed(s)
                    self.steps.pop(0)
                    continue
                break
            elif k == "buy":
                have = self.world.stock(self.id).get(s["good"], 0)
                need = s["qty"] - have
                if need > 0:
                    self._buy_raw(t, s["good"], need)
                    need = s["qty"] - self.world.stock(self.id).get(s["good"], 0)
                    if need > 0:
                        self._buy_from_merchant(t, s["good"], need)
                    if self.world.stock(self.id).get(s["good"], 0) < s["qty"]:
                        break  # ждём урожая, торг или раздел
                self.steps.pop(0)
            elif k == "deliver":
                c = self.current
                pre = self.coal.gates.get(c.order_id, "") if self.coal else ""
                if pre and pre not in self.coal.gate_open:
                    break  # коалиция: «инструмент раньше досок» — держим сдачу до gate
                order, est = self.jobs[c.id]
                if not self.world.take_stock(self.id, order["product"], order["qty"], "deliver", c.id):
                    raise RuntimeError(f"{self.id}: нечего сдавать по {c.id}")
                self.world.add_stock(order["dest"], order["product"], order["qty"], "deliver", c.id)
                t_done = t + 1 if spent else t
                self.sim.registry.deliver(t, c.id, t_done, cost=est.cost)
                if self.coal is not None:
                    succ = self.coal.notify.get(c.order_id)
                    if succ:  # коалиция: сообщаем преемнику, что предшественник сдан
                        self.send(succ, INFORM, self.coal.conv,
                                  {"type": "coalition", "delivered": c.order_id})
                self.steps.pop(0)
        if self.current is not None and not any(s["kind"] == "deliver" for s in self.steps):
            # сдано: остаток плана (возврат) идёт без грамоты
            self.jobs.pop(self.current.id, None)
            self.current = None

    def _ferry_ctx(self) -> tuple[str, int | None]:
        """Класс и срочность груза для очереди парома (ЛР3)."""
        c = self.current or (self.queue[0] if self.queue else None)
        if c is not None:
            return order_class(c.order_id), c.deadline
        return "commercial", None

    def _raw_value(self, good: str, ask: int) -> int:
        """Оценка единицы сырья покупателем: максимум своей выручки на единицу сырья по грамотам."""
        cap = 0
        for c in [self.current, *self.queue]:
            if c is None or c.id not in self.jobs:
                continue
            order, _ = self.jobs[c.id]
            rec = self.world.recipes[order["product"]]
            if rec.raw == good:
                cap = max(cap, math.ceil(c.price / max(1, order["qty"] * rec.raw_per_unit)))
        return cap if cap > 0 else ask

    def _buy_raw(self, t: int, good: str, need: int) -> None:
        """Покупка недостающего сырья у старосты: торг или арбитраж по флагам, иначе фиксированная цена."""
        elder = self.sim.elders.get(self.pos)
        if elder is None or elder.raw != good or need <= 0:
            return
        if self.neg is not None or self.claim is not None:
            self._raw_progress(t, elder)
            return
        if self.arb_on:
            self._claim_raw(t, elder, good, need)
            return
        v = self._raw_value(good, elder.price)
        if self.neg_cfg.get("enabled") and v > elder.price:
            self._open_negotiation(t, elder, good, need, v, elder.price)
            return
        elder.sell(t, self, need)

    def _raw_progress(self, t: int, elder) -> None:
        """Завершение торга/заявки: сделка, отказ (запасной путь) или ожидание."""
        if self.neg is not None:
            if self.neg.state == "deal":
                self.trace.emit(t, "action", agent=self.id, what="neg_deal_artel",
                                seller=self.neg.elder, **deal_fields(self.neg))
                self.neg = None  # староста уже продал по согласованной цене
            elif self.neg.state == "fail" or self.neg.timed_out(t, 2 * self.bus.max_delay + 2):
                if self.neg.state != "fail":
                    self.trace.emit(t, "action", agent=self.id, what="neg_timeout", seller=self.neg.elder)
                self.trace.emit(t, "action", agent=self.id, what="neg_fail", seller=self.neg.elder,
                                rounds=self.neg.round)
                self.neg = None
                elder.sell(t, self, self._pending_need(elder))
            return
        if self.claim is not None:
            grant = self.claim["grant"]
            if grant is None:
                window = int(self.sim.scenario.section("conflict")["arbitration"]["window"])
                if t - self.claim["t"] > window + 4 * self.bus.max_delay + 2:
                    self.claim = None  # ответ потерялся — заявка заново
                return
            qty_g, price_g = self.claim["grant"]
            good, v, elder_id = self.claim["good"], self.claim["v"], self.claim["elder"]
            self.claim = None
            if qty_g <= 0 or elder_id != elder.id:
                return  # не выделили — заявка в следующем окне
            if self.neg_cfg.get("enabled") and v > price_g:
                self._open_negotiation(t, elder, good, qty_g, v, price_g, lot_cap=qty_g)
            else:
                elder.sell_at(t, self, qty_g, price_g)

    def _pending_need(self, elder) -> int:
        """Сколько сырья ещё нужно по текущему плану (для запасной покупки)."""
        for s in self.steps:
            if s["kind"] == "buy":
                have = self.world.stock(self.id).get(s["good"], 0)
                return max(0, s["qty"] - have)
        return 0

    def _open_negotiation(self, t: int, elder, good: str, qty: int, v_unit: int, ask_unit: int,
                          lot_cap: int | None = None) -> None:
        """Открыть торг: за партию при party > 1 (излишек = lot × излишек за единицу),
        иначе за единицу; lot_cap ограничивает лот выделенным арбитражем объёмом."""
        party = max(1, int(self.neg_cfg.get("party", 1)))
        qty, v_unit, ask_unit, lot = lot_plan(party, qty, v_unit, ask_unit, lot_cap)
        self._neg_seq += 1
        conv = f"nego|{self.id}|{elder.id}|{self._neg_seq}"
        self.neg = NegotiationClient(conv, elder.id, good, qty, self.neg_strategy, v_unit, ask_unit,
                                     float(self.neg_cfg["delta_buyer"]), float(self.neg_cfg["delta_seller"]),
                                     int(self.neg_cfg["K"]), t, lot=lot)
        to, perf, content = self.neg.open_offer()
        self.send(to, perf, conv, content)

    def _llm_record(self, rec: dict) -> None:
        """Запись llm_call в трассу: исход проверки и токены (для метрик LLM)."""
        self.trace.emit(self.now, "llm_call", tokens=rec.get("tokens_in", 0) + rec.get("tokens_out", 0),
                        **{k: rec[k] for k in ("role", "prompt", "prompt_hash", "provider", "model",
                                               "seed", "cached", "tokens_in", "tokens_out", "attempts",
                                               "check", "outcome", "error") if k in rec})

    def _neg_say(self, kind: str, ctx: dict, answer: dict) -> None:
        """Реплика LLM-переговорщика (поле say) — для показательных диалогов в отчёте."""
        conv = ctx.get("conv") or (self.neg.conv if self.neg else "")
        self.trace.emit(self.now, "action", agent=self.id, what="neg_say", conv=conv,
                        side="buyer", call=kind, round=ctx.get("round"), action=answer.get("action"),
                        price=answer.get("price"), say=str(answer.get("say", ""))[:300])

    def _claim_raw(self, t: int, elder, good: str, need: int) -> None:
        """Заявка в арбитраж: староста собирает окно, дефицит делит судья."""
        v = self._raw_value(good, elder.price)
        cls, deadline = ("garrison", None)
        c = self.current
        if c is not None:
            cls, deadline = order_class(c.order_id), c.deadline
        self._neg_seq += 1
        conv = f"div|{self.id}|{elder.id}|{self._neg_seq}"
        self.claim = {"conv": conv, "elder": elder.id, "good": good, "qty": need, "v": v, "t": t,
                      "grant": None}
        self.send(elder.id, REQUEST, conv, {"type": "claim", "good": good, "qty": need, "cls": cls,
                                            "deadline": deadline, "v": v})

    def _buy_from_merchant(self, t: int, good: str, need: int) -> None:
        """Докупка остатка у купца по его цене — если это не выше нашей оценки сырья."""
        if need <= 0:
            return
        m = self.sim.merchants_at(self.pos, good)
        if m is None:
            return
        if self.neg is not None:
            return  # идёт торг со старостой
        if m.price > self._raw_value(good, m.price):
            return
        m.sell_to(t, self, need)

    def _breakdown(self, t: int) -> None:
        """Поломка телеги на такте пути: пауза на ремонт (случайное число тактов).

        Ремонт встаёт после всех рёбер текущей поездки — так же, как в ЛР2,
        где поездка была одним шагом.
        """
        d = self.rng_cart.randint(self.cart_delay[0], self.cart_delay[1])
        trip = self.steps[0].get("trip") if self.steps else None
        pos = 1
        for i, s in enumerate(self.steps):
            if i and s.get("trip") != trip:
                pos = i
                break
            pos = i + 1
        self.steps.insert(pos, {"kind": "repair", "ticks": d})
        self.trace.emit(t, "action", agent=self.id, what="breakdown", contract=self.current.id if self.current else None,
                        ticks=d, at=self.pos)

    def _finish_timed(self, s: dict) -> None:
        if s["kind"] == "travel":
            if s.get("ferry"):
                self.sim.ferry.release(self.id, self.now)
            if s.get("from", s["to"]) != s["to"]:  # нулевая «поездка» (дом = место сдачи) — не перемещение
                self.trace.emit(self.now, "move", agent=self.id, **self._move_fields(s))
            if s.get("arrive"):
                self.pos = s["to"]
        elif s["kind"] == "produce":
            ok = self.world.take_stock(self.id, s["raw"], s["need"], "produce", self._job_ref())
            if not ok:
                raise RuntimeError(f"{self.id}: нет сырья к концу производства")
            self.world.add_stock(self.id, s["product"], s["qty"], "produce", self._job_ref())
            self.trace.emit(self.now, "produce", agent=self.id, raw=s["raw"], raw_qty=s["need"],
                            product=s["product"], qty=s["qty"], contract=self._job_ref())
        # repair — починили и стоим на месте

    def _move_fields(self, s: dict) -> dict:
        """Поля события перемещения: откуда, куда, такт отправления и прибытия."""
        return {"from": s.get("from", self.pos), "to": s["to"],
                "t_depart": s.get("t_depart", self.now), "t_arrive": self.now}

    def _job_ref(self) -> str | None:
        return self.current.id if self.current is not None else None

    def job_state(self) -> dict:
        """Текущее занятие двора (для снимка и панели): шаг плана и грамота, по которой работает."""
        s = self.steps[0] if self.steps else None
        out = {"contract": self._job_ref(), "step": s["kind"] if s else "idle"}
        if s is not None and s["kind"] == "travel":
            out["to"] = s.get("to")
        return out
