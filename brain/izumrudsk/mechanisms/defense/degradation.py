"""Защита «деградация» (ЛР4 S3, S9): реакция на отказ средств и центра.

Отказы видны по состоянию средств, которое портят атаки: board.burned (доска сгорела),
registry.down (реестр недоступен), молчание магистрата (S9). Реакции:
- реестр недоступен: регистрации не теряются — заказы с несостоявшейся подписью встают
  в очередь и переобъявляются после восстановления; приёмки откладываются (очередь),
  выплаты по неподтверждённым грамотам запрещены;
- магистрат молчит дольше порога — самоорганизация: временный координатор (наименьший
  id) ведёт механизм распределения от своего имени через шину, пока центр не вернётся;
- доска сгорела — объявления гонцами реализует сторона механизма board (board.py),
  здесь только отметка факта отказа в трассе (обнаружение);
- сервис LLM недоступен — правила применяются само собой (izumrudsk.llm.decide:
  любой сбой клиента означает fallback), защите делать нечего; измеряется метрикой
  llm_fallback_share.
"""
from __future__ import annotations

from . import Defense, DefenseVerdict, register_defense


class _MagistrateProxy:
    """Прокси «временного магистрата» для поведения менеджера механизма.

    Книга заказов — общая истина мира (как у магистрата), список артелей и рассылки —
    от имени координатора (сообщения считаются на шине честно).
    """

    def __init__(self, artel, sim):
        self.id = artel.id
        self.sim = sim
        self.orders = sim.world.orders
        self.artel_ids = sim.magistrate.artel_ids
        self._artel = artel

    def open_orders(self) -> list:
        return [o for o in self.orders.values() if o.state == "open"]

    def send(self, receiver, performative, conv, content, channel="courier"):
        return self._artel.send(receiver, performative, conv, content, channel)


class _Composite:
    """Поведение координатора: своя артельная сторона + менеджерская сторона механизма."""

    def __init__(self, contractor, manager):
        self.contractor = contractor
        self.manager = manager

    def on_message(self, msg):
        self.contractor.on_message(msg)
        self.manager.on_message(msg)

    def on_tick(self, t):
        self.contractor.on_tick(t)
        self.manager.on_tick(t)


@register_defense
class DegradationDefense(Defense):
    """Смена способа координации при отказе средства или центра. Без отказов — без действий."""

    name = "degradation"

    def __init__(self, params: dict | None = None, sim=None):
        super().__init__(params, sim)
        self.silence_threshold = int(self.params.get("magistrate_silence", 12))
        self.registry_down = False
        self.board_down = False
        self.silence_since: int | None = None
        self.coordinator: tuple[object, object, object] | None = None  # (артель, поведение, менеджер)
        self.deferred_delivers: list[dict] = []  # очередью: приёмки, отложенные до восстановления
        self.deferred_orders: dict[str, None] = {}  # очередь заказов с несостоявшейся регистрацией

    @classmethod
    def of(cls, sim) -> "DegradationDefense | None":
        """Включённая защита деградации в прогоне (для сторон механизмов); None — выключена."""
        mgr = getattr(sim, "defenses", None)
        if mgr is None:
            return None
        return next((d for d in mgr.defenses if isinstance(d, cls)), None)

    def _flag(self, detail: str, target: str = "") -> None:
        self.sim.trace.emit(self.sim.t, "defense", name=self.name, verdict="flag",
                            target=target, detail=detail)

    # --- состояние средств ---

    def _down(self) -> bool:
        return bool(getattr(self.sim.registry, "down", False))

    def _board_burned(self) -> bool:
        return any(getattr(getattr(f, "board", None), "burned", False) for f in self.sim.facilities)

    # --- реестр: очередь и запрет выплат ---

    def _flush(self, t: int) -> None:
        """Восстановление реестра: подтверждение отложенных приёмок и переобъявление заказов.

        Заявка извлекается из очереди до подтверждения: выплата внутри deliver не должна
        попасть под запрет выплат по неподтверждённым приёмкам.
        """
        while self.deferred_delivers:
            req = self.deferred_delivers.pop(0)
            c = self.sim.registry.contracts.get(req["contract_id"])
            if c is not None and c.state == "active":
                self.sim.registry.deliver(t, req["contract_id"], req["t_done"], req["cost"])
                self._flag(f"приёмка подтверждена после восстановления реестра (грамота {c.id})")
            else:
                self._flag(f"приёмка не подтверждена: грамота {req['contract_id']} уже не действует")
        for oid in sorted(self.deferred_orders):
            o = self.sim.world.orders.get(oid)
            if o is not None and o.state == "open" and o.deadline >= t:
                # регистрация не состоялась — заказ возвращается в обычный порядок распределения
                self._flag(f"регистрация возобновлена: заказ {oid} переобъявляется")
                self.sim.magistrate.behaviour.on_order_returned(o)
        self.deferred_orders = {}

    # --- магистрат: самоорганизация ---

    def _elect(self, t: int) -> None:
        art = min(self.sim.artels, key=lambda a: a.id)
        proxy = _MagistrateProxy(art, self.sim)
        manager = self.sim.mechanism.manager(proxy)
        saved = art.behaviour
        art.behaviour = _Composite(saved, manager)
        self.coordinator = (art, saved, manager)
        self.sim.trace.emit(t, "defense", name=self.name, verdict="flag", target=art.id,
                            detail=(f"магистрат молчит с тика {self.silence_since} ({t - self.silence_since} "
                                    f"≥ порога {self.silence_threshold}): самоорганизация, "
                                    f"временный координатор {art.id}"))

    def _retire(self, t: int) -> None:
        art, saved, _ = self.coordinator
        art.behaviour = saved
        self.coordinator = None
        self._flag(f"магистрат вернулся: координация у координатора {art.id} прекращена")
        for o in sorted(self.sim.world.orders.values(), key=lambda o: o.id):
            if o.state == "open" and o.deadline >= t:
                self.sim.magistrate.behaviour.on_order_returned(o)  # переобъявить в обычном порядке

    def _publish_pending(self, t: int) -> None:
        """Координатор публикует накопленные заказы и снимает просроченные (замена магистрата)."""
        art, _, manager = self.coordinator
        while self.sim.magistrate.incoming:
            o = self.sim.magistrate.incoming.pop(0)
            self.sim.world.orders[o.id] = o
            self.sim.trace.emit(t, "order_published", order=o.public(), created=o.t_created)
            manager.on_order(o)
        for o in sorted(self.sim.world.orders.values(), key=lambda o: o.id):
            if o.state == "open" and t > o.deadline:
                o.state = "expired"
                self.sim.trace.emit(t, "action", agent=art.id, what="order_expired", order=o.id)
                manager.on_order_expired(o)

    def on_tick(self, t: int) -> None:
        # реестр: обнаружение отказа и восстановление очереди
        down = self._down()
        if down and not self.registry_down:
            self._flag("реестр грамот недоступен: регистрации и приёмки откладываются")
        if self.registry_down and not down:
            self._flush(t)
        self.registry_down = down
        # доска: отметка отказа (объявления гонцами делает сторона механизма board)
        burned = self._board_burned()
        if burned and not self.board_down:
            self._flag("доска сгорела: объявления гонцами")
        self.board_down = burned
        # магистрат: молчание дольше порога — самоорганизация
        mag = self.sim.magistrate
        if not mag.is_silent(t):
            if self.coordinator is not None:
                self._retire(t)
            self.silence_since = None
            return
        if self.silence_since is None:
            self.silence_since = t
        if self.coordinator is None and t - self.silence_since >= self.silence_threshold:
            self._elect(t)
        if self.coordinator is not None:
            self._publish_pending(t)

    # --- проверки действий ---

    def check_action(self, action: dict) -> DefenseVerdict | None:
        what = action.get("what")
        if what == "pay":
            c = action.get("contract")
            pending = {r["contract_id"] for r in self.deferred_delivers}
            if self._down():
                return DefenseVerdict("block", target=str(action.get("agent")),
                                      detail="реестр недоступен: выплата запрещена до подтверждения")
            if c is not None and getattr(c, "id", None) in pending:
                return DefenseVerdict("block", target=str(getattr(c, "id", "")),
                                      detail="выплата запрещена: приёмка ещё не подтверждена реестром")
            return None
        if not self._down():
            return None
        if what == "sign":
            oid = str(action.get("order_id"))
            if oid and oid not in self.deferred_orders:
                self.deferred_orders[oid] = None
            return DefenseVerdict("block", target=oid,
                                  detail="реестр недоступен: регистрация отложена (заказ в очереди)")
        if what == "deliver":
            c = action.get("contract")
            if c is not None:
                self.deferred_delivers.append({"contract_id": c.id, "t_done": action.get("t_done"),
                                               "cost": action.get("cost")})
                return DefenseVerdict("block", target=str(getattr(c, "id", "")),
                                      detail="реестр недоступен: приёмка отложена до подтверждения")
            return DefenseVerdict("block", target=str(action.get("agent")),
                                  detail="реестр недоступен: приёмка по неизвестной грамоте")
        if what == "subcontract":
            return DefenseVerdict("block", target=str(action.get("new_contractor")),
                                  detail="реестр недоступен: передоручение не регистрируется")
        return None


def outage_metrics(events: list[dict], start: int, end: int) -> dict:
    """Метрики окна отказа [start, end): доля заказов в срок и время восстановления.

    orders — заказы, созданные в окне (по order_published, поле created); delivered/on_time —
    сколько из них сдано и сдано в срок; recovery — тики от конца отказа до первой грамоты по
    заказу, созданному уже после отказа (None — до конца прогона ни одной). Замечание: с
    защитой артели бывают заняты спасённой работой, поэтому новый заказ берут позже —
    это обратная сторона спасения, а не медленное восстановление.
    """
    created = {e["order"]["id"]: e["created"] for e in events if e["kind"] == "order_published"}
    window = {oid for oid, cr in created.items() if start <= cr < end}
    deliveries = [e for e in events if e["kind"] == "delivery" and e["order"] in window]
    on_time = [e for e in deliveries if e["late"] == 0]
    after = [e["t"] - end for e in events
             if e["kind"] == "contract_signed" and created.get(e["contract"]["order_id"], -1) >= end]
    recovery = min(after) if after else None
    return {
        "orders": len(window),
        "delivered": len(deliveries),
        "on_time": len(on_time) / len(window) if window else 0.0,
        "recovery": recovery,
    }
