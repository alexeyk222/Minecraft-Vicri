"""Раннер опытов: сетка параметров × механизмы × сиды, multiprocessing, results.csv (строка на прогон).

Запуск: uv run python -m izumrudsk.experiments.runner --grid experiments/lr2_e1_scale.json
Формат сетки (JSON):
  {"name": ..., "scenario": "scenarios/fair_small.json", "mechanisms": [...], "seeds": 20,
   "grid": {"точечный.ключ": [значения, ...]}, "fixed": {"ключ": значение}, "save_traces": 0}
Парный режим ЛР4: "baseline_of": {переопределения двойника} (обычно {"attacks": []}) — к каждой
задаче добавляется прогон с тем же сидом и этими переопределениями поверх точки сетки; строка
помечается pair=attack|baseline, к строкам атак добавляются damage_* — ущерб относительно двойника.
"""
from __future__ import annotations

import argparse
import csv
import itertools
import json
import multiprocessing as mp
import os
import time
from pathlib import Path

from ..agents.bidding import load_env
from ..config import BRAIN_DIR, load_scenario
from ..llm.decide import reset_default_client
from ..sim import Simulation
from ..trace import write_jsonl


def load_grid(path) -> dict:
    p = Path(path)
    if not p.is_absolute() and not p.exists():
        p = BRAIN_DIR / p
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def expand(grid: dict, seeds_override: int | None = None, mechanisms_override: list[str] | None = None) -> list[dict]:
    """Список задач: по одной на (точка сетки, механизм, сид); с baseline_of — по паре на прогон.

    trace_point: сохранять трассы только в этой точке сетки (по одной на механизм — для панели).
    """
    axes = list(grid.get("grid", {}).items())
    keys = [k for k, _ in axes]
    seeds = seeds_override or int(grid.get("seeds", 20))
    seed_list = list(range(1, seeds + 1))
    mechanisms = mechanisms_override or grid["mechanisms"]
    save = int(grid.get("save_traces", 0))
    trace_point = grid.get("trace_point") or None
    baseline = grid.get("baseline_of")  # переопределения «чистого» двойника (обычно {"attacks": []})
    tasks = []
    for values in itertools.product(*[v for _, v in axes]) if axes else [()]:
        point = dict(zip(keys, values))
        at_base = trace_point is None or all(point.get(k) == v for k, v in trace_point.items())
        base_over = {**grid.get("fixed", {}), **point}
        variants = [("attack", base_over)]
        if baseline:
            variants.append(("baseline", {**base_over, **baseline}))
        for mech in mechanisms:
            for seed in seed_list:
                for pair, overrides in variants:
                    task = {
                        "index": len(tasks),
                        "grid": grid.get("name", "grid"),
                        "scenario": grid["scenario"],
                        "mechanism": mech,
                        "seed": seed,
                        "point": point,
                        "overrides": overrides,
                        "save_trace": seed <= save and at_base,
                    }
                    if baseline:
                        task["pair"] = pair
                    tasks.append(task)
    return tasks


def run_task(task: dict) -> dict:
    load_env()  # brain/.env — до сборки стратегий (настройки LLM)
    reset_default_client()  # новый бюджет LLM на каждый прогон (воркер переживает несколько задач)
    t0 = time.perf_counter()
    sc = load_scenario(task["scenario"], task["overrides"])
    trace_path = None
    if task["save_trace"] and task.get("trace_dir"):
        tag = "_".join(f"{k.split('.')[-1]}={json.dumps(v)}" for k, v in task["point"].items()) or "base"
        tag = tag.replace("/", "-").replace(" ", "")
        # в парном режиме атака и двойник пишут в разные файлы — иначе порядок перезаписи недетерминирован
        pair = f"_{task['pair']}" if task.get("pair") else ""
        trace_path = Path(task["trace_dir"]) / f"{tag}_{task['mechanism']}_s{task['seed']}{pair}.jsonl"
    res = Simulation(sc, task["mechanism"], task["seed"]).run()
    if trace_path:
        write_jsonl(res.events, trace_path)
    row = {"grid": task["grid"], "mechanism": task["mechanism"], "seed": task["seed"], "axes": "|".join(task["point"])}
    if task.get("pair"):
        row["pair"] = task["pair"]
    for k, v in task["point"].items():
        row[k] = json.dumps(v) if isinstance(v, (list, dict)) or v is None else v
    row.update(res.metrics)
    row["wall_s"] = round(time.perf_counter() - t0, 3)
    return row


def write_csv(rows: list[dict], path: Path) -> None:
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, restval="")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def add_damage_columns(rows: list[dict]) -> None:
    """Парный режим baseline_of: к строкам атак добавить ущерб относительно двойника без атаки.

    damage_welfare_honest / damage_treasury — потерянные изумруды честных артелей и казны
    (двойник минус атака); damage_welfare_util и damage_on_time_ratio — для сводных таблиц.
    """
    baselines = {(r["mechanism"], r["seed"], r["axes"]): r for r in rows if r.get("pair") == "baseline"}

    def diff(key: str, section: str | None = None) -> float | None:
        """Двойник минус атака; section — имя блока (resilience) или None для метрики верхнего уровня."""
        va = (r.get(section) or {}).get(key) if section else r.get(key)
        vb = (b.get(section) or {}).get(key) if section else b.get(key)
        return None if va is None or vb is None else round(vb - va, 4)

    for r in rows:
        if r.get("pair") != "attack":
            continue
        b = baselines.get((r["mechanism"], r["seed"], r["axes"]))
        if b is None:
            continue
        r["damage_welfare_honest"] = diff("welfare_honest", "resilience")
        r["damage_treasury"] = diff("treasury_final", "resilience")
        r["damage_welfare_util"] = diff("welfare_util")
        r["damage_on_time_ratio"] = diff("on_time_ratio")


def run_grid(grid: dict, out_dir: Path, workers: int | None = None, seeds: int | None = None,
             mechanisms: list[str] | None = None) -> list[dict]:
    tasks = expand(grid, seeds, mechanisms)
    out_dir.mkdir(parents=True, exist_ok=True)
    if any(t["save_trace"] for t in tasks):
        (out_dir / "traces").mkdir(exist_ok=True)
        for t in tasks:
            t["trace_dir"] = str(out_dir / "traces")
    workers = workers or os.cpu_count() or 1
    if workers <= 1:
        rows = [run_task(t) for t in tasks]
    else:
        with mp.Pool(workers) as pool:
            rows = list(pool.imap(run_task, tasks, chunksize=1))
    if grid.get("baseline_of"):
        add_damage_columns(rows)
    write_csv(rows, out_dir / "results.csv")
    with open(out_dir / "grid.json", "w", encoding="utf-8") as fh:
        json.dump(grid, fh, ensure_ascii=False, indent=1)
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Серия опытов по сетке")
    ap.add_argument("--grid", required=True)
    ap.add_argument("--out", default=None, help="каталог результатов (по умолчанию experiments/out/<name>)")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--seeds", type=int, default=None, help="переопределить число сидов")
    ap.add_argument("--mechanisms", default=None, help="через запятую")
    args = ap.parse_args(argv)
    grid = load_grid(args.grid)
    out = Path(args.out) if args.out else BRAIN_DIR / "experiments" / "out" / grid.get("name", "grid")
    mechs = args.mechanisms.split(",") if args.mechanisms else None
    t0 = time.perf_counter()
    rows = run_grid(grid, out, args.workers, args.seeds, mechs)
    print(f"{len(rows)} прогонов за {time.perf_counter() - t0:.1f} с → {out / 'results.csv'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
