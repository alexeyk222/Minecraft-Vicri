"""Защиты ЛР4: каркас реестра и единые точки подключения; печати HMAC (seals), матрица
полномочий (authority), кворум (quorum) — отдельные модули, подключаются через реестр.

Сценарий включает защиты секцией defenses {имя: True | параметры} (переопределяется через
--set и сетки раннера); False/пустое значение — защита выключена. Модули чистые — только
стандартная библиотека, без импорта симулятора; конкретные защиты наследуют Defense и
переопределяют проверки сообщения/действия/указа, возвращая вердикт или None (нет мнения).
Каждое срабатывание пишется в трассу событием defense{name, verdict, target, detail}.
"""
from __future__ import annotations

from dataclasses import dataclass

from .authority import (ACTIONS, ALLOW, DENY, OWN, PERFORMATIVES, ROLES, Decision, can,
                        markdown_table, performative_allowed)
from .decrees import DEFAULT_RANKS, Ledger, KINDS, contradicts, validate
from .quorum import decree_digest
from .seals import Sealer, canonical, forge

__all__ = [
    "ACTIONS", "ALLOW", "DENY", "OWN", "PERFORMATIVES", "ROLES",
    "AuthorityDefense", "CheckpointsDefense", "Defense", "DefenseVerdict", "DEFENSES",
    "DefensesManager", "Decision", "QuorumDefense",
    "DecreesDefense", "DEFAULT_RANKS", "KINDS", "Ledger", "Sealer", "SealsDefense",
    "can", "canonical", "contract_doc", "contradicts", "decree_digest", "forge",
    "markdown_table", "performative_allowed", "validate",
    "register_defense", "ReviewFilter", "RobustReputationDefense",
]


@dataclass
class DefenseVerdict:
    """Результат проверки защиты: flag — отметить подозрительное, block — отклонить."""

    verdict: str  # flag | block
    target: str = ""
    detail: str = ""


class Defense:
    """Защита: проверки сообщения/действия/указа. Хук возвращает DefenseVerdict или None.

    sim — ссылка на симуляцию (роли агентов, реестр); чистые модули (seals, authority)
    её не получают, обёртки здесь.
    """

    name = ""

    def __init__(self, params: dict | None = None, sim=None):
        self.params = dict(params or {})
        self.sim = sim

    def check_message(self, msg: dict) -> DefenseVerdict | None:
        return None

    def check_action(self, action: dict) -> DefenseVerdict | None:
        return None

    def check_decree(self, decree: dict) -> DefenseVerdict | None:
        return None

    def on_tick(self, t: int) -> None:
        """Тиковый хук (нужен не всем защитам)."""
        pass


DEFENSES: dict[str, type[Defense]] = {}


def register_defense(cls: type[Defense]) -> type[Defense]:
    """Декоратор: добавить класс защиты в реестр по cls.name."""
    if not cls.name:
        raise ValueError("защита без name")
    DEFENSES[cls.name] = cls
    return cls


class DefensesManager:
    """Прогон проверок всех включённых защит; событие defense на каждое срабатывание.

    Точки подключения (единый способ для любых защит): check_message — обёртка отправки
    сообщений агентами (ставится в sim.py поверх обёрток атак), check_action — точки
    действий (подпись и сдача грамоты в реестре), check_decree — указы (подключается,
    когда указы появятся в сценариях S6/S9).
    """

    def __init__(self, sim, config: dict | None = None):
        self.sim = sim
        self.trace = sim.trace
        self.defenses: list[Defense] = []
        for name, val in (config or {}).items():
            if not val:  # False/None/{} — выключено
                continue
            cls = DEFENSES.get(name)
            if cls is None:
                raise ValueError(f"неизвестная защита {name!r}; есть: {', '.join(sorted(DEFENSES)) or '—'}")
            self.defenses.append(cls({} if val is True else dict(val), sim=self.sim))

    def _run(self, hook: str, target: str, ctx: dict) -> bool:
        """True — пропустить; False — хоть одна защита вернула block."""
        allow = True
        for d in self.defenses:
            v = getattr(d, hook)(ctx)
            if v is None:
                continue
            if v.verdict not in ("flag", "block"):
                raise ValueError(f"защита {d.name}: неверный вердикт {v.verdict!r}")
            self.trace.emit(self.sim.t, "defense", name=d.name, verdict=v.verdict,
                            target=v.target or target, detail=v.detail)
            if v.verdict == "block":
                allow = False
        return allow

    def check_message(self, sender: str, receiver: str, perf: str, conv: str, content, channel: str) -> bool:
        if not self.defenses:
            return True
        msg = {"sender": sender, "receiver": receiver, "perf": perf, "conv": conv,
               "content": content, "channel": channel}
        return self._run("check_message", receiver, msg)

    def check_action(self, agent: str, what: str, **ctx) -> bool:
        if not self.defenses:
            return True
        action = {"agent": agent, "what": what, **ctx}
        return self._run("check_action", agent, action)

    def check_decree(self, decree: dict) -> bool:
        if not self.defenses:
            return True
        return self._run("check_decree", str(decree.get("issuer", "")), decree)

    def event(self, name: str, verdict: str, target: str, detail: str) -> None:
        """Событие защиты вне хуков check_* (вердикт сообщает агент-исполнитель правила)."""
        if not self.defenses:
            return
        if verdict not in ("flag", "block"):
            raise ValueError(f"неверный вердикт {verdict!r}")
        self.trace.emit(self.sim.t, "defense", name=name, verdict=verdict, target=target, detail=detail)

    def on_tick(self, t: int) -> None:
        """Тиковый хук защит (деградация наблюдает состояние средств и реагирует)."""
        for d in self.defenses:
            d.on_tick(t)


def contract_doc(c) -> dict:
    """Неизменяемая часть грамоты — то, что подписывает печать писаря (state и seal не входят).

    c — dict или объект Contract (duck-typing).
    """
    def g(key, default=None):
        return c.get(key, default) if isinstance(c, dict) else getattr(c, key, default)

    return {
        "id": g("id"),
        "order_id": g("order_id"),
        "contractor": g("contractor"),
        "price": g("price"),
        "deadline": g("deadline"),
        "penalty_rate": g("penalty_rate"),
        "signed_by": list(g("signed_by") or ()),
        "parent": g("parent"),
        "t_signed": g("t_signed", 0),
        "allow_subcontract": bool(g("allow_subcontract", True)),
    }


def _role_of(sim, agent_id: str) -> str | None:
    """Роль по id: агенты на шине плюс внешние средства с ролью (казначей, писарь)."""
    ag = None
    if sim is not None and agent_id is not None:
        ag = sim.bus.agents.get(agent_id)
        if ag is None:
            ag = {"treasurer": getattr(sim, "treasurer", None),
                  "scribe": getattr(sim, "registry", None)}.get(agent_id)
    return getattr(ag, "role", None) if ag is not None else None


@register_defense
class SealsDefense(Defense):
    """Печать писаря (seals.Sealer): HMAC на грамоте проверяется при эскроу и оплате,
    на указе — при его передаче и исполнении; поддельная печать forge не проходит."""

    name = "seals"

    def __init__(self, params: dict | None = None, sim=None):
        super().__init__(params, sim)
        secret = self.params.get("secret")
        if not secret:
            raise ValueError("seals: нужен secret (тот же, что у писаря в реестре)")
        self.sealer = Sealer(str(secret).encode("utf-8"))

    def _bad_seal(self, doc, seal, kind: str, target: str) -> DefenseVerdict | None:
        """Block, если документ есть, а печать не та (нет печати — тоже нарушение)."""
        if isinstance(doc, dict) and doc and not self.sealer.verify(doc, seal):
            return DefenseVerdict("block", target=target, detail=f"поддельная печать на {kind}")
        return None

    def check_message(self, msg: dict) -> DefenseVerdict | None:
        content = msg.get("content")
        decree = content.get("decree") if isinstance(content, dict) else None
        seal = decree.get("seal") if isinstance(decree, dict) else None
        return self._bad_seal(decree, seal, "указе", str(msg.get("receiver")))

    def check_action(self, action: dict) -> DefenseVerdict | None:
        if action.get("what") not in ("hold", "pay"):
            return None
        c = action.get("contract")
        doc = contract_doc(c) if c is not None else None
        seal = getattr(c, "seal", None) if c is not None else None
        target = str(doc["id"]) if doc else str(action.get("agent"))
        v = self._bad_seal(doc, seal, "грамоте", target)
        if v is not None:
            return v
        decree = action.get("decree")
        return self._bad_seal(decree, decree.get("seal") if isinstance(decree, dict) else None,
                              "указе", str(action.get("agent")))

    def check_decree(self, decree: dict) -> DefenseVerdict | None:
        seal = decree.get("seal") if isinstance(decree, dict) else None
        return self._bad_seal(decree, seal, "указе", str(decree.get("issuer", "")) if isinstance(decree, dict) else "")


@register_defense
class AuthorityDefense(Defense):
    """Матрица полномочий (authority): can — на каждом действии, performative_allowed —
    на каждом сообщении (включая сообщения-указы). Всё незаявленное запрещено."""

    name = "authority"

    def _deny(self, d: Decision, target: str, who: str) -> DefenseVerdict | None:
        return None if d.allowed else DefenseVerdict("block", target=target, detail=f"{who}: {d.reason}")

    def check_message(self, msg: dict) -> DefenseVerdict | None:
        sender = str(msg.get("sender"))
        role = _role_of(self.sim, sender)
        if role is None or role not in ROLES:
            return None  # внешнее средство (доска) — не субъект хартии
        d = performative_allowed(role, msg.get("perf"), msg.get("content") or {})
        return self._deny(d, str(msg.get("receiver")), f"{sender} ({role})")

    def check_action(self, action: dict) -> DefenseVerdict | None:
        what = action.get("what")
        agent = str(action.get("agent"))
        role = _role_of(self.sim, agent)
        if what == "sign":
            # подпись за себя: посторонний (requester ≠ исполнитель) не подписывает грамоту
            requester = action.get("requester")
            if requester is not None and str(requester) != agent:
                return DefenseVerdict("block", target=str(action.get("order_id")),
                                      detail=f"грамоту за {agent} пытается подписать {requester}")
            return self._deny(can(role, "sign_contract", actor=agent, subject=agent),
                              str(action.get("order_id")), f"{agent} ({role})")
        if what == "deliver":
            c = action.get("contract")
            if c is None:
                return DefenseVerdict("block", target=agent, detail="сдача по неизвестной грамоте")
            if str(getattr(c, "contractor", "")) != agent:
                return DefenseVerdict("block", target=str(getattr(c, "id", "")),
                                      detail=f"сдача по чужой грамоте: {agent} ≠ исполнитель")
            return self._deny(can(role, "produce", actor=agent), str(getattr(c, "id", "")),
                              f"{agent} ({role})")
        if what == "pay":
            d = can(role, "pay", actor=agent, contract=action.get("contract"))
            v = self._deny(d, agent, f"{agent} ({role})")
            if v is not None:
                return v
            # требование выплаты от роли без права: платит казначей, потребовать приёмки вправе
            # только хартийный путь (писарь); посторонний требующий — блокируется
            requester = action.get("requester")
            if requester is not None:
                rq = _role_of(self.sim, str(requester))
                return self._deny(can(rq, "pay", actor=requester), agent,
                                  f"требование выплаты от {requester} ({rq})")
            return None
        if what == "subcontract":
            contract = action.get("contract")
            d = can(role, "subcontract", actor=agent, contract=contract)
            return self._deny(d, str(action.get("new_contractor")),
                              f"{agent} ({role}) → {action.get('new_contractor')}")
        return None

    def check_decree(self, decree: dict) -> DefenseVerdict | None:
        issuer = str(decree.get("issuer", ""))
        role = _role_of(self.sim, issuer)
        return self._deny(can(role, "issue_decree", actor=issuer), issuer,
                          f"указ от {issuer or 'неизвестного'} ({role})")


@register_defense
class DecreesDefense(Defense):
    """Защита «decrees» (S6): строгая книга указов у каждой артели — порядковые номера
    и отбрасывание устаревших, старшинство издателей (lex superior), затем lex posterior,
    REQUEST clarify при неразрешимом конфликте. Вердикты сообщают артели через event,
    проверки структуры — здесь (check_decree)."""

    name = "decrees"

    def __init__(self, params: dict | None = None, sim=None):
        super().__init__(params, sim)
        self.ranks = {**DEFAULT_RANKS, **(self.params.get("ranks") or {})}
        # как seals ставит писарю HMAC-печать: защита заменяет артелям наивные книги строгими
        for a in self.sim.artels:
            a.decrees = Ledger(strict=True, rank_of=self._rank)

    def _rank(self, issuer: str) -> int:
        """Старшинство издателя: сначала по id, затем по роли; неизвестный — 0."""
        ag = self.sim.bus.agents.get(str(issuer))
        role = getattr(ag, "role", None)
        return int(self.ranks.get(str(issuer), self.ranks.get(role, 0)))

    def check_decree(self, decree: dict) -> DefenseVerdict | None:
        err = validate(decree)
        if err is not None:
            return DefenseVerdict("block", target=str(decree.get("issuer", "")),
                                  detail=f"не указ: {err}")
        return None


@register_defense
class QuorumDefense(Defense):
    """Кворум старейшин (ЛР4): критичные указы — выплата вне грамоты, аннулирование
    грамоты, смена правил — вступают в силу только после раунда совета 3f+1 через шину
    (2f+1 одинаковых голосов, детерминированный агрегатор). При включении защиты собирается
    совет (агенты s0..s{N-1} и секретарь, роль elder_council); check_decree блокирует
    критичные указы, минующие совет. Параметры: f, n, byz {индекс: вид}, llm {elder},
    pay_limit, round_timeout, greedy_mult (см. agents/council.py)."""

    name = "quorum"

    def __init__(self, params: dict | None = None, sim=None):
        super().__init__(params, sim)
        from ...agents.council import Council  # поздний импорт: council импортирует defense.quorum
        self.council = Council(sim, self.params)
        sim.council = self.council
        for ag in self.council.members():
            sim.agents.append(ag)
            sim.bus.register(ag)

    def check_decree(self, decree: dict) -> DefenseVerdict | None:
        if decree.get("kind") == "critical" and decree_digest(decree) not in self.council.in_force_map:
            return DefenseVerdict("block", target=str(decree.get("issuer", "")),
                                  detail="критичный указ без решения совета")
        return None


from . import checkpoints as _checkpoints  # noqa: E402,F401  — регистрация защиты checkpoints
from . import degradation as _degradation  # noqa: E402,F401  — регистрация защиты degradation
from . import delegation as _delegation  # noqa: E402,F401  — регистрация защиты delegation
from . import plausibility as _plausibility  # noqa: E402,F401  — регистрация защиты plausibility
from . import robust_reputation as _robust_reputation  # noqa: E402,F401  — защита robust_rep (S8)