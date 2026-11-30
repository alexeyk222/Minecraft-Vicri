"""T1b: llm_share, risk-режим E5, метрики (overpay по выплатам, разложение прибыли), trace_point, графики."""
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from izumrudsk.config import load_scenario
from izumrudsk.experiments.plots import mean_ci, paired_t, read_rows, summarize
from izumrudsk.experiments.runner import expand
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL

DISABLE_LLM = {"IZUM_LLM_MODEL": ""}  # пустая модель — LLM выключен, ставки по правилам


def _sim_llm_disabled(monkeypatch):
    from izumrudsk.llm.decide import reset_default_client

    monkeypatch.setenv("IZUM_LLM_MODEL", "")
    reset_default_client()


def test_llm_share_assignment(monkeypatch):
    """0/0.25/0.5 доли от 12 артелей = 0/3/6 LLM-артелей; выбор детерминирован по сиду."""
    _sim_llm_disabled(monkeypatch)
    for share, expect in ((0, 0), (0.25, 3), (0.5, 6)):
        sc = load_scenario("scenarios/fair_scale.json", {"generator.n": 12, "strategies.llm_share": share})
        sim = Simulation(sc, "cnp", 1)
        n_llm = sum(1 for a in sim.artels if a.strategy.name == "llm")
        assert n_llm == expect, f"llm_share={share}: {n_llm} != {expect}"
    sc = load_scenario("scenarios/fair_scale.json", {"generator.n": 12, "strategies.llm_share": 0.5})
    sel1 = [a.id for a in Simulation(sc, "cnp", 1).artels if a.strategy.name == "llm"]
    sel2 = [a.id for a in Simulation(sc, "cnp", 1).artels if a.strategy.name == "llm"]
    assert sel1 == sel2  # один сид — один набор LLM-артелей (воспроизводимость)


def test_llm_share_run_falls_back_without_network(monkeypatch):
    """Прогон с LLM-артелями без сети: ставки truthful, метрики profit_llm и llm-счётчики на месте."""
    _sim_llm_disabled(monkeypatch)
    sc = load_scenario(FAIR_SMALL, {"strategies.llm_share": 0.5, "days": 1})
    res = Simulation(sc, "vickrey", 3).run()
    m = res.metrics
    assert m["profit_llm"] is not None and m["llm_calls"] > 0
    assert m["llm_fallback_share"] == 1.0  # всё ушло в fallback
    assert m["llm_tokens_per_order"] >= 0
    llm_calls = [e for e in res.events if e["kind"] == "llm_call"]
    assert all(e["outcome"] == "fallback" and e["check"] == "disabled" for e in llm_calls)


def test_focus_risk_mode(monkeypatch):
    _sim_llm_disabled(monkeypatch)
    over = {"strategies.focus_artel": "a1", "strategies.focus_k": "risk"}
    sim = Simulation(load_scenario(FAIR_SMALL, over), "vickrey", 3)
    assert sim.artels[0].strategy.name == "risk_aware"
    assert sim.artels[1].strategy.name == "truthful"
    m = sim.run().metrics
    assert m["focus_profit"] is not None


def test_metrics_overpay_and_split(monkeypatch):
    """overpay — по выплатам; разложение сходится с прибылью артелей; удержанное неустоек ≥ 0."""
    sc = load_scenario(FAIR_SMALL, {"orders.lambda": 0.5})
    m = Simulation(sc, "random", 3).run().metrics  # random: много неустоек
    assert m["overpay_ratio"] == pytest.approx(m["treasury_payouts"] / m["social_cost"]) if m["social_cost"] else True
    assert m["treasury_payouts"] >= 0
    assert m["treasury_kept"] >= 0
    assert m["treasury_spend"] == pytest.approx(m["treasury_payouts"] - m["split_forfeit"])
    identity = (m["split_income"] - m["split_raw"] - m["split_wage"] - m["split_haul"] - m["split_forfeit"])
    assert m["welfare_util"] == pytest.approx(identity)
    assert m["split_penalty_undelivered"] >= 0


def test_runner_trace_point_only_base():
    grid = {"name": "g", "scenario": "s", "mechanisms": ["cnp"], "seeds": 2,
            "grid": {"bus.p_loss": [0, 0.2]}, "save_traces": 1, "trace_point": {"bus.p_loss": 0}}
    tasks = expand(grid)
    assert [t["save_trace"] for t in tasks] == [True, False, False, False]  # трасса только в базовой точке
    grid_wo = {k: v for k, v in grid.items() if k != "trace_point"}
    assert [t["save_trace"] for t in expand(grid_wo)] == [True, False, True, False]  # без trace_point — все точки


def test_mean_ci_known():
    m, h = mean_ci([1.0] * 20)
    assert m == 1.0 and h == 0.0
    m, h = mean_ci(list(range(1, 21)))  # n=20, t19=2.093, sd выборочная ≈ 5.916
    assert m == 10.5
    assert h == pytest.approx(2.093 * 5.9161 / 20 ** 0.5, rel=1e-3)


def test_paired_t_known():
    a = [10, 12, 11, 13, 12, 11, 12, 13, 12, 11]
    b = [x + 2 for x in a]  # b больше ровно на 2 везде
    r = paired_t(a, b)
    assert r["mean_diff"] == -2 and r["significant"] is True and r["t"] < 0
    same = paired_t(a, list(a))
    assert same["t"] == 0 and same["significant"] is False


def test_summarize_groups_and_orders():
    rows = [
        {"mechanism": "cnp", "axes": "generator.load", "generator.load": "0.9", "seed": 1, "on_time_ratio": "0.5"},
        {"mechanism": "cnp", "axes": "generator.load", "generator.load": "0.9", "seed": 2, "on_time_ratio": "0.7"},
        {"mechanism": "board", "axes": "generator.load", "generator.load": "0.5", "seed": 1, "on_time_ratio": "0.1"},
    ]
    data = summarize(rows, "generator.load", "on_time_ratio")
    assert list(data) == ["board", "cnp"]
    assert data["cnp"][0][1] == pytest.approx(0.6)


def test_plot_png_cyrillic(tmp_path):
    """Кириллица рисуется: нет предупреждений о недостающих глифах, PNG создан."""
    pytest.importorskip("matplotlib")
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from izumrudsk.experiments.plots import plot

    rows = [{"mechanism": "cnp", "axes": "", "seed": 1, "on_time_ratio": "0.6", "welfare_util": "12"},
            {"mechanism": "cnp", "axes": "", "seed": 2, "on_time_ratio": "0.8", "welfare_util": "18"},
            {"mechanism": "board", "axes": "", "seed": 1, "on_time_ratio": "0.3", "welfare_util": "4"}]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        paths = plot(rows, None, ["on_time_ratio", "welfare_util"], tmp_path, prefix="проба_")
        for p in paths:
            fig = plt.figure()
            fig.text(0.5, 0.5, "Доля заказов в срок, изумрудов — проверка ЁёЖж")
            fig.savefig(tmp_path / "text_check.png", dpi=150)
            plt.close(fig)
    glyphs = [w for w in caught if "missing from font" in str(w.message) or "Glyph" in str(w.message)]
    assert not glyphs, [str(w.message) for w in glyphs]
    assert all(p.exists() and p.stat().st_size > 5000 for p in paths)
    assert paths[0].name == "проба_on_time_ratio.png"


def test_read_rows_and_csv_roundtrip(tmp_path):
    f = tmp_path / "r.csv"
    f.write_text("mechanism,seed,axes,m\ncnp,1,,0.5\n", encoding="utf-8")
    assert read_rows(f)[0]["m"] == "0.5"
