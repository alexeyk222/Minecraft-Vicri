"""Каталог прогонов: поиск трасс .jsonl и файлов results.csv, разбор CSV."""
from __future__ import annotations

import csv
import json
from pathlib import Path

CHUNK = 1 << 20
MAX_ROWS = 20000


def _first_line(path: Path) -> str:
    """Первая содержательная строка; если это не run_start (кошельки открываются до него),
    ищем run_start в первых строках файла."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        first = ""
        for i, line in enumerate(fh):
            if not line.strip():
                continue
            if not first:
                first = line
            rec = try_json(line)
            if rec.get("kind") == "run_start" or i > 200:
                return line if rec.get("kind") == "run_start" else first
    return first


def last_line(path: Path) -> str:
    size = path.stat().st_size
    if size == 0:
        return ""
    with open(path, "rb") as fh:
        fh.seek(max(0, size - 65536))
        tail = fh.read().decode("utf-8", errors="replace")
    lines = [ln for ln in tail.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _count_lines(path: Path) -> int:
    n = 0
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            n += chunk.count(b"\n")
    return n


def try_json(line: str) -> dict:
    try:
        rec = json.loads(line)
        return rec if isinstance(rec, dict) else {}
    except json.JSONDecodeError:
        return {}


class RunStore:
    """Скан каталога прогонов с кэшем по сигнатуре файлов (mtime, размер)."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self._sig = None
        self._data: dict = {}

    def scan(self) -> dict:
        files = sorted(self.root.rglob("*")) if self.root.is_dir() else []
        sig = []
        for p in files:
            try:
                st = p.stat()
                sig.append((str(p.relative_to(self.root)), st.st_mtime_ns, st.st_size))
            except OSError:
                continue
        if sig == self._sig:
            return self._data
        runs = []
        results = []
        for rel, _, size in sig:
            p = self.root / rel
            if rel.endswith(".jsonl"):
                start = try_json(_first_line(p))
                end = try_json(last_line(p))
                runs.append({
                    "id": rel[:-len(".jsonl")],
                    "file": str(p),
                    "scenario": start.get("scenario", "?"),
                    "mechanism": start.get("mechanism", "?"),
                    "seed": start.get("seed"),
                    "t_end": start.get("t_end"),
                    "n_events": _count_lines(p),
                    "n_bytes": size,
                    "metrics": end.get("metrics") if isinstance(end.get("metrics"), dict) else {},
                })
            elif rel == "results.csv" or rel.endswith("/results.csv"):
                rows = _read_csv_rows(p)
                results.append({
                    "id": rel[:-len("results.csv")].rstrip("/") or rel,
                    "file": str(p),
                    "n_rows": len(rows),
                    "grid": (rows[0].get("grid") if rows else "") or "",
                })
        self._sig = sig
        self._data = {"runs_root": str(self.root), "runs": runs, "results": results}
        return self._data

    def resolve_run(self, run_id: str) -> Path:
        if ".." in run_id or run_id.startswith("/"):
            raise ValueError("недопустимый id прогона")
        p = (self.root / f"{run_id}.jsonl")
        if not p.is_file():
            raise FileNotFoundError(f"трасса не найдена: {run_id}")
        return p

    @staticmethod
    def results_data(path: Path) -> dict:
        rows = _read_csv_rows(path)
        cols: list[str] = []
        for r in rows[:1000]:
            for k in r:
                if k not in cols:
                    cols.append(k)
        numeric = []
        for c in cols:
            vals = [r[c] for r in rows if r.get(c, "") != ""]
            if vals and all(_is_num(v) for v in vals):
                numeric.append(c)
        return {"path": str(path), "columns": cols, "numeric_columns": numeric,
                "rows": rows[:MAX_ROWS], "truncated": len(rows) > MAX_ROWS}


def _is_num(v: str) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


def _read_csv_rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))
