"""Запуск панели: uv run python -m izumrudsk.dashboard --port 8765 --runs experiments/out"""
from __future__ import annotations

import argparse

from .server import serve


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Веб-панель анализа прогонов Изумрудска")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--runs", default="experiments/out",
                    help="каталог с трассами .jsonl и results.csv")
    args = ap.parse_args(argv)
    serve(args.host, args.port, args.runs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
