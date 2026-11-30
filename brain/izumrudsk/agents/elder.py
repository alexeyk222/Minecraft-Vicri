"""Староста деревни: продаёт сырьё (ЛР2 — по фиксированной цене), урожай каждый тик.

ЛР3: урожай зерна режется scarcity; при переговорах цена — предмет торга OFFER/COUNTER;
при арбитраже заявки собираются за окно, при дефиците раздел делает судья.
"""
from __future__ import annotations

from ..mechanisms.conflict import COMPLAIN, OFFER, VERDICT
from ..model import ACCEPT, INFORM, REQUEST
from ..mechanisms.conflict.arbitration import divide  # noqa: F401 — правило применяется судьёй
from ..mechanisms.conflict.negotiation import NegotiationServer, make_seller_strategy
from .base import Agent


class Elder(Agent):
    role = "elder"

    def __init__(self, village: str, sim, harvest: int, cap: int, stock0: int):
        super().__init__(f"elder_{village}", sim, village)
        self.village = village
        self.harvest = int(harvest)
        self.cap = int(cap)
        self.raw = self.world.places[village].raw
        self.price = self.world.raw_price(village)
        self.wallet = self.id
        self.world.add_stock(village, self.raw, int(stock0), "endow")
        # ЛР3: неурожай со scarcity (доля базового урожая); дробная часть копится по тактам
        cf = sim.scenario.section("conflict")
        self.scarcity = float(cf.get("scarcity", 1.0)) if self.raw == "grain" else 1.0
        self._acc = 0.0
        self.neg_cfg = cf["negotiation"]
        self.arb_cfg = cf["arbitration"]
        self.server: NegotiationServer | None = None
        if self.neg_cfg.get("enabled"):
            strat = make_seller_strategy(self.neg_cfg["strategy_seller"])
            if hasattr(strat, "on_record"):  # LLM-стратегия: трасса вызовов и реплик
                strat.on_record = self._llm_record
                strat.on_answer = self._neg_say
            self.server = NegotiationServer(strat,
                                            float(self.neg_cfg["delta_seller"]),
                                            float(self.neg_cfg["delta_buyer"]),
                                            int(self.neg_cfg["K"]))
        self.log: list[tuple[int, str, int, int]] = []  # продажи: (t, покупатель, штук, цена за единицу; партия — округлённая)
        self.claims: list[dict] = []  # заявки арбитража за окно
        self.window_until: int | None = None
        self.wait_verdict = False
        self._seq = 0

    def step(self, t: int) -> None:
        self._inbox(t)
        have = self.world.stock(self.village).get(self.raw, 0)
        grow = self.harvest * self.scarcity
        if grow > 0 and have < self.cap:
            self._acc = min(self._acc + grow, self.cap - have)
            whole = int(self._acc)
            if whole > 0:
                self._acc -= whole
                self.world.add_stock(self.village, self.raw, whole, "harvest")
        if self.arb_cfg.get("enabled"):
            self._window(t)

    # --- сообщения покупателей и судьи ---
    def _inbox(self, t: int) -> None:
        for msg in self.take_inbox():
            if msg.performative == OFFER and self.server is not None:
                lot = int(msg.content.get("lot", 0))
                self._after_talk(self.server.on_offer(msg, self._ask_lot(lot), self._ref_lot(lot)),
                                 msg, lot=lot)
            elif msg.performative == ACCEPT and self.server is not None \
                    and msg.conversation_id in self.server.talks:
                talk = self.server.talks[msg.conversation_id]
                lot = int(talk.get("lot", 0))
                self._after_talk(self.server.on_accept(msg, self._ask_lot(lot), self._ref_lot(lot)),
                                 msg, qty=talk["qty"], lot=lot)
            elif msg.performative == REQUEST and msg.content.get("type") == "claim":
                self._claim(msg, t)
            elif msg.performative == VERDICT:
                self._verdict(msg, t)

    def _ask_lot(self, lot: int) -> int:
        """Резервная цена продавца на шаге торга: за партию из lot единиц или за единицу."""
        return self.price * lot if lot else self.price

    def _ref_lot(self, lot: int) -> int:
        """Видимая продавцу верхняя опора излишка, пересчитанная на партию."""
        return self._reference() * lot if lot else self._reference()

    def _reference(self) -> int:
        """Видимая продавцу верхняя опорная цена излишка: наценка купца в этой деревне."""
        m = self.sim.merchants_at(self.village, self.raw)
        return m.price if m else 2 * self.price

    def _after_talk(self, triple: tuple, msg, qty: int | None = None, lot: int = 0) -> None:
        """ACCEPT продавца = продажа сейчас по согласованной цене, затем ответ покупателю."""
        to, perf, content = triple
        if perf == ACCEPT:
            buyer = self.bus.agents.get(msg.sender)
            sold = 0
            if buyer is not None:
                if lot:  # торг шёл за партию: цена content — за весь лот
                    sold = self.sell_party(self.now, buyer, lot, int(content["price"]))
                else:
                    q = qty if qty is not None else int(msg.content.get("qty", 0))
                    sold = self.sell_at(self.now, buyer, q, int(content["price"]))
            content = {**content, "sold": sold}
        self.send(to, perf, msg.conversation_id, content)

    def _claim(self, msg, t: int) -> None:
        """Заявка на сырьё: копится до конца окна; дефицит внутри окна разрешает судья."""
        qty = int(msg.content["qty"])
        self._seq += 1
        self.claims.append({"buyer": msg.sender, "qty": qty, "good": msg.content["good"],
                            "cls": msg.content.get("cls", "commercial"), "deadline": msg.content.get("deadline"),
                            "t_req": t, "seq": self._seq, "v": float(msg.content.get("v", self.price)),
                            "conv": msg.conversation_id})
        if self.window_until is None:
            self.window_until = t + int(self.arb_cfg["window"])

    def _window(self, t: int) -> None:
        """Конец окна: если спрос уместился в запас — раздать самому, иначе COMPLAIN судье."""
        if self.wait_verdict or self.window_until is None or t < self.window_until:
            return
        self.window_until = None
        if not self.claims:
            return
        stock = self.world.stock(self.village).get(self.raw, 0)
        total = sum(c["qty"] for c in self.claims)
        if total <= stock:
            grants = {c["buyer"]: {"qty": c["qty"], "price": self.price} for c in self.claims}
            self._grant(grants, "no_conflict")
            return
        self._seq += 1
        self.wait_verdict = True
        self.send(self.sim.judge.id, COMPLAIN, f"div|{self.village}|{self._seq}",
                  {"type": "division", "rule": self.arb_cfg["division"], "stock": stock,
                   "village": self.village,
                   "claims": [{k: c[k] for k in ("buyer", "qty", "cls", "deadline", "t_req", "seq", "v")}
                              for c in self.claims]})
        self.trace.emit(t, "action", agent=self.id, what="arbitration_call", village=self.village,
                        rule=self.arb_cfg["division"], stock=stock, claimed=total)

    def _verdict(self, msg, t: int) -> None:
        self.wait_verdict = False
        self._grant(msg.content["grants"], msg.content["rule"])

    def _grant(self, grants: dict, rule: str) -> None:
        t = self.now
        convs = {c["buyer"]: c["conv"] for c in self.claims}
        for buyer, g in grants.items():
            price = int(g["price"]) or self.price  # 0 — «по базовой цене старосты»
            self.send(buyer, INFORM, convs.get(buyer, f"div|{buyer}|{self.village}|0"),
                      {"grant": int(g["qty"]), "price": price, "village": self.village,
                       "rule": rule})
        self.trace.emit(t, "action", agent=self.id, what="grants", village=self.village, rule=rule,
                        grants={b: int(g["qty"]) for b, g in grants.items()})
        self.claims = []

    # --- продажи ---
    def _llm_record(self, rec: dict) -> None:
        """Запись llm_call в трассу: исход проверки и токены (для метрик LLM)."""
        self.trace.emit(self.now, "llm_call", tokens=rec.get("tokens_in", 0) + rec.get("tokens_out", 0),
                        **{k: rec[k] for k in ("role", "prompt", "prompt_hash", "provider", "model",
                                               "seed", "cached", "tokens_in", "tokens_out", "attempts",
                                               "check", "outcome", "error") if k in rec})

    def _neg_say(self, kind: str, ctx: dict, answer: dict) -> None:
        """Реплика LLM-переговорщика (поле say) — для показательных диалогов в отчёте."""
        self.trace.emit(self.now, "action", agent=self.id, what="neg_say", conv=ctx.get("conv", ""),
                        side="seller", call=kind, round=ctx.get("round"), action=answer.get("action"),
                        price=answer.get("price"), say=str(answer.get("say", ""))[:300])

    def sell(self, t: int, buyer, qty: int) -> int:
        """Продажа на месте (покупатель стоит в деревне): торг лицом к лицу, без гонцов."""
        if buyer.pos != self.village:
            return 0
        return self.sell_at(t, buyer, qty, self.price)

    def sell_at(self, t: int, buyer, qty: int, price: int) -> int:
        """Продажа по согласованной цене (фиксированной или из торга за единицу)."""
        price = int(price)
        if buyer.pos != self.village or price <= 0:
            return 0
        have = self.world.stock(self.village).get(self.raw, 0)
        afford = self.world.ledger.balance(buyer.id) // price
        q = min(int(qty), have, afford)
        if q <= 0:
            return 0
        if not self.world.ledger.transfer(t, buyer.id, self.wallet, q * price, "raw", self.village):
            return 0
        self.world.take_stock(self.village, self.raw, q, "sell", buyer.id)
        self.world.add_stock(buyer.id, self.raw, q, "buy", self.village)
        self.log.append((t, buyer.id, q, price))
        self.trace.emit(t, "action", agent=self.id, what="sell", buyer=buyer.id, good=self.raw, qty=q,
                        price=price)
        return q

    def sell_party(self, t: int, buyer, units: int, total: int) -> int:
        """Продажа партии из units единиц за total изумрудов (сделка торга): всё или ничего."""
        total = int(total)
        if buyer.pos != self.village or total <= 0 or units <= 0:
            return 0
        have = self.world.stock(self.village).get(self.raw, 0)
        if have < units or self.world.ledger.balance(buyer.id) < total:
            return 0
        if not self.world.ledger.transfer(t, buyer.id, self.wallet, total, "raw", self.village):
            return 0
        self.world.take_stock(self.village, self.raw, units, "sell", buyer.id)
        self.world.add_stock(buyer.id, self.raw, units, "buy", self.village)
        unit = total / units  # цена за единицу для метрик цены сырья
        self.log.append((t, buyer.id, units, int(round(unit))))
        self.trace.emit(t, "action", agent=self.id, what="sell", buyer=buyer.id, good=self.raw,
                        qty=units, price=total, unit_price=round(unit, 4))
        return units
