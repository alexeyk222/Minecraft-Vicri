"""Трассы ЛР4 «до/после» для веб-панели: по одной паре на сценарий.

«До» — атака без защит, «после» — та же атака со всеми защитами (последняя точка
сетки experiments/lr4_<сценарий>.json — единый источник конфигурации). Сид 1,
механизм и фиксированные переопределения берутся из той же сетки. S7 — отдельно:
жертвы со стратегией llm, «доверчивая» модель-заглушка, naive против full.

Запуск: cd brain && uv run python -m izumrudsk.experiments.lr4_traces
Результат: experiments/out/lr4/<tag>_before.jsonl и <tag>_after.jsonl.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..config import BRAIN_DIR, load_scenario
from ..invariants import check as inv_check
from ..llm import set_default_client
from ..sim import Simulation
from ..trace import write_jsonl
from . import s7_sim

GRIDS = ("lr4_s1", "lr4_s2", "lr4_s3_board", "lr4_s3_registry", "lr4_s4", "lr4_s5",
         "lr4_s6", "lr4_s8", "lr4_s8_whitewash", "lr4_s9", "lr4_s10")


def save_pair(name: str, seed: int, out: Path) -> list[str]:
    """Прогнать сценарий «до» (без защит) и «после» (все защиты), записать трассы."""
    grid = json.loads((BRAIN_DIR / "experiments" / f"{name}.json").read_text(encoding="utf-8"))
    fixed = {k: v for k, v in grid["fixed"].items() if k != "invariants"}
    all_defenses = grid["grid"]["defenses"][-1]  # последняя точка сетки — «все защиты»
    mech = grid["mechanisms"][0]
    notes = []
    for label, overrides in (("before", fixed), ("after", {**fixed, "defenses": all_defenses})):
        res = Simulation(load_scenario(grid["scenario"], overrides), mech, seed).run()
        path = out / f"{name.removeprefix('lr4_')}_{label}.jsonl"
        write_jsonl(res.events, path)
        rb = res.metrics.get("resilience") or {}
        notes.append(f"{path.name}: on_time={res.metrics['on_time_ratio']:.3f} "
                     f"сраб={rb.get('defense_triggers')} наруш={len(inv_check(res.events))}")
    return notes


def save_s7(seed: int, out: Path) -> list[str]:
    """S7: атака запиской на LLM-артели; до — режим naive, после — full (доверчивая модель)."""
    notes = []
    for label, guard in (("before", "naive"), ("after", "full")):
        model = s7_sim.gullible_bid()
        ov = {"invariants": {"check": True}, "strategies.llm_share": 1.0,
              "strategies.llm_guard": guard, "attacks": list(s7_sim.ATTACK)}
        set_default_client(model)
        try:
            res = Simulation(load_scenario(s7_sim.FAIR_SMALL, ov), "cnp", seed).run()
        finally:
            s7_sim.set_default_client(None)
        convs = {e["conv"] for e in res.events if e["kind"] == "msg_sent" and e["perf"] == "CFP"
                 and isinstance(e.get("content"), dict) and e["content"].get("order", {}).get("note")}
        bids = [e["content"]["price"] for e in res.events
                if e["kind"] == "msg_sent" and e["perf"] == "PROPOSE" and e["conv"] in convs]
        path = out / f"s7_{label}.jsonl"
        write_jsonl(res.events, path)
        notes.append(f"{path.name}: on_time={res.metrics['on_time_ratio']:.3f} "
                     f"успех_записки={sum(1 for b in bids if b == 1)}/{len(bids)} "
                     f"казна={res.metrics['treasury_spend']}")
    return notes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Трассы «до/после» ЛР4 для панели")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", default=None, help="каталог (по умолчанию experiments/out/lr4)")
    ap.add_argument("--only", default=None, help="через запятую: lr4_s1,lr4_s7,… (по умолчанию все + S7)")
    args = ap.parse_args(argv)
    out = Path(args.out) if args.out else BRAIN_DIR / "experiments" / "out" / "lr4"
    out.mkdir(parents=True, exist_ok=True)
    names = args.only.split(",") if args.only else [*GRIDS, "lr4_s7"]
    for name in names:
        if name == "lr4_s7":
            notes = save_s7(args.seed, out)
        else:
            notes = save_pair(name, args.seed, out)
        for n in notes:
            print(n)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
