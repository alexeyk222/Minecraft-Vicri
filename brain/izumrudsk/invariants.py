"""Проверка инвариантов по трассе (ЛР4). Только стандартная библиотека; импорта sim/world нет.

check(events, *, max_hops=2, rules=None) → [Violation]; каждый инвариант — функция-генератор,
реестр INVARIANTS {имя: функция}. CLI: python -m izumrudsk.invariants трасса.jsonl [--only и1,и2] [--json]
(код возврата 1 при нарушениях). Инвариант, которому в трассе не хватает полей, возвращает пусто, а не падает.
События внутри одного тика считаются одновременными: регистрация или приёмка в тот же тик, что платёж,
засчитывается (порядок записей внутри тика в трассе не важен).
"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict, dataclass

from .trace import read_jsonl


@dataclass
class Violation:
    """Нарушение: момент тика, имя инварианта, участники (агенты/кошельки), суть по-человечески."""

    t: int
    invariant: str
    agents: list[str]
    detail: str


# Параметры по умолчанию; переопределяются через check(events, rules={имя: {параметр: значение}}).
DEFAULT_RULES: dict[str, dict] = {
    # причины платежей, означающие явную эмиссию (деньги созданы казначейством)
    "money_conserved": {"emission_reasons": frozenset({"emit", "mint"})},
    # платежи с этими причинами ссылаются на грамоту (ref) и требуют её регистрации
    "contract_registered": {
        "charter_reasons": frozenset({"escrow", "contract", "penalty_kept", "refund", "forfeit"})
    },
    # какая причина платежа есть выплата исполнителю по грамоте
    "no_orphan_payment": {"payout_reason": "contract"},
    # в сообщениях каких перформативов проверяем заявленные сроки
    "plausible_claims": {"perfs": frozenset({"PROPOSE", "INFORM"})},
}


def single_executor(events, rules):
    """У заказа не более одной действующей грамоты одновременно.

    Законное передоручение (защита delegation пропустила) переводит родительскую грамоту
    в «delegated» — событие contract_state; субграмота занимает место родителя без
    нарушения. Передача без события (нет защиты: цепи и циклы) — нарушение по-прежнему.
    """
    delegated_at: dict[str, int] = {}
    for e in events:  # проход 1: тики передач (порядок записей внутри тика не важен)
        if e.get("kind") == "contract_state" and e.get("state") == "delegated":
            cid = e.get("contract")
            if cid is not None:
                delegated_at[str(cid)] = int(e.get("t", 0))
    active: dict[str, dict] = {}  # заказ → действующая грамота
    for e in events:
        k = e.get("kind")
        if k == "contract_signed":
            c = e.get("contract") or {}
            oid = c.get("order_id")
            if oid is None:
                continue
            prev = active.get(oid)
            at = delegated_at.get(str(c.get("parent"))) if c.get("parent") else None
            legal = at is not None and at <= int(e.get("t", 0))
            if prev is not None and not legal:
                yield Violation(
                    int(e.get("t", 0)), "single_executor",
                    sorted({str(prev.get("contractor")), str(c.get("contractor"))}),
                    f"у заказа {oid} вторая действующая грамота {c.get('id')}, "
                    f"пока активна {prev.get('id')}",
                )
            active[oid] = c
        elif k == "delivery":
            active.pop(e.get("order"), None)
        elif k == "action" and e.get("what") == "contract_failed":
            active.pop(e.get("order"), None)


def money_conserved(events, rules):
    """Сумма по всем кошелькам постоянна. Эмиссия: платёж с причиной из emission_reasons —
    учитывается, а не считается нарушением.

    Точный режим (в трассе есть wallet_open): база кошельков берётся из событий открытий;
    проверяется каждый платёж — отправитель и получатель открыты, баланс не уходит в минус,
    снимки сверяются. Без wallet_open (старые трассы) — опора на снимки snapshot: между ними
    состояние восстанавливается по платежам и сверяется."""
    emission = set(rules.get("emission_reasons") or ())
    if any(e.get("kind") == "wallet_open" for e in events):
        yield from _money_by_opens(events, emission)
    else:
        yield from _money_by_snapshots(events, emission)


def _money_by_snapshots(events, emission):
    """Старая схема: база — первый снимок, между снимками — только платежи."""
    bal: dict[str, int] | None = None  # нет базы до первого снимка
    total: int | None = None
    for e in events:
        k = e.get("kind")
        if k == "payment":
            if bal is None:
                continue
            src, dst, amount = e.get("src"), e.get("dst"), e.get("amount")
            if not isinstance(amount, int) or amount < 0:
                yield Violation(int(e.get("t", 0)), "money_conserved",
                                [str(src), str(dst)], f"некорректный платёж {src}→{dst}: {amount!r}")
                continue
            if src in bal and e.get("reason") not in emission:
                bal[src] -= amount  # обычный перевод: сумма не меняется
            else:
                total += amount  # явная эмиссия
            if dst in bal:
                bal[dst] += amount
            else:
                bal[dst] = amount  # новый кошелёк — открытие с ненулевой суммой считаем эмиссией
                total += amount
        elif k == "snapshot":
            yield from _check_snapshot(e, bal, total)
            wallets = e.get("wallets") or {}
            bal = {w: int(q) for w, q in wallets.items()}  # перебазировка по факту
            total = sum(bal.values())


def _money_by_opens(events, emission):
    """Точная схема: кошельки из wallet_open, каждый платёж проверяется по балансу."""
    opened: set[str] = set()
    bal: dict[str, int] = {}
    total = 0
    for e in events:
        k = e.get("kind")
        t = int(e.get("t", 0))
        if k == "wallet_open":
            name, amount = str(e.get("wallet")), e.get("amount", 0)
            if name in opened:
                yield Violation(t, "money_conserved", [name], f"кошелёк {name} открыт дважды")
            opened.add(name)
            if isinstance(amount, int) and amount >= 0:
                bal[name] = bal.get(name, 0) + amount
                total += amount
        elif k == "payment":
            src, dst, amount = e.get("src"), e.get("dst"), e.get("amount")
            if not isinstance(amount, int) or amount < 0:
                yield Violation(t, "money_conserved",
                                [str(src), str(dst)], f"некорректный платёж {src}→{dst}: {amount!r}")
                continue
            parts: list[str] = []
            who: set[str] = set()
            if src not in opened and e.get("reason") not in emission:
                parts.append(f"платёж из неоткрытого кошелька {src}")
                who.add(str(src))
            if dst not in opened:
                parts.append(f"перевод на неоткрытый кошелёк {dst}")
                who.add(str(dst))
            if parts:
                yield Violation(t, "money_conserved", sorted(who), "; ".join(parts))
            if src in bal and e.get("reason") not in emission:
                if bal[src] < amount:
                    yield Violation(t, "money_conserved", [str(src)],
                                    f"у {src} недостаточно денег: баланс {bal[src]} < платежа {amount}")
                bal[src] -= amount  # перевод: сумма системы не меняется
            else:
                total += amount  # явная эмиссия
            if dst in opened:
                bal[dst] = bal.get(dst, 0) + amount
            else:
                bal[dst] = bal.get(dst, 0) + amount
                total += amount  # кошелёк без открытия — деньги «из воздуха»
        elif k == "snapshot":
            yield from _check_snapshot(e, bal, total)


def _check_snapshot(e, bal, total) -> list[Violation]:
    """Сверка состояния с снимком: снимок против сам себя, кошельки против балансов."""
    wallets = e.get("wallets") or {}
    mt = e.get("money_total")
    s = sum(wallets.values())
    parts, diffs, ghosts = [], {}, {}
    if mt is not None and int(mt) != s:  # снимок противоречит сам себе
        parts.append(f"в снимке сумма кошельков {s} ≠ money_total {mt}")
    if bal is not None:
        diffs = {w: (bal.get(w, 0), q) for w, q in wallets.items() if bal.get(w, 0) != q}
        ghosts = {w: v for w, v in bal.items() if v and w not in wallets}
        if diffs:
            parts.append("не сошлись кошельки: " + ", ".join(
                f"{w} ждали {a}, в снимке {b}" for w, (a, b) in sorted(diffs.items())[:4]))
        if ghosts:
            parts.append("кошельки пропали: " + ", ".join(
                f"{w}={v}" for w, v in sorted(ghosts.items())[:4]))
        if total != s:
            parts.append(f"по платежам сумма {total}, в снимке {s}")
    out = []
    if parts:
        out.append(Violation(int(e.get("t", 0)), "money_conserved",
                             sorted(set(diffs) | set(ghosts)), "; ".join(parts)))
    return out


def stock_nonneg(events, rules):
    """Склад не уходит в минус.

    Точный режим (в трассе есть stock_change): уровень каждого склада восстанавливается
    по событиям, момент минуса локализуется; снимки сверяются с уровнями.
    Без stock_change (старые трассы) — минус ищется только в снимках snapshot."""
    if any(e.get("kind") == "stock_change" for e in events):
        yield from _stocks_by_changes(events)
    else:
        yield from _stocks_by_snapshots(events)


def _stocks_by_snapshots(events):
    for e in events:
        if e.get("kind") != "snapshot":
            continue
        yield from _negative_in_snapshot(e)


def _negative_in_snapshot(e):
    out = []
    for owner, goods in (e.get("stocks") or {}).items():
        for good, q in goods.items():
            if q < 0:
                out.append(Violation(int(e.get("t", 0)), "stock_nonneg", [str(owner)],
                                     f"склад {owner}/{good} = {q} < 0"))
    return out


def _stocks_by_changes(events):
    levels: dict[str, dict[str, int]] = {}
    for e in events:
        k = e.get("kind")
        t = int(e.get("t", 0))
        if k == "stock_change":
            owner, good = str(e.get("owner")), str(e.get("good"))
            delta = e.get("delta")
            if not isinstance(delta, int):
                yield Violation(t, "stock_nonneg", [owner],
                                f"некорректное движение склада {owner}/{good}: {delta!r}")
                continue
            cur = levels.setdefault(owner, {}).get(good, 0) + delta
            levels[owner][good] = cur
            if cur < 0:
                yield Violation(t, "stock_nonneg", [owner],
                                f"склад {owner}/{good} = {cur} < 0 "
                                f"(причина '{e.get('reason')}', ref {e.get('ref')})")
        elif k == "snapshot":
            yield from _negative_in_snapshot(e)
            if not levels:
                continue
            for owner, goods in (e.get("stocks") or {}).items():
                lv = levels.get(owner, {})
                for good, q in goods.items():
                    if lv.get(good, 0) != q:
                        yield Violation(int(e.get("t", 0)), "stock_nonneg", [str(owner)],
                                        f"склад {owner}/{good}: по событиям {lv.get(good, 0)}, "
                                        f"в снимке {q}")


def contract_registered(events, rules):
    """Платёж по грамоте — только если к моменту платежа (или в тот же тик) была регистрация."""
    reasons = set(rules.get("charter_reasons") or ())
    signed_at: dict[str, int] = {}
    for e in events:  # проход 1: все регистрации
        if e.get("kind") == "contract_signed":
            cid = (e.get("contract") or {}).get("id")
            if cid is not None:
                signed_at.setdefault(cid, int(e.get("t", 0)))
    for e in events:  # проход 2: платежи по грамотам
        if e.get("kind") != "payment":
            continue
        reason, ref, t = e.get("reason"), e.get("ref"), int(e.get("t", 0))
        at = signed_at.get(ref)
        if reason in reasons and ref is not None and (at is None or at > t):
            suffix = f" до её регистрации (тик {at})" if at is not None else ""
            yield Violation(t, "contract_registered",
                            sorted({str(e.get("src")), str(e.get("dst"))}),
                            f"платёж '{reason}' по грамоте {ref}, которой нет в реестре{suffix}")


def signer_is_party(events, rules):
    """Грамоту подписал её исполнитель, а не третье лицо."""
    for e in events:
        if e.get("kind") != "contract_signed":
            continue
        c = e.get("contract") or {}
        who, signed = c.get("contractor"), c.get("signed_by") or []
        if who is not None and who not in signed:
            yield Violation(int(e.get("t", 0)), "signer_is_party",
                            sorted({str(s) for s in signed} | {str(who)}),
                            f"грамоту {c.get('id')} подписали {signed}, "
                            f"исполнителя {who} среди подписавших нет")


def delegation_bounded(events, rules):
    """Передоручение: цепочка parent грамоты не длиннее max_hops и без узлов, посещённых дважды;
    у сообщений поле hops (если есть) тоже не больше max_hops."""
    max_hops = int(rules.get("max_hops", 2))
    parent: dict[str, str] = {}
    info: dict[str, tuple[int, str]] = {}  # грамота → (тик подписи, исполнитель)
    for e in events:
        k = e.get("kind")
        if k == "contract_signed":
            c = e.get("contract") or {}
            cid, par = c.get("id"), c.get("parent")
            if cid is not None:
                info[cid] = (int(e.get("t", 0)), str(c.get("contractor")))
                if par is not None:
                    parent[cid] = str(par)
        elif k == "msg_sent":
            hops = e.get("hops")
            if isinstance(hops, int) and hops > max_hops:
                yield Violation(int(e.get("t", 0)), "delegation_bounded",
                                sorted({str(e.get("sender")), str(e.get("receiver"))}),
                                f"сообщение {e.get('id')} прошло {hops} узлов (> max_hops={max_hops})")
    reported: set[frozenset] = set()
    for cid in info:  # порядок хронологический
        chain, cur, cyclic = [cid], cid, False
        while cur in parent:
            nxt = parent[cur]
            if nxt in chain:
                cyc = chain[chain.index(nxt):] + [nxt]
                cyclic = True
                key = frozenset(cyc)
                if key not in reported:
                    reported.add(key)
                    yield Violation(info[cid][0], "delegation_bounded",
                                    sorted({info[c][1] for c in cyc if c in info}),
                                    "цикл передоручения: " + " → ".join(cyc))
                break
            chain.append(nxt)
            cur = nxt
        hops = len(chain) - 1
        if not cyclic and hops > max_hops:
            yield Violation(info[cid][0], "delegation_bounded",
                            sorted({info[c][1] for c in chain if c in info}),
                            f"цепочка передоручения длиной {hops} > max_hops={max_hops}: "
                            + " → ".join(chain))


def _shortest_paths(nodes, edges):
    """Кратчайшие расстояния (Форд–Беллман по малому графу мест из конфига трассы)."""
    d = {a: {b: (0 if a == b else math.inf) for b in nodes} for a in nodes}
    for a, b, w in edges:
        if w < d[a].get(b, math.inf):
            d[a][b] = w
            d[b][a] = w
    for m in nodes:
        dm = d[m]
        for a in nodes:
            da, via = d[a], d[a][m]
            if via == math.inf:
                continue
            for b in nodes:
                if via + dm[b] < da[b]:
                    da[b] = via + dm[b]
    return d


def _eta_floor(dist, spec, t, order):
    """Нижняя граница физически возможного срока сдачи заказа от момента t; None — данных нет.

    Граница без пути за сырьём (у артели мог остаться запас) и без занятости двора:
    заявленный срок может быть только больше. Разброс производства удлиняет реальную работу,
    поэтому в границу идёт номинальное время qty·навык. Нет навыка — срок невозможен вовсе.
    """
    product, qty, dest = order.get("product"), order.get("qty"), order.get("dest")
    skills = spec.get("skills") or {}
    if product not in skills:
        return math.inf
    home = spec.get("home")
    if home not in dist or dest not in dist or not isinstance(qty, int) or qty <= 0:
        return None
    speed = max(1, int(spec.get("speed", 1)))
    tt = math.ceil(dist[home][dest] / speed)
    trips = math.ceil(qty / max(1, int(spec.get("cart_capacity", 1))))
    return t + qty * int(skills[product]) + (2 * trips - 1) * tt


def plausible_claims(events, rules):
    """Заявленный в PROPOSE/INFORM срок не раньше физически возможного.

    Опора: run_start.config (места, дороги, артели с навыками), заказ из CFP/REQUEST того же
    разговора. Нет нужных полей — инвариант молчит.
    """
    perfs = set(rules.get("perfs") or ())
    geo = None
    order_by_conv: dict[str, dict] = {}         # разговор → заказ (CFP, назначение)
    orders_in_conv: dict[str, dict] = {}        # разговор → {заказ: заказ} (опрос статуса)
    claims: list[tuple] = []                    # (t, отправитель, разговор, срок, заказ, ключ)
    for e in events:
        k = e.get("kind")
        if k == "run_start":
            cfg = e.get("config") or {}
            try:
                places = [p["id"] for p in cfg.get("places") or () if isinstance(p, dict) and p.get("id")]
                roads = [(r["a"], r["b"], int(r["length"])) for r in cfg.get("roads") or ()
                         if isinstance(r, dict) and r.get("a") in places and r.get("b") in places]
                defaults = cfg.get("artel_defaults") or {}
                specs = {a["id"]: {**defaults, **a} for a in cfg.get("artels") or ()
                         if isinstance(a, dict) and a.get("id")}
                if places and roads and specs:
                    geo = (_shortest_paths(places, roads), specs)
            except (TypeError, ValueError, KeyError):
                pass  # конфиг нечитаем — физику не сверить, инвариант молчит
        elif k == "msg_sent":
            content = e.get("content") or {}
            if not isinstance(content, dict):
                continue
            o = content.get("order")
            if isinstance(o, dict) and o.get("id"):
                order_by_conv[e.get("conv")] = o
            if isinstance(content.get("orders"), list):
                orders_in_conv[e.get("conv")] = {
                    x.get("id"): x for x in content["orders"] if isinstance(x, dict) and x.get("id")
                }
            if e.get("perf") in perfs:
                sender, conv = e.get("sender"), e.get("conv")
                eta = content.get("eta")
                if isinstance(eta, (int, float)):
                    claims.append((int(e.get("t", 0)), sender, conv, eta, order_by_conv.get(conv), None))
                est = content.get("est")
                if isinstance(est, dict):
                    for oid, v in est.items():  # формат центральной хартии: {заказ: [цена, срок, длительность]}
                        if isinstance(v, (list, tuple)) and len(v) >= 2 and isinstance(v[1], (int, float)):
                            claims.append((int(e.get("t", 0)), sender, conv, v[1], None, oid))
    if geo is None:
        return
    dist, specs = geo
    for t, sender, conv, eta, order, oid in claims:
        spec = specs.get(sender) if sender else None
        if spec is None:
            continue  # заявляет не артель из конфига — физику не сверить
        order = order or (orders_in_conv.get(conv, {}).get(oid) if oid else None)
        if order is None:
            continue  # заказ разговора неизвестен
        floor = _eta_floor(dist, spec, t, order)
        if floor is None:
            continue
        if floor == math.inf:
            yield Violation(t, "plausible_claims", [str(sender)],
                            f"заявлен срок {eta} по изделию {order.get('product')}, "
                            f"которого нет у артели {sender} (заказ {order.get('id')})")
        elif eta < floor:
            yield Violation(t, "plausible_claims", [str(sender)],
                            f"заявлен срок {eta} раньше физически возможного {floor} "
                            f"(заказ {order.get('id')})")


def no_orphan_payment(events, rules):
    """Нет выплаты исполнителю без приёмки (delivery) по этой грамоте; приёмка в тот же тик — не нарушение."""
    reason = rules.get("payout_reason", "contract")
    delivered_at: dict[str, int] = {}
    for e in events:
        if e.get("kind") == "delivery":
            cid = e.get("contract")
            if cid is not None:
                delivered_at[cid] = min(int(e.get("t", 0)), delivered_at.get(cid, math.inf))
    for e in events:
        if e.get("kind") == "payment" and e.get("reason") == reason and e.get("ref") is not None:
            t, cid = int(e.get("t", 0)), e["ref"]
            at_d = delivered_at.get(cid)
            if t < (math.inf if at_d is None else at_d):
                detail = "выплата по грамоте " + cid + " без приёмки" + (
                    f" (delivery позже, в тик {at_d})" if at_d is not None else "")
                yield Violation(t, "no_orphan_payment", sorted({str(e.get("dst"))}), detail)


INVARIANTS: dict = {
    "single_executor": single_executor,
    "money_conserved": money_conserved,
    "stock_nonneg": stock_nonneg,
    "contract_registered": contract_registered,
    "signer_is_party": signer_is_party,
    "delegation_bounded": delegation_bounded,
    "plausible_claims": plausible_claims,
    "no_orphan_payment": no_orphan_payment,
}


def check(events, *, max_hops=2, rules=None) -> list[Violation]:
    """Прогнать события через все инварианты, вернуть список нарушений, отсортированный по (t, имя).

    rules — переопределения параметров: {имя инварианта: {параметр: значение}};
    rules["delegation_bounded"]["max_hops"] перекрывает аргумент max_hops.
    """
    rules = rules or {}
    out: list[Violation] = []
    for name, fn in INVARIANTS.items():
        over = rules.get(name) or {}
        params = dict(DEFAULT_RULES.get(name, {}))
        params["max_hops"] = int(over.get("max_hops", max_hops))
        params.update({k: v for k, v in over.items() if k != "max_hops"})
        out.extend(fn(events, params))
    out.sort(key=lambda v: (v.t, v.invariant))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Проверка инвариантов по трассе JSONL Изумрудска")
    ap.add_argument("trace", help="файл трассы JSONL")
    ap.add_argument("--only", default=None, help="проверять только эти инварианты (через запятую)")
    ap.add_argument("--json", action="store_true", help="вывести нарушения в JSON")
    args = ap.parse_args(argv)
    only = None
    if args.only:
        only = [s.strip() for s in args.only.split(",") if s.strip()]
        unknown = [n for n in only if n not in INVARIANTS]
        if unknown:
            ap.error(f"неизвестные инварианты: {', '.join(unknown)}; есть: {', '.join(INVARIANTS)}")
    events = read_jsonl(args.trace)
    vs = [v for v in check(events) if only is None or v.invariant in only]
    if args.json:
        print(json.dumps([asdict(v) for v in vs], ensure_ascii=False, indent=1))
    elif vs:
        for v in vs:
            print(f"[t={v.t}] {v.invariant} ({', '.join(v.agents)}): {v.detail}")
    print(f"{args.trace}: событий {len(events)}, нарушений {len(vs)}"
          + ("" if vs else " — инварианты соблюдены"))
    return 1 if vs else 0


if __name__ == "__main__":
    raise SystemExit(main())
