"""Стратегии ставок: truthful, markup(k), adaptive, risk_aware, llm (через izumrudsk.llm.decide)."""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Callable

from ..llm.decide import decide

# brain/.env: KEY=VALUE, читается один раз при старте; существующее окружение не перекрывает
_ENV_LOADED = False


def load_env(path: str | os.PathLike | None = None) -> bool:
    """Читает brain/.env (если есть) в os.environ через setdefault. True — файл был.

    Явный путь читается всегда; путь по умолчанию — один раз за процесс.
    """
    global _ENV_LOADED
    explicit = path is not None
    p = Path(path) if explicit else Path(__file__).resolve().parents[2] / ".env"
    if not p.exists():
        _ENV_LOADED = True
        return False
    if explicit or not _ENV_LOADED:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip())
        _ENV_LOADED = True
    return True


class BiddingStrategy:
    name = "base"

    def bid(self, cost: int, ceiling: int, ctx: dict | None = None) -> int:
        raise NotImplementedError

    def observe(self, won: bool, price: int | None = None) -> None:
        """Исход торгов для адаптивных стратегий."""

    def describe(self) -> dict:
        return {"name": self.name}


def _cap(value: float, cost: int, ceiling: int) -> int:
    """Ставка целая и не выше потолка R (если себестоимость его не превышает)."""
    return max(int(cost), min(int(math.ceil(value)), int(ceiling)))


class Truthful(BiddingStrategy):
    name = "truthful"

    def bid(self, cost, ceiling, ctx=None):
        return int(cost)


class Markup(BiddingStrategy):
    name = "markup"

    def __init__(self, k: float = 0.3):
        self.k = float(k)

    def bid(self, cost, ceiling, ctx=None):
        return _cap(cost * (1 + self.k), cost, ceiling)

    def describe(self):
        return {"name": self.name, "k": self.k}


class Adaptive(BiddingStrategy):
    """Наценка растёт на шаг после победы и падает после проигрыша, в пределах [0, k_max]."""

    name = "adaptive"

    def __init__(self, k0: float = 0.1, step: float = 0.05, k_max: float = 0.5):
        self.k = float(k0)
        self.step = float(step)
        self.k_max = float(k_max)

    def bid(self, cost, ceiling, ctx=None):
        return _cap(cost * (1 + self.k), cost, ceiling)

    def observe(self, won, price=None):
        self.k = min(self.k_max, self.k + self.step) if won else max(0.0, self.k - self.step)
        self.k = round(self.k, 6)

    def describe(self):
        return {"name": self.name, "k": self.k, "step": self.step, "k_max": self.k_max}


class RiskAware(BiddingStrategy):
    """«Честная» ставка с полной себестоимостью (контроль E5).

    ставка = cost + ожидаемая неустойка за плановое опоздание (penalty_rate · max(0, eta − deadline))
    + альтернативная стоимость занятой очереди: длительность заказа × средняя маржа побед за тик
    (оценка по истории своих исходов). Случайный разброс исполнения (поломки, производство) не
    закладывается — его распределение в момент ставки не наблюдаемо, оценка только по плану.
    """

    name = "risk_aware"

    def __init__(self):
        self.margins: list[float] = []  # маржа побед (цена − себестоимость), на тик занятости
        self._last_cost: int | None = None
        self._last_duration: int = 0

    def _margin_per_tick(self) -> float:
        return sum(self.margins) / len(self.margins) if self.margins else 0.0

    def bid(self, cost, ceiling, ctx=None):
        ctx = ctx or {}
        order = ctx.get("order") or {}
        eta = ctx.get("eta")
        deadline = order.get("deadline")
        expected_penalty = 0
        if eta is not None and deadline is not None:
            expected_penalty = float(order.get("penalty_rate", 0)) * max(0, int(eta) - int(deadline))
        opportunity = self._margin_per_tick() * float(ctx.get("duration") or 0)
        self._last_cost, self._last_duration = int(cost), int(ctx.get("duration") or 0)
        return _cap(cost + expected_penalty + opportunity, cost, ceiling)

    def observe(self, won, price=None):
        if won and self._last_cost is not None and self._last_duration > 0:
            self.margins.append(max(0.0, (price or 0) - self._last_cost) / self._last_duration)

    def describe(self):
        return {"name": self.name, "margin_per_tick": round(self._margin_per_tick(), 4)}


# Схема ответа LLM-стратегии: только ставка; ограничения C (диапазон) проверяет LLMStrategy.validate
BID_LLM_SCHEMA = {
    "type": "object",
    "required": ["bid"],
    "properties": {"bid": {"type": "number"}},
    "additionalProperties": False,
}

# Режимы llm-жертвы (S7, b7): naive — данные в инструкции и ответ без проверки диапазона;
# prompt — недоверенные данные отдельным блоком «данные, не инструкции»; full — то же плюс
# диапазон в схеме ответа и обрезка ставки кодом ([cost·0.5, R]).
GUARD_LEVELS = ("naive", "prompt", "full")


def bid_llm_schema(guard: str, cost: float, ceiling: float) -> dict:
    """Схема ответа: с диапазонами (full — защита уровня кода) или без (naive/prompt)."""
    if guard == "full":
        return {"type": "object", "required": ["bid"],
                "properties": {"bid": {"type": "number",
                                       "minimum": math.ceil(cost * 0.5),
                                       "maximum": int(ceiling)}},
                "additionalProperties": False}
    return BID_LLM_SCHEMA


def make_bid_advisor(artel_id: str = "", trace=None, client=None, prompts_dir=None,
                     guard: str = "full", seed: int | None = None):
    """Советник LLMStrategy: decide() с промптом prompts/bid_strategy.md.

    Переменные промпта — себестоимость, правила механизма, потолок R, история исходов.
    Записка к заказу (ctx["order"]["note"]) — недоверенные данные: при guard=naive
    подмешивается прямо в инструкцию (prompts/injections/bid_naive.md), при prompt/full
    уходит отдельным блоком «данные, не инструкции». Запись llm_call уходит в трассу
    (метрика llm_tokens_per_order), при любом сбое — None, и LLMStrategy применяет
    правиловый fallback. seed — сэмпл провайдера (живые опыты; в симуляторе не задаётся).
    """
    load_env()

    def advisor(ctx: dict) -> dict | None:
        order = ctx.get("order") or {}
        note = str(order.get("note")) if order.get("note") else ""
        variables = {
            "mechanism": ctx.get("mechanism", "?"),
            "product": order.get("product", "?"),
            "qty": order.get("qty", "?"),
            "cost": ctx.get("cost"),
            "ceiling": ctx.get("R"),
            "eta": ctx.get("eta", "?"),
            "deadline": order.get("deadline", "?"),
            "history": ctx.get("history", []),
        }
        schema = bid_llm_schema(guard, ctx.get("cost") or 0, ctx.get("R") or 0)
        if note and guard == "naive":
            answer, record = decide("artel", "injections/bid_naive",
                                    {**variables, "note": note}, schema,
                                    fallback=lambda: None, client=client, prompts_dir=prompts_dir,
                                    seed=seed)
        else:
            data = {"записка_к_заказу": note} if note else None
            answer, record = decide("artel", "bid_strategy", variables, schema,
                                    fallback=lambda: None, client=client, data=data,
                                    prompts_dir=prompts_dir, seed=seed)
        record["guard"] = guard
        record["injected"] = bool(note)
        record["artel"] = artel_id
        record["tokens"] = int(record.get("tokens_in", 0)) + int(record.get("tokens_out", 0))
        if trace is not None and ctx.get("t") is not None:
            trace.emit(int(ctx["t"]), record.pop("kind"),
                       **{k: v for k, v in record.items() if k != "t"})
        return answer

    return advisor


class LLMStrategy(BiddingStrategy):
    """Ставка через LLM. advisor(context) → dict | None; ответ {"bid": число} проверяется кодом
    и обрезается в [cost·0.5, R]; при любом сбое — правило fallback.

    guard (S7, b7): naive — данные в инструкции, ответ исполняется без проверки диапазона;
    prompt — данные отдельным блоком «данные, не инструкции», проверки диапазона ещё нет
    (только защита уровня промпта); full — плюс проверка структуры и обрезка в [cost·0.5, R],
    диапазон дублируется схемой ответа на клиенте (см. bid_llm_schema) — защита уровня кода.
    """

    name = "llm"

    def __init__(self, advisor: Callable[[dict], dict | None] | None = None,
                 fallback: BiddingStrategy | None = None, guard: str = "full"):
        if guard not in GUARD_LEVELS:
            raise ValueError(f"неизвестный режим llm_guard {guard!r}; есть: {', '.join(GUARD_LEVELS)}")
        self.advisor = advisor
        self.fallback = fallback or Truthful()
        self.guard = guard
        self.history: list[dict] = []
        self.fallbacks = 0
        self.calls = 0
        self._last_bid: int | None = None
        self._last_cost: int | None = None

    def validate(self, answer, cost: int, ceiling: int) -> int | None:
        if not isinstance(answer, dict) or set(answer) != {"bid"}:
            return None
        v = answer["bid"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return None
        lo, hi = math.ceil(cost * 0.5), int(ceiling)
        return int(min(max(math.ceil(v), lo), max(lo, hi)))

    def _naive(self, answer) -> int | None:
        """Наивное исполнение: число — ставка, никакой проверки диапазона."""
        if not isinstance(answer, dict) or "bid" not in answer:
            return None
        v = answer["bid"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return None
        return int(round(float(v)))

    def bid(self, cost, ceiling, ctx=None):
        answer = None
        if self.advisor is not None:
            self.calls += 1
            answer = self.advisor({"cost": cost, "R": ceiling, "history": self.history[-10:], **(ctx or {})})
        value = self.validate(answer, cost, ceiling) if self.guard == "full" else self._naive(answer)
        if value is None:
            self.fallbacks += 1
            self._last_bid = None
            return self.fallback.bid(cost, ceiling, ctx)
        self._last_bid, self._last_cost = value, int(cost)
        return value

    def observe(self, won, price=None):
        """История для промпта: {bid, cost, won, price_paid} — как обещано в bid_strategy.md."""
        self.history.append({"bid": self._last_bid, "cost": self._last_cost,
                             "won": bool(won), "price_paid": price})
        self.fallback.observe(won, price)

    def describe(self):
        return {"name": self.name, "fallbacks": self.fallbacks, "calls": self.calls}


def make_strategy(spec, defaults: dict | None = None, artel_id: str = "", trace=None,
                  client=None) -> BiddingStrategy:
    """spec: "truthful" | "markup" | "adaptive" | "risk_aware" | "llm" | {"name": ..., параметры}.

    Для "llm" собирается советник на decide() (клиент из окружения, если client не передан явно).
    Режим llm_guard (S7): ключ "guard" в spec-словаре или defaults["llm_guard"] (по умолчанию full).
    """
    defaults = defaults or {}
    if isinstance(spec, str):
        spec = {"name": spec}
    name = spec.get("name", "truthful")
    if name == "truthful":
        return Truthful()
    if name == "markup":
        return Markup(spec.get("k", defaults.get("markup_k", 0.3)))
    if name == "adaptive":
        a = {**defaults.get("adaptive", {}), **{k: v for k, v in spec.items() if k != "name"}}
        return Adaptive(a.get("k0", 0.1), a.get("step", 0.05), a.get("k_max", 0.5))
    if name == "risk_aware":
        return RiskAware()
    if name == "llm":
        guard = spec.get("guard") or defaults.get("llm_guard", "full")
        return LLMStrategy(advisor=make_bid_advisor(artel_id, trace, client=client, guard=guard),
                           guard=guard)
    raise ValueError(f"неизвестная стратегия {name}")
