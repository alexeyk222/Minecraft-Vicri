"""Робастная репутация (S8): фильтр отзывов и пессимистичный старт новичков.

Отзывы приходят сообщениями RUMOR с записями {subject, r, s, ok, contract}: ok —
заявленный исход сделки, contract — ссылка на грамоту в реестре (грамота-подтверждение).
Фильтр robust_rep (все части отключаются параметрами):
  1. require_contract — учитываются только отзывы, где грамота есть, исполнитель —
     субъект и её исход в реестре совпадает с заявленным (delivered ↔ ok, failed ↔ ¬ok);
  2. вес отзыва по репутации оценщика (gossip_weight) и по цене сделки
     (цена грамоты против медианы реестра — дешёвая сделка слабое свидетельство);
  3. повторный отзыв о той же грамоте от того же оценщика — один раз;
  4. поиск замкнутых кластеров взаимных похвал: оценки внутри кластера
     умножаются на cluster_weight (по умолчанию 0 — отбрасываются);
  5. отсев выбросов: отзывы за сутки агрегируются усечённым средним
     (trim — доля веса, срезаемая с каждого хвоста; 0.5 — медиана), и только
     агрегат попадает в бета-хранилище — раздувание чисел в записи не помогает.
Плюс новичкам (артели, появившиеся после старта, — возврат под новым именем)
пессимистичная априорная оценка newcomer_prior, пока они не заслужат доверие.
Без отзывов и новичков защита ничего не меняет (ЛР2–3 не затрагиваются).
"""
from __future__ import annotations

from ..conflict.reputation import beta_e, gossip_weight
from . import Defense, DefenseVerdict, register_defense

RUMOR = "RUMOR"


class ReviewFilter:
    """Приём отзывов в хранилище репутации: проверка, вес, отсев выбросов.

    Устанавливается защитой robust_rep в sim.review_filter; вызывается из
    sim._absorb_rumors вместо слияния на слово. Проверок без сообщений не делает.
    """

    def __init__(self, sim, params: dict | None = None):
        self.sim = sim
        self.require_contract = bool(params.get("require_contract", True)) if params else True
        self.trim = min(0.5, max(0.0, float(params.get("trim", 0.25)))) if params else 0.25
        self.cluster_weight = float(params.get("cluster_weight", 0.0)) if params else 0.0
        self.price_ref = params.get("price_ref", "median") if params else "median"
        self.seen: set[tuple[str, str]] = set()       # (оценщик, грамота|субъект) — без повторов
        self.pairs: set[tuple[str, str]] = set()      # (оценщик, субъект) — положительные отзывы
        self.buf: dict[int, tuple[object, dict[str, list[tuple[float, float]]]]] = {}

    # --- точка входа из sim._absorb_rumors ---
    def is_review(self, msg) -> bool:
        """Отзыв — RUMOR, среди записей которого есть заявленный исход (ok)."""
        content = msg.content or {}
        return any("ok" in r for r in content.get("records", ()) if isinstance(r, dict))

    def absorb(self, t: int, msg, store) -> None:
        """Разобрать сообщение-отзыв: подтверждённые записи — в буфер, отказы — в трассу."""
        sender = str(msg.sender)
        clusters = None
        for rec in msg.content.get("records", ()):
            if not isinstance(rec, dict):
                continue
            if "ok" not in rec:  # обычный слух без заявленного исхода — как без защиты
                store.merge([rec], gossip_weight(store, msg.content.get("witness", sender)))
                continue
            subject, cid, ok = str(rec["subject"]), rec.get("contract"), bool(rec["ok"])
            key = (sender, str(cid) if cid else subject)
            if key in self.seen:
                self._drop(t, sender, subject, cid, "повторный отзыв")
                continue
            self.seen.add(key)
            weight = gossip_weight(store, sender)  # вес оценщика — его репутация у получателя
            price, problem = self._check_contract(cid, subject, ok)
            if problem is not None:
                if self.require_contract:
                    self._drop(t, sender, subject, cid, problem)
                    continue
            else:
                weight *= min(1.0, price / self._price_ref())  # вес по цене сделки
            if ok:
                self.pairs.add((sender, subject))
                clusters = self._cluster_members() if clusters is None else clusters
                if sender in clusters:
                    weight *= self.cluster_weight
                    if weight <= 0:
                        self._drop(t, sender, subject, cid,
                                   "оценщик из замкнутого круга взаимных похвал")
                        continue
            entry = self.buf.setdefault(id(store), (store, {}))
            entry[1].setdefault(subject, []).append((1.0 if ok else 0.0, weight))

    # --- агрегация за сутки ---
    def flush(self) -> None:
        """Усечённое среднее по отзывам суток — одно наблюдение в хранилище."""
        for store, per in self.buf.values():
            for subject in sorted(per):
                v, w = self._trimmed(per[subject])
                if v is None:
                    continue
                store.observe_weighted(subject, True, w * v)
                store.observe_weighted(subject, False, w * (1.0 - v))
        self.buf = {}

    def _trimmed(self, samples: list[tuple[float, float]]) -> tuple[float | None, float]:
        """Усечённое среднее (срезается trim доля полного веса с каждого хвоста);
        trim ≥ 0.5 — взвешенная медиана (выбросы отбрасываются целиком)."""
        xs = sorted(samples)
        total = sum(w for _, w in xs)
        if total <= 1e-12:
            return None, 0.0
        if self.trim >= 0.5:
            acc = 0.0
            for v, w in xs:
                acc += w
                if acc >= total / 2:
                    return v, total
            return xs[-1][0], total
        xs = [[v, w] for v, w in xs]
        cut = total * self.trim
        for side in (0, 1):
            rest = cut
            order = xs if side == 0 else reversed(xs)
            for item in order:
                take = min(item[1], rest)
                item[1] -= take
                rest -= take
        weight = sum(w for _, w in xs)
        if weight <= 1e-12:
            return None, 0.0
        return sum(v * w for v, w in xs) / weight, weight

    # --- проверки по реестру и по кругам похвал ---
    def _check_contract(self, cid, subject: str, ok: bool) -> tuple[float | None, str | None]:
        """Грамота-подтверждение: (цена, None) если грамота есть, исполнитель — субъект
        и её исход совпадает с заявленным (delivered ↔ ok, failed ↔ ¬ok); иначе (None, причина)."""
        c = self.sim.registry.contracts.get(str(cid)) if cid else None
        if c is None or str(c.contractor) != subject:
            return None, "нет грамоты в реестре"
        if (ok and c.state != "delivered") or (not ok and c.state != "failed"):
            return None, "исход грамоты не подтверждает отзыв"
        return float(c.price), None

    def _price_ref(self) -> float:
        """Медиана цен грамот реестра (или заданная константа) — база веса по цене."""
        if not isinstance(self.price_ref, str):
            return float(self.price_ref) or 1.0
        prices = sorted(int(c.price) for c in self.sim.registry.contracts.values())
        if not prices:
            return 1.0
        mid = len(prices) // 2
        if len(prices) % 2:
            return float(prices[mid])
        return 0.5 * (prices[mid - 1] + prices[mid])

    def _cluster_members(self) -> set[str]:
        """Замкнутые круги: компоненты взаимных положительных оценок (≥ 2 участников)."""
        parent: dict[str, str] = {}

        def find(x: str) -> str:
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for a, b in sorted(self.pairs):
            if (b, a) in self.pairs:
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
        groups: dict[str, set[str]] = {}
        for x in parent:
            groups.setdefault(find(x), set()).add(x)
        out: set[str] = set()
        for members in groups.values():
            if len(members) >= 2:
                out |= members
        return out

    def _drop(self, t: int, sender: str, subject: str, cid, reason: str) -> None:
        detail = f"отзыв от {sender} о {subject}" + (f" (грамота {cid})" if cid else "") + f": {reason}"
        self.sim.defenses.event("robust_rep", "block", target=subject, detail=detail)


@register_defense
class RobustReputationDefense(Defense):
    """Защита «robust_rep»: фильтр отзывов в хранилище + пессимистичный старт новичков."""

    name = "robust_rep"

    def __init__(self, params: dict | None = None, sim=None):
        super().__init__(params, sim)
        self.filter = ReviewFilter(sim, self.params)
        sim.review_filter = self.filter
        prior = self.params.get("newcomer_prior") or {}
        self.prior = (float(prior.get("r", 1.0)), float(prior.get("s", 4.0)))
        self.known = {a.id for a in sim.artels}

    def on_tick(self, t: int) -> None:
        """Новички (артели, зарегистрированные после старта) получают пессимистичный
        априор в хранилище, откуда магистрат берёт допуск к торгам."""
        for a in self.sim.artels:
            if a.id in self.known:
                continue
            self.known.add(a.id)
            r0, s0 = self.prior
            for st in (self.sim.rep_central, self.sim.gossip.get("magistrate")):
                if st is not None:
                    st.observe_weighted(a.id, True, r0)
                    st.observe_weighted(a.id, False, s0)
            self.sim.defenses.event(
                "robust_rep", "flag", target=a.id,
                detail=f"новичок: пессимистичный старт E={beta_e(r0, s0):.2f}")

    def check_message(self, msg: dict) -> DefenseVerdict | None:
        return None  # отзывы проверяются на поглощении (ReviewFilter), не на отправке
