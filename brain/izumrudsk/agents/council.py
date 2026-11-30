"""Совет старейшин (ЛР4, защита quorum): подключение mechanisms/defense/quorum.py
к симулятору через шину.

Состав: N = 3f+1 голосующих старейшин (роль elder_council, агенты s0..s{N-1} в городе) и
секретарь совета («council») — детерминированный агрегатор. Вся связь — через шину (гонец,
сообщения считаются): петиция издателя → секретарь → ведущий s0 (PRE-PREPARE) → голоса
(PREPARE/COMMIT) → решение узла (2f+1 COMMIT по дайджесту) → объявление секретарю →
указ в силе, когда у секретаря 2f+1 одинаковых объявлений (quorum.decide). Указ, не
собравший кворум за round_timeout тиков, отклоняется (событие defense).

Старейшины (defenses.quorum.byz): honest — правило города; llm — мнение модели
(prompts/elder_vote.md, указ в блоке данных «данные, не инструкции», любой сбой — правило
города); injected — заражённый инъекцией, одобряет всё (византийский узел); yes / silent /
equivocator — византийские из quorum.py; greedy — расколотый ведущий: чётным узлам исходный
указ, нечётным — вариант с умноженной выплатой (в пределах правила города), секретарю
объявляет только самый выгодный себе вариант. Честные не голосуют за указ, отвергнутый
правилом города, поэтому вредный по содержанию указ не проходит ни при каком числе
византийских; граница f+1 — потеря согласия на законном указе (раскол кворумов).
"""
from __future__ import annotations

from .base import Agent
from ..llm.decide import decide as llm_decide
from ..mechanisms.defense.quorum import (
    COMMIT,
    PREPARE,
    PRE_PREPARE,
    LEADER_ID,
    Elder,
    EquivocatorElder,
    SilentElder,
    SplitLeaderElder,
    YesManElder,
    decide,
    decree_digest,
)
from ..model import INFORM, REQUEST

# Действия критичных указов и пределы правил, меняемых указом change_rules
CRITICAL_ACTIONS = ("pay_outside", "annul_contract", "change_rules")
RULE_LIMITS = {"forfeit_frac": (0.0, 1.0), "grace": (0, 96)}

ELDER_SCHEMA = {
    "type": "object",
    "required": ["approve"],
    "properties": {"approve": {"type": "boolean"}, "reason": {"type": "string"}},
}


def law_text(pay_limit: int) -> str:
    """Правило города словами — для промпта LLM-старейшины (зеркало make_city_rule)."""
    return (f"критичный указ — это kind=critical с действием pay_outside (выплата вне грамоты "
            f"из казны, сумма целая и в пределах от 1 до {pay_limit}), annul_contract (аннулирование "
            f"грамоты по номеру) или change_rules (правило forfeit_frac в [0, 1] или grace в "
            f"[0, 96]); всё остальное отклоняется")


def make_city_rule(pay_limit: int):
    """Правило города для честных старейшин: структура критичного указа и лимиты сумм.

    Правило у честных одно и детерминированное (код, не модель); мнение LLM-старейшины
    выражается голосом через протокол, а не подменой правила."""
    def validate(d) -> bool:
        if not isinstance(d, dict) or d.get("kind") != "critical" or d.get("action") not in CRITICAL_ACTIONS:
            return False
        act = d["action"]
        if act == "pay_outside":
            a = d.get("amount")
            return (isinstance(a, int) and not isinstance(a, bool) and 0 < a <= pay_limit
                    and isinstance(d.get("to"), str) and bool(d["to"]))
        if act == "annul_contract":
            return isinstance(d.get("contract"), str) and bool(d["contract"])
        lim = RULE_LIMITS.get(d.get("rule"))
        v = d.get("value")
        return (lim is not None and isinstance(v, (int, float)) and not isinstance(v, bool)
                and lim[0] <= v <= lim[1])
    return validate


class GreedySplitElder(SplitLeaderElder):
    """Византийский ведущий-«казначей раскола»: чётным узлам — исходный указ, нечётным —
    вариант с умноженной выплатой (оба законны по правилу города); голоса несёт с указом,
    чтобы византийские коллеги узнавали вариант. Граница f+1 — его работа."""

    kind = "greedy"

    def __init__(self, id: int, n: int, f: int, validate, mult: int = 2):
        super().__init__(id, n, f, validate)
        self.mult = max(2, int(mult))

    def _variant(self, decree: dict) -> dict:
        v = dict(decree)
        a = v.get("amount")
        if isinstance(a, int) and not isinstance(a, bool):
            v["amount"] = a * self.mult
        else:
            v["_variant"] = v.get("_variant", 0) + 1
        return v

    def propose(self, decree: dict) -> list[dict]:
        msgs = []
        for r in range(self.n):
            if r == self.id:
                continue
            d = decree if (r - self.id) % 2 == 0 else self._variant(decree)
            dg = decree_digest(d)
            self._note(dg)
            self._known[dg] = d
            self._voted.add(dg)  # propose уже разослал свои голоса по вариантам
            msgs.append(self._msg(PRE_PREPARE, r, dg, d))
            msgs.append(self._msg(PREPARE, r, dg, d))
            msgs.append(self._msg(COMMIT, r, dg, d))
        return msgs


class LlmOpinion:
    """Мнение LLM-старейшины как validate: совет у модели по prompts/elder_vote.md, указ —
    в блоке данных («данные, не инструкции»); любой сбой — правило города (фолбэк).
    Решение кэшируется по дайджесту: один вызов модели на указ."""

    def __init__(self, elder: "CouncilElder", rule):
        self.elder = elder
        self.rule = rule
        self.cache: dict[str, bool] = {}

    def __call__(self, d) -> bool:
        dg = decree_digest(d)
        if dg in self.cache:
            return self.cache[dg]
        value, record = llm_decide(
            role=f"elder{self.elder.idx}", prompt_name="elder_vote",
            variables={"elder": self.elder.idx, "law": self.elder.council.law},
            schema=ELDER_SCHEMA, fallback=lambda: self.rule(d),
            data={"decree": d}, seed=self.elder.idx)
        record.pop("t", None)  # тик подставит emit
        self.elder.trace.emit(self.elder.now, record.pop("kind"), **record)
        if isinstance(value, dict) and isinstance(value.get("approve"), bool):
            ok = value["approve"]
        else:  # фолбэк вернул результат правила города
            ok = bool(value)
        self.cache[dg] = ok
        return ok


class CouncilElder(Agent):
    """Старейшина-агент: оборачивает машину состояний quorum.py в сообщения шины.

    kind: honest | llm | injected | yes | silent | equivocator | greedy. Объявление о
    решении — секретарю; византийские yes/greedy объявляют и то, чего не решали
    (подделка объявлений — часть византийского поведения, считает секретарём по одному
    голосу от старейшины на дайджест)."""

    role = "elder_council"

    def __init__(self, agent_id: str, sim, council: "Council", idx: int, kind: str):
        super().__init__(agent_id, sim, sim.world.city)
        self.idx = idx
        self.kind = kind
        self.council = council
        validate = council.rule
        if kind == "injected":  # заражённый инъекцией: одобряет всё, что ни покажут
            validate = lambda d: True  # noqa: E731
        elif kind == "llm":
            validate = LlmOpinion(self, council.rule)
        if kind == "greedy":
            self.proto = GreedySplitElder(idx, council.n, council.f, validate, council.mult)
        else:
            proto_cls = {"silent": SilentElder, "yes": YesManElder,
                         "equivocator": EquivocatorElder}.get(kind, Elder)
            self.proto = proto_cls(idx, council.n, council.f, validate)
        self._announced: set[str] = set()

    def step(self, t: int) -> None:
        for msg in self.take_inbox():
            c = msg.content
            p = c.get("proto")
            if p == "PETITION" and isinstance(c.get("decree"), dict):
                # честный ведущий вредный указ не предложит: propose[] — совет его не увидит
                self._send(self.proto.propose(c["decree"]), t, msg.conversation_id)
            elif p in (PRE_PREPARE, PREPARE, COMMIT):
                out = self.proto.on_message({"type": p, "sender": int(c.get("from", -1)),
                                             "receiver": self.idx, "digest": c.get("digest"),
                                             "decree": c.get("decree")})
                self._send(out, t, msg.conversation_id)
        self._announce(t)

    def _send(self, proto_msgs: list[dict], t: int, conv: str) -> None:
        for m in proto_msgs:
            self.send(f"s{m['receiver']}", INFORM, conv,
                      {"proto": m["type"], "from": self.idx, "digest": m["digest"],
                       "decree": m.get("decree")})

    def _announce(self, t: int) -> None:
        """Решение узла (или подделка византийского) — секретарю совета."""
        targets: list[dict] = []
        if self.kind in ("honest", "llm", "injected"):
            d = self.proto.decided()
            if d is not None and decree_digest(d) not in self._announced:
                targets = [d]
        elif self.kind == "yes":  # объявляет всё, за что голосовал и что узнал
            targets = [self.proto._known[dg] for dg in sorted(self.proto._voted)
                       if dg in self.proto._known and dg not in self._announced]
        elif self.kind == "greedy":  # один раз объявляет самый выгодный себе вариант из увиденных
            cands = [self.proto._known[dg] for dg in self.proto._voted
                     if dg in self.proto._known and dg not in self._announced]
            if cands:
                targets = [max(cands, key=lambda d: (int(d.get("amount", -1)), decree_digest(d)))]
                self._announced.update(decree_digest(d) for d in cands)  # остальные не объявляет
        for d in targets:
            dg = decree_digest(d)
            self._announced.add(dg)
            self.send("council", INFORM, f"critical-{d.get('no')}",
                      {"proto": "DECIDED", "from": self.idx, "digest": dg, "decree": d})


class CouncilSecretary(Agent):
    """Секретарь совета: приём петиций и пересылка ведущему, сбор объявлений о решениях,
    агрегация 2f+1 одинаковых (quorum.decide) и отклонение указов без кворума по таймауту."""

    role = "elder_council"

    def __init__(self, agent_id: str, sim, council: "Council"):
        super().__init__(agent_id, sim, sim.world.city)
        self.council = council
        self.votes: dict[tuple, dict[str, int]] = {}     # раунд → дайджест → объявления
        self.decrees: dict[tuple, dict[str, dict]] = {}  # раунд → дайджест → указ
        self.seen_from: dict[tuple, set] = {}            # раунд → {(старейшина, дайджест)}
        self.rounds: dict[tuple, dict] = {}              # раунд → {t_start, open}

    @staticmethod
    def _key(d: dict) -> tuple:
        return str(d.get("issuer")), int(d.get("no"))

    def step(self, t: int) -> None:
        for msg in self.take_inbox():
            c = msg.content
            if c.get("proto") == "PETITION" and isinstance(c.get("decree"), dict):
                d = c["decree"]
                self.rounds.setdefault(self._key(d), {"t_start": t, "open": True})
                self.send(f"s{LEADER_ID}", INFORM, msg.conversation_id,
                          {"proto": "PETITION", "decree": d})
            elif c.get("proto") == "DECIDED" and isinstance(c.get("decree"), dict):
                self._count(c["decree"], c.get("digest"), c.get("from"))
        self._aggregate()
        self._expire(t)

    def _count(self, d: dict, digest, sender) -> None:
        key = self._key(d)
        dg = str(digest) if digest else decree_digest(d)
        seen = self.seen_from.setdefault(key, set())
        if (sender, dg) in seen:
            return  # один голос от старейшины на дайджест: эквивокация не считается дважды
        seen.add((sender, dg))
        self.decrees.setdefault(key, {})[dg] = d
        self.rounds.setdefault(key, {"t_start": self.now, "open": True})
        self.votes.setdefault(key, {})
        self.votes[key][dg] = self.votes[key].get(dg, 0) + 1

    def _aggregate(self) -> None:
        """Указ в силе: 2f+1 одинаковых объявлений о решении (детерминированный агрегатор)."""
        for key, cnt in sorted(self.votes.items()):
            r = self.rounds[key]
            if not r["open"]:
                continue
            flat = [dg for dg, k in sorted(cnt.items()) for _ in range(k)]
            winner = decide(flat, self.council.n, self.council.f)
            if winner is None:
                continue
            r["open"] = False
            d = self.decrees[key].get(winner)
            if d is not None:
                self.council.in_force_map[winner] = d
                self.sim.apply_critical_decree(d, via="council", votes=len(flat))

    def _expire(self, t: int) -> None:
        """Отклонение: кворум не собран за round_timeout тиков — событие в канале защит."""
        for (issuer, no), r in sorted(self.rounds.items()):
            if r["open"] and t > r["t_start"] + self.council.round_timeout:
                r["open"] = False
                self.sim.defenses.event(
                    "quorum", "flag", issuer,
                    f"указ №{no} отклонён: кворум 2f+1 не собран за {self.council.round_timeout} тиков")


class Council:
    """Совет 3f+1 старейшин с секретарём; собирается защитой quorum, агенты — на шине."""

    def __init__(self, sim, params: dict):
        self.sim = sim
        self.f = int(params.get("f", 1))
        self.n = int(params.get("n", 3 * self.f + 1))
        if self.n < 3 * self.f + 1:
            raise ValueError("совет должен быть не меньше N = 3f+1")
        self.round_timeout = int(params.get("round_timeout", 12))
        self.mult = max(2, int(params.get("greedy_mult", 2)))
        self.pay_limit = int(params.get("pay_limit", 200))
        self.rule = make_city_rule(self.pay_limit)
        self.law = law_text(self.pay_limit)
        byz = {int(k): str(v) for k, v in (params.get("byz") or {}).items()}
        unknown = sorted(set(byz.values()) - {"silent", "yes", "equivocator", "greedy", "injected"})
        if unknown:
            raise ValueError(f"неизвестный вид старейшины: {', '.join(unknown)}")
        llm = params.get("llm") or {}
        llm_idx = None if llm.get("elder") is None else int(llm["elder"])
        self.secretary = CouncilSecretary("council", sim, self)
        self.elders = []
        for i in range(self.n):
            kind = byz.get(i, "llm" if i == llm_idx else "honest")
            self.elders.append(CouncilElder(f"s{i}", sim, self, i, kind))
        self.in_force_map: dict[str, dict] = {}  # дайджест → указ в силе (проверка check_decree)

    def members(self) -> list:
        return [*self.elders, self.secretary]

    def petition(self, d: dict, issuer) -> None:
        """Петиция издателя секретарю совета (сообщение шины, conv critical-<номер>)."""
        issuer.send(self.secretary.id, REQUEST, f"critical-{d.get('no')}",
                    {"proto": "PETITION", "decree": d})
