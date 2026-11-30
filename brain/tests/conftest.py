"""Общие помощники тестов."""
import pytest

from izumrudsk.config import load_scenario
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL, MECHANISMS


@pytest.fixture(scope="session")
def fair_runs():
    """Один прогон каждого механизма на fair_small, сид 1 (переиспользуется тестами)."""
    sc = load_scenario(FAIR_SMALL)
    return {m: Simulation(sc, m, 1).run() for m in MECHANISMS}
