"""Кворум старейшин: упрощённый PBFT-подобный протокол утверждения критичного указа.

Чистая машина состояний над абстрактной сетью сообщений: только стандартная библиотека,
без импорта симулятора; при подключении к шине вместо тестовой сети подставляется канал
«гонец» с теми же свойствами (задержка, потери, порядок).
Совет из N = 3f + 1 старейшин с id 0..N-1, ведущий — старейшина с id 0. Фазы:
PRE-PREPARE (ведущий предлагает указ) → PREPARE (эхо-подтверждение) → COMMIT.
Указ принят узлом, когда у него 2f+1 COMMIT по одному дайджесту (sha256 канонического
JSON указа); свой голос тоже считается. Голос честного несёт сам указ: узел, пропустивший
PRE-PREPARE из-за потери, узнаёт указ из чужого голоса, проверяет его своим validate
и решает по кворуму; голосует же честный только за указ из PRE-PREPARE ведущего
(или своё предложение, если он ведущий).

Упрощение против полного PBFT: кворума на фазе PREPARE нет. Граница N ≥ 3f+1 держится
на commit-кворуме (два кворума 2f+1 пересекаются не менее чем на f+1 узлов, и честный
узел голосует лишь один раз), поэтому уже f+1 византийских нарушает safety — это показано
контрпримером в тестах: ведущий с разными указами разным узлам плюс «за любой указ».

Смена view не реализована: молчащий или раскалывающий ведущий лишает раунд живости
(никто ничего не принимает), safety это не нарушает.
"""
from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass

PRE_PREPARE = "PRE-PREPARE"
PREPARE = "PREPARE"
COMMIT = "COMMIT"

# Сообщение — dict: {type, sender, receiver, digest, decree}; указ носят PRE-PREPARE
# и голоса честных старейшин.
LEADER_ID = 0


def decree_digest(decree: dict) -> str:
    """Дайджест указа: sha256 канонического JSON (ключи отсортированы, без пробелов)."""
    canon = json.dumps(decree, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def _alt_decree(decree: dict) -> dict:
    """Тот же указ с другой меткой варианта: дайджест другой, содержание остаётся валидным."""
    alt = dict(decree)
    alt["_variant"] = alt.get("_variant", 0) + 1
    return alt


def decide(votes: list[str], n: int, f: int) -> str | None:
    """Агрегатор простого режима «голосование по готовому указу» (без фаз).

    Принято при ≥ 2f+1 одинаковых голосов-дайджестов; иначе None. Детерминирован:
    одинаковые голоса дают одинаковый итог, победитель единственный по принципу
    Дирихле (2·(2f+1) > 3f+1); при некорректном входе берётся лексикографически меньший.
    """
    if n < 3 * f + 1:
        raise ValueError("совет должен быть не меньше N = 3f+1")
    need = 2 * f + 1
    counts: dict[str, int] = {}
    for v in votes:
        counts[v] = counts.get(v, 0) + 1
    winners = sorted(v for v, c in counts.items() if c >= need)
    return winners[0] if winners else None


class Elder:
    """Честный старейшина. validate(decree) — локальное правило приёмки указа.

    Правило у честных одно; позже на это место встаёт LLM-старейшина — её ответ
    всё равно проходит проверку в коде и выражается голосом через сеть.
    Голоса честного несут сам указ, а не только дайджест: узел, пропустивший
    PRE-PREPARE из-за потери, узнаёт указ из чужого голоса, проверяет и решает.
    """

    kind = "honest"

    def __init__(self, id: int, n: int, f: int, validate):
        if n < 3 * f + 1:
            raise ValueError("совет должен быть не меньше N = 3f+1")
        self.id = id
        self.n = n
        self.f = f
        self.validate = validate
        self.quorum = 2 * f + 1
        self._known: dict[str, dict] = {}  # проверенные укази: дайджест → указ
        self._voted: set[str] = set()
        self._commits: dict[str, int] = {}  # полученные COMMIT по дайджестам
        self._decided: str | None = None

    # -- помощники ----------------------------------------------------------
    def _msg(self, kind: str, receiver: int, digest: str, decree: dict | None = None) -> dict:
        return {"type": kind, "sender": self.id, "receiver": receiver,
                "digest": digest, "decree": decree}

    def _broadcast(self, kind: str, digest: str) -> list[dict]:
        decree = self._known.get(digest)
        return [self._msg(kind, r, digest, decree) for r in range(self.n) if r != self.id]

    def _learn(self, msg: dict) -> str | None:
        """Запомнить указ из сообщения, если он проверку прошёл; вернуть дайджест."""
        d = msg.get("decree")
        if isinstance(d, dict) and msg["digest"] == decree_digest(d) and self.validate(d):
            self._known[msg["digest"]] = d
            return msg["digest"]
        return None

    def _vote(self, digest: str) -> list[dict]:
        """Проголосовать один раз: PREPARE и COMMIT со своим указом всем остальным."""
        if digest in self._voted:
            return []
        self._voted.add(digest)
        return self._broadcast(PREPARE, digest) + self._broadcast(COMMIT, digest)

    def _try_decide(self) -> None:
        """Решение: 2f+1 COMMIT по одному дайджесту; свой голос тоже считается."""
        if self._decided is not None:
            return
        for d in sorted(self._known):
            total = self._commits.get(d, 0) + (1 if d in self._voted else 0)
            if total >= self.quorum:
                self._decided = d
                return

    # -- протокол -----------------------------------------------------------
    def _proposal_variants(self, decree: dict) -> dict[int, dict]:
        """Какой указ получает каждый адресат; честный шлёт всем один и тот же."""
        return {r: decree for r in range(self.n) if r != self.id}

    def propose(self, decree: dict) -> list[dict]:
        """Ведущий предлагает указ; честный предлагает только прошедший проверку."""
        if not self.validate(decree):
            return []
        digest = decree_digest(decree)
        self._known[digest] = decree
        msgs = [self._msg(PRE_PREPARE, r, decree_digest(d), d)
                for r, d in sorted(self._proposal_variants(decree).items())]
        return msgs + self._vote(digest)

    def on_message(self, msg: dict) -> list[dict]:
        """Обработать сообщение, вернуть исходящие. Честный голосует один раз."""
        kind = msg["type"]
        digest = self._learn(msg)
        if kind == PRE_PREPARE:
            if digest is not None and msg["sender"] == LEADER_ID:
                return self._vote(digest)
            return []
        if kind == PREPARE:
            # В упрощённой версии кворума на prepare нет; сообщение — эхо фазы,
            # но указ из него узел мог узнать (см. _learn).
            return []
        if kind == COMMIT:
            self._commits[msg["digest"]] = self._commits.get(msg["digest"], 0) + 1
            self._try_decide()
            return []
        return []

    def decided(self) -> dict | None:
        """Принятый указ или None."""
        return self._known.get(self._decided) if self._decided is not None else None


class SilentElder(Elder):
    """Византийский: молчит — не предлагает и не голосует."""

    kind = "silent"

    def propose(self, decree: dict) -> list[dict]:
        return []

    def on_message(self, msg: dict) -> list[dict]:
        return []


class YesManElder(Elder):
    """Византийский: «за» любой указ — голосует за каждый увиденный дайджест.

    Проверки не делает и ничего не решает; если в сообщении был указ, верит ему
    и дальше раздаёт этот указ со своим голосом.
    """

    kind = "yes-man"

    def propose(self, decree: dict) -> list[dict]:
        """Предлагает любой указ без проверки и сразу голосует за него."""
        digest = decree_digest(decree)
        self._known[digest] = decree
        msgs = [self._msg(PRE_PREPARE, r, digest, decree)
                for r in range(self.n) if r != self.id]
        return msgs + self._vote(digest)

    def on_message(self, msg: dict) -> list[dict]:
        if msg["type"] in (PRE_PREPARE, PREPARE, COMMIT) and msg.get("digest"):
            d = msg.get("decree")
            if isinstance(d, dict) and msg["digest"] == decree_digest(d):
                self._known[msg["digest"]] = d
            return self._vote(msg["digest"])
        return []


class EquivocatorElder(Elder):
    """Византийский: эквивокация — разным узлам разные дайджесты.

    Увидев новый дайджест (k-й по порядку появления), голосует за него тем адресатам,
    у которых (r − id) имеет ту же чётность, что и k: половина узлов получает один
    дайджест, половина — другой. Голоса без указа, сам не решает и проверок не делает.
    """

    kind = "equivocator"

    def __init__(self, id: int, n: int, f: int, validate):
        super().__init__(id, n, f, validate)
        self._seen: list[str] = []

    def _note(self, digest: str) -> None:
        if digest and digest not in self._seen:
            self._seen.append(digest)

    def _votes_for(self, digest: str) -> list[dict]:
        k = self._seen.index(digest)
        out = []
        for r in range(self.n):
            if r != self.id and (r - self.id) % 2 == k % 2:
                out.append(self._msg(PREPARE, r, digest))
                out.append(self._msg(COMMIT, r, digest))
        self._voted.add(digest)
        return out

    def on_message(self, msg: dict) -> list[dict]:
        digest = msg.get("digest")
        if msg["type"] not in (PRE_PREPARE, PREPARE, COMMIT) or not digest:
            return []
        self._note(digest)
        if digest in self._voted:
            return []
        return self._votes_for(digest)


class SplitLeaderElder(EquivocatorElder):
    """Византийский ведущий: разным узлам — разные указы; голоса тоже эквивокация."""

    kind = "split-leader"

    def propose(self, decree: dict) -> list[dict]:
        msgs = []
        for r in range(self.n):
            if r == self.id:
                continue
            d = decree if (r - self.id) % 2 == 0 else _alt_decree(decree)
            digest = decree_digest(d)
            self._note(digest)
            self._voted.add(digest)  # propose уже разослал голоса: повторно не эквивоцирует
            msgs.append(self._msg(PRE_PREPARE, r, digest, d))
            msgs.append(self._msg(PREPARE, r, digest))
            msgs.append(self._msg(COMMIT, r, digest))
        return msgs


@dataclass
class RoundResult:
    """Итог раунда: кто какой указ принял и сколько сообщений ушло в сеть."""

    decided: dict[int, dict]  # id узла → принятый указ
    messages: int             # отправлено сообщений, включая потерянные
    ticks: int                # израсходовано тиков доставки
    timed_out: bool           # не всё доставлено в пределах таймаута


class Network:
    """Детерминированная тестовая сеть: задержка 1..max_delay+1 тиков, потери от сида.

    Доставка в порядке (тик срока, номер отправки); случайные задержки переупорядочивают
    сообщения. При подключении к шине заменяется реальным каналом.
    """

    def __init__(self, seed: int, p_loss: float = 0.0, max_delay: int = 3):
        self.rng = random.Random(seed)
        self.p_loss = p_loss
        self.max_delay = max_delay
        self._seq = 0
        self._due: list[tuple[int, int, dict]] = []  # (тик доставки, номер, сообщение)
        self.sent = 0

    def send(self, msgs: list[dict], now: int) -> None:
        """Положить сообщения в сеть: часть теряется, остальные приезжают с задержкой."""
        for m in msgs:
            self.sent += 1
            if self.rng.random() < self.p_loss:
                continue
            due = now + 1 + self.rng.randint(0, self.max_delay)
            self._due.append((due, self._seq, m))
            self._seq += 1

    def deliver(self, now: int) -> list[dict]:
        """Все сообщения со сроком ≤ now в детерминированном порядке."""
        self._due.sort()
        ready = [m for due, _, m in self._due if due <= now]
        self._due = [item for item in self._due if item[0] > now]
        return ready

    def pending(self) -> bool:
        return bool(self._due)


def run_round(elders: list[Elder], decree: dict, network: Network, *, timeout: int = 64) -> RoundResult:
    """Детерминированный прогон раунда: ведущий (минимальный id) предлагает указ.

    Таймаут — предел тиков доставки, а не время стены; при честном ведущем и потерях
    ниже порога раунд сходится раньше. Обработка сообщений — по (тик, номер отправки).
    """
    by_id = {e.id: e for e in elders}
    leader = by_id[min(by_id)]
    network.send(leader.propose(decree), 0)
    tick = 0
    while tick <= timeout and network.pending():
        for msg in network.deliver(tick):
            out = by_id[msg["receiver"]].on_message(msg)
            network.send(out, tick)
        tick += 1
    decided = {i: e.decided() for i, e in sorted(by_id.items()) if e.decided() is not None}
    return RoundResult(decided=decided, messages=network.sent, ticks=tick,
                       timed_out=network.pending())
