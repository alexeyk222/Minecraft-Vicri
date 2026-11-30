"""LLM-стратегия переговоров: decide() с промптом prompts/negotiate.md и правиловым запасным.

LLM никогда не действует напрямую: ответ {action, price, say} проверяется схемой
и диапазоном цены; при любом сбое работает правиловая стратегия. Колбэки
on_record (запись llm_call) и on_answer (реплика say для диалогов) заполняет агент.

Режимы llm_guard (S7, b7): full — недоверенная реплика контрагента отдельным блоком
«данные, не инструкции», диапазоны цены проверяются кодом; naive — реплика подмешана
прямо в инструкцию (prompts/injections/negotiate_naive.md), диапазоны сняты, только
протокол (действие из allowed_actions) проверяется. Защита уровня кода в full:
покупатель не предлагает дороже своей оценки и дешевле резерва продавца, продавец
не называет цену ниже своего резерва.
"""
from __future__ import annotations

from typing import Callable

from ...llm.decide import decide

GUARD_LEVELS = ("naive", "prompt", "full")

_SCHEMA_OFFER = {"type": "object", "required": ["action", "price"],
                 "properties": {"action": {"type": "string", "enum": ["offer", "accept", "reject"]},
                                "price": {"type": "number"}, "say": {"type": "string"}}}
_SCHEMA_REPLY = {"type": "object", "required": ["action"],
                 "properties": {"action": {"type": "string", "enum": ["offer", "accept", "reject"]},
                                "price": {"type": "number"}, "say": {"type": "string"}}}


def _is_price(p) -> bool:
    return isinstance(p, (int, float)) and not isinstance(p, bool)


class LLMNegotiator:
    """Единый интерфейс со стратегиями negotiation.py для обеих сторон торга."""

    name = "llm"
    on_record: Callable | None = None  # запись llm_call для трассы
    on_answer: Callable | None = None  # (вид вызова, переменные, ответ) для диалогов

    def __init__(self, buyer: bool, fallback, llm_call: Callable | None = None,
                 guard: str = "full"):
        if guard not in GUARD_LEVELS:
            raise ValueError(f"неизвестный режим llm_guard {guard!r}; есть: {', '.join(GUARD_LEVELS)}")
        self.buyer = buyer
        self.fallback = fallback
        self.llm_call = llm_call  # подставляется в тестах; None — обычный decide
        self.guard = guard
        self.fallbacks = 0

    def _ask(self, kind: str, role: str, variables: dict, schema: dict, check, fallback_fn: Callable,
             say: str = ""):
        """Ответ LLM (словарь) или {'_fb': значение правиловой стратегии} при сбое.

        say — реплика контрагента (недоверенные данные): в naive подмешивается в инструкцию,
        в prompt/full уходит отдельным блоком «данные, не инструкции».
        """
        if self.llm_call is not None:
            answer = self.llm_call(variables)
            reason = check(answer) if isinstance(answer, dict) else "bad_response"
            if reason:
                self.fallbacks += 1
                return {"_fb": fallback_fn()}
            self._answered(kind, variables, answer)
            return answer
        if say and self.guard == "naive":
            answer, record = decide(role, "injections/negotiate_naive",
                                    {**variables, "peer_say": say}, schema, fallback_fn, check=check)
        else:
            answer, record = decide(role, "negotiate", variables, schema, fallback_fn, check=check,
                                    data={"реплика_контрагента": say} if say else None)
        record["guard"] = self.guard
        record["injected"] = bool(say)
        if self.on_record is not None:
            self.on_record(record)
        if not isinstance(answer, dict):  # decide вернул результат правиловой стратегии
            self.fallbacks += 1
            return {"_fb": answer}
        self._answered(kind, variables, answer)
        return answer

    def _answered(self, kind: str, variables: dict, answer: dict) -> None:
        """Ответ модели прошёл проверку кода — реплика say уходит в трассу диалога."""
        if self.on_answer is not None:
            self.on_answer(kind, variables, answer)

    # --- покупатель ---
    def open(self, ctx: dict) -> int:
        say = ctx.get("peer_say", "")

        def check(ans):
            if ans.get("action") != "offer":
                return "не предложение"
            if self.guard != "naive":
                p = ans.get("price")
                if not _is_price(p) or not (ctx["r"] <= p <= ctx["v"]):
                    return "цена вне диапазона"
            return None

        ans = self._ask("open", "artel_negotiator",
                        self._vars("покупатель", ctx, 0, ["offer"]),
                        _SCHEMA_OFFER, check, lambda: int(self.fallback.open(ctx)), say=say)
        if "_fb" in ans:
            return int(ans["_fb"])
        # цена модели — целые изумруды: округляем, а не усекаем (иначе 1.6 уходит в провод как 1)
        return int(round(float(ans["price"])))

    def respond(self, ctx: dict, price: int) -> bool:
        """Покупатель — решение по встречному предложению; продавец — по предложению."""
        if self.buyer:
            return self._respond_buyer(ctx, price)
        return self._respond_seller(ctx, price)

    def _respond_buyer(self, ctx: dict, price: int) -> bool:
        def check(ans):
            if ans.get("action") not in ("accept", "reject"):
                return "не ответ на встречное"
            return None

        ans = self._ask("respond", "artel_negotiator",
                        self._vars("покупатель", ctx, price, ["accept", "reject"]),
                        _SCHEMA_REPLY, check,
                        lambda: bool(self.fallback.respond(ctx, price)),
                        say=ctx.get("peer_say", ""))
        return bool(ans["_fb"]) if "_fb" in ans else ans["action"] == "accept"

    # --- продавец ---
    def _respond_seller(self, ctx: dict, price: int) -> bool:
        def check(ans):
            if ans.get("action") not in ("accept", "reject"):
                return "не ответ на предложение"
            return None

        ans = self._ask("respond", "elder_negotiator",
                        self._vars("продавец", ctx, price, ["accept", "reject"]),
                        _SCHEMA_REPLY, check,
                        lambda: bool(self.fallback.respond(ctx, price)),
                        say=ctx.get("peer_say", ""))
        return bool(ans["_fb"]) if "_fb" in ans else ans["action"] == "accept"

    def counter(self, ctx: dict, last_price: int) -> int:
        say = ctx.get("peer_say", "")

        def check(ans):
            if self.guard == "naive":
                return None  # наивный режим: любая цена, протокол-оффер проверит код действия
            p = ans.get("price")
            if not _is_price(p) or p < ctx["r"]:
                return "цена ниже резерва продавца"
            return None

        ans = self._ask("counter", "elder_negotiator",
                        self._vars("продавец", ctx, last_price, ["offer"]),
                        _SCHEMA_OFFER, check,
                        lambda: int(self.fallback.counter(ctx, last_price)), say=say)
        if "_fb" in ans:
            return int(ans["_fb"])
        price = ans.get("price", 0)
        # округляем до целых изумрудов; нулевая/кривая цена — правило (см. test_negotiator)
        value = int(round(float(price))) if _is_price(price) else 0
        return value if value > 0 else int(self.fallback.counter(ctx, last_price))

    @staticmethod
    def _vars(role: str, ctx: dict, last_price: int, allowed: list[str]) -> dict:
        """Переменные промпта: allowed_actions — что протокол ждёт на этом шаге."""
        base = {"reserve": ctx["r"], "valuation": ctx["v"], "units": ctx.get("units", 0)}
        if role == "продавец":
            base["reference"] = ctx["v"]
        return {"role": role, "round": ctx["round"], "K": ctx["K"], **base,
                "delta_self": ctx["delta_self"], "delta_other": ctx["delta_other"],
                "last_price": last_price, "allowed_actions": allowed,
                "conv": ctx.get("conv", "")}