"""Сводные опыты ЛР4: трассы «до/после» для панели, сводные таблицы, цена «всех защит».

Здесь же — контроль прозрачности защит на чистом прогоне: все защиты включены, атак нет —
исход равен чистому прогону ЛР2, срабатываний и нарушений нет, залоги возвращены.
"""
import json

from izumrudsk.config import load_scenario
from izumrudsk.experiments import lr4_summary, lr4_traces
from izumrudsk.experiments.runner import run_grid
from izumrudsk.invariants import check as inv_check
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL
from test_adversary_framework import StubPricer  # noqa: F401 — импорт регистрирует заглушку атаки


def _all_defenses() -> dict:
    """Набор «все защиты» — последняя точка сетки lr4_s1 (единый источник с опытами)."""
    grid = json.loads((lr4_summary.BRAIN_DIR / "experiments" / "lr4_s1.json").read_text(encoding="utf-8"))
    return grid["grid"]["defenses"][-1]


def test_all_defenses_clean_run_matches_lr2():
    """Чистый прогон со всеми защитами: ни срабатываний, ни нарушений, исход и учёт
    казны равны чистому прогону ЛР2 (этапные выплаты checkpoints считает той же
    статьёй расходов, f1), залоги возвращены."""
    common = {"invariants": {"check": True}}
    res_none = Simulation(load_scenario(FAIR_SMALL, common), "cnp", 1).run()
    res_all = Simulation(load_scenario(FAIR_SMALL, {**common, "defenses": _all_defenses()}),
                         "cnp", 1).run()
    for m in ("on_time_ratio", "welfare_util", "social_cost", "delivered",
              "treasury_spend", "treasury_payouts"):
        assert res_all.metrics[m] == res_none.metrics[m], m
    rb = res_all.metrics["resilience"]
    assert rb["false_triggers"] == 0 and rb["defense_triggers"] == 0
    assert res_none.metrics["resilience"]["violations_total"] == 0
    assert len(inv_check(res_all.events)) == 0
    last = [e for e in res_all.events if e["kind"] == "snapshot"][-1]
    assert last["wallets"].get("deposits", 0) == 0  # залоги возвращены


def test_runner_pair_traces_separate_files(tmp_path):
    """Парная запись с трассами: атака и двойник пишутся в разные файлы (перемешивание)."""
    grid = {
        "name": "pair_traces",
        "scenario": FAIR_SMALL,
        "mechanisms": ["cnp"],
        "seeds": 1,
        "grid": {},
        "fixed": {"attacks": [{"id": "stub_pricer", "target": "a3", "start": 10, "end": 60,
                               "params": {"price_add": 200}}],
                  "invariants": {"check": True}},
        "baseline_of": {"attacks": []},
        "save_traces": 1,
    }
    run_grid(grid, tmp_path, workers=1)
    atk = tmp_path / "traces" / "base_cnp_s1_attack.jsonl"
    base = tmp_path / "traces" / "base_cnp_s1_baseline.jsonl"
    assert atk.exists() and base.exists()
    atk_text, base_text = atk.read_text(encoding="utf-8"), base.read_text(encoding="utf-8")
    assert '"kind": "attack"' in atk_text.replace(", ", ",\n ") or '"attack"' in atk_text
    assert "stub_pricer" in atk_text and "stub_pricer" not in base_text


def test_lr4_traces_before_after(tmp_path):
    """Трассы «до/после» для панели: до — атака без защит (нарушения есть), после — с защитами."""
    notes = lr4_traces.save_pair("lr4_s4", 1, tmp_path)
    assert len(notes) == 2
    before = tmp_path / "s4_before.jsonl"
    after = tmp_path / "s4_after.jsonl"
    assert before.exists() and after.exists()
    res_before = [json.loads(l) for l in before.read_text(encoding="utf-8").splitlines()]
    res_after = [json.loads(l) for l in after.read_text(encoding="utf-8").splitlines()]
    assert any(e["kind"] == "attack" for e in res_before)
    assert sum(1 for e in res_before if e["kind"] == "defense") == 0
    assert len(inv_check(res_before)) == 8  # пять векторов S4 дают 8 нарушений
    assert sum(1 for e in res_after if e["kind"] == "defense") > 0
    assert len(inv_check(res_after)) == 0


def test_summary_labels_and_cost_table():
    """Маркировка точек сетки и таблица цены защит не теряют имена защит."""
    assert lr4_summary.point_label({}) == "none"
    assert lr4_summary.point_label({"plausibility": True}) == "plausibility"
    assert lr4_summary.point_label({"seals": {"secret": "x"}, "authority": True}) == "authority+seals"
    assert lr4_summary.point_label(_all_defenses()).startswith("все (9)")
    lines: list[str] = []
    lr4_summary.cost_table("lr4_cost", lines, "цена", ["on_time_ratio", "messages_total"])
    text = "\n".join(lines)
    for name in ("authority", "checkpoints", "plausibility", "quorum", "все (9)"):
        assert name in text, name
    assert "own" not in text  # прежняя склейка всех не-пустых точек в «own» устранена
