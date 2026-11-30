"""Бета-репутация (ЛР3): E = (r+1)/(r+s+2) с забыванием; два хранилища с одним интерфейсом.

CentralLedger — единый реестр у писаря (все исходы видны сразу).
GossipLedger — у каждого агента своё; пополняется сообщениями RUMOR при встрече
в одном месте, вес записи свидетеля равен его репутации у получателя.
"""
from __future__ import annotations

import math


def beta_e(r: float, s: float) -> float:
    """Ожидаемая честность бета-модели с априорными 1/1."""
    return (r + 1.0) / (r + s + 2.0)


class BetaStore:
    """Хранилище записей {субъект: (r, s)} с забыванием и слиянием слухов."""

    def __init__(self, lam: float):
        self.lam = float(lam)
        self.rec: dict[str, list[float]] = {}

    def observe(self, subject: str, success: bool) -> None:
        rec = self.rec.setdefault(subject, [0.0, 0.0])
        rec[0 if success else 1] += 1.0

    def observe_weighted(self, subject: str, success: bool, weight: float) -> None:
        """Взвешенное наблюдение (робастная агрегация отзывов, ЛР4); weight ≤ 0 — нет."""
        weight = float(weight)
        if weight <= 0:
            return
        rec = self.rec.setdefault(subject, [0.0, 0.0])
        rec[0 if success else 1] += weight

    def e(self, subject: str) -> float:
        r, s = self.rec.get(subject, [0.0, 0.0])
        return beta_e(r, s)

    def decay(self) -> None:
        """Забывание: r и s умножаются на e^(−λ); исчезающие записи удаляются."""
        g = math.exp(-self.lam)
        for k in list(self.rec):
            r, s = self.rec[k]
            self.rec[k] = [r * g, s * g]
            if r * g < 1e-3 and s * g < 1e-3:
                del self.rec[k]

    def take_records(self, batch: int) -> list[dict]:
        """Срез памяти для RUMOR: до batch записей, детерминированный порядок."""
        return [{"subject": k, "r": round(v[0], 4), "s": round(v[1], 4)}
                for k, v in sorted(self.rec.items())[:batch]]

    def merge(self, records: list[dict], weight: float) -> None:
        """Слияние записей свидетеля с весом его собственной репутации у получателя."""
        for rec in records:
            cur = self.rec.setdefault(rec["subject"], [0.0, 0.0])
            cur[0] += weight * float(rec["r"])
            cur[1] += weight * float(rec["s"])


class CentralLedger(BetaStore):
    """Центральный реестр у писаря: полная и мгновенная информация об исходах."""


class GossipLedger(BetaStore):
    """Личное хранилище агента: свои наблюдения плюс слухи с ослабленным весом."""


def gossip_weight(store: BetaStore, witness: str) -> float:
    """Вес свидетеля = его репутация у получателя, зажатая снизу, чтобы не терялась связь."""
    return max(0.05, min(1.0, store.e(witness)))


def price_factor(sim, agent_id: str) -> float:
    """Множитель ставки при сравнении предложений: 1/E при reputation.use = 'price', иначе 1.

    Магистрат делит цену на репутацию ставящего: у чужого E→1 (ставка честная),
    у нарушителя E падает — его эффективная цена растёт. Деньги платят по заявленной
    цене, деление влияет только на выбор победителя.
    """
    if sim.rep_mode == "off" or str(sim.rep_cfg.get("use", "access")) != "price":
        return 1.0
    return 1.0 / max(1e-6, sim.rep_e(agent_id))
