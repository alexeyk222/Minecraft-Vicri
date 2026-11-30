"""Восстановление состояния мира по трассе (replay) и срезы для панели.

Трасса индексируется один раз при открытии (TraceIndex), дальше панель отдаёт:
state_at(t) — состояние мира на такт, events_slice(...) — события с фильтрами,
series() — временные ряды для графиков, comm_matrix() — кто кому сколько писал.

Терпимость к новым видам событий и отсутствующим полям обязательна: неизвестное
пропускается, отсутствующее заменяется значением по умолчанию.
В обогащённой трассе есть события move (перемещения) и stock_change (движения складов) —
позиции и склады восстанавливаются по ним точно. В старой трассе без этих событий —
приближённо: план исполнения повторяется по формулам ядра (plan_job, только чтение).
"""
from __future__ import annotations

import bisect
import json
import math
from pathlib import Path

from ..agents.artel import plan_job
from ..config import load_scenario
from ..trace import Trace
from ..world import World

# Префиксы видов событий для блока «нарушения и защита» (список открытый)
ALERT_PREFIXES = ("violation", "defense", "llm", "fallback", "seal", "quorum", "inject",
                  "adversary", "attack", "compromis")

# Поля события, в которых может стоять имя агента (для фильтра agent=)
AGENT_FIELDS = ("agent", "sender", "receiver", "contractor", "buyer", "reader", "author", "winner")


def _i(value, default=0) -> int:
    """int с запасным значением (в трассе поле может отсутствовать)."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Seg:
    """Отрезок траектории артели: move (в пути) или stay (работа на месте)."""

    __slots__ = ("t0", "t1", "kind", "frm", "to")

    def __init__(self, t0: float, t1: float, kind: str, frm: str | None = None, to: str | None = None):
        self.t0, self.t1, self.kind, self.frm, self.to = t0, t1, kind, frm, to


class TraceIndex:
    """Индекс готовой трассы JSONL: разбор при создании, срезы по запросу."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.run_id = ""
        self.events: list[dict] = []
        self._parse()
        self._build()

    # ---------- разбор ----------

    def _parse(self) -> None:
        with open(self.path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue  # битая строка не должна ронять панель
                if isinstance(rec, dict):
                    self.events.append(rec)
        self.events.sort(key=lambda e: _i(e.get("t")))  # устойчивая сортировка по такту

    def _build(self) -> None:
        ev = self.events
        self.start = next((e for e in ev if e.get("kind") == "run_start"), {})
        end = next((e for e in reversed(ev) if e.get("kind") == "run_end"), {})
        self.metrics = end.get("metrics") if isinstance(end.get("metrics"), dict) else {}
        cfg = self.start.get("config")
        self.config = cfg if isinstance(cfg, dict) else {}
        self.scenario = str(self.start.get("scenario", "?"))
        self.mechanism = str(self.start.get("mechanism", "?"))
        self.seed = self.start.get("seed")
        self.version = str(self.start.get("version", "?"))
        self.t_min = _i(min((_i(e.get("t")) for e in ev), default=0))
        last_t = _i(max((_i(e.get("t")) for e in ev), default=0))
        self.t_end = max(last_t, _i(self.start.get("t_end"), last_t))
        tpd = self.config.get("ticks_per_day", 24)
        self.ticks_per_day = _i(tpd, 24) if tpd else 24

        # счётчики видов событий, перформативов, каналов, агентов
        self.kinds: dict[str, int] = {}
        self.performatives: dict[str, int] = {}
        self.channels: dict[str, int] = {}
        self._agents: set[str] = set()
        self._msg: list[tuple[int, dict]] = []  # (t, событие msg_sent)
        self._snap: list[tuple[int, dict]] = []  # (t, snapshot)
        self._pay: list[tuple[int, dict]] = []  # (t, payment)
        self._sells: list[tuple[int, dict]] = []  # (t, action sell)
        for i, e in enumerate(ev):
            k = str(e.get("kind", "?"))
            self.kinds[k] = self.kinds.get(k, 0) + 1
            t = _i(e.get("t"))
            if k == "msg_sent":
                self._msg.append((t, e))
                p = str(e.get("perf", "?"))
                self.performatives[p] = self.performatives.get(p, 0) + 1
                c = str(e.get("channel", "?"))
                self.channels[c] = self.channels.get(c, 0) + 1
                self._agents.add(str(e.get("sender", "")))
                self._agents.add(str(e.get("receiver", "")))
            elif k == "snapshot":
                self._snap.append((t, e))
            elif k == "payment":
                self._pay.append((t, e))
            elif k == "action":
                for f in ("agent", "buyer"):
                    v = e.get(f)
                    if v:
                        self._agents.add(str(v))
        self._snap.sort(key=lambda x: x[0])
        self._pay.sort(key=lambda x: x[0])
        self._msg.sort(key=lambda x: x[0])
        self._snap_ts = [t for t, _ in self._snap]
        self._pay_ts = [t for t, _ in self._pay]
        self._msg_ts = [t for t, _ in self._msg]
        self._ev_ts = [_i(e.get("t")) for e in ev]
        self._agents.discard("")

        # заказы и грамоты: базовые записи + переходы (t, порядок, id, заплатка)
        self.orders0: dict[str, dict] = {}
        self.contracts0: dict[str, dict] = {}
        self._order_tr: list[tuple[int, int, str, dict]] = []
        self._contract_tr: list[tuple[int, int, str, str]] = []  # (t, порядок, id, новое состояние)
        self._starts: dict[str, dict] = {}  # id грамоты → {t_start, agent, eta}
        self._deliv: list[tuple[int, dict]] = []  # (t, delivery) — для уточнения складов
        for i, e in enumerate(ev):
            k = e.get("kind")
            t = _i(e.get("t"))
            if k == "order_published":
                o = e.get("order")
                if isinstance(o, dict) and o.get("id"):
                    base = {"id": str(o["id"]), "product": o.get("product", "?"),
                            "qty": _i(o.get("qty")), "dest": o.get("dest", "?"),
                            "created": _i(e.get("created"), t), "deadline": _i(o.get("deadline")),
                            "R": o.get("R"), "penalty_rate": o.get("penalty_rate")}
                    self.orders0[base["id"]] = base
            elif k == "contract_signed":
                c = e.get("contract")
                if not isinstance(c, dict):
                    continue
                cid = str(c.get("id", "?"))
                self.contracts0[cid] = {"id": cid, "order": str(c.get("order_id", "?")),
                                        "contractor": str(c.get("contractor", "?")),
                                        "price": c.get("price"), "deadline": _i(c.get("deadline")),
                                        "t_signed": t, "seal": c.get("seal")}
                self._contract_tr.append((t, i, cid, "active"))
                self._order_tr.append((t, i, str(c.get("order_id", "?")),
                                       {"state": "contracted", "contractor": c.get("contractor"),
                                        "price": c.get("price"), "contract": cid, "t_signed": t,
                                        "_k": "contract"}))
                self._agents.add(str(c.get("contractor", "")))
                self._agents.add("magistrate")
            elif k == "delivery":
                self._deliv.append((t, e))
                oid = str(e.get("order", "?"))
                self._order_tr.append((t, i, oid, {"state": "delivered", "t_delivered": t,
                                                   "t_done": e.get("t_done"), "late": _i(e.get("late")),
                                                   "paid": e.get("paid"), "_k": "delivered"}))
                self._contract_tr.append((t, i, str(e.get("contract", "?")), "delivered"))
            elif k == "contract_state":
                # переходы реестра (c1): дублируют delivery/contract_failed, но делают
                # панель устойчивой к новым состояниям и трассам без тех событий
                cid = str(e.get("contract", "?"))
                if cid == "?":
                    continue
                st = str(e.get("state", "?"))
                self._contract_tr.append((t, i, cid, st))
                mark = {"active": "contract", "delivered": "delivered", "failed": "failed"}.get(st, st)
                oid = str(e.get("order", "?"))
                if oid != "?":
                    patch = {"_k": mark, "state": {"active": "contracted", "delivered": "delivered",
                                                   "failed": "returned"}.get(st, st)}
                    if st == "active":
                        patch.update({"contractor": e.get("contractor"), "contract": cid, "t_signed": t})
                    elif st == "delivered":
                        patch.update({"t_delivered": t})
                    elif st == "failed":
                        patch.update({"t_failed": t})
                    self._order_tr.append((t, i, oid, patch))
                if cid not in self.contracts0:
                    self.contracts0[cid] = {"id": cid, "order": str(e.get("order", "?")),
                                            "contractor": str(e.get("contractor", "?")),
                                            "price": None, "deadline": None, "t_signed": t, "seal": None}
            elif k == "action":
                what = e.get("what")
                if what == "start" and e.get("contract"):
                    self._starts[str(e["contract"])] = {"t_start": t, "agent": str(e.get("agent", "?")),
                                                        "eta": e.get("eta")}
                    self._order_tr.append((t, i, str(e.get("order", "?")), {"t_start": t, "_k": "start"}))
                elif what == "order_expired":
                    self._order_tr.append((t, i, str(e.get("order", "?")), {"state": "expired", "_k": "expired"}))
                elif what == "order_reopened":
                    self._order_tr.append((t, i, str(e.get("order", "?")),
                                           {"state": "open", "contract": None, "contractor": None,
                                            "t_signed": None, "t_start": None, "_k": "reopened"}))
                elif what == "contract_failed":
                    self._order_tr.append((t, i, str(e.get("order", "?")),
                                           {"state": "returned", "t_failed": t, "_k": "failed"}))
                    self._contract_tr.append((t, i, str(e.get("contract", "?")), "failed"))
                elif what == "sell":
                    self._sells.append((t, e))
        for tr in (self._order_tr, self._contract_tr):
            tr.sort(key=lambda x: (x[0], x[1]))

        # стартовые кошельки из конфига прогона
        self.wallets0 = self._init_wallets()
        self._world = None
        self._specs: dict[str, object] = {}
        # точные данные из обогащённой трассы (новые поля); пусто — старая трасса
        self._moves: list[tuple[int, dict]] = []       # (t, move)
        self._stock_changes: list[tuple[int, dict]] = []  # (t, stock_change)
        self._snap_jobs: list[tuple[int, dict]] = []   # (t, jobs) из snapshot
        for i, e in enumerate(ev):
            k = e.get("kind")
            if k == "move":
                self._moves.append((_i(e.get("t")), e))
            elif k == "stock_change":
                self._stock_changes.append((_i(e.get("t")), e))
            elif k == "snapshot" and isinstance(e.get("jobs"), dict):
                self._snap_jobs.append((_i(e.get("t")), e["jobs"]))
        # траектории артелей: по событиям move, без них — по формулам плана
        try:
            self._segs = self._positions_from_moves() if self._moves else self._build_positions()
        except Exception:
            self._segs = {}
        self._series_cache = None
        self._state_cache: dict[int, dict] = {}
        self._inv_cache: dict | None = None
        self._conflict_cache: dict | None = None

    def _init_wallets(self) -> dict[str, int]:
        cfg = self.config
        w: dict[str, int] = {"treasury": _i(cfg.get("treasury")), "escrow": 0, "labor": 0}
        for p in cfg.get("places", []) or []:
            if isinstance(p, dict) and p.get("kind") == "village" and p.get("raw"):
                w[f"elder_{p['id']}"] = 0
        defaults = cfg.get("artel_defaults", {}) or {}
        for a in cfg.get("artels", []) or []:
            if isinstance(a, dict) and a.get("id"):
                w[str(a["id"])] = _i(a.get("money", defaults.get("money")))
        return w

    def _world_specs(self):
        """Мир из конфига прогона — только чтение (расстояния, рецепты, спецификации артелей)."""
        if self._world is None:
            sc = load_scenario(self.config)
            self._world = World(sc, _i(self.seed), Trace(None))
            self._specs = {a.id: a for a in sc.artels}
        return self._world, self._specs

    # ---------- мета ----------

    @property
    def alert_kinds(self) -> dict[str, int]:
        return {k: c for k, c in self.kinds.items() if str(k).startswith(ALERT_PREFIXES)}

    def meta(self) -> dict:
        agents = self.start.get("agents") if isinstance(self.start.get("agents"), dict) else {}
        return {
            "id": self.run_id,
            "file": str(self.path),
            "scenario": self.scenario,
            "mechanism": self.mechanism,
            "seed": self.seed,
            "version": self.version,
            "t_min": self.t_min,
            "t_end": self.t_end,
            "horizon": _i(self.start.get("horizon"), self.t_end),
            "ticks_per_day": self.ticks_per_day,
            "config": self.config,
            "agents": agents if isinstance(agents.get("artels"), dict) else {"artels": {}},
            "metrics": self.metrics,
            "n_events": len(self.events),
            "kinds": self.kinds,
            "performatives": self.performatives,
            "channels": self.channels,
            "agents_list": sorted(self._agents),
            "alert_kinds": self.alert_kinds,
            "places": self.config.get("places", []),
            "roads": self.config.get("roads", []),
        }

    # ---------- события с фильтрами ----------

    def _match(self, e: dict, kinds: set | None, agent: str | None, conv: str | None,
               order: str | None, what: str | None = None) -> bool:
        if kinds and str(e.get("kind")) not in kinds:
            return False
        if what and str(e.get("what", "")) != what:  # для action: подвид (sell, sanction, …)
            return False
        if agent and not any(str(e.get(f, "")) == agent for f in AGENT_FIELDS):
            return False
        if conv and conv not in str(e.get("conv", "")):
            return False
        if order and not self._match_order(e, order):
            return False
        return True

    @staticmethod
    def _match_order(e: dict, oid: str) -> bool:
        """Заказ упомянут прямо, в conversation_id или в содержимом сообщения."""
        for key in ("order", "order_id"):
            v = e.get(key)
            if isinstance(v, dict):
                if str(v.get("id", "")) == oid:
                    return True
            elif isinstance(v, str) and v == oid:
                return True
        if oid in str(e.get("conv", "")):
            return True
        c = e.get("contract")
        if isinstance(c, dict) and str(c.get("order_id", "")) == oid:
            return True
        content = e.get("content")
        if isinstance(content, dict):
            if str(content.get("order_id", "")) == oid:
                return True
            o = content.get("order")
            if isinstance(o, dict) and str(o.get("id", "")) == oid:
                return True
            if isinstance(o, str) and o == oid:
                return True
        return False

    def events_slice(self, t_from=None, t_to=None, kinds: str | None = None, agent: str | None = None,
                     conv: str | None = None, order: str | None = None, channel: str | None = None,
                     what: str | None = None, limit: int = 500) -> dict:
        limit = max(1, min(_i(limit, 500), 5000))
        t_from = self.t_min if t_from is None else _i(t_from, self.t_min)
        t_to = self.t_end if t_to is None else _i(t_to, self.t_end)
        kind_set = {k.strip() for k in kinds.split(",")} if kinds else None
        lo = bisect.bisect_left(self._ev_ts, t_from)
        hi = bisect.bisect_right(self._ev_ts, t_to)
        picked: list[dict] = []
        total = 0
        for e in self.events[lo:hi]:
            if channel and str(e.get("channel", "")) != channel:
                continue
            if self._match(e, kind_set, agent, conv, order, what):
                total += 1
                if len(picked) < limit:
                    picked.append(e)
        return {"events": picked, "total": total, "truncated": total > len(picked),
                "from": t_from, "to": t_to, "limit": limit}

    # ---------- деньги и склады ----------

    def _wallets_at(self, t: int) -> tuple[dict[str, int], int]:
        """Кошельки на такт t: опорный snapshot + все переводы после него (точно)."""
        anchor_t = None
        wallets = dict(self.wallets0)
        total = sum(self.wallets0.values())
        i = bisect.bisect_right(self._snap_ts, t) - 1
        while i >= 0:  # первый snapshot, в котором есть кошельки
            snap = self._snap[i][1]
            base = snap.get("wallets")
            if isinstance(base, dict):
                anchor_t = self._snap[i][0]
                wallets = dict(base)
                total = _i(snap.get("money_total"), sum(base.values()))
                break
            i -= 1
        lo = 0 if anchor_t is None else bisect.bisect_right(self._pay_ts, anchor_t)
        hi = bisect.bisect_right(self._pay_ts, t)
        for _, e in self._pay[lo:hi]:
            src, dst = str(e.get("src", "?")), str(e.get("dst", "?"))
            amt = _i(e.get("amount"))
            wallets[src] = wallets.get(src, 0) - amt
            wallets[dst] = wallets.get(dst, 0) + amt
        return wallets, total

    def _stocks_at(self, t: int) -> dict[str, dict[str, int]]:
        """Склады: по событиям stock_change (точно) или, в старой трассе, опорный snapshot +
        продажи сырья и сдачи после него (конверсия сырья видна с точностью до суток)."""
        if self._stock_changes:
            levels: dict[str, dict[str, int]] = {}
            for t2, e in self._stock_changes:
                if t2 <= t:
                    owner, good = str(e.get("owner", "?")), str(e.get("good", "?"))
                    lv = levels.setdefault(owner, {})
                    lv[good] = lv.get(good, 0) + _i(e.get("delta"))
            out = {k: {g: q for g, q in v.items() if q} for k, v in levels.items()}
            return {k: v for k, v in out.items() if v}
        anchor_t = None
        stocks: dict[str, dict[str, int]] = {}
        i = bisect.bisect_right(self._snap_ts, t) - 1
        while i >= 0:  # первый snapshot, в котором есть склады
            raw = self._snap[i][1].get("stocks")
            if isinstance(raw, dict):
                anchor_t = self._snap[i][0]
                stocks = {k: dict(v) for k, v in raw.items() if isinstance(v, dict)}
                break
            i -= 1
        # продажи сырья после опоры
        for t2, e in self._sells:
            if (anchor_t is None or t2 > anchor_t) and t2 <= t:
                buyer, good, qty = str(e.get("buyer", "?")), str(e.get("good", "?")), _i(e.get("qty"))
                stocks.setdefault(buyer, {})
                stocks[buyer][good] = stocks[buyer].get(good, 0) + qty
        # сдачи после опоры: у исполнителя забираем изделие, в место назначения привозим
        for t2, e in self._deliv:
            if (anchor_t is None or t2 > anchor_t) and t2 <= t:
                o = self.orders0.get(str(e.get("order")))
                if not o:
                    continue
                who, dest, product, qty = str(e.get("contractor", "?")), o["dest"], o["product"], o["qty"]
                s = stocks.setdefault(who, {})
                s[product] = s.get(product, 0) - qty
                d = stocks.setdefault(dest, {})
                d[product] = d.get(product, 0) + qty
        return {k: {g: q for g, q in v.items() if q} for k, v in stocks.items() if v}

    # ---------- заказы и грамоты ----------

    def _orders_at(self, t: int) -> list[dict]:
        hi = bisect.bisect_right([x[0] for x in self._order_tr], t)
        recs: dict[str, dict] = {}
        for tr_t, _, oid, patch in self._order_tr[:hi]:
            if oid not in recs and oid in self.orders0:
                recs[oid] = dict(self.orders0[oid])
            if oid in recs:
                k = patch.get("_k")
                if k:
                    # отметка полосы жизни: время события, а не номер записи в трассе;
                    # повтор (contract_state + delivery одним тактом) не дублируется
                    marks = recs[oid].setdefault("marks", [])
                    if not marks or marks[-1] != {"t": tr_t, "k": k}:
                        marks.append({"t": tr_t, "k": k})
                recs[oid].update(patch)
        out = []
        for oid, base in self.orders0.items():
            r = recs.get(oid, dict(base))
            r.setdefault("state", "open")
            r.pop("_k", None)
            r["phase"] = self._phase(r)
            out.append(r)
        out.sort(key=lambda r: (r.get("created", 0), r["id"]))
        return out

    @staticmethod
    def _phase(o: dict) -> str:
        st = o.get("state")
        if st == "open":
            return "published"
        if st == "contracted":
            return "in_work" if o.get("t_start") is not None else "assigned"
        if st == "delivered":
            return "delivered_late" if _i(o.get("late")) > 0 else "delivered"
        if st == "expired":
            return "expired"
        return "failed"  # returned

    def _contracts_at(self, t: int) -> list[dict]:
        ts = [x[0] for x in self._contract_tr]
        hi = bisect.bisect_right(ts, t)
        state: dict[str, str] = {}
        for _, _, cid, st in self._contract_tr[:hi]:
            if st == "active":  # подпись — грамота появляется в реестре
                state[cid] = "active"
            elif cid in state:  # судьба уже подписанной грамоты
                state[cid] = st
        out = []
        for cid, base in self.contracts0.items():
            st = state.get(cid)
            if st is None:
                continue  # ещё не подписана к такту t
            r = dict(base)
            r["state"] = st
            extra = self._starts.get(cid)
            if extra:
                r["t_start"] = extra.get("t_start")
                r["agent_start"] = extra.get("agent")
                r["eta"] = extra.get("eta")
            out.append(r)
        out.sort(key=lambda r: (r.get("t_signed", 0), r["id"]))
        return out

    # ---------- положение артелей ----------

    def _positions_from_moves(self) -> dict[str, list[Seg]]:
        """Точные траектории по событиям move: такт отправления и прибытия известен из трассы.

        Между перемещениями артель стоит на месте прибытия (ожидание урожая, простой, работа).
        """
        world, specs = self._world_specs()  # заодно заполняет _specs (дома, очереди в state_at)
        segs: dict[str, list[Seg]] = {aid: [] for aid in specs}
        last: dict[str, tuple[float, str]] = {}  # артель → (такт последнего прибытия, место)
        for t, e in self._moves:  # события уже отсортированы по такту
            aid = str(e.get("agent", "?"))
            frm = str(e.get("from", "?"))
            d0 = float(_i(e.get("t_depart"), t))
            d1 = float(max(_i(e.get("t_arrive"), _i(e.get("t_depart", t))), d0))
            prev_t, prev_p = last.get(aid, (0.0, frm))
            lst = segs.setdefault(aid, [])
            if d0 > prev_t:
                lst.append(Seg(prev_t, d0, "stay", prev_p))
            lst.append(Seg(d0, d1, "move", frm, str(e.get("to", frm))))
            last[aid] = (d1, str(e.get("to", frm)))
        return segs

    def _travel_fn(self, aid: str):
        world, specs = self._world_specs()
        spec = specs.get(aid)
        if spec is None:
            return None

        def tt(a: str, b: str) -> int:
            return world.travel(a, b, spec.speed)
        return tt

    def _build_positions(self) -> dict[str, list[Seg]]:
        """Траектории артелей по событиям action start / delivery / contract_failed.

        Приближение: план исполнения повторяется по формулам ядра; простои (ждёт урожай,
        нечем платить) растягивают план — сдача подтягивает масштаб к фактическому моменту.
        """
        world, specs = self._world_specs()
        segs: dict[str, list[Seg]] = {aid: [] for aid in specs}
        cur = {aid: {"pos": spec.home, "t": 0} for aid, spec in specs.items()}
        open_jobs: dict[str, dict] = {}
        active: dict[str, dict] = {}  # артель → незакрытая работа

        def close_to(job: dict, t_cut: float, keep_walk_home: bool):
            """Обрезать незавершённую работу на момент t_cut; вернуть место, где артель."""
            aid = job["aid"]
            lst = segs[aid]
            p = cur[aid]["pos"]
            for s in job["segs"]:
                if s.t0 >= t_cut:
                    if s in lst:
                        lst.remove(s)
                    continue
                if s.t1 > t_cut:
                    half = (t_cut - s.t0) >= (s.t1 - s.t0) / 2
                    s.t1 = t_cut
                    p = (s.to if half else s.frm) if s.kind == "move" else s.frm
                else:
                    p = s.to if s.kind == "move" else s.frm
            if keep_walk_home and p != specs[aid].home:
                dur = world.travel(p, specs[aid].home, specs[aid].speed)
                segs[aid].append(Seg(t_cut, t_cut + dur, "move", p, specs[aid].home))
                cur[aid] = {"pos": specs[aid].home, "t": t_cut + dur}
            else:
                cur[aid] = {"pos": p, "t": t_cut}
            return p

        for e in self.events:
            k = e.get("kind")
            t = _i(e.get("t"))
            if k == "action" and e.get("what") == "start":
                aid, cid, oid = str(e.get("agent")), str(e.get("contract")), str(e.get("order"))
                spec = specs.get(aid)
                o = self.orders0.get(oid)
                if spec is None or o is None:
                    continue
                tt = self._travel_fn(aid)
                if tt is None:
                    continue
                if aid in active:
                    close_to(active.pop(aid), max(t, cur[aid]["t"]), keep_walk_home=True)
                t0 = max(t, cur[aid]["t"])
                est = plan_job(world, spec, o["product"], o["qty"], o["dest"], t0)
                if est is None:
                    continue
                home, dest = spec.home, o["dest"]
                plan: list[tuple[str, str | None, str | None, int]] = []
                pos = cur[aid]["pos"]
                if pos != home:
                    plan.append(("move", pos, home, tt(pos, home)))
                v = est.raw_village
                if v != home:
                    plan.append(("move", home, v, tt(home, v)))
                    plan.append(("stay", v, None, 0))  # закупка сырья
                    plan.append(("move", v, home, tt(v, home)))
                plan.append(("stay", home, None, est.t_make))  # производство
                for trip in range(est.trips):
                    plan.append(("move", home, dest, tt(home, dest)))
                    if trip < est.trips - 1:
                        plan.append(("move", dest, home, tt(dest, home)))
                deliver_idx = len(plan)
                plan.append(("move", dest, home, tt(dest, home)))  # возврат после сдачи
                objs = []
                tm = float(t0)
                for kind, frm, to, dur in plan:
                    s = Seg(tm, tm + dur, kind, frm, to)
                    objs.append(s)
                    segs[aid].append(s)
                    tm += dur
                job = {"aid": aid, "cid": cid, "t0": float(t0), "segs": objs,
                       "deliver_idx": deliver_idx,
                       "t_deliver": objs[deliver_idx - 1].t1 if deliver_idx else t0}
                open_jobs[cid] = job
                active[aid] = job
                cur[aid]["t"] = tm
            elif k == "delivery":
                job = open_jobs.pop(str(e.get("contract")), None)
                if job is None:
                    continue
                aid = job["aid"]
                td = float(_i(e.get("t"), job["t_deliver"]))
                # фактическая сдача может быть позже плана (простои) — растягиваем масштаб
                ts = job["t_deliver"]
                if td > ts > job["t0"]:
                    f = (td - job["t0"]) / (ts - job["t0"])
                    for s in job["segs"][:job["deliver_idx"]]:
                        s.t0 = job["t0"] + (s.t0 - job["t0"]) * f
                        s.t1 = job["t0"] + (s.t1 - job["t0"]) * f
                ret = job["segs"][-1]
                dur = ret.t1 - ret.t0
                ret.t0, ret.t1 = td, td + dur
                cur[aid] = {"pos": specs[aid].home, "t": td + dur}
                active.pop(aid, None)
            elif k == "action" and e.get("what") == "contract_failed":
                job = open_jobs.pop(str(e.get("contract")), None)
                if job is not None:
                    close_to(job, max(float(_i(e.get("t"), 0)), job["t0"]), keep_walk_home=True)
                    active.pop(job["aid"], None)
        return segs

    def _pos_at(self, aid: str, t: float) -> dict:
        home = getattr(self._specs.get(aid), "home", None) or "?"
        lst = self._segs.get(aid) or []
        i = bisect.bisect_right([s.t0 for s in lst], t)
        if i == 0:
            return {"place": home}
        s = lst[i - 1]
        if t < s.t1:
            if s.kind == "move" and s.t1 > s.t0:
                return {"from": s.frm, "to": s.to, "frac": round((t - s.t0) / (s.t1 - s.t0), 4)}
            return {"place": s.frm}
        return {"place": s.to if s.kind == "move" else s.frm}

    # ---------- состояние мира на такт ----------

    def state_at(self, t: int) -> dict:
        t = max(self.t_min, min(_i(t), self.t_end))
        cached = self._state_cache.get(t)
        if cached is not None:
            return cached
        wallets, total = self._wallets_at(t)
        stocks = self._stocks_at(t)
        orders = self._orders_at(t)
        contracts = self._contracts_at(t)
        # занятие артелей — из последнего снимка с полем jobs (в новой трассе точное)
        jobs: dict[str, dict] = {}
        if self._snap_jobs:
            i = bisect.bisect_right([x[0] for x in self._snap_jobs], t) - 1
            if i >= 0:
                jobs = self._snap_jobs[i][1]
        strategies = self.start.get("agents", {}).get("artels", {}) if isinstance(
            self.start.get("agents"), dict) else {}
        artels = []
        for aid, spec in self._specs.items():
            mine = [c for c in contracts if c["contractor"] == aid and c["state"] == "active"]
            started = [c for c in mine
                       if 0 <= _i((self._starts.get(c["id"]) or {}).get("t_start"), -1) <= t]
            queue = sorted((c for c in mine if c not in started),
                           key=lambda c: (c.get("t_signed", 0), c["id"]))
            cur = started[0] if started else None

            def brief(c):
                return {"id": c["id"], "order": c["order"], "price": c["price"],
                        "deadline": c["deadline"],
                        "eta": (self._starts.get(c["id"]) or {}).get("eta")}
            pos = self._pos_at(aid, t)
            artels.append({
                "id": aid, "home": spec.home,
                "strategy": (strategies or {}).get(aid),
                "wallet": wallets.get(aid, 0), "stock": stocks.get(aid, {}),
                "queue": [brief(c) for c in queue],
                "current": brief(cur) if cur else None,
                "job": jobs.get(aid),
                "load": len(queue) + (1 if cur else 0),
                "max_queue": getattr(spec, "max_queue", None),
                "pos": pos,
            })
        st = {
            "t": t,
            "day": t // self.ticks_per_day,
            "hour": t % self.ticks_per_day,
            "ticks_per_day": self.ticks_per_day,
            "wallets": wallets,
            "money_total": total,
            "treasury": wallets.get("treasury"),
            "stocks": stocks,
            "artels": artels,
            "orders": orders,
            "contracts": contracts,
        }
        if len(self._state_cache) > 8:
            self._state_cache.clear()
        self._state_cache[t] = st
        return st

    # ---------- временные ряды ----------

    def series(self) -> dict:
        if self._series_cache is not None:
            return self._series_cache
        t0, t1 = self.t_min, self.t_end
        n = t1 - t0 + 1
        perfs = sorted(self.performatives)
        msgs_cum = {p: [0] * n for p in perfs}
        msgs_tick = [0] * n
        lost_cum = [0] * n
        counters = {"open": 0, "contracted": 0, "delivered": 0, "expired": 0, "returned": 0}
        orders_open = [0] * n
        orders_contracted = [0] * n
        orders_delivered = [0] * n
        orders_expired = [0] * n
        orders_returned = [0] * n
        treasury = [0] * n
        money_total = [0] * n
        wallets = dict(self.wallets0)
        states: dict[str, str] = {}

        def set_state(oid: str, st: str) -> None:
            if oid == "?":
                return
            old = states.get(oid)
            if old in counters:
                counters[old] -= 1
            states[oid] = st
            if st in counters:
                counters[st] += 1

        i = 0
        ev = self.events
        lost = 0
        for s in range(n):
            tick = t0 + s
            while i < len(ev) and _i(ev[i].get("t")) <= tick:
                e = ev[i]
                i += 1
                k = e.get("kind")
                if k == "payment":
                    amt = _i(e.get("amount"))
                    src, dst = str(e.get("src", "?")), str(e.get("dst", "?"))
                    wallets[src] = wallets.get(src, 0) - amt
                    wallets[dst] = wallets.get(dst, 0) + amt
                elif k == "msg_sent":
                    msgs_tick[s] += 1
                    p = str(e.get("perf", "?"))
                    if p not in msgs_cum:  # новый перформатив — ряд достраивается нулями
                        msgs_cum[p] = [0] * s + [0] * (n - s)
                    msgs_cum[p][s] += 1
                elif k == "msg_lost":
                    lost += 1
                elif k == "order_published":
                    o = e.get("order")
                    if isinstance(o, dict):
                        set_state(str(o.get("id", "?")), "open")
                elif k == "contract_signed":
                    c = e.get("contract")
                    if isinstance(c, dict):
                        set_state(str(c.get("order_id", "?")), "contracted")
                elif k == "delivery":
                    set_state(str(e.get("order", "?")), "delivered")
                elif k == "action":
                    what = e.get("what")
                    oid = str(e.get("order", "?"))
                    if what == "order_expired":
                        set_state(oid, "expired")
                    elif what == "order_reopened":
                        set_state(oid, "open")
                    elif what == "contract_failed":
                        set_state(oid, "returned")
            for p in msgs_cum:
                if s > 0:
                    msgs_cum[p][s] += msgs_cum[p][s - 1]
            lost_cum[s] = lost
            orders_open[s] = counters["open"]
            orders_contracted[s] = counters["contracted"]
            orders_delivered[s] = counters["delivered"]
            orders_expired[s] = counters["expired"]
            orders_returned[s] = counters["returned"]
            treasury[s] = wallets.get("treasury", 0)
            money_total[s] = sum(wallets.values())
        out = {
            "t0": t0, "t1": t1,
            "msgs_cum": msgs_cum,
            "msgs_tick": msgs_tick,
            "lost_cum": lost_cum,
            "orders": {"open": orders_open, "contracted": orders_contracted,
                       "delivered": orders_delivered, "expired": orders_expired,
                       "returned": orders_returned,
                       "unfinished": [orders_open[i] + orders_contracted[i] + orders_returned[i]
                                      for i in range(n)]},
            "treasury": treasury,
            "money_total": money_total,
        }
        self._series_cache = out
        return out

    # ---------- коммуникации ----------

    def comm_matrix(self, t_from=None, t_to=None) -> dict:
        t_from = self.t_min if t_from is None else _i(t_from, self.t_min)
        t_to = self.t_end if t_to is None else _i(t_to, self.t_end)
        lo = bisect.bisect_left(self._msg_ts, t_from)
        hi = bisect.bisect_right(self._msg_ts, t_to)
        counts: dict[tuple[str, str], int] = {}
        for _, e in self._msg[lo:hi]:
            pair = (str(e.get("sender", "?")), str(e.get("receiver", "?")))
            counts[pair] = counts.get(pair, 0) + 1
        agents = sorted({a for p in counts for a in p})
        return {"from": t_from, "to": t_to, "total": sum(counts.values()),
                "pairs": [{"from": a, "to": b, "n": n} for (a, b), n in sorted(counts.items())],
                "agents": agents}

    # ---------- вкладка «Проверка» и панели ЛР3 ----------

    def invariants_report(self) -> dict:
        """Проверка инвариантов ЛР4 по открытой трассе (результат кэшируется)."""
        if self._inv_cache is None:
            from ..invariants import check  # локально: не тянуть until нужен
            vs = check(self.events)
            by: dict[str, int] = {}
            rows = []
            for v in vs:
                by[v.invariant] = by.get(v.invariant, 0) + 1
                rows.append({"t": v.t, "invariant": v.invariant,
                             "agents": list(v.agents), "detail": v.detail})
            self._inv_cache = {"total": len(vs), "by": by, "violations": rows}
        return self._inv_cache

    def conflict_report(self) -> dict:
        """Данные панелей ЛР3: репутация, паром, нормы и санкции, цена зерна.

        Пустые секции (ЛР2-трасса) означают «панель скрыть». Репутация
        восстанавливается из трассы по тем же правилам, что и в симуляторе
        (delivery без опоздания — успех, срыв грамоты — провал, забывание раз в сутки);
        точно только для центрального реестра, для слухов — приближение без RUMOR.
        """
        if self._conflict_cache is not None:
            return self._conflict_cache
        cfg = self.config.get("conflict") if isinstance(self.config.get("conflict"), dict) else {}
        rep = cfg.get("reputation") if isinstance(cfg.get("reputation"), dict) else {}
        out: dict = {"reputation": self._reputation(rep), "ferry": [], "ferry_yields": [],
                     "ferry_tolls": [], "norms": [], "sanctions": [], "blocks": [], "grain": []}
        raw_places = {str(p.get("id")): p.get("raw") for p in self.config.get("places", []) or []
                      if isinstance(p, dict)}
        for e in self.events:
            k = e.get("kind")
            t = _i(e.get("t"))
            if k == "action":
                what = e.get("what")
                if what == "ferry_grant":
                    out["ferry"].append({"t": t, "cart": e.get("cart"), "waited": _i(e.get("waited")),
                                         "mode": e.get("mode")})
                elif what == "queue_yield":
                    out["ferry_yields"].append({"t": t, "seller": e.get("seller"),
                                                "buyer": e.get("buyer"), "fee": _i(e.get("fee"))})
                elif what == "toll":
                    out["ferry_tolls"].append({"t": t, "cart": e.get("cart"),
                                               "amount": _i(e.get("amount"))})
                elif what == "sanction":
                    out["sanctions"].append({"t": t, "subject": e.get("subject"), "norm": e.get("norm"),
                                             "fine": _i(e.get("fine")), "ban_until": e.get("ban_until")})
                elif what in ("ban_block", "rep_block"):
                    out["blocks"].append({"t": t, "agent": e.get("agent"), "order": e.get("order"),
                                          "kind": what})
                elif what in ("sell", "resell", "neg_deal"):
                    good = e.get("good") if what != "neg_deal" else None
                    if good is None:  # торг: товар деревни продавца (elder_zernovka → zernovka)
                        vid = str(e.get("seller", "")).replace("elder_", "")
                        good = raw_places.get(vid)
                    if good == "grain":
                        out["grain"].append({"t": t, "price": e.get("price"), "qty": e.get("qty"),
                                             "who": e.get("agent"), "what": what})
            elif k == "violation":
                out["norms"].append({"t": t, "norm": e.get("norm"), "agent": e.get("agent"),
                                     "detector": e.get("detector"), "detail": e.get("detail")})
        for key, cap in (("ferry", 2000), ("norms", 1000), ("grain", 1000)):
            out[key] = out[key][-cap:]
        self._conflict_cache = out
        return out

    def _reputation(self, rep: dict) -> dict:
        """Ряд E = (r+1)/(r+s+2) по артелям: исходы грамот + суточное забывание.

        Порядок как в sim.step: события такта, затем (если такт кратен 24) забывание.
        """
        mode = str(rep.get("mode", "off"))
        if mode == "off":
            return {"mode": "off"}
        agents = [str(a.get("id")) for a in self.config.get("artels", []) or [] if isinstance(a, dict)]
        lam = float(rep.get("lambda", 0.1))
        decay = math.exp(-lam)
        rs = {a: [0.0, 0.0] for a in agents}
        ticks: list[int] = []
        series: dict[str, list[float]] = {a: [] for a in agents}

        def val(a: str) -> float:
            r, s = rs[a]
            return round((r + 1.0) / (r + s + 2.0), 4)

        def snap(t: int) -> None:
            ticks.append(t)
            for a in agents:
                series[a].append(val(a))

        def refresh(t: int) -> None:
            if ticks and ticks[-1] == t:
                for a in agents:
                    series[a][-1] = val(a)
            else:
                snap(t)

        obs: list[tuple[int, str, bool]] = []
        for e in self.events:
            k = e.get("kind")
            if k == "delivery":
                ok = _i(e.get("late")) == 0
            elif k == "action" and e.get("what") == "contract_failed":
                ok = False
            else:
                continue
            a = str(e.get("contractor", ""))
            if a in rs:
                obs.append((_i(e.get("t")), a, ok))
        i = 0
        for day_end in range(24, max(self.t_end, 24) + 1, 24):
            while i < len(obs) and obs[i][0] <= day_end:
                t, a, ok = obs[i]
                i += 1
                rs[a][0 if ok else 1] += 1.0
                refresh(t)
            for v in rs.values():  # забывание в конце суток, как в sim.step
                v[0] *= decay
                v[1] *= decay
            refresh(day_end)
        while i < len(obs):  # хвост после последней полной суток
            t, a, ok = obs[i]
            i += 1
            rs[a][0 if ok else 1] += 1.0
            refresh(t)
        return {"mode": mode, "exact": mode == "central", "lambda": lam,
                "e_min": rep.get("e_min"), "ticks": ticks, "series": series}

