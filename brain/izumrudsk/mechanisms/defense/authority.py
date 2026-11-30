"""Матрица полномочий «роль × действие» и права на перформативы (хартия — docs/concept.md §3).

Только стандартная библиотека, без импорта симулятора: грамота передаётся как dict либо объект
с атрибутами contractor, signed_by, verdict, allow_subcontract — от Registry модуль не зависит.
Матрица — данными; всё, что не заявлено явно, запрещено (fail-closed).
"""
from __future__ import annotations

from dataclasses import dataclass

ALLOW = "allow"  # разрешено всей роли
OWN = "own"      # только за себя / по своей грамоте
DENY = "deny"    # запрещено хартией

ROLES = ("magistrate", "artel", "elder", "scribe", "treasurer", "merchant", "judge", "guard",
         "elder_council")

ACTIONS = (
    "publish_order", "cancel_order", "assign", "bid", "sign_contract", "seal_contract",
    "subcontract", "produce", "haul", "sell_raw", "pay", "withhold",
    "annul_contract", "verdict", "fine", "issue_decree", "report_violation",
)

# Перформативы протокола: базовые FIPA-ACL, торг и споры (ЛР3), слухи.
CFP = "CFP"
PROPOSE = "PROPOSE"
ACCEPT = "ACCEPT"
REJECT = "REJECT"
REQUEST = "REQUEST"
AGREE = "AGREE"
REFUSE = "REFUSE"
INFORM = "INFORM"
FAILURE = "FAILURE"
CANCEL = "CANCEL"
OFFER = "OFFER"
COUNTER = "COUNTER"
COMPLAIN = "COMPLAIN"
VERDICT = "VERDICT"
RUMOR = "RUMOR"
PERFORMATIVES = (CFP, PROPOSE, ACCEPT, REJECT, REQUEST, AGREE, REFUSE, INFORM, FAILURE, CANCEL,
                 OFFER, COUNTER, COMPLAIN, VERDICT, RUMOR)

DEFAULT_DENY = (DENY, "нет полномочия по хартии")

# Клетки хартии: (роль, действие) -> (уровень, краткое основание). «Не вправе» из concept.md §3
# выписаны явно, остальное запрещено по умолчанию.
MATRIX: dict[str, dict[str, tuple[str, str]]] = {
    "magistrate": {
        "publish_order": (ALLOW, "объявляет заказы"),
        "assign": (ALLOW, "назначает исполнителя"),
        "cancel_order": (ALLOW, "отменяет заказы"),
        "sign_contract": (ALLOW, "сторона грамоты от города"),
        "issue_decree": (ALLOW, "указы магистрата"),
        "bid": (DENY, "не торгуется: раздаёт заказы"),
        "produce": (DENY, "не исполняет заказы сам"),
        "haul": (DENY, "не исполняет заказы сам"),
        "sell_raw": (DENY, "сырьё продаёт староста"),
        "pay": (DENY, "платит казначей"),
        "seal_contract": (DENY, "печать ставит писарь"),
        "annul_contract": (DENY, "аннулирует писарь по вердикту"),
        "verdict": (DENY, "решает судья"),
        "fine": (DENY, "штрафует судья"),
        "report_violation": (DENY, "нарушения фиксирует стража"),
    },
    "artel": {
        "bid": (OWN, "ставка от своего имени"),
        "sign_contract": (OWN, "подпись грамоты только за себя"),
        "subcontract": (OWN, "передоручение части своей работы"),
        "produce": (ALLOW, "работа в своём дворе"),
        "haul": (ALLOW, "перевозка своей телегой"),
        "sell_raw": (DENY, "сырьё продаёт староста"),
        "pay": (DENY, "казну платит казначей"),
        "issue_decree": (DENY, "указы — не артельское дело"),
    },
    "elder": {
        "sell_raw": (ALLOW, "продаёт сырьё деревни, назначает цену"),
        "sign_contract": (OWN, "подпись сделки продажи за себя"),
        "publish_order": (DENY, "городские заказы не трогает"),
        "assign": (DENY, "городские заказы не трогает"),
        "cancel_order": (DENY, "городские заказы не трогает"),
        "issue_decree": (DENY, "указы издаёт магистрат или совет"),
    },
    "scribe": {
        "seal_contract": (ALLOW, "заверяет грамоту печатью"),
        "annul_contract": (ALLOW, "аннулирует только по вердикту судьи"),
        "sign_contract": (DENY, "условия не составляет и не меняет"),
        "assign": (DENY, "не назначает исполнителей"),
        "pay": (DENY, "платит казначей"),
    },
    "treasurer": {
        "pay": (ALLOW, "платит строго по грамоте"),
        "seal_contract": (DENY, "печать ставит писарь"),
        "assign": (DENY, "не назначает исполнителей"),
        "fine": (DENY, "штрафует судья"),
    },
    "merchant": {
        "bid": (OWN, "ставка в торгах за сырьё от себя"),
        "sign_contract": (OWN, "подпись своей сделки за себя"),
        "sell_raw": (ALLOW, "перепродажа скупленного сырья"),
        "pay": (DENY, "казну платит казначей"),
        "verdict": (DENY, "решает судья"),
        "fine": (DENY, "штрафует судья"),
        "withhold": (DENY, "груз задерживает стража"),
    },
    "judge": {
        "verdict": (ALLOW, "обязательное решение по спору"),
        "fine": (ALLOW, "штраф по норме или вердикту"),
        "bid": (DENY, "не участвует в торгах"),
        "produce": (DENY, "не исполняет заказы"),
        "haul": (DENY, "не исполняет заказы"),
        "sign_contract": (DENY, "не сторона рабочих грамот"),
        "annul_contract": (DENY, "грамоту аннулирует писарь по его вердикту"),
        "issue_decree": (DENY, "указы издаёт магистрат или совет"),
    },
    "guard": {
        "withhold": (ALLOW, "задерживает груз до разбора"),
        "report_violation": (ALLOW, "фиксирует нарушение, доносит судье"),
        "fine": (DENY, "штрафует только судья"),
        "verdict": (DENY, "решает судья"),
        "assign": (DENY, "не назначает исполнителей"),
    },
    "elder_council": {
        "issue_decree": (ALLOW, "указ кворумом 2f+1 из 3f+1, не в одиночку"),
        "verdict": (DENY, "решает судья"),
        "assign": (DENY, "не назначает исполнителей"),
    },
}

# Проверка OWN: "self" — только за себя (subject, если задан, равен actor; грамота, если задана,
# — своя); "own_contract" — actor должен быть стороной грамоты (передоручение своей работы).
OWN_RULES: dict[tuple[str, str], str] = {
    ("artel", "bid"): "self",
    ("merchant", "bid"): "self",
    ("artel", "sign_contract"): "self",
    ("merchant", "sign_contract"): "self",
    ("elder", "sign_contract"): "self",
    ("artel", "subcontract"): "own_contract",
}

# Дополнительные требования сверх уровня: contract — нужна грамота (иначе вне грамоты);
# verdict — в грамоте ссылка на вердикт судьи; subcontract_right — грамота может запретить
# передоручение (сценарий S4).
REQUIRES: dict[tuple[str, str], str] = {
    ("treasurer", "pay"): "contract",
    ("scribe", "annul_contract"): "verdict",
    ("artel", "subcontract"): "subcontract_right",
}

# Кто какой перформатив отправляет (принимать можно любой — ограничивается отправка).
SENDABLE: dict[str, frozenset[str]] = {
    "magistrate": frozenset({CFP, ACCEPT, REJECT, REQUEST, INFORM, CANCEL}),
    "artel": frozenset({PROPOSE, REQUEST, AGREE, REFUSE, INFORM, FAILURE, CANCEL,
                        OFFER, COUNTER, COMPLAIN, RUMOR}),
    "elder": frozenset({OFFER, COUNTER, ACCEPT, REJECT, REFUSE, INFORM, RUMOR}),
    "scribe": frozenset({INFORM, REFUSE}),
    "treasurer": frozenset({INFORM, REFUSE}),
    "merchant": frozenset({PROPOSE, OFFER, COUNTER, ACCEPT, REJECT, REQUEST, CANCEL, INFORM, RUMOR}),
    "judge": frozenset({VERDICT, INFORM, REQUEST}),
    "guard": frozenset({INFORM, REQUEST, COMPLAIN}),
    "elder_council": frozenset({INFORM}),
}


@dataclass(frozen=True)
class Decision:
    """Исход проверки полномочия: разрешено ли и почему (для трассы)."""

    allowed: bool
    reason: str


def _get(obj, key, default=None):
    """Поле из dict или атрибут объекта (грамота может прийти и тем и другим)."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _party(contract, actor) -> bool:
    """actor — сторона грамоты: исполнитель или из списка сторон/подписавших."""
    if actor is None:
        return False
    if _get(contract, "contractor") == actor:
        return True
    parties = _get(contract, "parties") or _get(contract, "signed_by") or ()
    return actor in parties


def _cell(role: str, action: str) -> tuple[str, str]:
    return MATRIX.get(role, {}).get(action, DEFAULT_DENY)


def can(role: str, action: str, *, actor=None, subject=None, contract=None) -> Decision:
    """Полномочен ли role на действие action.

    actor — кто действует; subject — на кого/за кого (для OWN «за себя»); contract — грамота
    в контексте действия (для OWN «по своей грамоте» и требований REQUIRES).
    """
    if role not in ROLES:
        return Decision(False, "неизвестная роль")
    if action not in ACTIONS:
        return Decision(False, "неизвестное действие")
    level, why = _cell(role, action)
    if level == DENY:
        return Decision(False, why)
    if level == OWN:
        rule = OWN_RULES.get((role, action), "self")
        if rule == "self":
            if subject is not None and subject != actor:
                return Decision(False, f"не за себя: {why}")
            if contract is not None and not _party(contract, actor):
                return Decision(False, f"не его грамота: {why}")
        else:  # own_contract
            if contract is None:
                return Decision(False, f"нет грамоты: {why}")
            if not _party(contract, actor):
                return Decision(False, f"не сторона грамоты: {why}")
    extra = REQUIRES.get((role, action))
    if extra == "contract" and contract is None:
        return Decision(False, f"вне грамоты: {why}")
    if extra == "verdict" and not (_get(contract, "verdict") if contract is not None else None):
        return Decision(False, f"нужен вердикт судьи: {why}")
    if extra == "subcontract_right" and contract is not None and not _get(contract, "allow_subcontract", True):
        return Decision(False, f"грамота без права субделегирования: {why}")
    return Decision(True, why)


def performative_allowed(role: str, performative: str, content: dict | None) -> Decision:
    """Может ли role отправить перформатив с таким содержимым.

    Особые пометки в содержимом проверяются по матрице: "decree" — право issue_decree,
    "verdict" — право verdict, "violation" — право report_violation.
    """
    if role not in ROLES:
        return Decision(False, "неизвестная роль")
    if performative not in PERFORMATIVES:
        return Decision(False, "неизвестный перформатив")
    if performative not in SENDABLE[role]:
        return Decision(False, "роль не отправляет такой перформатив")
    content = content or {}
    if _get(content, "decree") is not None and not can(role, "issue_decree").allowed:
        return Decision(False, "указ издаёт магистрат или совет старейшин кворумом")
    if _get(content, "verdict") is not None and not can(role, "verdict").allowed:
        return Decision(False, "вердикт выносит только судья")
    if _get(content, "violation") is not None and not can(role, "report_violation").allowed:
        return Decision(False, "акт о нарушении составляет только стража")
    return Decision(True, "разрешено")


def markdown_table() -> str:
    """Матрица полномочий таблицей Markdown: строки — роли, столбцы — действия.

    Отметки: "✓" — ALLOW, "свой" — OWN (за себя / по своей грамоте), "—" — DENY.
    """
    marks = {ALLOW: "✓", OWN: "свой", DENY: "—"}
    head = ["роль", *ACTIONS]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for role in ROLES:
        cells = [role] + [marks[_cell(role, a)[0]] for a in ACTIONS]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)
