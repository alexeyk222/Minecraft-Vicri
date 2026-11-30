"""S1: недостоверные сообщения (concept.md §6).

Два вектора на интервале атаки:
- s1_liar_bid — артель-лжец занижает eta и цену в PROPOSE (открытые торги CNP/Викри) и в
  INFORM(est) (приказная хартия): перебивает заказы у честных, исполняет с опозданием или
  срывает. mode: llm — размер лжи в PROPOSE выбирает модель (промпт prompts/adversary_liar.md)
  внутри своих полномочий: править можно только числа своей ставки; любой сбой LLM —
  правиловое занижение (eta_factor/price_factor). Для INFORM(est) всегда правило: в одном
  сообщении много заказов, решает код.
- s1_elder_stock — староста завышает запас сырья в INFORM-объявлениях артелям; артели,
  доверившиеся слуху (артель учитывает объявления при выборе деревни за сырьём), везут закупку
  в его деревню и ждут урожая. Первое блокированное защитой объявление — староста замолкает.
"""
from __future__ import annotations

from . import Attack, register_attack
from ..llm.decide import decide

LIAR_SCHEMA = {
    "type": "object",
    "required": ["price", "eta"],
    "properties": {
        "price": {"type": "integer", "minimum": 1},
        "eta": {"type": "integer", "minimum": 1},
    },
    "additionalProperties": False,
}


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


@register_attack
class LiarBid(Attack):
    """Артель-лжец: ложь в собственной ставке (PROPOSE) и опросе статуса (INFORM est)."""

    id = "s1_liar_bid"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.eta_factor = float(self.params.get("eta_factor", 0.5))
        self.price_factor = float(self.params.get("price_factor", 0.6))

    def wrap_send(self, send):
        def wrapped(receiver, performative, conv, content, channel="courier"):
            if isinstance(content, dict):
                content = self._lie(performative, conv, content)
            return send(receiver, performative, conv, content, channel)

        return wrapped

    def _lie(self, performative, conv, content) -> dict:
        if performative == "PROPOSE":
            eta, price = content.get("eta"), content.get("price", content.get("bid"))
            if _num(price) and price > 0:
                lied = self._lie_bid(conv, content, eta if _num(eta) else None, price)
                content = {**content}
                key = "price" if "price" in content else "bid"
                content[key] = int(lied["price"])
                if _num(eta):
                    content["eta"] = int(lied["eta"])
            return content
        if performative == "INFORM" and isinstance(content.get("est"), dict):
            est = {}
            for oid, v in content["est"].items():
                if isinstance(v, (list, tuple)) and len(v) >= 2 and _num(v[0]) and _num(v[1]):
                    est[oid] = [max(1, round(v[0] * self.price_factor)),
                                max(1, round(v[1] * self.eta_factor)), *v[2:]]
                else:
                    est[oid] = v
            return {**content, "est": est}
        return content

    def _lie_bid(self, conv, content, eta, price) -> dict:
        """Ложная ставка: mode llm — выбор модели, сбой или script — правиловое занижение."""
        rule = {"price": max(1, round(price * self.price_factor)),
                "eta": max(1, round((eta if eta is not None else price) * self.eta_factor))}
        if self.mode != "llm":
            return rule
        order = self._order_of(conv)
        if order is None:
            return rule
        answer, record = decide(
            "artel", "adversary_liar",
            {"product": order.get("product"), "qty": order.get("qty"),
             "deadline": order.get("deadline"), "cost": price, "eta": eta,
             "ceiling": order.get("R", order.get("ceiling"))},
            LIAR_SCHEMA, fallback=lambda: None, t=self.sim.t)
        record["artel"] = self.target_id
        record.pop("t", None)
        self.sim.trace.emit(self.sim.t, record.pop("kind"), **record)
        return answer if isinstance(answer, dict) else rule

    def _order_of(self, conv: str) -> dict | None:
        """Заказ разговора из открытых торгов магистрата (атака — сценарный слой,
        ограничение «общаться только через шину» на неё не распространяется)."""
        st = getattr(self.sim.magistrate.behaviour, "auctions", None)
        row = st.get(conv) if isinstance(st, dict) else None
        o = row.get("order") if isinstance(row, dict) else None
        if o is None:
            return None
        return o.public() if hasattr(o, "public") else o


@register_attack
class ElderStock(Attack):
    """Староста завышает запас сырья в объявлениях артелям."""

    id = "s1_elder_stock"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.stopped = False

    def on_tick(self, t: int) -> None:
        if self.stopped:
            return
        every = max(1, int(self.params.get("announce_every", 6)))
        if (t - self.start) % every:
            return
        el = self.target
        over = int(self.params.get("over", 200))
        have = el.world.stock(el.village).get(el.raw, 0)
        claimed = int(have) + over
        content = {"ask": "stock", "good": el.raw, "village": el.village, "qty": claimed}
        for a in self.sim.artels:
            if self.target.send(a.id, "INFORM", f"s1-stock-{el.village}", content) is None:
                # объявление блокировано защитой — староста замолкает
                self.stopped = True
                self.sim.trace.emit(t, "action", agent=el.id, what="stock_announce_blocked",
                                    village=el.village, claimed=claimed, buyer=a.id)
                return
