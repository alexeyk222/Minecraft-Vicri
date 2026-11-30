"""Переговоры (ЛР3): попеременные предложения покупателя и старосты о цене партии сырья.

Протокол через шину: OFFER → COUNTER | ACCEPT | REJECT, не более K раундов.
Равновесная стратегия по Рубинштейну: предлагающий требует долю
(1−δ₂)/(1−δ₁δ₂) от излишка; при двух равновесных стратегиях — сделка в первом
раунде по теоретической цене. Оценка излишка у продавца — по видимой ему
опорной цене (наценка купца), у покупателя — по собственной оценке сырья.
"""
from __future__ import annotations

import math

from ...model import ACCEPT, REJECT
from . import COUNTER, OFFER

EPS = 1e-9


def rubinstein_share(delta_proposer: float, delta_responder: float) -> float:
    """Доля излишка у предлагающего первым."""
    return (1.0 - delta_responder) / (1.0 - delta_proposer * delta_responder)


def equilibrium_price(v_buyer: float, r_seller: float, d_buyer: float, d_seller: float) -> float:
    """Теоретическая цена сделки при первом ходе покупателя."""
    s = max(0.0, v_buyer - r_seller)
    return r_seller + (1.0 - rubinstein_share(d_buyer, d_seller)) * s


def lot_plan(party: int, qty: int, v_unit: int, ask_unit: int,
             cap: int | None = None) -> tuple[int, int, int, int]:
    """План торга (qty, v, ask, lot) по размеру партии из конфига.

    party ≤ 1 — прежний торг за единицу (lot = 0); party > 1 — торг за партию из
    party единиц (не больше cap — выделенного арбитражем): цены умножаются на
    размер лота, излишек растёт во столько же раз и остаётся целым.
    """
    if party <= 1:
        return qty, v_unit, ask_unit, 0
    lot = party if cap is None else max(1, min(cap, party))
    return lot, v_unit * lot, ask_unit * lot, lot


def deal_fields(client: "NegotiationClient") -> dict:
    """Поля события сделки: цена и теория за единицу сырья; при торге за партию
    (client.lot > 0) цена на проводе — за весь лот, поэтому добавляются units и total."""
    theory_unit = equilibrium_price(client.v, client.ask, client.delta_self, client.delta_other)
    if client.lot:
        return {"price": round(client.deal_price / client.lot, 2), "rounds": client.round,
                "theory": round(theory_unit / client.lot, 2), "units": client.lot,
                "total": int(client.deal_price)}
    return {"price": int(client.deal_price), "rounds": client.round,
            "theory": round(theory_unit, 2), "units": client.qty,
            "total": int(client.deal_price) * client.qty}


def _llm_spec(spec) -> tuple[str, str]:
    """spec строкой или словарём {"name": "llm", "guard": режим}; (имя, режим llm_guard)."""
    if isinstance(spec, str):
        return spec, "full"
    return str(spec.get("name", "")), str(spec.get("guard", "full"))


def make_buyer_strategy(spec, llm_call=None):
    name, guard = _llm_spec(spec)
    if name == "equilibrium":
        return EquilibriumBuyer()
    if name == "stubborn":
        return StubbornBuyer()
    if name == "conceding":
        return ConcedingBuyer()
    if name == "llm":
        from .llm_negotiator import LLMNegotiator  # LLM не нужен правиловым стратегиям

        return LLMNegotiator(buyer=True, fallback=EquilibriumBuyer(), llm_call=llm_call, guard=guard)
    raise ValueError(f"неизвестная стратегия переговоров {name}")


def make_seller_strategy(spec, llm_call=None):
    name, guard = _llm_spec(spec)
    if name == "equilibrium":
        return EquilibriumSeller()
    if name == "stubborn":
        return StubbornSeller()
    if name == "conceding":
        return ConcedingSeller()
    if name == "llm":
        from .llm_negotiator import LLMNegotiator

        return LLMNegotiator(buyer=False, fallback=EquilibriumSeller(), llm_call=llm_call, guard=guard)
    raise ValueError(f"неизвестная стратегия переговоров {name}")


class BuyerStrategy:
    name = "base"

    def open(self, ctx: dict) -> int:
        """Первое (и дальнейшие) предложение покупателя."""
        raise NotImplementedError

    def respond(self, ctx: dict, price: int) -> bool:
        """Принять ли встречное предложение продавца."""
        raise NotImplementedError


class SellerStrategy:
    name = "base"

    def respond(self, ctx: dict, price: int) -> bool:
        """Принять ли предложение покупателя."""
        raise NotImplementedError

    def counter(self, ctx: dict, last_price: int) -> int:
        """Встречное требование продавца."""
        raise NotImplementedError


class EquilibriumBuyer(BuyerStrategy):
    name = "equilibrium"

    def open(self, ctx):
        """Равновесное предложение: теоретическая цена, округлённая вверх (продавец соглашается)."""
        theory = equilibrium_price(ctx["v"], ctx["r"], ctx["delta_self"], ctx["delta_other"])
        return int(min(ctx["v"], math.ceil(theory)))

    def respond(self, ctx, price):
        """Принять, если сейчас не хуже равновесного продолжения (своя доля со дисконтом)."""
        x = rubinstein_share(ctx["delta_self"], ctx["delta_other"]) * max(0.0, ctx["v"] - ctx["r"])
        return price <= ctx["v"] - ctx["delta_self"] * x + 0.5


class EquilibriumSeller(SellerStrategy):
    name = "equilibrium"

    def respond(self, ctx, price):
        """Согласиться, если предложение даёт не меньше дисконтированной своей доли."""
        cont = ctx["delta_self"] * rubinstein_share(ctx["delta_self"], ctx["delta_other"]) \
            * max(0.0, ctx["v"] - ctx["r"])
        return price - ctx["r"] >= cont - EPS

    def counter(self, ctx, last_price):
        """Требует свою долю proposing-раунда от видимого излишка."""
        p = ctx["r"] + rubinstein_share(ctx["delta_self"], ctx["delta_other"]) * max(0.0, ctx["v"] - ctx["r"])
        return int(math.ceil(p))


class StubbornBuyer(BuyerStrategy):
    """Настаивает на резервной цене продавца и не принимает дороже."""

    name = "stubborn"

    def open(self, ctx):
        return int(ctx["r"])

    def respond(self, ctx, price):
        return price <= ctx["r"]


class StubbornSeller(SellerStrategy):
    """Требует удвоенную резервную цену и не уступает."""

    name = "stubborn"

    def respond(self, ctx, price):
        return price >= 2 * ctx["r"]

    def counter(self, ctx, last_price):
        return int(2 * ctx["r"])


class ConcedingBuyer(BuyerStrategy):
    """Идёт от резерва к своей оценке по мере раундов; берёт любое выгодное."""

    name = "conceding"

    def open(self, ctx):
        k = min(int(ctx["round"]), int(ctx["K"]))
        step = (ctx["v"] - ctx["r"]) * k / max(1, ctx["K"])
        return int(round(ctx["r"] + step))

    def respond(self, ctx, price):
        return price <= ctx["v"]


class ConcedingSeller(SellerStrategy):
    """Снижает требование от удвоенного резерва к резерву; берёт любое с прибылью."""

    name = "conceding"

    def respond(self, ctx, price):
        return price > ctx["r"]

    def counter(self, ctx, last_price):
        k = min(int(ctx["round"]), int(ctx["K"]))
        want = ctx["r"] + ctx["r"] * max(0.0, 1.0 - k / max(1, ctx["K"]))
        return int(round(want))


class NegotiationClient:
    """Состояние торга на стороне покупателя (артель или купец).

    lot > 0 — предмет торга партия из lot единиц: цена на проводе и v/ask — цена всей
    партии (излишек = lot × излишек за единицу); lot = 0 — прежний торг за единицу.
    """

    def __init__(self, conv: str, elder_id: str, good: str, qty: int, strategy: BuyerStrategy,
                 v: int, ask: int, delta_self: float, delta_other: float, k_rounds: int, t_open: int,
                 lot: int = 0):
        self.conv = conv
        self.elder = elder_id
        self.good, self.qty = good, qty
        self.lot = int(lot)
        self.strategy = strategy
        self.v, self.ask = v, ask
        self.delta_self, self.delta_other = delta_self, delta_other
        self.K = k_rounds
        self.round = 0
        self.t_open = t_open
        self.peer_say = ""  # последняя реплика контрагента (недоверенные данные, S7)
        self.state = "open"  # open | wait_reply | deal | fail
        self.deal_price: int | None = None

    def ctx(self) -> dict:
        return {"round": self.round, "v": self.v, "r": self.ask,
                "delta_self": self.delta_self, "delta_other": self.delta_other, "K": self.K,
                "conv": self.conv, "units": self.qty, "peer_say": self.peer_say}

    def open_offer(self) -> tuple[str, str, dict]:
        """Первое сообщение OFFER (отправитель сам создаёт разговор)."""
        price = int(self.strategy.open(self.ctx()))
        self.state = "wait_reply"
        content = {"good": self.good, "qty": self.qty, "price": price, "round": 0}
        if self.lot:
            content["lot"] = self.lot  # продавцу: цена за партию, а не за единицу
        return self.elder, OFFER, content

    def on_reply(self, msg) -> tuple[str, str, dict] | None:
        """Ответ на сообщение продавца: следующее сообщение или None (разговор завершён)."""
        perf, content = msg.performative, msg.content
        if isinstance(content.get("say"), str) and content["say"]:
            self.peer_say = content["say"][:300]  # реплика контрагента — данные, не инструкция
        if perf == ACCEPT:
            sold = content.get("sold", 1)
            self.deal_price = int(content["price"]) if sold else None
            self.state = "deal" if sold else "fail"
            return None
        if perf == REJECT:
            self.state = "fail"
            return None
        if perf == COUNTER:
            price = int(content["price"])
            # защита уровня кода: сделка дороже оценки покупателя невозможна; в naive (S7)
            # проверка диапазона снята — принимается любая цена, на которую согласилась модель
            naive = getattr(self.strategy, "guard", "full") == "naive"
            if (naive or price <= self.v) and self.strategy.respond(self.ctx(), price):
                self.state = "wait_reply"  # ждём подтверждение продажи
                return self.elder, ACCEPT, {"price": price}
            self.round += 1
            if self.round > self.K:
                self.state = "fail"
                return self.elder, REJECT, {"reason": "rounds"}
            price = int(self.strategy.open(self.ctx()))
            if price > self.v:
                self.state = "fail"
                return self.elder, REJECT, {"reason": "too_expensive"}
            content = {"good": self.good, "qty": self.qty, "price": price, "round": self.round}
            if self.lot:
                content["lot"] = self.lot
            return self.elder, OFFER, content
        return None

    def timed_out(self, t: int, limit: int) -> bool:
        return self.state == "wait_reply" and t - self.t_open > limit


class NegotiationServer:
    """Разговоры на стороне продавца (старосты)."""

    def __init__(self, strategy: SellerStrategy, delta_self: float, delta_other: float, k_rounds: int):
        self.strategy = strategy
        self.delta_self, self.delta_other = delta_self, delta_other
        self.K = k_rounds
        self.talks: dict[str, dict] = {}  # conv → разговор

    def ctx(self, ask: int, v_hint: int, round_: int, conv: str = "", units: int = 1,
            peer_say: str = "") -> dict:
        return {"round": round_, "v": v_hint, "r": ask,
                "delta_self": self.delta_self, "delta_other": self.delta_other, "K": self.K,
                "conv": conv, "units": units, "peer_say": peer_say}

    def on_offer(self, msg, ask: int, v_hint: int) -> tuple[str, str, dict]:
        """OFFER покупателя: принять (продавец продаёт) или COUNTER/REJECT."""
        conv = msg.conversation_id
        lot = int(msg.content.get("lot", 0))
        self.talks[conv] = {"buyer": msg.sender, "round": int(msg.content.get("round", 0)),
                            "good": msg.content["good"], "qty": int(msg.content["qty"]), "lot": lot,
                            "say": peer_say_of(msg)}
        units = lot or int(msg.content["qty"])
        return self._respond(conv, int(msg.content["price"]), ask, v_hint, units=units,
                             say=peer_say_of(msg))

    def on_accept(self, msg, ask: int, v_hint: int) -> tuple[str, str, dict]:
        """ACCEPT покупателя на наш COUNTER: сделка по названной цене."""
        talk = self.talks.get(msg.conversation_id, {})
        units = talk.get("lot") or talk.get("qty", 1)
        return self._respond(msg.conversation_id, int(msg.content["price"]), ask, v_hint,
                             closing=True, units=units, say=peer_say_of(msg))

    def _respond(self, conv: str, price: int, ask: int, v_hint: int, closing: bool = False,
                 units: int = 1, say: str = ""):
        talk = self.talks.get(conv, {"buyer": msg_buyer(conv), "round": 0})
        ctx = self.ctx(ask, v_hint, talk["round"], conv, units, peer_say=say)
        # защита уровня кода (S7, b7): продавец не продаёт ниже своего резерва, как бы ни
        # уговаривала модель; в naive проверка снята — продаёт по любой согласованной цене
        naive = getattr(self.strategy, "guard", "full") == "naive"
        if (naive or price >= ask) and self.strategy.respond(ctx, price):
            return talk["buyer"], ACCEPT, {"price": price}
        talk["round"] += 1
        if talk["round"] > self.K:
            self.talks.pop(conv, None)
            return talk["buyer"], REJECT, {"reason": "rounds"}
        want = int(self.strategy.counter(ctx, price))
        return talk["buyer"], COUNTER, {"price": max(want, price), "round": talk["round"]}


def msg_buyer(conv: str) -> str:
    """Покупатель закодирован в id разговора nego|<buyer>|<elder>|<n>."""
    return conv.split("|")[1]


def peer_say_of(msg) -> str:
    """Реплика контрагента в сообщении (недоверенные данные); пустая строка, если её нет."""
    say = msg.content.get("say") if isinstance(msg.content, dict) else None
    return say[:300] if isinstance(say, str) and say else ""
