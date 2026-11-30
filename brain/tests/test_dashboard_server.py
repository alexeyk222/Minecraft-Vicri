"""Тесты панели: HTTP API и запуск прогонов (dashboard/server.py) на реальном сервере."""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from _common import FAIR_SMALL

from izumrudsk.config import BRAIN_DIR, load_scenario
from izumrudsk.dashboard.server import make_server
from izumrudsk.sim import Simulation
from izumrudsk.trace import write_jsonl


def _get(base: str, path: str) -> tuple[int, dict | bytes]:
    try:
        with urllib.request.urlopen(base + path, timeout=10) as r:
            body = r.read()
            return r.status, json.loads(body) if r.headers.get("Content-Type", "").startswith("application/json") else body
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body)
        except json.JSONDecodeError:
            return e.code, body


def _post(base: str, path: str, obj: dict) -> tuple[int, dict]:
    req = urllib.request.Request(base + path, data=json.dumps(obj).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    root = tmp_path_factory.mktemp("runs")
    for mech, seed in (("cnp", 1), ("board", 2)):
        sc = load_scenario(FAIR_SMALL)
        res = Simulation(sc, mech, seed).run()
        write_jsonl(res.events, root / f"t_{mech}.jsonl")
    (root / "results.csv").write_text(
        "grid,mechanism,seed,axes,on_time_ratio,messages_total\n"
        "g,cnp,1,,0.6,100\n"
        "g,cnp,2,,0.7,110\n"
        "g,board,1,,0.5,80\n"
        "g,board,2,,0.6,90\n", encoding="utf-8")
    httpd = make_server("127.0.0.1", 0, root, BRAIN_DIR)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base, root
    httpd.shutdown()
    httpd.server_close()


def test_static_index(server):
    base, _ = server
    code, body = _get(base, "/")
    assert code == 200
    assert "Изумрудск".encode() in body
    for name in ("app.js", "charts.js", "style.css"):
        code, _ = _get(base, f"/static/{name}")
        assert code == 200


def test_runs_listing(server):
    base, _ = server
    code, d = _get(base, "/api/runs")
    assert code == 200
    ids = {r["id"] for r in d["runs"]}
    assert "t_cnp" in ids and "t_board" in ids
    run = next(r for r in d["runs"] if r["id"] == "t_cnp")
    assert run["mechanism"] == "cnp" and run["seed"] == 1
    assert run["metrics"]["messages_total"] > 0
    assert any(r["id"].endswith("results.csv") for r in d["results"])


def test_meta(server):
    base, _ = server
    code, m = _get(base, "/api/run/t_cnp/meta")
    assert code == 200
    assert m["mechanism"] == "cnp" and m["scenario"] == "fair_small"
    assert "places" in m and "metrics" in m
    assert m["n_events"] > 0


def test_state(server):
    base, _ = server
    code, st = _get(base, "/api/run/t_cnp/state?t=5")
    assert code == 200
    assert st["t"] == 5
    assert st["artels"] and "orders" in st and "wallets" in st
    code, st2 = _get(base, "/api/run/t_cnp/state?t=999999")
    assert st2["t"] == _get(base, "/api/run/t_cnp/meta")[1]["t_end"]  # ограничение сверху


def test_events_filters(server):
    base, _ = server
    code, d = _get(base, "/api/run/t_cnp/events?kind=msg_sent&limit=5")
    assert code == 200
    assert len(d["events"]) == 5 and d["truncated"] and d["total"] > 5
    assert all(e["kind"] == "msg_sent" for e in d["events"])
    code, d2 = _get(base, "/api/run/t_cnp/events?agent=a1&kind=msg_sent&limit=1000")
    assert d2["total"] > 0
    assert all("a1" in (e["sender"], e["receiver"]) for e in d2["events"])
    code, d3 = _get(base, "/api/run/t_cnp/events?conv=o0001&limit=1000")
    assert d3["total"] > 0
    assert all("o0001" in str(e.get("conv", "")) for e in d3["events"])


def test_series_and_comm(server):
    base, _ = server
    code, s = _get(base, "/api/run/t_cnp/series")
    assert code == 200
    assert "msgs_cum" in s and "treasury" in s and "orders" in s
    code, c = _get(base, "/api/run/t_cnp/comm?from=0&to=100000")
    assert code == 200
    assert c["total"] > 0 and sum(p["n"] for p in c["pairs"]) == c["total"]


def test_results_csv(server):
    base, root = server
    code, d = _get(base, f"/api/results?path={urllib.parse.quote(str(root / 'results.csv'))}")
    assert code == 200
    assert len(d["rows"]) == 4
    assert "on_time_ratio" in d["numeric_columns"]
    code, err = _get(base, "/api/results?path=" + urllib.parse.quote("нет_такого.csv"))
    assert code in (400, 404, 500) and "error" in err


def test_unknown_routes(server):
    base, _ = server
    code, err = _get(base, "/api/run/" + urllib.parse.quote("нет_такого") + "/meta")
    assert code == 404 and "error" in err
    code, err = _get(base, "/api/unknown")
    assert code == 404


def test_launch_run(server):
    base, root = server
    code, job = _post(base, "/api/launch", {
        "scenario": "scenarios/fair_small.json", "mechanism": "board", "seed": 3,
        "overrides": {"days": 1},
    })
    assert code == 200 and job["state"] == "running"
    jid = job["id"]
    deadline = time.time() + 60
    while time.time() < deadline:
        code, st = _get(base, f"/api/launch/{jid}")
        assert code == 200
        if st["state"] != "running":
            break
        time.sleep(0.2)
    assert st["state"] == "done", st
    assert st["run_id"] and st["run_id"].startswith("launched/")
    assert st["metrics"]["orders"] > 0
    # новый прогон виден в списке и открывается
    code, d = _get(base, "/api/runs")
    assert st["run_id"] in {r["id"] for r in d["runs"]}
    code, m = _get(base, f"/api/run/{urllib.parse.quote(st['run_id'])}/meta")
    assert code == 200 and m["mechanism"] == "board"


def test_launch_error_visible(server):
    base, _ = server
    code, job = _post(base, "/api/launch", {"scenario": "scenarios/нет_такого.json", "mechanism": "cnp"})
    assert code in (200, 400, 404, 500)
    if code == 200:  # задание создано и должно завершиться ошибкой
        code, st = _get(base, f"/api/launch/{job['id']}")
        assert st["state"] == "error" and "не найден" in st["error"]


def test_launch_bad_body(server):
    base, _ = server
    req = urllib.request.Request(base + "/api/launch", data=b"{not json",
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    assert code == 400


# ---------- инварианты по трассе, реестры атак/защит, конфиг сценария ----------

def test_invariants_endpoint(server):
    base, _ = server
    code, inv = _get(base, "/api/run/t_cnp/invariants")
    assert code == 200
    assert inv["total"] == 0 and inv["violations"] == []  # чистая трасса ЛР2
    code, err = _get(base, "/api/run/" + urllib.parse.quote("нет_такого") + "/invariants")
    assert code == 404 and "error" in err


def test_conflict_endpoint(server):
    base, _ = server
    code, c = _get(base, "/api/run/t_cnp/conflict")
    assert code == 200
    assert c["reputation"]["mode"] == "off"  # fair_small без конфликта
    assert isinstance(c["ferry"], list) and isinstance(c["grain"], list)


def test_registries_endpoint(server):
    base, _ = server
    code, reg = _get(base, "/api/registries")
    assert code == 200
    assert "s1_liar_bid" in reg["attacks"] and "s5_ring" in reg["attacks"]
    assert {"seals", "authority", "plausibility", "quorum"} <= set(reg["defenses"]) or \
        "seals" in reg["defenses"]
    for s in ("truthful", "markup", "llm"):
        assert s in reg["strategies"]
    assert "cnp" in reg["mechanisms"]


def test_scenario_endpoint(server):
    base, root = server
    code, d = _get(base, "/api/scenario/" + urllib.parse.quote("scenarios/fair_small.json"))
    assert code == 200
    assert d["name"] == "fair_small" and len(d["artels"]) >= 4
    # генераторный сценарий: артели разворачиваются так же, как в симуляторе
    code, d2 = _get(base, "/api/scenario/" + urllib.parse.quote("scenarios/fair_scale.json"))
    assert code == 200 and len(d2["artels"]) >= 4
    code, err = _get(base, "/api/scenario/" + urllib.parse.quote("нет_такого.json"))
    assert code == 404 and "error" in err
