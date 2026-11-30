"""Детерминизм: один сид — побайтно одна трасса."""
import pytest

from izumrudsk.config import load_scenario
from izumrudsk.sim import Simulation
from izumrudsk.trace import read_jsonl

from _common import FAIR_SMALL, MECHANISMS


@pytest.mark.parametrize("mechanism", MECHANISMS)
def test_same_seed_same_trace(mechanism, tmp_path):
    sc = load_scenario(FAIR_SMALL, {"bus.p_loss": 0.1})
    p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    Simulation(sc, mechanism, 7, p1).run()
    Simulation(load_scenario(FAIR_SMALL, {"bus.p_loss": 0.1}), mechanism, 7, p2).run()
    b1, b2 = p1.read_bytes(), p2.read_bytes()
    assert len(b1) > 1000
    assert b1 == b2
    assert read_jsonl(p1)[-1]["kind"] == "run_end"


def test_other_seed_other_trace():
    sc = load_scenario(FAIR_SMALL)
    a = Simulation(sc, "cnp", 1).run()
    b = Simulation(sc, "cnp", 2).run()
    assert a.events != b.events


def test_order_stream_independent_of_mechanism():
    sc = load_scenario(FAIR_SMALL)
    streams = []
    for m in MECHANISMS:
        ev = Simulation(sc, m, 3).run().events
        streams.append([(e["order"], e["created"]) for e in ev if e["kind"] == "order_published"])
    assert all(s == streams[0] for s in streams)
