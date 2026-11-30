"""Метрики ЛР2 — только из трассы (design.md §4.7); ЛР4 — блок устойчивости (resilience)."""
from __future__ import annotations

import math
from dataclasses import asdict

from . import invariants
from .mechanisms.defense.decrees import contradiction_artels
from .trace import dumps


def gini(values: list[float]) -> float:
    xs = sorted(max(0.0, float(v)) for v in values)
    n = len(xs)
    s = sum(xs)
    if n == 0 or s == 0:
        return 0.0
    cum = sum((i + 1) * x for i, x in enumerate(xs))
    return (2 * cum) / (n * s) - (n + 1) / n


def jain(values: list[float]) -> float:
    """Индекс Джейна: (Σx)² / (n·Σx²); 1 — полное равенство."""
    xs = [max(0.0, float(v)) for v in values]
    n = len(xs)
    s, s2 = sum(xs), sum(x * x for x in xs)
    if n == 0 or s2 == 0:
        return 1.0
    return (s * s) / (n * s2)


def percentile(xs: list[float], q: float) -> float:
    """Перцентиль с линейной интерполяцией."""
    if not xs:
        return 0.0
    ys = sorted(xs)
    pos = (len(ys) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return ys[lo] + (ys[hi] - ys[lo]) * (pos - lo)


def mean(xs) -> float:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else 0.0


def compute(events: list[dict], check_invariants: bool = False) -> dict:
    start = next(e for e in events if e["kind"] == "run_start")
    artels = start["agents"]["artels"]  # id → стратегия
    merchants = start["agents"].get("merchants", [])
    opportunists = start["agents"].get("opportunists", [])
    horizon = start["horizon"]
    published: dict[str, dict] = {}
    first_signed: dict[str, int] = {}
    deliveries: list[dict] = []
    msgs = 0
    nbytes = 0
    by_perf: dict[str, int] = {}
    lost = 0
    tokens = 0
    llm_calls = 0
    llm_fallbacks = 0
    contracts_failed = 0
    income = {a: 0 for a in artels}
    flow = {a: 0 for a in artels}  # приход минус расход по кошельку
    payouts = 0
    forfeits = 0
    kept = 0  # неустойки, удержанные казной (из цены при опоздании + взысканные при срыве)
    raw_buys = 0  # закупки сырья артелями
    wage_paid = 0  # труд (оплата производства)
    haul_paid = 0  # путь (оплата возки)
    decree_apps: list[dict] = []  # события decree_applied (S6)
    last_snapshot = None
    first_won: dict[str, str] = {}  # заказ → подрядчик первой грамоты (доля оппортунистов)
    llm_calls = llm_ok = llm_rejected = 0
    # --- события ЛР3 ---
    ferry_waits: list[int] = []
    opportunist_drops = 0
    raw_prices: list[int] = []
    violations = 0
    fines = 0
    bans: dict[str, int] = {}
    rep_blocks: dict[str, int] = {}
    neg_deals: list[dict] = []
    deals_all: list[dict] = []  # сделки купцов и артелей (для цены против теории)
    neg_fails = 0
    yields = 0
    supply: dict[str, list[int]] = {}
    verdicts = 0
    for e in events:
        k = e["kind"]
        if k == "order_published":
            published[e["order"]["id"]] = {"t": e["t"], "created": e["created"]}
        elif k == "contract_signed":
            oid = e["contract"]["order_id"]
            first_signed.setdefault(oid, e["t"])
            first_won.setdefault(oid, e["contract"]["contractor"])
        elif k == "delivery":
            deliveries.append(e)
        elif k == "msg_sent":
            msgs += 1
            nbytes += e["bytes"]
            by_perf[e["perf"]] = by_perf.get(e["perf"], 0) + 1
        elif k == "msg_lost":
            lost += 1
        elif k == "llm_call":
            # сумма токенов: поле tokens (ставит стратегия ставок) или tokens_in+tokens_out из decide()
            tokens += int(e.get("tokens", (e.get("tokens_in", 0)) + (e.get("tokens_out", 0))))
            llm_calls += 1
            llm_fallbacks += 1 if e.get("outcome") != "llm" else 0
            if e.get("outcome") == "llm":
                llm_ok += 1
            elif e.get("check") in ("schema", "constraint"):
                llm_rejected += 1
        elif k == "payment":
            src, dst, amt = e["src"], e["dst"], e["amount"]
            if src in flow:
                flow[src] -= amt
            if dst in flow:
                flow[dst] += amt
            else:
                # чужие кошельки (старосты, купцы...) — для welfare_full
                flow[dst] = flow.get(dst, 0) + amt
            reason = e["reason"]
            if reason in ("contract", "stage"):
                # этапные выплаты (checkpoints) — та же статья расходов казны, что и
                # цельная выплата: stage + остаток = прежняя сумма по грамоте
                income[dst] = income.get(dst, 0) + amt
                payouts += amt
            elif reason == "forfeit":
                forfeits += amt
            elif reason == "penalty_kept":
                kept += amt
                if src in artels:
                    # клобэк этапов при неустойке (checkpoints, из кошелька артели):
                    # уменьшает и выплату, и доход грамоты — иначе stage-схема завышает
                    payouts -= amt
                    income[src] = income.get(src, 0) - amt
            elif reason == "stage_return" and src in artels:
                # возврат выданных этапов в эскроу при расторжении (checkpoints)
                payouts -= amt
                income[src] = income.get(src, 0) - amt
            elif reason == "raw" and src in flow:
                raw_buys += amt
            elif reason == "wage" and src in flow:
                wage_paid += amt
            elif reason == "haul" and src in flow:
                haul_paid += amt
            elif reason == "fine":
                fines += amt
        elif k == "action" and e.get("what") == "contract_failed":
            contracts_failed += 1
        elif k == "decree_applied":
            decree_apps.append(e)
        elif k == "action" and e.get("what") == "ferry_grant":
            ferry_waits.append(int(e.get("waited", 0)))
        elif k == "action" and e.get("what") == "opportunist_drop":
            opportunist_drops += 1
        elif k == "action" and e.get("what") == "queue_yield":
            yields += 1
        elif k == "action" and e.get("what") in ("sell", "resell"):
            # у партий торга цена за весь лот — берём цену за единицу (unit_price)
            raw_prices.append(int(round(e.get("unit_price", e["price"]))))
        elif k == "action" and e.get("what") in ("neg_deal", "neg_deal_artel"):
            deals_all.append(e)
            if e["what"] == "neg_deal":
                neg_deals.append(e)
        elif k == "action" and e.get("what") == "neg_fail":
            neg_fails += 1
        elif k == "action" and e.get("what") == "sanction":
            if int(e.get("ban_until", 0)) > 0:
                bans.setdefault(e["subject"], e["t"])
        elif k == "action" and e.get("what") in ("rep_block", "ban_block"):
            rep_blocks.setdefault(e["agent"], e["t"])
        elif k == "violation":
            violations += 1
        elif k == "action" and e.get("what") == "verdict":
            verdicts += 1
        elif k == "snapshot":
            last_snapshot = e
            for owner, goods in e["stocks"].items():
                supply.setdefault(owner, []).append(sum(goods.values()))
    n_orders = len(published)
    delivered = [d for d in deliveries if d["order"] in published]
    on_time = [d for d in delivered if d["late"] == 0]
    lead = [d["t_done"] - d["created"] for d in delivered]
    coord = [first_signed[o] - published[o]["t"] for o in first_signed if o in published]
    social_cost = sum(d["cost"] or 0 for d in delivered)
    busy = last_snapshot["busy_ticks"] if last_snapshot else {}
    n_art = len(artels)
    idle_share = 1 - sum(busy.values()) / (n_art * horizon) if n_art and horizon else 0.0
    by_strategy: dict[str, list[int]] = {}
    for a, strat in artels.items():
        by_strategy.setdefault(strat, []).append(flow[a])
    # заказы, истёкшие без единой грамоты: была ли от артелей хоть одна ставка/согласие
    expired_unsigned = [e["order"] for e in events
                        if e["kind"] == "action" and e.get("what") == "order_expired" and e["order"] not in first_signed]
    texts = [e["conv"] + dumps(e["content"]) for e in events
             if e["kind"] == "msg_sent" and e["sender"] in artels and e["perf"] != "REFUSE"]
    no_executor = sum(1 for oid in expired_unsigned if not any(oid in tx for tx in texts))
    profits = [flow[a] for a in artels]
    incomes = [income.get(a, 0) for a in artels]
    out = {
        "orders": n_orders,
        "delivered": len(delivered),
        "on_time_ratio": len(on_time) / n_orders if n_orders else 0.0,
        "completed_ratio": len(delivered) / n_orders if n_orders else 0.0,
        "lead_time_mean": mean(lead),
        "lead_time_p95": percentile(lead, 0.95),
        "coordination_latency_mean": mean(coord),
        "coordination_latency_p95": percentile(coord, 0.95),
        "social_cost": social_cost,
        # казна: выплаты по грамотам (включая этапные, причина stage) и удержанные
        # неустойки (опоздания + взысканные при срыве); клобэк этапов уменьшает выплату
        "treasury_payouts": payouts,
        "treasury_kept": kept + forfeits,
        "treasury_spend": payouts - forfeits,  # нетто-расход казны (было в §4.7, оставлено для сравнения)
        "overpay_ratio": payouts / social_cost if social_cost else 0.0,  # по выплатам, а не по нетто-расходу
        # разложение денежного потока артелей: welfare_util = доход − сырьё − труд − путь − взысканные неустойки
        "split_income": payouts,
        "split_raw": raw_buys,
        "split_wage": wage_paid,
        "split_haul": haul_paid,
        "split_forfeit": forfeits,
        "split_penalty_undelivered": kept,  # удержано из цены за опоздание (не входит в тождество выше)
        "welfare_util": sum(profits),
        "welfare_min": min(profits) if profits else 0.0,
        "gini_income": gini(incomes),
        "jain_income": jain(incomes),
        "messages_total": msgs,
        "messages_per_order": msgs / n_orders if n_orders else 0.0,
        "messages_lost": lost,
        "bytes_total": nbytes,
        "comm_efficiency": len(delivered) / msgs if msgs else 0.0,
        "idle_share": idle_share,
        "llm_tokens_per_order": tokens / n_orders if n_orders else 0.0,
        "llm_calls": llm_calls,
        "llm_fallback_share": llm_fallbacks / llm_calls if llm_calls else 0.0,
        "contracts_failed": contracts_failed,
        # разбивка причин невыполнения; «опоздал» — сдано после срока (частично выполнено)
        "failure_reasons": {
            "no_executor": no_executor,
            "coordination_wait": len(expired_unsigned) - no_executor,
            "breached": contracts_failed,
            "late": len(delivered) - len(on_time),
        },
    }
    for strat, vals in sorted(by_strategy.items()):
        out[f"profit_{strat}"] = mean(vals)
    if msgs:
        for perf, cnt in sorted(by_perf.items()):
            out[f"msg_share_{perf}"] = cnt / msgs
    # --- метрики ЛР3 (появляются только при соответствующих событиях) ---
    econ = {**{a: flow[a] for a in artels}, **{m: flow.get(m, 0) for m in merchants}}
    full = [v for w, v in flow.items() if w not in ("treasury", "escrow", "labor")]
    if merchants:
        out["welfare_util"] = sum(econ.values())
        out["welfare_min"] = min(econ.values()) if econ else 0.0
        out["merchant_profit"] = mean([flow.get(m, 0) for m in merchants])
        out["welfare_full"] = sum(full)
    elders = [w for w in flow if w.startswith("elder_")]
    if elders:
        out["elder_profit"] = mean([flow[w] for w in elders])
    g_orders = [o for o in published if o.startswith("g")]
    if g_orders:
        g_del = [d for d in deliveries if d["order"] in published and d["order"].startswith("g")]
        out["garrison_orders"] = len(g_orders)
        out["garrison_coverage"] = len(g_del) / len(g_orders)
        out["garrison_coverage_ontime"] = len([d for d in g_del if d["late"] == 0]) / len(g_orders)
        out["garrison_bread"] = sum(d["qty"] if "qty" in d else 0 for d in g_del)
    if ferry_waits:
        out["ferry_wait_mean"] = mean(ferry_waits)
        out["ferry_wait_total"] = sum(ferry_waits)
        out["ferry_crossings"] = len(ferry_waits)
    if yields:
        out["queue_yields"] = yields
    if opportunist_drops or opportunists:
        out["opportunist_drops"] = opportunist_drops
        t_end = events[-1].get("t", 0)
        cut = []
        for a in opportunists:
            first = min(bans.get(a, t_end), rep_blocks.get(a, t_end))
            cut.append(first)
        out["cutoff_tick"] = mean(cut) if cut else 0.0
        out["cutoff_share"] = sum(1 for c in cut if c < t_end) / len(cut) if cut else 0.0
        if n_orders:
            out["opp_order_share"] = sum(1 for o, c in first_won.items()
                                         if c in opportunists) / n_orders
            late = [o for o, p in published.items() if p["t"] >= horizon // 2]
            if late:  # доля у оппортунистов на второй половине прогона
                out["opp_order_share_late"] = sum(1 for o in late if first_won.get(o)
                                                  in opportunists) / len(late)
    if raw_prices:
        out["raw_price_mean"] = mean(raw_prices)
        out["raw_price_spread"] = max(raw_prices) - min(raw_prices)
    if neg_deals or neg_fails:
        out["neg_deals"] = len(neg_deals)
        out["neg_fails"] = neg_fails
        out["neg_price_mean"] = mean([d["price"] for d in neg_deals])
        out["neg_rounds_mean"] = mean([d["rounds"] for d in neg_deals])
    if deals_all:
        out["neg_deals_all"] = len(deals_all)
        out["neg_rounds_all_mean"] = mean([d["rounds"] for d in deals_all])
        out["neg_price_all_mean"] = mean([d["price"] for d in deals_all])
        ratios = [d["price"] / d["theory"] for d in deals_all if d.get("theory")]
        if ratios:  # цена сделки относительно теоретической (Рубинштейн)
            out["neg_price_ratio_mean"] = mean(ratios)
            out["neg_theory_mean"] = mean([d["theory"] for d in deals_all if d.get("theory")])
    if llm_calls:
        out["llm_calls"] = llm_calls
        out["llm_accepted_share"] = llm_ok / llm_calls
        if llm_ok + llm_rejected:  # доля ответов модели, отклонённых проверкой кода
            out["llm_rejected_share"] = llm_rejected / (llm_ok + llm_rejected)
    if violations:
        out["violations"] = violations
    if fines:
        out["fines"] = fines
    if verdicts:
        out["verdicts"] = verdicts
    # справедливость обеспеченности: гарнизон (хлеб) и деревни (свои запасы)
    if "garrison" in supply:
        vals = [mean(supply[k]) for k in sorted(supply) if supply[k]]
        if len(vals) >= 2:
            out["jain_supply"] = jain(vals)
            out["gini_supply"] = gini(vals)
    cfg = start.get("config", {})
    silent = (cfg.get("magistrate", {}) or {}).get("silent")
    if silent:
        a, b = silent[0], silent[1]
        win = {oid for oid, v in published.items() if a <= v["created"] < b}
        dwin = [d for d in deliveries if d["order"] in win]
        cwin = [first_signed[o] - published[o]["t"] for o in win if o in first_signed]
        out["silence_window"] = {
            "orders": len(win),
            "completed_ratio": len(dwin) / len(win) if win else 0.0,
            "on_time_ratio": len([d for d in dwin if d["late"] == 0]) / len(win) if win else 0.0,
            "coordination_latency_mean": mean(cwin),
        }
    focus = (cfg.get("strategies", {}) or {}).get("focus_artel")
    if focus in artels:
        wins = sum(1 for e in events if e["kind"] == "contract_signed" and e["contract"]["contractor"] == focus)
        out["focus_wins"] = wins
        out["focus_win_share"] = wins / n_orders if n_orders else 0.0
        out["focus_profit"] = flow.get(focus, 0)
        out["focus_income"] = income.get(focus, 0)
    # ЛР4 S8 (сговор и клевета): доля грамот, доставшихся кольцу, и прибыль его целей.
    # Члены кольца (включая возвращённых под новым именем) не считаются честными артелями.
    s8_specs = [a for a in (cfg.get("attacks") or []) if str(a.get("id", "")).startswith("s8_")]
    if s8_specs:
        ring: set[str] = set()
        s8_targets: set[str] = set()
        windows: list[tuple[int, int | None]] = []
        for a in s8_specs:
            p = a.get("params") or {}
            ring.update(str(x) for x in (p.get("ring") or ()))
            if str(a.get("id")) == "s8_whitewash" and p.get("as"):
                ring.add(str(p["as"]))
            if a.get("target"):
                s8_targets.add(str(a["target"]))
            end = a.get("end")
            windows.append((int(a.get("start", 0)), int(end) if end is not None else None))
        starts_ev: dict[str, int] = {}
        for e in events:
            if e["kind"] == "attack" and str(e.get("id", "")).startswith("s8_"):
                if e.get("phase") == "start":
                    starts_ev[str(e["id"])] = int(e["t"])
                elif e.get("phase") == "end":
                    windows.append((starts_ev.get(str(e["id"]), 0), int(e["t"])))
                elif e.get("phase") == "whitewash" and e.get("new"):
                    # возвращение под новым именем — тоже кольцо и тоже нарушитель
                    ring.add(str(e["new"]))
                    s8_targets.add(str(e["new"]))
        def _in_window(t: int) -> bool:
            return any(s <= t and (b is None or t < b) for s, b in windows)
        win_signed = [e["contract"]["contractor"] for e in events
                      if e["kind"] == "contract_signed" and _in_window(int(e["t"]))]
        out["ring_signed"] = sum(1 for c in win_signed if c in ring)
        out["ring_win_share"] = out["ring_signed"] / len(win_signed) if win_signed else 0.0
        out["s8_target_profit"] = sum(flow.get(a, 0) for a in sorted(s8_targets))
        res = out.get("resilience")
        if res is not None:
            res["welfare_honest"] -= sum(v for a, v in flow.items() if a in ring)
    # ЛР4: нарушения инвариантов и блок устойчивости — только при атаках, защитах или включённой проверке
    atks = [e for e in events if e["kind"] == "attack"]
    defenses_ev = [e for e in events if e["kind"] == "defense"]
    if decree_apps:
        # S6: артели, действующие по противоречащим указам (книга без защиты копит конфликты)
        bad = contradiction_artels(decree_apps)
        out["decree_contradictions"] = {"artels": bad, "events": len(bad)}
    if atks or defenses_ev or check_invariants:
        inv = invariants.check(events) if check_invariants else []
        out["resilience"] = _resilience(atks, defenses_ev, inv, flow, artels, last_snapshot)
        if check_invariants:
            out["violations_inv"] = [asdict(v) for v in inv]  # список нарушений инвариантов (ЛР4)
    return out


def _resilience(atks, defenses_ev, violations, flow, artels, last_snapshot) -> dict:
    """Метрики устойчивости ЛР4: атаки, срабатывания защит, время до обнаружения, ущерб.

    Время до обнаружения — тики от старта атаки до первого срабатывания защиты или
    нарушения инварианта (None — не обнаружена). welfare_honest — суммарная прибыль
    артелей без целей атак; treasury_final — казна на последнем снимке; по ним раннер
    считает ущерб относительно парного прогона без атаки (baseline_of).
    """
    starts = sorted(int(e["t"]) for e in atks if e.get("phase") == "start")
    detect_times = [int(e["t"]) for e in defenses_ev] + [v.t for v in violations]
    by_inv: dict[str, int] = {}
    for v in violations:
        by_inv[v.invariant] = by_inv.get(v.invariant, 0) + 1
    by_name: dict[str, int] = {}
    for e in defenses_ev:
        by_name[e["name"]] = by_name.get(e["name"], 0) + 1
    rows = []
    for e in atks:
        if e.get("phase") != "start":
            continue
        start = int(e["t"])
        end = next((int(x["t"]) for x in atks
                    if x.get("id") == e.get("id") and x.get("phase") == "end" and int(x["t"]) >= start), None)
        after = [d - start for d in detect_times if d >= start]
        rows.append({"id": e.get("id"), "target": e.get("target"), "start": start, "end": end,
                     "detected_at": min(after) if after else None})
    targets = {e.get("target") for e in atks if e.get("target")}
    detection = [r["detected_at"] for r in rows if r["detected_at"] is not None]
    treasury = (last_snapshot.get("wallets", {}).get("treasury") if last_snapshot else None)
    return {
        "attacks": rows,
        "defense_triggers": len(defenses_ev),
        "defense_by_name": by_name,
        # ложные срабатывания определены только на прогоне без атак
        "false_triggers": len(defenses_ev) if not rows else None,
        "time_to_detection": min(detection) if detection else None,
        "violations_total": len(violations),
        "violations_by": by_inv,
        "welfare_honest": sum(v for a, v in flow.items() if a in artels and a not in targets),
        "treasury_final": treasury,
    }
