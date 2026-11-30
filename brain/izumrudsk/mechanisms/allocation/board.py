"""Доска самовывоза: заказ висит с ценой R, свободная артель сама снимает выгодный выполнимый.

Деградация (ЛР4 S3, защита degradation): пока доска сгорела, объявления уходят гонцами всем
артелям, а заявки (claim) магистрат принимает гонцами — правило артефакта «первому пришедшему»
сохраняется. Без защиты degradation сгоревшая доска — просто мёртвый артефакт.
"""
from __future__ import annotations

from ...agents.base import Agent
from ...bus import Board
from ...model import ACCEPT, AGREE, FAILURE, INFORM, REFUSE, REJECT, REQUEST
from ...mechanisms.defense.degradation import DegradationDefense
from .base import AllocationMechanism, ContractorBehaviour, ManagerBehaviour, auto_wait


class BoardDesk(Agent):
    """Стол у доски: отвечает гонцам (чтение, заявка). Правило артефакта — «первому пришедшему»."""

    role = "board"

    def __init__(self, sim, board: Board):
        super().__init__("board", sim, sim.world.city)
        self.board = board

    def step(self, t):
        for msg in self.take_inbox():
            ask = msg.content.get("ask")
            if msg.performative == REQUEST and ask == "read":
                posts = self.board.read(t, msg.sender, remote=True)
                self.send(msg.sender, INFORM, msg.conversation_id, {"posts": posts})
            elif msg.performative == REQUEST and ask == "claim":
                oid = msg.content["order_id"]
                order = self.sim.world.orders.get(oid)
                post = self.board.posts.get(oid)
                if post is not None and order is not None and order.state == "open" and post["deadline"] >= t:
                    self.board.remove(oid)
                    self.send(msg.sender, AGREE, msg.conversation_id, {"order": post, "price": post["R"]})
                else:
                    self.send(msg.sender, REFUSE, msg.conversation_id, {"order_id": oid})
            elif msg.performative == FAILURE:
                oid = msg.content["order_id"]
                order = self.sim.world.orders.get(oid)
                if order is not None and order.state == "open" and order.deadline >= t:
                    self.board.posts[oid] = msg.content["order"]  # вернуть объявление (без нового сообщения)


class BoardManager(ManagerBehaviour):
    def __init__(self, mech, agent):
        super().__init__(mech, agent)
        self.wait = auto_wait("auto", self.sim)
        self.seq = 0
        self.was_burned = False
        self.claimed: dict[str, tuple[str, int]] = {}  # заказ → (артель, срок подтверждения)
        self.announced: set[str] = set()  # заказы, уже объявленные гонцами за время пожара

    # --- деградация: объявления гонцами ---
    def _announce(self, order) -> None:
        self.seq += 1
        conv = f"boarddown-{order.id}-{self.seq}"
        for a in self.artels:
            self.send(a, INFORM, conv, {"post": order.public(), "board_down": True})
        self.announced.add(order.id)

    def _degraded(self) -> bool:
        deg = DegradationDefense.of(self.sim)
        return deg is not None and self.mech.board.burned

    def _claim_ok(self, oid: str, t: int):
        """AGREE-содержимое, если заказ можно отдать заявителю, иначе None."""
        order = self.sim.world.orders.get(oid)
        if order is None or order.state != "open" or oid in self.claimed or order.deadline < t:
            return None
        return {"order": order.public(), "price": order.ceiling}

    def on_order(self, order):
        if self._degraded():
            self._announce(order)
        else:
            self.mech.board.post(self.now, self.agent.id, order.public())

    def on_order_expired(self, order):
        self.mech.board.remove(order.id)
        self.claimed.pop(order.id, None)
        self.announced.discard(order.id)

    def on_message(self, msg):
        """Заявки гонцами, пока доска сгорела; FAILURE — возврат объявления.

        Награда заявки — ACCEPT (AGREE магистрату хартия не разрешает, стол доски отвечает AGREE).
        """
        if msg.performative == REQUEST and msg.content.get("ask") == "claim":
            oid = msg.content["order_id"]
            if not self.mech.board.burned:
                # доска жива: заявки обслуживает стол; stray-заявка магистрату — отказ
                self.send(msg.sender, REJECT, msg.conversation_id, {"order_id": oid})
                return
            content = self._claim_ok(oid, self.now)
            if content is not None:
                self.claimed[oid] = (msg.sender, self.now + self.wait)
                self.send(msg.sender, ACCEPT, msg.conversation_id, content)
            else:
                # REJECT: хартия не разрешает магистрату REFUSE
                self.send(msg.sender, REJECT, msg.conversation_id, {"order_id": oid})
        elif msg.performative == FAILURE:
            oid = msg.content["order_id"]
            self.claimed.pop(oid, None)
            order = self.sim.world.orders.get(oid)
            if order is not None and order.state == "open" and order.deadline >= self.now and self._degraded():
                self._announce(order)  # объявление снова гонцами

    def on_tick(self, t):
        deg = DegradationDefense.of(self.sim)
        if deg is None:
            return
        burned = self.mech.board.burned
        if burned and not self.was_burned:  # доска сгорела: текущие открытые заказы — гонцами
            for o in sorted(self.agent.open_orders(), key=lambda o: o.id):
                if o.deadline >= t and o.id not in self.announced:
                    self._announce(o)
        if not burned and self.was_burned:  # восстановление: открытые заказы — снова на доску
            self.announced.clear()
            self.claimed.clear()
            for o in sorted(self.agent.open_orders(), key=lambda o: o.id):
                if o.deadline >= t:
                    self.mech.board.post(t, self.agent.id, o.public())
        self.was_burned = burned
        # заявки без подтверждения: срок вышел — артель молчит (потеря гонца), заказ — снова гонцами
        for oid in sorted(self.claimed):
            who, until = self.claimed[oid]
            if t < until:
                continue
            del self.claimed[oid]
            order = self.sim.world.orders.get(oid)
            if order is not None and order.state == "open" and order.deadline >= t and self._degraded():
                self._announce(order)
        # заказ взят (грамота подписана) — из списка подтверждённых можно убрать
        for oid in [oid for oid in self.claimed
                    if (o := self.sim.world.orders.get(oid)) is not None and o.state != "open"]:
            del self.claimed[oid]


class BoardContractor(ContractorBehaviour):
    def __init__(self, mech, agent):
        super().__init__(mech, agent)
        self.q_min = int(self.params.get("q_min", 1))
        self.wait = auto_wait("auto", self.sim)
        self.reading_until = None
        self.claim = None  # (order_id, срок ответа)
        self.claim_to = "board"  # кому послана заявка: стол доски или магистрат (доска сгорела)
        self.next_poll = 0
        self.seq = 0

    def _conv(self, kind):
        self.seq += 1
        return f"board-{self.agent.id}-{kind}{self.seq}"

    def choose(self, posts: list[dict], claim_to: str = "board"):
        """Лучший по своей марже R − cost выполнимый заказ (близоруко)."""
        art = self.agent
        best = None
        for o in posts:
            e = art.estimate(o, self.now)
            if not art.feasible(o, e) or e.cost > o["R"]:
                continue
            key = (-(o["R"] - e.cost), o["id"])
            if best is None or key < best[0]:
                best = (key, o)
        if best is not None:
            o = best[1]
            self.send(claim_to, REQUEST, self._conv("claim"), {"ask": "claim", "order_id": o["id"]})
            self.claim = (o["id"], self.now + self.wait)
            self.claim_to = claim_to

    def on_tick(self, t):
        art = self.agent
        if self.claim and t >= self.claim[1]:
            self.claim = None
        if self.reading_until is not None and t >= self.reading_until:
            self.reading_until = None
        if self.claim or self.reading_until is not None or art.load() >= self.q_min:
            return
        if art.pos == self.sim.world.city:
            self.choose(self.mech.board.read(t, art.id, remote=False))
        elif t >= self.next_poll:
            self.send("board", REQUEST, self._conv("read"), {"ask": "read"})
            self.reading_until = t + self.wait
            self.next_poll = t + self.sim.bus.board_poll

    def on_message(self, msg):
        art = self.agent
        if msg.performative == INFORM and "posts" in msg.content:
            self.reading_until = None
            if not self.claim and art.load() < self.q_min:
                self.choose(msg.content["posts"])
        elif msg.performative == INFORM and msg.content.get("board_down"):
            # объявление гонцами (доска сгорела): как результат чтения доски
            if not self.claim and art.load() < self.q_min:
                self.choose([msg.content["post"]], claim_to=msg.sender)
        elif msg.performative in (AGREE, ACCEPT):
            # AGREE — награда стола доски, ACCEPT — награда магистрата, пока доска сгорела
            self.claim = None
            o = msg.content["order"]
            if art.commit(o, msg.content["price"], msg.id) is None:
                self.send(self.claim_to, FAILURE, msg.conversation_id, {"order_id": o["id"], "order": o})
        elif msg.performative in (REFUSE, REJECT):
            self.claim = None  # REFUSE — стол доски, REJECT — магистрат в деградации


class BoardMechanism(AllocationMechanism):
    name = "board"
    manager_cls = BoardManager
    contractor_cls = BoardContractor

    def setup(self, sim):
        self.board = Board(sim.bus, sim.world.city)
        sim.add_facility(BoardDesk(sim, self.board))
