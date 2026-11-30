"""Указы (ЛР4, S6): чистая логика — структура, конфликт, старшинство, книга указов артели.

Указ — INFORM с content["decree"]: {issuer, no, kind, product|order, valid_until, seal?}.
Издатель, порядковый номер и срок действия обязательны. Виды (kind):
- priority — приоритет: заказы изделия (product) или заказ (order) — первыми в очереди;
- prohibit — запрет: новые заказы изделия (product) не брать;
- cancel — отмена заказа (order): держатель приостанавливает работу по грамоте.

Книга указов (Ledger) у каждой артели:
- наивный режим (по умолчанию, без защиты): указы накапливаются до истечения срока;
  конфликтующие указы действуют одновременно — артель буквально следует противоречащим
  указаниям (метрику decree_contradictions считает metrics.py по трассе decree_applied);
- строгий режим (защита «decrees»): устаревшие и повторные номера отбрасываются; конфликт
  разрешается lex superior (старшинство издателя), затем lex posterior (поздний номер того же
  издателя); неразрешимый конфликт (равное старшинство) — REQUEST clarify издателям.

Только стандартная библиотека, без импорта симулятора.
"""
from __future__ import annotations

import json

KINDS = ("priority", "prohibit", "cancel")

# Старшинство издателей: роль с правом issue_decree по матрице полномочий (authority.py).
# Магистрат первенствует над советом; у остальных ролей и неизвестных издателей — 0.
DEFAULT_RANKS = {"magistrate": 2, "elder_council": 1}


def validate(d) -> str | None:
    """Причина, почему d не указ (строка), или None — структура верна."""
    if not isinstance(d, dict):
        return "не словарь"
    if not d.get("issuer"):
        return "нет издателя"
    no = d.get("no")
    if not isinstance(no, int) or isinstance(no, bool) or no < 1:
        return f"номер {no!r} не положительное целое"
    if d.get("kind") not in KINDS:
        return f"вид {d.get('kind')!r} неизвестен"
    if d.get("kind") == "cancel" and not d.get("order"):
        return "отмена без заказа"
    if d.get("kind") in ("priority", "prohibit") and not (d.get("product") or d.get("order")):
        return f"{d.get('kind')} без изделия и без заказа"
    vu = d.get("valid_until")
    if vu is not None and (not isinstance(vu, int) or isinstance(vu, bool) or vu < 0):
        return f"срок действия {vu!r} некорректен"
    return None


def subject(d: dict) -> tuple[str, str]:
    """Предмет указа: ("order", id) или ("product", изделие)."""
    return ("order", d["order"]) if d.get("order") else ("product", d["product"])


def contradicts(a: dict, b: dict) -> bool:
    """Указы несовместимы: один предмет, а директивы взаимоисключающие
    (отмена против приоритета; запрет против приоритета)."""
    if subject(a) != subject(b):
        return False
    return {a["kind"], b["kind"]} in ({"cancel", "priority"}, {"prohibit", "priority"})


def digest(d: dict) -> str:
    """Отпечаток содержания (для опознания повтора: тот же номер — то же содержание)."""
    return json.dumps(d, sort_keys=True, ensure_ascii=False)


def prioritized(effects: dict, order_id: str, product: str) -> bool:
    """Заказ под приоритетом активных указов?"""
    return ("order", order_id) in effects["priority"] or ("product", product) in effects["priority"]


class Ledger:
    """Книга указов получателя. strict=False — наивный приказный (накопление),
    strict=True — защита «decrees» (номера, старшинство, posterior, clarify)."""

    def __init__(self, strict: bool = False, rank_of=None):
        self.strict = strict
        self.rank_of = rank_of or (lambda issuer: 0)
        self.book: list[tuple[dict, int]] = []  # (указ, тик применения), включая истёкшие
        self.last_no: dict[str, int] = {}       # издатель → последний увиденный номер (strict)
        self.seen: dict[tuple[str, int], str] = {}  # (издатель, номер) → отпечаток (strict)
        self.annulled: list[tuple[dict, str]] = []  # вытесненные указы и правило (strict)

    def offer(self, d, t: int) -> tuple[str, str, list]:
        """Решение по поступившему указу: ("apply"|"drop"|"clarify", деталь, аннулированные).
        "clarify" — вариант drop: конфликт неразрешим, запрошено подтверждение.
        Аннулированные — указы, вытесненные этим (lex superior/posterior): их действие снято."""
        err = validate(d)
        if err is not None:
            return "drop", f"не указ ({err})", []
        if not self.strict:
            self.book.append((d, t))
            return "apply", "", []
        return self._offer_strict(d, t)

    def _offer_strict(self, d: dict, t: int) -> tuple[str, str, list]:
        issuer, no = str(d["issuer"]), int(d["no"])
        key = (issuer, no)
        seen = self.seen.get(key)
        if seen is not None:
            if seen == digest(d):
                return "drop", f"повтор указа №{no} издателя {issuer} (дубликат)", []
            return "clarify", (f"номер №{no} издателя {issuer} уже с другим содержанием — "
                               "неразрешимо, запрошено подтверждение"), []
        last = self.last_no.get(issuer, 0)
        if no <= last:
            return "drop", f"устаревший указ (№{no} ≤ последнего №{last} издателя {issuer})", []
        # конфликт с действующими указами: lex superior, затем lex posterior
        mine = (self.rank_of(issuer), no)
        annulled = []
        for other in self.active(t):
            if not contradicts(d, other):
                continue
            theirs = (self.rank_of(str(other["issuer"])), int(other["no"]))
            if mine < theirs:
                rule = "lex superior" if mine[0] < theirs[0] else "lex posterior"
                return "drop", (f"уступает указу №{other['no']} издателя {other['issuer']} ({rule})"), []
            if mine == theirs:
                return "clarify", (f"противоречит указу №{other['no']} издателя {other['issuer']} "
                                   "при равном старшинстве — неразрешимо, запрошено подтверждение"), []
            rule = "lex superior" if mine[0] > theirs[0] else "lex posterior"
            annulled.append((other, rule))
        for other, rule in annulled:
            self._annul(other, rule)
        self.seen[key] = digest(d)
        self.last_no[issuer] = max(last, no)
        self.book.append((d, t))
        detail = ""
        if annulled:
            detail = "; ".join(f"аннулирован указ №{o['no']} издателя {o['issuer']} ({r})"
                               for o, r in annulled)
        return "apply", detail, [o for o, _r in annulled]

    def _annul(self, d: dict, rule: str) -> None:
        self.book = [(x, t0) for x, t0 in self.book if x is not d]
        self.annulled.append((d, rule))

    def active(self, t: int) -> list[dict]:
        """Действующие указы: срок не истёк (valid_until None — до конца прогона)."""
        return [d for d, _t0 in self.book if d.get("valid_until") is None or t <= d["valid_until"]]

    def effects(self, t: int) -> dict:
        """Сводное действие активных указов: запреты, приоритеты, отменённые заказы."""
        out = {"prohibit": set(), "priority": set(), "cancel": set()}
        for d in self.active(t):
            if d["kind"] == "prohibit":
                out["prohibit"].add(d.get("product"))
            elif d["kind"] == "priority":
                out["priority"].add(subject(d))
            else:
                out["cancel"].add(d["order"])
        return out


def contradiction_artels(applications) -> list[str]:
    """Артели, действовавшие по противоречащим указам: applications — записи события
    decree_applied {t, agent, decree, annulled}. Повторяет книги: истёкшие по сроку и
    аннулированные (вытесненные строгой книгой) указы конфликтующими не считаются."""
    by_agent: dict[str, list[dict]] = {}
    for e in applications:
        by_agent.setdefault(str(e.get("agent")), []).append(e)
    bad = []
    for a, evs in sorted(by_agent.items()):
        active: list[dict] = []
        conflict = False
        for e in evs:
            t = int(e.get("t", 0))
            d = e.get("decree") or {}
            gone = {(str(x.get("issuer")), x.get("no")) for x in (e.get("annulled") or [])}
            active = [x for x in active
                      if (str(x.get("issuer")), x.get("no")) not in gone
                      and (x.get("valid_until") is None or t <= x["valid_until"])]
            if any(contradicts(x, d) for x in active):
                conflict = True
                break
            active.append(d)
        if conflict:
            bad.append(a)
    return bad
