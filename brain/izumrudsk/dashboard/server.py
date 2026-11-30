"""HTTP-сервер панели: статика, JSON API, запуск прогонов отдельными процессами.

Только стандартная библиотека: http.server.ThreadingHTTPServer + json.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from ..config import BRAIN_DIR, load_scenario
from ..adversary import ATTACKS
from ..mechanisms.defense import DEFENSES
from .replay import TraceIndex
from .store import RunStore, last_line, try_json

STATIC_DIR = Path(__file__).resolve().parent / "static"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}
# Реестры ЛР2–ЛР4 для экрана «Запуск» (id атак, имена защит, стратегии ставок, механизмы)
STRATEGIES = ("truthful", "markup", "adaptive", "risk_aware", "llm")


def registries() -> dict:
    return {
        "attacks": sorted(ATTACKS),
        "defenses": sorted(DEFENSES),
        "strategies": list(STRATEGIES),
        "mechanisms": sorted(["central", "cnp", "vickrey", "board", "random", "oracle"]),
    }


class IndexCache:
    """Готовые индексы трасс (LRU): трасса индексируется один раз."""

    def __init__(self, limit: int = 4):
        self.limit = limit
        self._items: dict[str, TraceIndex] = {}
        self._lock = threading.Lock()

    def get(self, path: Path) -> TraceIndex:
        key = str(path)
        with self._lock:
            idx = self._items.get(key)
            if idx is None:
                idx = TraceIndex(path)
                self._items[key] = idx
                while len(self._items) > self.limit:
                    self._items.pop(next(iter(self._items)))
            return idx


class LaunchManager:
    """Прогоны по запросу: `python -m izumrudsk.sim ...` отдельным процессом."""

    def __init__(self, runs_root: Path, brain_dir: Path):
        self.out = Path(runs_root) / "launched"
        self.out.mkdir(parents=True, exist_ok=True)
        self.brain_dir = Path(brain_dir)
        self.jobs: dict[str, dict] = {}
        self._lock = threading.Lock()

    def resolve_scenario(self, name: str) -> Path:
        p = Path(name)
        if not p.is_absolute():
            for base in (self.brain_dir / "scenarios", self.brain_dir):
                cand = base / p
                if cand.is_file():
                    return cand
            raise FileNotFoundError(f"сценарий не найден: {name}")
        if not p.is_file():
            raise FileNotFoundError(f"сценарий не найден: {name}")
        return p

    def start(self, params: dict) -> dict:
        scenario = self.resolve_scenario(str(params.get("scenario", "")))
        mechanism = str(params.get("mechanism", "cnp"))
        seed = int(params.get("seed", 1))
        overrides = params.get("overrides") or {}
        if not isinstance(overrides, dict):
            raise ValueError("overrides должен быть объектом {ключ: значение}")
        tag = f"launch_{time.strftime('%Y%m%d_%H%M%S')}_{mechanism}_s{seed}_{uuid.uuid4().hex[:4]}"
        trace = self.out / f"{tag}.jsonl"
        log = self.out / f"{tag}.log"
        cmd = [sys.executable, "-m", "izumrudsk.sim",
               "--scenario", str(scenario), "--mechanism", mechanism,
               "--seed", str(seed), "--trace", str(trace)]
        for k, v in overrides.items():
            cmd += ["--set", f"{k}={v}" if isinstance(v, str) else f"{k}={json.dumps(v)}"]
        jid = uuid.uuid4().hex[:8]
        with open(log, "w", encoding="utf-8") as fh:
            proc = subprocess.Popen(cmd, cwd=str(self.brain_dir), stdout=fh, stderr=subprocess.STDOUT)
        job = {"id": jid, "state": "running", "params": {
            "scenario": str(scenario), "mechanism": mechanism, "seed": seed, "overrides": overrides,
        }, "proc": proc, "trace": str(trace), "log": str(log),
            "started": time.strftime("%H:%M:%S"), "metrics": None, "run_id": None, "error": None}
        with self._lock:
            self.jobs[jid] = job
        return self.status(jid)

    def status(self, jid: str) -> dict:
        with self._lock:
            job = self.jobs.get(jid)
            if job is None:
                raise KeyError(jid)
            proc = job.get("proc")
            if job["state"] == "running" and proc is not None and proc.poll() is not None:
                self._finalize(job, proc.returncode)  # под замком: двойной вызов исключён
            return self._public(job)

    def _finalize(self, job: dict, rc: int) -> None:
        job["proc"] = None
        trace = Path(job["trace"])
        if rc == 0 and trace.is_file() and trace.stat().st_size > 0:
            job["state"] = "done"
            try:
                run_id = str(trace.relative_to(self.out.parent).with_suffix(""))
            except ValueError:
                run_id = trace.name[:-len(".jsonl")]
            job["run_id"] = run_id
            rec = try_json(last_line(trace))
            job["metrics"] = rec.get("metrics") if isinstance(rec.get("metrics"), dict) else None
        else:
            job["state"] = "error"
            job["error"] = f"код возврата {rc}; {self._log_tail(Path(job['log']))}"

    @staticmethod
    def _log_tail(path: Path, limit: int = 800) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="replace")[-limit:]
        except OSError:
            return ""

    def _public(self, job: dict) -> dict:
        return {k: v for k, v in job.items() if k != "proc"}


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, runs_root: Path, brain_dir: Path):
        self.store = RunStore(Path(runs_root))
        self.indexes = IndexCache()
        self.launches = LaunchManager(Path(runs_root), brain_dir)
        super().__init__(addr, PanelHandler)


class PanelHandler(BaseHTTPRequestHandler):
    server_version = "IzumrudskPanel/1.0"

    def log_message(self, fmt, *args):  # тишина в консоли
        pass

    # ---------- ответы ----------

    def _json(self, obj, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _static(self, name: str) -> None:
        p = (STATIC_DIR / name).resolve()
        if not str(p).startswith(str(STATIC_DIR)) or not p.is_file():
            return self._json({"error": "не найдено"}, 404)
        body = p.read_bytes()
        ctype = CONTENT_TYPES.get(p.suffix, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    # ---------- маршруты ----------

    def do_GET(self):
        try:
            self._route_get()
        except BrokenPipeError:
            pass
        except Exception as exc:  # ошибка не должна ронять поток сервера
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def do_POST(self):
        try:
            self._route_post()
        except BrokenPipeError:
            pass
        except Exception as exc:
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def _route_get(self):
        url = urlsplit(self.path)
        path = unquote(url.path)
        q = parse_qs(url.query)
        srv: DashboardServer = self.server
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path == "/api/runs":
            return self._json(srv.store.scan())
        if path == "/api/scenarios":
            d = srv.launches.brain_dir / "scenarios"
            names = sorted(p.name for p in d.glob("*.json")) if d.is_dir() else []
            return self._json({"scenarios": names})
        if path == "/api/results":
            target = self._resolve_results(q.get("path", [""])[0], srv)
            return self._json(RunStore.results_data(target))
        if path == "/api/registries":
            return self._json(registries())
        if path.startswith("/api/scenario/"):
            # через load_scenario: генераторные сценарии и профили разворачиваются так же,
            # как при запуске симулятора
            try:
                sc = srv.launches.resolve_scenario(path[len("/api/scenario/"):])
                sc = load_scenario(sc)
            except FileNotFoundError as exc:
                return self._json({"error": str(exc)}, 404)
            except Exception as exc:  # битый сценарий не должен ронять сервер
                return self._json({"error": f"{type(exc).__name__}: {exc}"}, 400)
            return self._json({"name": sc.name, "artels": [a.id for a in sc.artels],
                               "days": sc.data.get("days")})
        if path.startswith("/api/run/"):
            rest = path[len("/api/run/"):]
            for suffix, fn in (("meta", self._run_meta), ("state", self._run_state),
                               ("events", self._run_events), ("series", self._run_series),
                               ("comm", self._run_comm), ("invariants", self._run_invariants),
                               ("conflict", self._run_conflict)):
                if rest.endswith("/" + suffix):
                    try:
                        return fn(rest[: -len(suffix) - 1], q)
                    except FileNotFoundError as exc:
                        return self._json({"error": str(exc)}, 404)
        if path.startswith("/api/launch/"):
            jid = path[len("/api/launch/"):]
            try:
                return self._json(srv.launches.status(jid))
            except KeyError:
                return self._json({"error": "задание не найдено"}, 404)
        return self._json({"error": "нет такого маршрута"}, 404)

    def _route_post(self):
        url = urlsplit(self.path)
        path = unquote(url.path)
        srv: DashboardServer = self.server
        if path == "/api/launch":
            length = int(self.headers.get("Content-Length") or 0)
            try:
                params = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            except json.JSONDecodeError:
                return self._json({"error": "тело запроса не JSON"}, 400)
            if not isinstance(params, dict):
                return self._json({"error": "ожидался объект JSON"}, 400)
            return self._json(srv.launches.start(params))
        return self._json({"error": "нет такого маршрута"}, 404)

    @staticmethod
    def _resolve_results(path_str: str, srv: DashboardServer) -> Path:
        if not path_str:
            raise ValueError("нужен параметр path")
        p = Path(path_str)
        if not p.is_absolute():
            for base in (srv.store.root, srv.launches.brain_dir):
                cand = base / p
                if cand.is_file():
                    return cand
            raise FileNotFoundError(f"файл не найден: {path_str}")
        if not p.is_file():
            raise FileNotFoundError(f"файл не найден: {path_str}")
        return p

    # ---------- обработчики API прогона ----------

    def _index(self, run_id: str) -> TraceIndex:
        srv: DashboardServer = self.server
        idx = srv.indexes.get(srv.store.resolve_run(run_id))
        idx.run_id = run_id
        return idx

    def _run_meta(self, run_id: str, q) -> None:
        return self._json(self._index(run_id).meta())

    def _run_state(self, run_id: str, q) -> None:
        t = _qint(q, "t", 0)
        return self._json(self._index(run_id).state_at(t))

    def _run_events(self, run_id: str, q) -> None:
        idx = self._index(run_id)
        return self._json(idx.events_slice(
            t_from=_qint(q, "from", None), t_to=_qint(q, "to", None),
            kinds=(q.get("kind", [None]) or [None])[0],
            agent=(q.get("agent", [None]) or [None])[0],
            conv=(q.get("conv", [None]) or [None])[0],
            order=(q.get("order", [None]) or [None])[0],
            channel=(q.get("channel", [None]) or [None])[0],
            limit=_qint(q, "limit", 500),
        ))

    def _run_series(self, run_id: str, q) -> None:
        return self._json(self._index(run_id).series())

    def _run_comm(self, run_id: str, q) -> None:
        idx = self._index(run_id)
        return self._json(idx.comm_matrix(_qint(q, "from", None), _qint(q, "to", None)))

    def _run_invariants(self, run_id: str, q) -> None:
        return self._json(self._index(run_id).invariants_report())

    def _run_conflict(self, run_id: str, q) -> None:
        return self._json(self._index(run_id).conflict_report())


def _qint(q, name: str, default):
    vals = q.get(name)
    if not vals:
        return default
    try:
        return int(vals[0])
    except ValueError:
        return default


def make_server(host: str, port: int, runs_root, brain_dir: Path = BRAIN_DIR) -> DashboardServer:
    root = Path(runs_root)
    if not root.is_absolute() and not root.exists():
        root = Path(brain_dir) / root
    root.mkdir(parents=True, exist_ok=True)
    return DashboardServer((host, port), root, Path(brain_dir))


def serve(host: str, port: int, runs_root, brain_dir: Path = BRAIN_DIR) -> None:
    httpd = make_server(host, port, runs_root, brain_dir)
    print(f"Панель: http://{host}:{httpd.server_port}/  (прогоны: {httpd.store.root})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
