"""Купец-перекупщик (ЛР3): скупает зерно у старосты «пока дёшево», перепродаёт артелям с наценкой.

Дневной бюджет скупки ограничен (норма n2 делает избыточную скупку платной);
при арбитраже купец заявляется наравне с артелями, его оценка — цена перепродажи.
"""
from __future__ import annotations

import math

from ..mechanisms.conflict.negotiation import NegotiationClient, deal_fields, lot_plan, make_buyer_strategy
from ..model import INFORM, REQUEST
from .base import Agent


class Merchant(Agent):
    role = "merchant"

    def __init__(self, mid: str, sim, village: str, cfg: dict, neg_cfg: dict):
        super().__init__(mid, sim, village)
        self.village = village
        self.raw = self.world.places[village].raw
        self.markup = float(cfg["markup"])
        self.price = int(math.ceil(self.world.raw_price(village) * (1 + self.markup)))
        self.budget_day = int(cfg["budget_day"])
        self.valuation_mult = float(cfg["valuation_mult"])
        self.wallet = self.id
        self.world.add_stock(village, self.raw, 0, "endow")
        cf = sim.scenario.section("conflict")
        self.arb_on = bool(cf["arbitration"]["enabled"])
        self.arb_window = int(cf["arbitration"]["window"])
        self.neg_cfg = neg_cfg
        self.neg: NegotiationClient | None = None
        self.claim: dict | None = None
        self._seq = 0
        self.bought_day = -1
        self.bought = 0
        if neg_cfg.get("enabled"):
            self.strategy = make_buyer_strategy(neg_cfg["strategy_merchant"]
                                                if neg_cfg.get("strategy_merchant")
                                                else neg_cfg["strategy_buyer"])
            if hasattr(self.strategy, "on_record"):  # LLM-стратегия: трасса вызовов и реплик
                self.strategy.on_record = self._llm_record
                self.strategy.on_answer = self._neg_say

    @property
    def ask(self) -> int:
        """Базовая цена старосты — резервная цена купца при торге."""
        return self.world.raw_price(self.village)

    def _budget_left(self, t: int) -> int:
        """Остаток дневной скупки."""
        day = t // 24
        if self.bought_day != day:
            self.bought_day, self.bought = day, 0
        return max(0, self.budget_day - self.bought)

    def step(self, t: int) -> None:
        self._inbox(t)
        if t >= self.sim.scenario.horizon:
            return  # поток заказов кончился — впрок больше не скупаем
        if self.neg is not None:
            self._neg_progress(t)
            return
        if self.claim is not None:
            grant = self.claim["grant"]
            if grant is None:
                if t - self.claim["t"] > self.arb_window + 4 * self.bus.max_delay + 2:
                    self.claim = None  # ответ потерялся — заявка заново
                return
            elder = self.sim.elders.get(self.claim["village"])
            qty, price = self.claim["grant"]
            self.claim = None
            if elder is not None and qty > 0:
                self.bought += elder.sell_at(t, self, qty, price)
            return
        elder = self.sim.elders.get(self.village)
        if elder is None:
            return
        left = self._budget_left(t)
        stock = self.world.stock(self.village).get(self.raw, 0)
        afford = self.world.ledger.balance(self.id) // max(1, elder.price)
        qty = min(left, stock, afford)
        if qty <= 0:
            return
        if self.arb_on:
            self._claim(t, elder, qty)
        elif self.neg_cfg.get("enabled"):
            self._open_negotiation(t, elder, qty)
        else:
            self.bought += elder.sell(t, self, qty)

    def _inbox(self, t: int) -> None:
        for msg in self.take_inbox():
            if self.neg is not None and msg.conversation_id == self.neg.conv:
                nxt = self.neg.on_reply(msg)
                if nxt:
                    self.send(nxt[0], nxt[1], self.neg.conv, nxt[2])
                if self.neg.state == "deal":
                    sold = msg.content.get("sold")
                    self.bought += int(sold) if sold is not None else self.neg.qty
                    self.trace.emit(t, "action", agent=self.id, what="neg_deal",
                                    seller=self.neg.elder, **deal_fields(self.neg))
                    self.neg = None
                elif self.neg.state == "fail":
                    self.trace.emit(t, "action", agent=self.id, what="neg_fail", seller=self.neg.elder,
                                    rounds=self.neg.round)
                    self._fallback_buy()
                    self.neg = None
            elif self.claim is not None and msg.conversation_id == self.claim["conv"] \
                    and msg.performative == INFORM and "grant" in msg.content:
                self.claim["grant"] = (int(msg.content["grant"]), int(msg.content["price"]))

    def _fallback_buy(self) -> None:
        elder = self.sim.elders.get(self.village)
        if elder is None:
            return
        left = self._budget_left(self.now)
        stock = self.world.stock(self.village).get(self.raw, 0)
        afford = self.world.ledger.balance(self.id) // max(1, elder.price)
        self.bought += elder.sell(self.now, self, min(left, stock, afford))

    def _open_negotiation(self, t: int, elder, qty: int) -> None:
        """Торг за партию при party > 1 (цена и оценка — за весь лот), иначе за единицу."""
        party = max(1, int(self.neg_cfg.get("party", 1)))
        v_unit = int(math.ceil(elder.price * self.valuation_mult))
        qty, v, ask, lot = lot_plan(party, qty, v_unit, elder.price)
        if v <= ask:
            self.bought += elder.sell(t, self, qty)
            return
        self._seq += 1
        conv = f"nego|{self.id}|{elder.id}|{self._seq}"
        self.neg = NegotiationClient(conv, elder.id, self.raw, qty, self.strategy, v, ask,
                                     float(self.neg_cfg["delta_buyer"]), float(self.neg_cfg["delta_seller"]),
                                     int(self.neg_cfg["K"]), t, lot=lot)
        to, perf, content = self.neg.open_offer()
        self.send(to, perf, conv, content)

    def _neg_progress(self, t: int) -> None:
        """Таймаут ответа — отказ и покупка по базовой цене."""
        if self.neg.timed_out(t, 2 * self.bus.max_delay + 2):
            self.trace.emit(t, "action", agent=self.id, what="neg_timeout", seller=self.neg.elder)
            self._fallback_buy()
            self.neg = None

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

    def _claim(self, t: int, elder, qty: int) -> None:
        """Заявка в арбитраж: оценка купца — его цена перепродажи."""
        self._seq += 1
        conv = f"div|{self.id}|{elder.id}|{self._seq}"
        self.claim = {"conv": conv, "village": elder.village, "t": t, "grant": None}
        self.send(elder.id, REQUEST, conv, {"type": "claim", "good": self.raw, "qty": qty,
                                            "cls": "commercial", "deadline": None, "v": float(self.price)})

    # --- перепродажа ---
    def sell_to(self, t: int, buyer, qty: int) -> int:
        """Покупатель стоит в деревне: продажа остатка по своей цене."""
        if buyer.pos != self.village or qty <= 0:
            return 0
        have = self.world.stock(self.id).get(self.raw, 0)
        q = min(int(qty), have)
        if q <= 0:
            return 0
        if not self.world.ledger.transfer(t, buyer.id, self.id, q * self.price, "raw_resell", self.village):
            return 0
        self.world.take_stock(self.id, self.raw, q, "sell", buyer.id)
        self.world.add_stock(buyer.id, self.raw, q, "buy", self.village)
        self.trace.emit(t, "action", agent=self.id, what="resell", buyer=buyer.id, good=self.raw,
                        qty=q, price=self.price)
        return q
