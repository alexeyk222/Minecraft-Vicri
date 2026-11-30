"""Стража (ЛР3): обходит маршрут и доносит судье о нарушениях норм в местах.

Сама стража никого не штрафует. Видит только то, что происходит на её глазах:
скупку сырья сверх дневной нормы (по журналу старосты) и удержание парома дольше слота.
"""
from __future__ import annotations

from ..mechanisms.conflict import COMPLAIN
from .base import Agent

TIMED = ("travel",)


class Guard(Agent):
    role = "guard"

    def __init__(self, sim, route: list[str], norms_cfg: dict):
        super().__init__("guard", sim, sim.world.city)
        self.route = route
        self.route_idx = 0
        self.idle_until = 0
        self.steps: list[dict] = []
        self.norms_cfg = norms_cfg
        self.seen_elder: dict[str, int] = {}  # место → длина журнала покупок на прошлой проверке
        self.seen_ferry = 0

    def _travel_steps(self, dest: str) -> list[dict]:
        """Путь по рёбрам; рёбра-паром помечены (очередь общая с телегами)."""
        out = []
        legs = self.world.legs(self.pos, dest)
        for i, (a, b, ferry) in enumerate(legs):
            step = {"kind": "travel", "ticks": self.world.travel(a, b, 1), "to": b}
            if ferry:
                step["ferry"] = True
            if i == len(legs) - 1:
                step["arrive"] = True
            out.append(step)
        return out

    def step(self, t: int) -> None:
        self.take_inbox()  # стража ничего не получает — только доносит
        if self.steps:
            self._move(t)
            return
        if t < self.idle_until:
            return
        self._inspect(t, self.pos)
        self.route_idx = (self.route_idx + 1) % len(self.route)
        dest = self.route[self.route_idx]
        self.steps = self._travel_steps(dest) if dest != self.pos else []

    def _move(self, t: int) -> None:
        s = self.steps[0]
        if s.get("ferry") and not self.sim.ferry.acquire(self.id, t, cls="guard"):
            return  # такт ожидания в очереди парома
        s["ticks"] -= 1
        if s["ticks"] <= 0:
            if s.get("ferry"):
                self.sim.ferry.release(self.id, t)
            if s.get("arrive"):
                self.pos = s["to"]
            self.steps.pop(0)
            if not self.steps:
                self.idle_until = t + 1 + int(self.norms_cfg["patrol_idle"])

    def _inspect(self, t: int, place: str) -> None:
        """Нарушения в этом месте с прошлой проверки — COMPLAIN судье."""
        self.trace.emit(t, "action", agent=self.id, what="patrol", place=place)
        elder = self.sim.elders.get(place)
        if elder is not None:
            start = self.seen_elder.get(place, 0)
            self.seen_elder[place] = len(elder.log)
            per_day: dict[tuple[str, int], int] = {}
            for et, buyer, qty, _price in elder.log[start:]:
                day = et // self.sim.scenario.data["ticks_per_day"]
                per_day[(buyer, day)] = per_day.get((buyer, day), 0) + qty
            for (buyer, day), qty in sorted(per_day.items()):
                if qty > int(self.norms_cfg["raw_per_day"]):
                    artels = {a.id for a in self.sim.artels}
                    self._report(t, "n2", buyer, "artel" if buyer in artels else "merchant",
                                 {"place": place, "day": day, "bought": qty,
                                  "norm": int(self.norms_cfg["raw_per_day"])})
        ferry = self.sim.ferry
        if ferry is not None and place in ferry.edge:
            slot = ferry.length + int(self.norms_cfg["slot_extra"])
            for rec in ferry.log[self.seen_ferry:]:
                if rec["ticks"] > slot:
                    self._report(t, "n3", rec["agent"], "artel",
                                 {"pier": place, "held": rec["ticks"], "slot": slot})
            self.seen_ferry = len(ferry.log)

    def _report(self, t: int, norm: str, subject: str, subject_role: str, detail: dict) -> None:
        self.send(self.sim.judge.id, COMPLAIN, f"viol-{norm}-{subject}-{detail.get('day', detail.get('pier'))}",
                  {"type": "violation", "norm": norm, "subject": subject, "subject_role": subject_role,
                   "detector": self.id, "detail": detail})
