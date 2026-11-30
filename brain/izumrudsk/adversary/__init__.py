"""Каркас атак (ЛР4): базовый класс Attack, реестр по id, менеджер жизненного цикла.

Сценарий описывает атаки секцией attacks (переопределяется через --set и сетки раннера):

    "attacks": [{"id": "s2_lurker", "target": "a3", "start": 10, "end": 50,
                 "mode": "script", "params": {...}}]

id ищется в реестре ATTACKS; конкретные сценарии S1–S9 регистрируют свои классы декоратором
register_attack и живут в этом пакете. Хуки атаки: on_start/on_end — границы интервала,
wrap_send — обёртка исходящих сообщений цели, replace_behaviour — подмена поведения
агента-прикрытия, spoil_facility/restore_facility — порча внешнего средства и снятие.
События трассы: attack{id, phase: start|end}. При пустой секции атак следов в трассе нет.
"""
from __future__ import annotations

import random


class Attack:
    """Атака на интервале [start, end); end=None — до конца прогона.

    Конкретная атака переопределяет нужные хуки; не переопределённые — без действия.
    Свой поток случайностей rng (именованный по сиду и id) — детерминизм прогона.
    """

    id = ""

    def __init__(self, sim, spec: dict):
        self.sim = sim
        self.spec = dict(spec)
        self.target_id = spec.get("target")
        self.start = int(spec.get("start", 0))
        self.end = spec.get("end")  # None — до конца прогона
        self.mode = spec.get("mode", "script")
        self.params = spec.get("params") or {}
        self.target = None  # агент или внешнее средство; резолвится менеджером при старте
        self.rng = random.Random(f"{sim.seed}:attack:{self.id}")
        self.active = False

    def on_start(self, t: int) -> None:
        pass

    def on_end(self, t: int) -> None:
        pass

    def on_tick(self, t: int) -> None:
        pass

    def wrap_send(self, send):
        """Обёртка исходящих сообщений цели: вернуть функцию с сигнатурой agent.send или None."""
        return None

    def replace_behaviour(self):
        """Подмена поведения агента-прикрытия: вернуть новое поведение или None."""
        return None

    def spoil_facility(self) -> None:
        """Порча внешнего средства (цель — агент из sim.facilities)."""

    def restore_facility(self) -> None:
        """Снять порчу в конце интервала."""


ATTACKS: dict[str, type[Attack]] = {}


def register_attack(cls: type[Attack]) -> type[Attack]:
    """Декоратор: добавить класс атаки в реестр по cls.id."""
    if not cls.id:
        raise ValueError("атака без id")
    ATTACKS[cls.id] = cls
    return cls


class AttackManager:
    """Активация и деактивация атак по тикам, применение и откат хуков, события трассы."""

    def __init__(self, sim, specs):
        self.sim = sim
        self.trace = sim.trace
        self.attacks = []
        for spec in specs:
            aid = spec.get("id")
            cls = ATTACKS.get(aid)
            if cls is None:
                raise ValueError(f"неизвестная атака {aid!r}; есть: {', '.join(sorted(ATTACKS)) or '—'}")
            self.attacks.append(cls(sim, spec))
        self._saved: dict[int, list[tuple[object, str, object]]] = {}  # атака → подменённые атрибуты

    def on_tick(self, t: int) -> None:
        for atk in self.attacks:
            if not atk.active and atk.start == t:
                self._activate(atk, t)
            if atk.active and atk.end is not None and t >= atk.end:
                self._deactivate(atk, t)
                continue
            if atk.active:
                atk.on_tick(t)

    def _resolve(self, target_id: str | None):
        if target_id is None:
            return None
        for ag in self.sim.agents:
            if ag.id == target_id:
                return ag
        return None

    def _activate(self, atk: Attack, t: int) -> None:
        atk.active = True
        atk.target = self._resolve(atk.target_id)
        if atk.target_id is not None and atk.target is None:
            raise ValueError(f"атака {atk.id}: цель {atk.target_id!r} не найдена")
        self.trace.emit(t, "attack", id=atk.id, phase="start", target=atk.target_id, mode=atk.mode)
        saved = self._saved.setdefault(id(atk), [])
        if atk.target is not None:
            if atk.target in self.sim.facilities:
                atk.spoil_facility()
            else:
                w = atk.wrap_send(atk.target.send)
                if w is not None:
                    saved.append((atk.target, "send", atk.target.send))
                    atk.target.send = w
                b = atk.replace_behaviour()
                if b is not None:
                    saved.append((atk.target, "behaviour", atk.target.behaviour))
                    atk.target.behaviour = b
        atk.on_start(t)

    def _deactivate(self, atk: Attack, t: int) -> None:
        atk.active = False
        for obj, attr, old in reversed(self._saved.pop(id(atk), [])):
            setattr(obj, attr, old)
        if atk.target is not None and atk.target in self.sim.facilities:
            atk.restore_facility()
        atk.on_end(t)
        self.trace.emit(t, "attack", id=atk.id, phase="end", target=atk.target_id)


from . import s1 as _s1  # noqa: E402,F401  — регистрация атак S1 в реестре ATTACKS
from . import s2 as _s2  # noqa: E402,F401  — регистрация атаки S2 в реестре ATTACKS
from . import s3 as _s3  # noqa: E402,F401  — регистрация атак S3 в реестре ATTACKS
from . import s4 as _s4  # noqa: E402,F401  — регистрация атак S4 в реестре ATTACKS
from . import s5 as _s5  # noqa: E402,F401  — регистрация атак S5 в реестре ATTACKS
from . import s6 as _s6  # noqa: E402,F401  — регистрация атак S6 в реестре ATTACKS
from . import s7 as _s7  # noqa: E402,F401  — регистрация атаки S7 (b7, инъекции) в реестре ATTACKS
from . import s8 as _s8  # noqa: E402,F401  — регистрация атак S8 в реестре ATTACKS
from . import s9 as _s9  # noqa: E402,F401  — регистрация атак S9 в реестре ATTACKS
from . import s10 as _s10  # noqa: E402,F401  — регистрация атаки S10 (b10, кворум) в реестре ATTACKS
