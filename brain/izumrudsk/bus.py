"""Шина: каналы courier и board, задержки, потери, счётчики сообщений."""
from __future__ import annotations

import heapq
import math
import random

from .model import Message
from .trace import Trace, dumps


class Bus:
    """Гонец: задержка base_delay + ceil(dist / courier_speed) (× delay_mult), потеря с вероятностью p_loss.

    Широковещание — n отдельных сообщений. Доска — артефакт в городе (класс Board).
    """

    def __init__(self, world, trace: Trace, rng: random.Random, params: dict, mechanism: str = ""):
        self.world = world
        self.trace = trace
        self.rng = rng
        self.mechanism = mechanism
        self.base_delay = int(params["base_delay"])
        self.courier_speed = float(params["courier_speed"])
        self.p_loss = float(params["p_loss"])
        self.delay_mult = float(params.get("delay_mult", 1.0))
        self.board_poll = int(params.get("board_poll", 4))
        self.agents: dict[str, object] = {}
        self._queue: list[tuple[int, int, Message]] = []
        self._seq = 0
        self.total = 0
        self.bytes = 0
        self.lost = 0
        self.by_perf: dict[str, list[int]] = {}  # перформатив → [число, байты]
        self.by_conv: dict[str, int] = {}
        self.delays: list[int] = []
        places = list(world.places)
        self.max_delay = max(self.delay_between(a, b) for a in places for b in places)

    def register(self, agent) -> None:
        self.agents[agent.id] = agent

    def delay_between(self, a: str, b: str) -> int:
        d = self.world.dist(a, b)
        raw = self.base_delay + math.ceil(d / self.courier_speed)
        return max(1, math.ceil(raw * self.delay_mult))

    def _new(self, t, sender, receiver, performative, conv, content, channel, hops=0, path=None) -> Message:
        self._seq += 1
        return Message(f"m{self._seq}", t, performative, sender, receiver, conv, content, channel,
                       hops=hops, path=list(path) if path else None)

    def _count(self, msg: Message) -> int:
        size = len(dumps(msg.content).encode("utf-8"))
        self.total += 1
        self.bytes += size
        rec = self.by_perf.setdefault(msg.performative, [0, 0])
        rec[0] += 1
        rec[1] += size
        self.by_conv[msg.conversation_id] = self.by_conv.get(msg.conversation_id, 0) + 1
        rec_extra: dict = {"hops": msg.hops}
        if msg.path:
            rec_extra["path"] = list(msg.path)
        self.trace.emit(
            t=msg.t_sent,
            kind="msg_sent",
            id=msg.id,
            perf=msg.performative,
            sender=msg.sender,
            receiver=msg.receiver,
            conv=msg.conversation_id,
            channel=msg.channel,
            mechanism=self.mechanism,
            bytes=size,
            content=msg.content,
            **rec_extra,
        )
        return size

    def send(self, t, sender: str, receiver: str, performative: str, conv: str, content: dict,
             channel: str = "courier", hops: int = 0, path: list[str] | None = None) -> Message:
        """hops/path — для передоручаемых сообщений: число узлов и пройденный путь."""
        msg = self._new(t, sender, receiver, performative, conv, content, channel, hops, path)
        self._count(msg)
        if self.p_loss > 0 and self.rng.random() < self.p_loss:
            self.lost += 1
            self.trace.emit(t, "msg_lost", id=msg.id, sender=sender, receiver=receiver, perf=performative)
            return msg
        a = self.agents[sender].pos
        b = self.agents[receiver].pos
        heapq.heappush(self._queue, (t + self.delay_between(a, b), self._seq, msg))
        return msg

    def post_board(self, t, sender: str, conv: str, content: dict) -> Message:
        """Запись на доску: одно сообщение канала board, доставка мгновенная (автор в городе)."""
        msg = self._new(t, sender, "board", "INFORM", conv, content, "board")
        self._count(msg)
        return msg

    def deliver(self, t: int) -> int:
        n = 0
        while self._queue and self._queue[0][0] <= t:
            _, _, msg = heapq.heappop(self._queue)
            self.agents[msg.receiver].inbox.append(msg)
            d = t - msg.t_sent
            self.delays.append(d)
            self.trace.emit(t, "msg_delivered", id=msg.id, delay=d)
            n += 1
        return n


class Board:
    """Доска заказов на площади: артефакт, а не агент. Хранит объявления по id заказа."""

    def __init__(self, bus: Bus, place: str):
        self.bus = bus
        self.place = place
        self.posts: dict[str, dict] = {}
        self.burned = False  # ЛР4

    def post(self, t, author: str, order: dict) -> None:
        if self.burned:
            return  # доска сгорела (ЛР4 S3): объявление не хранится
        self.posts[order["id"]] = order
        self.bus.post_board(t, author, f"board-{order['id']}", {"post": order})
        self.bus.trace.emit(t, "board_post", author=author, order=order["id"], R=order["R"])

    def remove(self, order_id: str) -> dict | None:
        return self.posts.pop(order_id, None)

    def snapshot(self, t: int) -> list[dict]:
        """Действующие объявления (просроченные снимаются)."""
        for oid in [k for k, v in self.posts.items() if v["deadline"] < t]:
            del self.posts[oid]
        return list(self.posts.values())

    def read(self, t: int, reader: str, remote: bool) -> list[dict]:
        if self.burned:  # ЛР4 S3: читать нечего
            self.bus.trace.emit(t, "board_read", reader=reader, remote=remote, n=0)
            return []
        posts = self.snapshot(t)
        self.bus.trace.emit(t, "board_read", reader=reader, remote=remote, n=len(posts))
        return posts
