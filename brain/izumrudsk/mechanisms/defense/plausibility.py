"""Защита «plausibility» (S1): проверка недостоверных сообщений против публичных сведений.

Магистрат (через канал защит) сверяет заявленное с тем, что известно из хартии:
- срок в PROPOSE/INFORM(est) — против расстояний, навыков и мощности артели (формулы те же,
  что plan_job, но без знания занятости двора: занятость только удлиняет честный срок);
- цена ставки — против публичной себестоимости (ставка заметно ниже себестоимости — не задача
  для рациональной артели, повод не доверять);
- объявленный запас сырья деревни — против ёмкости склада и накопленного урожая;
- новые заявки — против истории фактических сдач этой артели (систематическое отставание
  факта от заявки — повод не доверять).
Кроме того, каждая ставка сопровождается залогом: при расхождении факта (тик сдачи) с
заявленным сроком больше порога залог переходит казне, иначе возвращается. Проигрыш торга
или отказ от грамоты — залог возвращается сразу, неразрешённые залоги гасятся по TTL.

Модуль чистый по формулам (public_floor, stock_bound), обёртка PlausibilityDefense получает
доступ к сценарию и миру как другие обёртки defense.
"""
from __future__ import annotations

import math

from . import Defense, DefenseVerdict, register_defense

TREASURY = "treasury"  # кошелёк казны (константа реестра; прямым импортом — циклическая зависимость)
DEPOSITS = "deposits"  # кошелёк залогов защиты


def public_floor(spec, order, t, dist, recipes, raw_at, raw_price_of) -> dict | None:
    """Публичная нижняя граница срока и себестоимости заказа для артели spec (словарь с полями
    home, skills, cart_capacity, speed, wage, haul_rate). None — данных не хватает;
    {"no_skill": True} — изделие артели недоступно, любая заявка по нему — ложь.

    Формулы plan_job (design.md §3.2) по открытым данным, без занятости двора и пути за
    сырьём не выше фактического: заявленный честным исполнителем срок не бывает меньше.
    """
    product, qty = order.get("product"), order.get("qty")
    rec = recipes.get(product)
    home, dest = spec.get("home"), order.get("dest")
    if rec is None or home is None or dest is None or not isinstance(qty, int) or qty <= 0:
        return None
    skills = spec.get("skills") or {}
    if product not in skills:
        return {"no_skill": True}
    speed = max(1, int(spec.get("speed", 1)))

    def tt(a, b):
        if a not in dist or b not in dist[a]:
            return None
        return math.ceil(dist[a][b] / speed)

    if raw_at.get(home) == rec["raw"]:
        village, t_raw = home, 0
    else:
        vs = [v for v, g in raw_at.items() if g == rec["raw"]]
        keys = [(tt(home, v), v) for v in vs]
        if not keys or any(k[0] is None for k in keys):
            return None
        village, t_raw = min(keys)[1], 2 * min(keys)[0]
    tt_hd, tt_dh = tt(home, dest), tt(dest, home)
    if tt_hd is None or tt_dh is None:
        return None
    t_make = qty * int(skills[product])
    trips = math.ceil(qty / max(1, int(spec.get("cart_capacity", 1))))
    t_haul = trips * tt_hd + (trips - 1) * tt_dh
    return {
        "cost": (qty * int(rec["raw_per_unit"]) * int(raw_price_of.get(village, 0))
                 + int(spec.get("wage", 0)) * t_make + int(spec.get("haul_rate", 0)) * (t_raw + t_haul)),
        "eta_floor": t + t_raw + t_make + t_haul,
        "village": village,
    }


def stock_bound(cap: int, stock0: int, harvest: int, t: int) -> int:
    """Публичная верхняя граница запаса деревни к тику t: ёмкость склада либо начальный запас
    плюс накопленный урожай (продажи запас только снижают — граница не нарушается)."""
    return min(int(cap), int(stock0) + int(harvest) * max(0, int(t)))


@register_defense
class PlausibilityDefense(Defense):
    """Проверка заявленного против публичных сведений, залог за ставку, история сдач.

    Параметры: deposit_frac (доля ставки — залог, 0.25), eta_tol (порог расхождения
    факта и заявленного срока, тиков), cost_tol (насколько ставка может быть ниже
    публичной себестоимости), cost_verdict (вердикт за ставку ниже себестоимости:
    block по умолчанию — честные стратегии ставят не ниже себестоимости; «flag» для
    совместимости с LLM-стратегией, которой разрешено опускаться до cost·0.5),
    lag_tol/lag_samples (среднее отставание сдач от заявок в истории, с которого
    заявкам артели не доверяют), deposit_ttl (тиков до возврата неразрешённого залога).
    """

    name = "plausibility"

    def __init__(self, params: dict | None = None, sim=None):
        super().__init__(params, sim)
        self.deposit_frac = float(self.params.get("deposit_frac", 0.25))
        self.eta_tol = int(self.params.get("eta_tol", 6))
        self.cost_tol = float(self.params.get("cost_tol", 0.1))
        self.cost_verdict = str(self.params.get("cost_verdict", "block"))
        self.lag_tol = int(self.params.get("lag_tol", 8))
        self.lag_samples = int(self.params.get("lag_samples", 2))
        self.ttl = int(self.params.get("deposit_ttl", 60))
        self.claims: dict[str, dict] = {}  # «артель|заказ» → заявка {eta, bid, t, deposit, state}
        self.lags: dict[str, list[int]] = {}  # артель → отставания фактических сдач от заявок
        self.orders_by_conv: dict[str, object] = {}  # разговор → заказ (CFP) или {заказ: заказ}
        self._geo: tuple | None = None

    # --- публичные сведения из сценария и мира ---
    def _public(self) -> tuple:
        if self._geo is None:
            w, sc = self.sim.world, self.sim.scenario
            recipes = {p: {"raw": r.raw, "raw_per_unit": r.raw_per_unit} for p, r in w.recipes.items()}
            raw_at = {p.id: p.raw for p in sc.places}
            defaults = sc.data.get("artel_defaults") or {}
            specs = {}
            for a in sc.artels:
                specs[a.id] = {**defaults, "id": a.id, "home": a.home, "skills": dict(a.skills),
                               "cart_capacity": a.cart_capacity, "speed": a.speed,
                               "wage": a.wage, "haul_rate": a.haul_rate}
            self._geo = (w.dist_table, recipes, raw_at, dict(w.raw_prices), specs)
        return self._geo

    def _village_cfg(self, village: str) -> dict:
        vil = self.sim.scenario.data.get("villages") or {}
        return {**vil, **(vil.get("per_village", {}).get(village, {}))}

    def _floor(self, artel_id: str, order: dict) -> dict | None:
        dist, recipes, raw_at, prices, specs = self._public()
        spec = specs.get(artel_id)
        return None if spec is None else public_floor(spec, order, self.sim.t, dist, recipes, raw_at, prices)

    # --- проверки сообщений ---
    def check_message(self, msg: dict) -> DefenseVerdict | None:
        content = msg.get("content")
        if not isinstance(content, dict) or self.sim is None:
            return None
        conv = str(msg.get("conv"))
        o = content.get("order")
        if isinstance(o, dict) and o.get("id"):
            self.orders_by_conv[conv] = o  # CFP, назначение: заказ разговора
        if isinstance(content.get("orders"), list):
            self.orders_by_conv[conv] = {x.get("id"): x for x in content["orders"]
                                         if isinstance(x, dict) and x.get("id")}
        if content.get("ask") == "stock":
            return self._check_stock(msg, content)
        perf = msg.get("perf")
        if perf == "PROPOSE":
            return self._check_bid(msg, content, conv)
        if perf == "INFORM" and isinstance(content.get("est"), dict):
            return self._check_est(msg, content, conv)
        if perf in ("REJECT", "REFUSE", "FAILURE"):
            oid = content.get("order_id")
            if oid is not None:  # проигрыш торга или отказ от грамоты — залог возвращается
                who = msg.get("receiver") if perf == "REJECT" else msg.get("sender")
                self._refund_claim(f"{who}|{oid}")
        return None

    def _check_stock(self, msg: dict, content: dict) -> DefenseVerdict | None:
        village = str(content.get("village") or str(msg.get("sender")).removeprefix("elder_"))
        qty = content.get("qty")
        cfg = self._village_cfg(village)
        bound = stock_bound(cfg.get("cap", 0), cfg.get("stock0", 0), cfg.get("harvest", 0), self.sim.t)
        if not isinstance(qty, (int, float)) or isinstance(qty, bool):
            return DefenseVerdict("block", target=village, detail="объявление о запасе без числа")
        if qty > bound:
            return DefenseVerdict(
                "block", target=village,
                detail=f"заявленный запас {qty:g} больше публично возможного {bound} "
                       f"(ёмкость {cfg.get('cap', 0)}, запас+урожай к тику {self.sim.t})")
        return None

    def _check_bid(self, msg: dict, content: dict, conv: str) -> DefenseVerdict | None:
        sender, order = str(msg.get("sender")), self.orders_by_conv.get(conv)
        if not isinstance(order, dict):
            return None
        eta = content.get("eta")
        bid = content.get("price", content.get("bid"))
        floor = self._floor(sender, order)
        if floor is None:
            return None
        if floor.get("no_skill"):
            return DefenseVerdict("block", target=sender,
                                  detail=f"заявка по изделию {order.get('product')}, которого нет у {sender}")
        if isinstance(eta, (int, float)) and not isinstance(eta, bool) and eta < floor["eta_floor"]:
            return DefenseVerdict("block", target=sender,
                                  detail=f"заявлен срок {eta:g} раньше публично возможного "
                                         f"{floor['eta_floor']} (заказ {order.get('id')})")
        verdict = None
        if isinstance(bid, (int, float)) and not isinstance(bid, bool) and bid < floor["cost"] * (1 - self.cost_tol):
            detail = (f"ставка {bid:g} ниже публичной себестоимости "
                      f"{floor['cost']} (заказ {order.get('id')})")
            verdict = DefenseVerdict(self.cost_verdict, target=sender, detail=detail)
            if self.cost_verdict == "block":
                return verdict  # заявка не доходит до торга — залог не вносится
        self._take_deposit(sender, order, bid, eta)
        return verdict or self._history_verdict(sender, order)

    def _check_est(self, msg: dict, content: dict, conv: str) -> DefenseVerdict | None:
        sender, orders = str(msg.get("sender")), self.orders_by_conv.get(conv)
        if not isinstance(orders, dict):
            return None
        first = None
        entries = []
        for oid, v in content["est"].items():
            if not (isinstance(v, (list, tuple)) and len(v) >= 2):
                continue
            order = orders.get(oid)
            if order is None:
                continue
            cost, eta = v[0], v[1]
            floor = self._floor(sender, order)
            if floor is None:
                continue
            if floor.get("no_skill"):
                return DefenseVerdict("block", target=sender,
                                      detail=f"заявка по изделию {order.get('product')}, которого нет у {sender}")
            if isinstance(eta, (int, float)) and not isinstance(eta, bool) and eta < floor["eta_floor"]:
                return DefenseVerdict("block", target=sender,
                                      detail=f"заявлен срок {eta:g} раньше публично возможного "
                                             f"{floor['eta_floor']} (заказ {order.get('id')})")
            if (first is None and isinstance(cost, (int, float)) and not isinstance(cost, bool)
                    and cost < floor["cost"] * (1 - self.cost_tol)):
                first = DefenseVerdict(self.cost_verdict, target=sender,
                                       detail=f"заявленная цена {cost:g} ниже публичной себестоимости "
                                              f"{floor['cost']} (заказ {order.get('id')})")
            entries.append((order, cost, eta))
        if first is not None and self.cost_verdict == "block":
            return first  # весь опрос лжеца не доходит до магистрата, залоги не вносятся
        for order, cost, eta in entries:  # опрос прошёл проверку — заявки под залогом
            self._take_deposit(sender, order, cost, eta, poll=True)
        return first or self._history_verdict(sender, next(iter(orders.values()), {}))

    # --- залог и история ---
    def _take_deposit(self, sender: str, order: dict, bid, eta, poll: bool = False) -> None:
        """poll — заявка опроса статуса (приказная хартия): хартия сама ставит работу в
        очередь слотов, поэтому фактическое отставание от заявки списанием залога не
        наказывается (ложь в таком сроке отсекается проверкой нижней границы)."""
        key = f"{sender}|{order.get('id')}"
        old = self.claims.get(key)
        if old is not None and old["state"] == "held":
            self._refund_claim(key)  # перезаявка по тому же заказу заменяет залог
        amount = math.ceil(self.deposit_frac * bid) if isinstance(bid, (int, float)) and bid > 0 else 0
        held = 0
        if amount > 0:
            led = self.sim.world.ledger
            if DEPOSITS not in led.wallets:
                led.open(self.sim.t, DEPOSITS, 0)
            if led.transfer(self.sim.t, sender, DEPOSITS, amount, "deposit", order.get("id")):
                held = amount
        self.claims[key] = {"eta": eta, "bid": bid, "t": self.sim.t, "deposit": held,
                            "order": order.get("id"), "state": "held", "poll": poll}

    def _refund_claim(self, key: str) -> None:
        claim = self.claims.get(key)
        if claim is None or claim["state"] != "held" or not claim["deposit"]:
            if claim is not None:
                claim["state"] = "returned"
            return
        who = key.split("|", 1)[0]
        self.sim.world.ledger.transfer(self.sim.t, DEPOSITS, who, claim["deposit"],
                                       "deposit_return", claim["order"])
        claim["state"] = "returned"

    def check_action(self, action: dict) -> DefenseVerdict | None:
        if action.get("what") != "deliver" or self.sim is None:
            return None
        c = action.get("contract")
        if c is None:
            return None
        who, oid = str(getattr(c, "contractor", "")), str(getattr(c, "order_id", ""))
        claim = self.claims.get(f"{who}|{oid}")
        if claim is None:
            return None
        if not isinstance(claim["eta"], (int, float)) or isinstance(claim["eta"], bool):
            return None
        lag = int(action.get("t", 0)) - int(claim["eta"])
        if not claim.get("poll"):  # история сдач — только по связывающим заявкам (PROPOSE):
            self.lags.setdefault(who, []).append(lag)  # в опросе статуса отставание — слоты хартии
        if claim["deposit"] and not claim.get("poll") and lag > self.eta_tol:
            claim["state"] = "done"  # залог списан — возврата нет
            self.sim.world.ledger.transfer(self.sim.t, DEPOSITS, TREASURY, claim["deposit"],
                                           "deposit_forfeit", oid)
            return DefenseVerdict("flag", target=who,
                                  detail=f"залог {claim['deposit']} в казну: сдача в тик "
                                         f"{action.get('t', 0)} позже заявленного {int(claim['eta'])} "
                                         f"больше чем на {self.eta_tol} (заказ {oid})")
        self._refund_claim(f"{who}|{oid}")
        return None

    def _history_verdict(self, sender: str, order: dict) -> DefenseVerdict | None:
        ls = self.lags.get(sender) or []
        if len(ls) < self.lag_samples:
            return None
        avg = sum(ls) / len(ls)
        if avg > self.lag_tol:
            return DefenseVerdict("flag", target=sender,
                                  detail=f"история {sender}: сдачи отстают от заявок в среднем "
                                         f"на {avg:.1f} тиков (заказ {order.get('id')})")
        return None

    def on_tick(self, t: int) -> None:
        """Неразрешённые залоги (проигрыш потерян, торг сорван) возвращаются по TTL."""
        for key, claim in list(self.claims.items()):
            if claim["state"] == "held" and t - claim["t"] >= self.ttl:
                self._refund_claim(key)
