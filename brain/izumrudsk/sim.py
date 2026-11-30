"""Симуляция: сборка мира и агентов, цикл тиков, run(scenario, mechanism, seed) → RunResult.

Запуск: uv run python -m izumrudsk.sim --scenario scenarios/fair_small.json --mechanism cnp --seed 1
ЛР3: при включённых флагах conflict добавляются паром, гарнизон, купцы, судья, стража,
переговоры, арбитраж, нормы и репутация; по умолчанию всё выключено (ЛР2 без изменений).
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from dataclasses import dataclass

from . import __version__
from .adversary import AttackManager
from .agents.artel import Artel, plan_job
from .agents.bidding import make_strategy
from .agents.elder import Elder
from .agents.guard import Guard
from .agents.judge import Judge
from .agents.magistrate import Magistrate
from .agents.merchant import Merchant
from .bus import Bus
from .config import Scenario, load_scenario
from .mechanisms.allocation import make_mechanism
from .mechanisms.conflict import RUMOR
from .mechanisms.conflict.norms import NormBase
from .mechanisms.conflict.priority import Ferry
from .mechanisms.conflict.reputation import CentralLedger, GossipLedger, gossip_weight
from .mechanisms.defense import DefensesManager, Sealer
from .metrics import compute
from .model import Order
from .registry import ESCROW, TREASURY, Registry, Treasurer
from .trace import Trace
from .world import World


@dataclass
class RunResult:
    metrics: dict
    events: list[dict]
    t_end: int


class Simulation:
    def __init__(self, scenario: Scenario, mechanism: str, seed: int, trace_path=None):
        self.scenario = scenario
        self.seed = int(seed)
        self.mechanism_name = mechanism
        self.t = 0
        self.trace = Trace(trace_path)
        # Один сид; именованные потоки, чтобы поток заказов не зависел от механизма
        self.rng = random.Random(self.seed)
        self.rng_bus = random.Random(f"{self.seed}:bus")
        self.rng_mechanism = random.Random(f"{self.seed}:mechanism")
        self.rng_cart = random.Random(f"{self.seed}:cart")  # поломки телег
        self.rng_prod = random.Random(f"{self.seed}:prod")  # разброс времени производства
        self.world = World(scenario, self.seed, self.trace)
        data = scenario.data
        self.bus = Bus(self.world, self.trace, self.rng_bus, data["bus"], mechanism)
        led = self.world.ledger
        led.open(0, TREASURY, int(data["treasury"]))
        led.open(0, ESCROW, 0)
        led.open(0, "labor", 0)
        self.treasurer = Treasurer(led)
        self.magistrate = Magistrate(self, data["magistrate"].get("silent"))
        cc = data["contracts"]
        # защита seals: писарь ставит HMAC-печать тем же секретом, что проверяют защит
        scfg = data.get("defenses", {}).get("seals")
        secret = scfg.get("secret") if isinstance(scfg, dict) else None
        if scfg and not secret:
            raise ValueError("защита seals: нужен secret писаря")
        sealer = Sealer(str(secret).encode("utf-8")) if secret else None
        self.registry = Registry(self.world.orders, self.treasurer, self.trace, self.magistrate.id,
                                 cc["grace"], cc["forfeit_frac"], sealer=sealer,
                                 allow_subcontract=bool(cc.get("allow_subcontract", True)))
        vil = data["villages"]
        per = vil.get("per_village", {})
        self.elders: dict[str, Elder] = {}
        for p in scenario.places:
            if p.kind == "village" and p.raw:
                cfg = {**vil, **per.get(p.id, {})}
                el = Elder(p.id, self, cfg["harvest"], cfg["cap"], cfg["stock0"])
                led.open(0, el.wallet, 0)
                self.elders[p.id] = el
        strategies = self._assign_strategies()
        self.artels: list[Artel] = []
        for spec in scenario.artels:
            led.open(0, spec.id, spec.money)
            strat = make_strategy(strategies[spec.id], data["strategies"],
                                  artel_id=spec.id, trace=self.trace)
            self.artels.append(Artel(spec, self, strat, cc["grace"], scenario.horizon,
                                     cc.get("accept_slack", 0)))
        self.magistrate.artel_ids = [a.id for a in self.artels]
        self.facilities: list = []
        self.mechanism = make_mechanism(mechanism, data["mechanisms"].get(mechanism, {}))
        # --- ЛР3: механизмы конфликта (по флагам, по умолчанию выключены) ---
        cf = data["conflict"]
        self.conflict = cf
        self._poll_idx = 0
        self.ferry = None
        if scenario.roads and any(r.capacity for r in scenario.roads):
            edge = next((r.a, r.b) for r in scenario.roads if r.capacity)
            self.ferry = Ferry(self.world, self.trace, edge,
                               bool(cf["priority"]["enabled"]),
                               cf["norms"] if cf["norms"]["enabled"] else None,
                               cf["priority"]["yield_min_slack"])
        self.merchants: list[Merchant] = []
        grain_vills = sorted(v for v, el in self.elders.items() if el.raw == "grain")
        for i in range(int(cf["merchants"])):
            if not grain_vills:
                break
            mid = f"m{i + 1}"
            led.open(0, mid, int(cf["merchant"]["money"]))
            self.merchants.append(Merchant(mid, self, grain_vills[i % len(grain_vills)],
                                           cf["merchant"], cf["negotiation"]))
        self.judge = None
        if cf["norms"]["enabled"] or cf["arbitration"]["enabled"]:
            self.judge = Judge(self, NormBase(cf["norms"]) if cf["norms"]["enabled"] else None)
        self.guard = None
        if cf["norms"]["enabled"]:
            route = sorted(self.elders)
            if self.ferry is not None:
                route += [x for x in self.ferry.edge if x != self.world.city]
            self.guard = Guard(self, sorted(set(route)), cf["norms"])
        # репутация
        self.rep_cfg = cf["reputation"]
        self.rep_mode = str(self.rep_cfg["mode"])
        self.rep_central = None
        self.review_filter = None  # фильтр отзывов (ЛР4, защита robust_rep)
        self.gossip: dict[str, GossipLedger] = {}
        if self.rep_mode == "central":
            self.rep_central = CentralLedger(float(self.rep_cfg["lambda"]))
        elif self.rep_mode == "gossip":
            lam = float(self.rep_cfg["lambda"])
            members = ["magistrate", self.judge.id if self.judge else None, self.guard.id if self.guard else None]
            members += [e.id for e in self.elders.values()] + [m.id for m in self.merchants] \
                + [a.id for a in self.artels]
            self.gossip = {m: GossipLedger(lam) for m in members if m}
        # оппортунисты
        opp_share = float(cf["opportunists"])
        self.opportunists: list[str] = []
        if opp_share > 0:
            rng_op = random.Random(f"{self.seed}:opportunists")
            k = min(len(self.artels), round(opp_share * len(self.artels)))
            self.opportunists = sorted(rng_op.sample([a.id for a in self.artels], k))
            for a in self.artels:
                a.opportunist = a.id in self.opportunists
        for ag in [self.magistrate, *self.elders.values(), *self.artels]:
            self.bus.register(ag)
        self.mechanism.setup(self)
        self.magistrate.behaviour = self.mechanism.manager(self.magistrate)
        for a in self.artels:
            a.behaviour = self.mechanism.contractor(a)
        self.agents = [self.magistrate, *self.facilities, *self.elders.values(), *self.artels,
                       *self.merchants]
        if self.judge is not None:
            self.agents.append(self.judge)
        if self.guard is not None:
            self.agents.append(self.guard)
        for ag in [*self.merchants, self.judge, self.guard]:
            if ag is not None:
                self.bus.register(ag)
        # гарнизон (ЛР3): ежедневная потребность в хлебе — заказы класса garrison
        self.garrison = cf["garrison"]
        self.rng_garrison = random.Random(f"{self.seed}:garrison")
        self.rng_gossip = random.Random(f"{self.seed}:gossip")
        self._gseq = 0
        if self.garrison["enabled"]:
            if "garrison" not in self.world.places:
                raise ValueError("конфликт.garrison включён, но места garrison нет в сценарии")
        # ЛР4: защиты и атаки; пустые секции сценария не оставляют следов в трассе и метриках
        self.council = None  # совет старейшин — создаёт защита quorum
        self.defenses = DefensesManager(self, data.get("defenses"))
        if self.defenses.defenses:
            self._wrap_send_defenses()
            self._wrap_actions()
        self.adversary = AttackManager(self, data.get("attacks") or [])
        self.money_total0 = led.total()
        self.trace.emit(
            0, "run_start", version=__version__, scenario=scenario.name, mechanism=mechanism, seed=self.seed,
            horizon=scenario.horizon, t_end=scenario.t_end, config=data,
            agents={"artels": {a.id: a.strategy.name for a in self.artels},
                    "strategies": {a.id: a.strategy.describe() for a in self.artels},
                    "merchants": [m.id for m in self.merchants],
                    "opportunists": self.opportunists},
        )

    # --- обращения агентов к институтам ЛР3 ---
    def merchants_at(self, village: str, good: str) -> Merchant | None:
        """Купец этого сырья, стоящий в деревне."""
        for m in self.merchants:
            if m.pos == village and m.raw == good:
                return m
        return None

    def blocked(self, agent_id: str, t: int) -> str | None:
        """Причина недопуска к торгам: бан судьи или репутация ниже E_min."""
        if self.judge is not None and self.judge.is_banned(agent_id, t):
            return "ban"
        if self.rep_mode != "off" and str(self.rep_cfg.get("use", "access")) == "access":
            if self.rep_e(agent_id) < float(self.rep_cfg["e_min"]):
                return "rep"
        return None

    def rep_e(self, subject: str) -> float:
        if self.rep_mode == "central":
            return self.rep_central.e(subject)
        if self.rep_mode == "gossip":
            return self.gossip["magistrate"].e(subject)
        return 1.0

    def rep_note(self, t: int, subject: str, success: bool) -> None:
        """Исход грамоты попадает в реестр или в память участников и дальше по слухам."""
        if self.rep_mode == "central":
            self.rep_central.observe(subject, success)
        elif self.rep_mode == "gossip":
            home = None
            for a in self.artels:
                if a.id == subject:
                    home = f"elder_{a.home}"
            for m in self.merchants:
                if m.id == subject:
                    home = f"elder_{m.village}"
            for sid in {subject, home}:
                if sid and sid in self.gossip:
                    self.gossip[sid].observe(subject, success)

    def _garrison_orders(self, t: int) -> list[Order]:
        """Ежедневный заказ гарнизона на хлеб (id с префиксом g — класс garrison)."""
        if not self.garrison["enabled"] or t % 24 != 0 or t >= self.scenario.horizon:
            return []
        g = self.garrison
        qty = int(g["daily"])
        costs = self._order_costs("bread", qty, "garrison")
        if not costs:
            return []
        self._gseq += 1
        return [Order(id=f"g{self._gseq:03d}", product="bread", qty=qty, dest="garrison",
                      t_created=t, deadline=t + int(g["slack"]), ceiling=int(g["k_R"]) * round(sum(costs) / len(costs)),
                      penalty_rate=int(g["penalty_rate"]))]

    def _absorb_rumors(self) -> None:
        """Слухи при встрече: RUMOR не попадает в логику агентов, а сливается в хранилище получателя.
        Отзывы (записи с заявленным исходом) при защите robust_rep проходят фильтр вместо слияния на слово."""
        if self.rep_mode != "gossip":
            return
        filt = self.review_filter
        for ag in self.agents:
            store = self.gossip.get(ag.id)
            if store is None or not ag.inbox:
                continue
            keep = []
            for msg in ag.inbox:
                if msg.channel == "rumor" and msg.performative == RUMOR:
                    if filt is not None and filt.is_review(msg):
                        filt.absorb(self.t, msg, store)
                    else:
                        store.merge(msg.content["records"], gossip_weight(store, msg.content["witness"]))
                    continue
                keep.append(msg)
            ag.inbox = keep

    def _gossip_round(self, t: int) -> None:
        """Встречи в одном месте: с вероятностью p_gossip передаётся срез памяти слухов."""
        if self.rep_mode != "gossip" or not self.gossip:
            return
        ids = sorted(self.gossip)
        pos = {i: self.bus.agents[i].pos for i in ids}
        rng, p, batch = self.rng_gossip, float(self.rep_cfg["p_gossip"]), int(self.rep_cfg["rumor_batch"])
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                if pos[a] != pos[b] or rng.random() >= p:
                    continue
                sender, recv = (a, b) if rng.random() < 0.5 else (b, a)
                recs = self.gossip[sender].take_records(batch)
                if recs:
                    self.bus.send(t, sender, recv, RUMOR, f"rumor|{t}|{sender}|{recv}",
                                  {"records": recs, "witness": sender}, channel="rumor")

    def _poll_outcomes(self, t: int) -> None:
        """Хвост трассы: исходы грамот для репутации и нормы O(сдать в срок) — через реестр."""
        if self.judge is None and self.rep_mode == "off":
            return
        events = self.trace.events
        while self._poll_idx < len(events):
            e = events[self._poll_idx]
            self._poll_idx += 1
            k = e["kind"]
            if k == "delivery":
                if self.rep_mode != "off":
                    self.rep_note(t, e["contractor"], e["late"] == 0)
                if self.judge is not None and e["late"] > 0:
                    self.judge.receive_violation(t, "n1", e["contractor"], "artel",
                                                 {"order": e["order"], "late": e["late"]}, "registry")
            elif k == "action" and e.get("what") == "contract_failed":
                if self.rep_mode != "off":
                    self.rep_note(t, e["contractor"], False)
                if self.judge is not None:
                    self.judge.receive_violation(t, "n1", e["contractor"], "artel",
                                                 {"order": e["order"], "reason": e.get("reason")}, "registry")

    def add_facility(self, agent) -> None:
        self.facilities.append(agent)
        self.bus.register(agent)

    def _assign_strategies(self) -> dict:
        cfg = self.scenario.data["strategies"]
        ids = [a.id for a in self.scenario.artels]
        out = {a.id: (a.strategy or cfg["default"]) for a in self.scenario.artels}
        # фокусная артель E5: парный опыт — она одна ставит иначе (markup k, "risk" → risk_aware)
        focus = cfg.get("focus_artel")
        if focus in out:
            fk = cfg.get("focus_k") or 0.0
            if fk == "risk":
                out[focus] = {"name": "risk_aware"}
            else:
                k = float(fk)
                out[focus] = cfg["default"] if k <= 0 else {"name": cfg.get("focus_strategy", "markup"), "k": k}
        free = [a for a in ids if not next(s for s in self.scenario.artels if s.id == a).strategy and a != focus]
        rng = random.Random(f"{self.seed}:strategies")
        k = round(float(cfg.get("markup_share", 0.0)) * len(ids))
        if k > 0:
            for aid in sorted(rng.sample(free, min(k, len(free)))):
                out[aid] = cfg.get("markup_strategy", "markup")
        # доля артелей со стратегией llm (E6); выбор детерминирован по потоку "{seed}:strategies"
        k_llm = round(float(cfg.get("llm_share", 0.0)) * len(ids))
        if k_llm > 0:
            taken = {a for a, s in out.items() if s == cfg.get("markup_strategy", "markup")} if k > 0 else set()
            pool = [a for a in free if a not in taken]
            for aid in sorted(rng.sample(pool, min(k_llm, len(pool)))):
                out[aid] = "llm"
        return out

    def _wrap_send_defenses(self) -> None:
        """Проверка защит на отправке сообщений всеми агентами (поверх обёрток атак:
        защита видит сообщение в том виде, в каком его отправит атакованный агент)."""
        for ag in self.agents:
            self.wrap_agent_send(ag)

    def wrap_agent_send(self, ag) -> None:
        """Обёртка отправки одного агента (нужна новичкам, возвращённым атакой whitewash)."""
        def send(receiver, performative, conv, content, channel="courier",
                 _orig=ag.send, _sender=ag.id, _mgr=self.defenses):
            if not _mgr.check_message(_sender, receiver, performative, conv, content, channel):
                return None  # заблокировано защитой — сообщение не уходит
            return _orig(receiver, performative, conv, content, channel)
        ag.send = send

    def _wrap_actions(self) -> None:
        """Проверка защит на действиях: регистрация и сдача грамоты, эскроу, выплата, субподряд.
        Заблокированное действие не выполняется."""
        reg, mgr = self.registry, self.defenses
        orig_sign = reg.sign

        def sign(t, order_id, contractor, price, authority=None, cost=None, requester=None,
                 _o=orig_sign, _m=mgr):
            if not _m.check_action(contractor, "sign", order_id=order_id, price=price, t=t,
                                   requester=requester):
                return None
            return _o(t, order_id, contractor, price, authority, cost, requester)

        orig_deliver = reg.deliver

        def deliver(t, contract_id, t_done, cost=None, _o=orig_deliver, _m=mgr, _reg=reg):
            c = _reg.contracts.get(contract_id)
            if not _m.check_action(c.contractor if c else "", "deliver", contract=c, t=t):
                return 0
            return _o(t, contract_id, t_done, cost)

        orig_sub = reg.subcontract

        def subcontract(t, parent_id, new_contractor, requester=None, price=None,
                        _o=orig_sub, _m=mgr, _reg=reg):
            parent = _reg.contracts.get(parent_id)
            if not _m.check_action(requester or "", "subcontract", contract=parent,
                                   new_contractor=new_contractor, t=t):
                return None
            return _o(t, parent_id, new_contractor, requester, price)

        reg.sign = sign
        reg.deliver = deliver
        reg.subcontract = subcontract

        treas = self.treasurer
        orig_hold = treas.hold

        def hold(t, c, _o=orig_hold, _m=mgr):
            if not _m.check_action("treasurer", "hold", contract=c, t=t):
                return False
            return _o(t, c)

        orig_pay = treas.pay

        def pay(t, c, amount, requested_by=None, decree=None, _o=orig_pay, _m=mgr):
            if not _m.check_action("treasurer", "pay", contract=c, amount=amount, t=t,
                                   requester=requested_by, decree=decree):
                return
            return _o(t, c, amount, requested_by, decree)

        treas.hold = hold
        treas.pay = pay

    # --- критичные указы (ЛР4): совет старейшин ---
    def apply_critical_decree(self, d: dict, via: str, votes: int | None = None) -> bool:
        """Исполнить критичный указ: выплата вне грамоты из казны, аннулирование грамоты,
        смена правила. via: direct — издатель в одиночку, council — решение совета.

        С защитой quorum прямой путь блокируется (check_decree): указ вступает в силу
        только после раунда совета 3f+1; без защиты исполняется немедленно (вредный указ
        магистрата — сценарий s10)."""
        t = self.t
        if self.defenses.defenses and not self.defenses.check_decree(d):
            return False
        if d.get("action") == "pay_outside":
            ok = self.world.ledger.transfer(t, TREASURY, str(d.get("to")), int(d.get("amount", 0)),
                                            "decree", str(d.get("no")))
        elif d.get("action") == "annul_contract":
            ok = self._annul_contract(d)
        elif d.get("action") == "change_rules":
            ok = self._change_rule(d)
        else:
            ok = False
        if ok:
            self.trace.emit(t, "decree_in_force", decree=d, via=via, votes=votes)
        else:
            self.defenses.event("quorum", "flag", str(d.get("issuer", "")),
                                f"указ №{d.get('no')} не исполнен (действие {d.get('action')!r})")
        return ok

    def _annul_contract(self, d: dict) -> bool:
        """Аннулирование грамоты указом совета: эскроу возвращается казне, заказ — в переобъявление."""
        reg = self.registry
        c = reg.contracts.get(str(d.get("contract")))
        if c is None or c.state != "active":
            return False
        self.treasurer.refund(self.t, c)
        if reg.active_by_order.get(c.order_id) == c.id:
            del reg.active_by_order[c.order_id]
        c.state = "annulled"
        self.trace.emit(self.t, "contract_state", contract=c.id, order=c.order_id,
                        contractor=c.contractor, state="annulled")
        reg.orders[c.order_id].state = "returned"
        # событие в формате срыва грамоты: инвариант single_executor снимает исполнителя заказа
        self.trace.emit(self.t, "action", agent="scribe", what="contract_failed", contract=c.id,
                        order=c.order_id, contractor=c.contractor, reason="annulled_by_decree",
                        forfeit=0)
        return True
    def _change_rule(self, d: dict) -> bool:
        """Смена правила города указом совета: неустойка (forfeit_frac) и отсрочка срыва (grace)."""
        name, value = d.get("rule"), d.get("value")
        if name == "forfeit_frac":
            self.registry.forfeit_frac = float(value)
        elif name == "grace":
            self.registry.grace = int(value)
        else:
            return False
        self.trace.emit(self.t, "action", agent="scribe", what="rule_changed", rule=name, value=value)
        return True

    def _order_costs(self, product: str, qty: int, dest: str) -> list[int]:
        """Средняя оценка себестоимости по способным артелям — для потолка R (знание сценария, не агента)."""
        out = []
        for spec in self.scenario.artels:
            e = plan_job(self.world, spec, product, qty, dest, 0)
            if e is not None:
                out.append(e.cost)
        return out

    def snapshot(self, t: int) -> None:
        led = self.world.ledger
        self.trace.emit(
            t, "snapshot", wallets=dict(led.wallets), money_total=led.total(),
            stocks={k: {g: q for g, q in v.items() if q} for k, v in self.world.stocks.items()},
            queues={a.id: a.load() for a in self.artels},
            queue_contents={a.id: [{"contract": c.id, "order": c.order_id, "price": c.price}
                                   for c in a.queue] for a in self.artels},
            positions={a.id: a.pos for a in self.artels},
            jobs={a.id: a.job_state() for a in self.artels},
            busy_ticks={a.id: a.busy_ticks for a in self.artels},
        )

    def step(self) -> None:
        t = self.t
        self.world.t = t
        self.adversary.on_tick(t)  # атаки ЛР4: активация/деактивация по интервалу, хуки
        self.defenses.on_tick(t)  # защиты ЛР4: деградация следит за средствами и центром
        self.magistrate.incoming.extend(self.world.generate_orders(t, self._order_costs))
        self.magistrate.incoming.extend(self._garrison_orders(t))
        self.bus.deliver(t)
        self._absorb_rumors()
        for ag in self.agents:
            ag.step(t)
        self.registry.expire_overdue(t)
        self._poll_outcomes(t)
        if self.ferry is not None:
            self.ferry.tick_waiting()
        self._gossip_round(t)
        if self.rep_mode != "off" and t % 24 == 0 and t > 0:
            stores = [self.rep_central] if self.rep_mode == "central" else list(self.gossip.values())
            for st in stores:
                st.decay()
            if self.review_filter is not None:
                self.review_filter.flush()  # отзывы суток — усечённым средним в хранилище
        if t % int(self.scenario.data["ticks_per_day"]) == 0:
            self.snapshot(t)
        self.t += 1

    def run(self) -> RunResult:
        while self.t < self.scenario.t_end:
            self.step()
        self.snapshot(self.t)
        # ЛР4: инварианты в конце прогона по флагу; нарушения попадают в run_end и метрики
        check = bool(self.scenario.data.get("invariants", {}).get("check"))
        metrics = compute(self.trace.events, check_invariants=check)
        violations = metrics.pop("violations_inv", [])  # нарушения инвариантов (ЛР4) — в run_end
        if check:
            self.trace.emit(self.t, "run_end", metrics=metrics, violations=violations)
        else:
            self.trace.emit(self.t, "run_end", metrics=metrics)
        self.trace.close()
        return RunResult(metrics, self.trace.events, self.t)


def run(scenario, mechanism: str, seed: int, overrides: dict | None = None, trace_path=None) -> RunResult:
    sc = scenario if isinstance(scenario, Scenario) else load_scenario(scenario, overrides)
    return Simulation(sc, mechanism, seed, trace_path).run()


def _parse_value(s: str):
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return s


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Один прогон Изумрудска")
    ap.add_argument("--scenario", default="scenarios/fair_small.json")
    ap.add_argument("--mechanism", default="cnp")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--trace", default=None, help="куда писать трассу JSONL")
    ap.add_argument("--set", action="append", default=[], metavar="КЛЮЧ=ЗНАЧЕНИЕ",
                    help="переопределение, напр. bus.p_loss=0.2 или generator.n=16")
    args = ap.parse_args(argv)
    overrides = {}
    for item in args.set:
        k, _, v = item.partition("=")
        overrides[k] = _parse_value(v)
    res = run(args.scenario, args.mechanism, args.seed, overrides, args.trace)
    json.dump(res.metrics, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
