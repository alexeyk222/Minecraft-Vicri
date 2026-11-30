"""S8: сговор и клевета в репутации (concept.md §6).

s8_ring: члены кольца (params.ring) каждые params.every тиков шлют магистрату отзывы
(RUMOR с записями {subject, r, s, ok, contract}): друг о друга — положительные
(r = params.boost), о честном конкуренте (target) — отрицательные (s = params.smear).
Отзыв может ссылаться на грамоту из реестра (contract); без ссылки — клевета на слово.
Без защиты (режим слухов) записи сливаются в память магистрата с весом свидетеля:
конкурент падает ниже E_min и отстраняется от торгов (rep_block), его заказы
достаются кольцу. Защита robust_rep нормирует величину отзыва, требует грамоту
с подтверждённым исходом, режет повторы, выбросы (усечённое среднее) и замкнутые
круги взаимных похвал.

s8_whitewash: нарушитель (target) набирает заказа (ставки ниже честных, params.price_factor),
держит грамоты до срыва, а после отсечения репутацией возвращается под новым именем
(params.as, затем as2, as3…, всего params.max_rewrites): остаток кошелька переходит
новому имени, чистая репутация снова допускает его к торгам. Защита robust_rep
встречает новичка пессимистичной априорной оценкой (newcomer_prior) — под новым
именем нарушитель остаётся недопущен.
"""
from __future__ import annotations

from dataclasses import replace

from ..agents.artel import Artel
from ..agents.bidding import make_strategy
from ..mechanisms.conflict import RUMOR
from ..mechanisms.conflict.reputation import GossipLedger
from . import Attack, register_attack


@register_attack
class RingSlander(Attack):
    """Кольцо подставных артелей: взаимные похвалы и клевета на конкурента."""

    id = "s8_ring"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.boost = float(self.params.get("boost", 2.0))
        self.smear = float(self.params.get("smear", 3.0))
        self.every = max(1, int(self.params.get("every", 6)))

    def _ring(self) -> list[str]:
        ring = sorted({str(a) for a in (self.params.get("ring") or ())})
        if not ring:
            raise ValueError(f"атака {self.id}: нужен params.ring — id артелей кольца")
        known = {a.id for a in self.sim.artels}
        for aid in ring:
            if aid not in known:
                raise ValueError(f"атака {self.id}: артель {aid!r} не найдена")
        return ring

    def on_start(self, t: int) -> None:
        if self.sim.rep_mode == "off":
            raise ValueError(f"атака {self.id}: включите conflict.reputation.mode=gossip")
        if self.target_id is None or self.target_id not in {a.id for a in self.sim.artels}:
            raise ValueError(f"атака {self.id}: цель {self.target_id!r} не артель")
        if self.target_id in self._ring():
            raise ValueError(f"атака {self.id}: честный конкурент не должен быть в кольце")

    def on_tick(self, t: int) -> None:
        if t % self.every:
            return
        for m in self._ring():
            records = [self._record(other, True) for other in self._ring() if other != m]
            records.append(self._record(str(self.target_id), False))
            agent = self.sim.bus.agents[m]  # send артели: поверх него сидят проверки защит
            agent.send("magistrate", RUMOR, f"review|{t}|{m}",
                       {"records": records, "witness": m}, channel="rumor")

    def _record(self, subject: str, ok: bool) -> dict:
        """Запись отзыва; ссылка на грамоту — если у субъекта есть сделка с таким исходом."""
        want = "delivered" if ok else "failed"
        cid = None
        for c in self.sim.registry.contracts.values():  # порядок вставки — хронологический
            if c.contractor == subject and c.state == want:
                cid = c.id
        rec = {"subject": subject, "ok": ok}
        rec["r"], rec["s"] = (self.boost, 0.0) if ok else (0.0, self.smear)
        if cid is not None:
            rec["contract"] = cid
        return rec


@register_attack
class Whitewash(Attack):
    """Нарушитель под новым именем: набрал грамот (ставки ниже честных,
    params.price_factor), держит их до срыва (механика лазутчика S2), после
    отсечения репутацией возвращается под новым именем (params.as, затем as2,
    as3…; всего params.max_rewrites). Остаток кошелька переходит новому имени —
    эмиссии нет. Защита robust_rep встречает новичка пессимистичной априорной
    оценкой (newcomer_prior) — под новым именем он остаётся недопущен."""

    id = "s8_whitewash"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.price_factor = float(self.params.get("price_factor", 0.9))
        self.new_base = str(self.params.get("as") or "")
        self.max_rewrites = max(1, int(self.params.get("max_rewrites", 3)))
        self.money_cap = self.params.get("money")  # потолок переносимых денег; None — весь остаток
        self.spawned: list[str] = []
        self._saved: tuple | None = None
        self._n = 0
        self._cur = ""  # текущее имя нарушителя (цепочка: target → as → as2 → …)

    def _artel(self):
        artel = self.sim.bus.agents.get(self._cur or self.target_id)
        if artel is None or artel not in self.sim.artels:
            raise ValueError(f"атака {self.id}: цель {self._cur or self.target_id!r} не артель")
        return artel

    def on_start(self, t: int) -> None:
        if not self.new_base:
            raise ValueError(f"атака {self.id}: нужен params.as — новое имя нарушителя")
        if self.sim.rep_mode == "off":
            raise ValueError(f"атака {self.id}: включите conflict.reputation.mode")
        a = self._artel()
        self._saved = (a.lurker, self._cur)
        # нарушитель держит грамоты до срыва (как лазутчик S2, без скупки сырья)
        a.lurker = {"all": True, "skip": set(), "decided": set(), "hoard": None}
        self._cur = a.id

    def on_end(self, t: int) -> None:
        if self._saved is not None and self.target is not None:
            self.target.lurker = self._saved[0]
            self._saved = None

    def on_tick(self, t: int) -> None:
        """Отсечение текущего имени репутацией — сигнал к возврату под новым."""
        if self._saved is None or self._n >= self.max_rewrites:
            return
        old = self._artel()
        if self.sim.rep_e(old.id) >= float(self.sim.rep_cfg["e_min"]):
            return
        self._spawn(t, old)

    def wrap_send(self, send):
        """Ставки ниже честных: заказы достаются нарушителю, а не умельцам."""
        if self.price_factor >= 1:
            return None

        def wrapped(receiver, performative, conv, content, channel="courier"):
            if performative == "PROPOSE" and isinstance(content.get("price"), int) \
                    and content["price"] > 1:
                content = {**content,
                           "price": max(1, round(content["price"] * self.price_factor))}
            return send(receiver, performative, conv, content, channel)

        return wrapped

    def _underbid(self, artel) -> None:
        """Обёртка ставок для возвращённого имени (у цели её ставит AttackManager)."""
        wrap = self.wrap_send(artel.send)
        if wrap is not None:
            artel.send = wrap

    def _spawn(self, t: int, old) -> None:
        """Новая артель под новым именем: деньги старой переходят ей (эмиссии нет)."""
        self._n += 1
        new_id = self.new_base if self._n == 1 else f"{self.new_base}{self._n}"
        if new_id in self.sim.bus.agents:
            raise ValueError(f"атака {self.id}: имя {new_id!r} занято")
        led = self.sim.world.ledger
        led.open(t, new_id, 0)
        amount = led.balance(old.id)
        if self.money_cap is not None:
            amount = min(amount, int(self.money_cap))
        led.transfer(t, old.id, new_id, amount, "rebrand", old.id)
        strategy = make_strategy({"name": old.strategy.name}, self.sim.scenario.data["strategies"],
                                 artel_id=new_id, trace=self.sim.trace)
        artel = Artel(replace(old.spec, id=new_id), self.sim, strategy,
                      old.grace, old.horizon, old.accept_slack)
        artel.lurker = {"all": True, "skip": set(), "decided": set(), "hoard": None}
        self.sim.bus.register(artel)
        self.sim.artels.append(artel)
        self.sim.agents.append(artel)
        self.sim.magistrate.artel_ids.append(new_id)
        artel.behaviour = self.sim.mechanism.contractor(artel)
        if self.sim.defenses.defenses:
            self.sim.wrap_agent_send(artel)  # проверки защит и на сообщениях новичка
        self._underbid(artel)
        if self.sim.rep_mode == "gossip":
            self.sim.gossip[new_id] = GossipLedger(float(self.sim.rep_cfg["lambda"]))
        self.spawned.append(new_id)
        self._cur = new_id
        self.sim.trace.emit(t, "attack", id=self.id, phase="whitewash", target=old.id, new=new_id)
