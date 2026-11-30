"""Трасса JSONL: одна запись на событие {t, kind, ...}."""
from __future__ import annotations

import json
from pathlib import Path


def dumps(rec: dict) -> str:
    """Каноническая сериализация записи (порядок ключей сохраняется)."""
    return json.dumps(rec, ensure_ascii=False, separators=(",", ":"))


class Trace:
    """Пишет события в память и, по желанию, в файл."""

    def __init__(self, path: str | Path | None = None):
        self.events: list[dict] = []
        self._fh = open(path, "w", encoding="utf-8") if path else None

    def emit(self, t: int, kind: str, **fields) -> dict:
        rec = {"t": t, "kind": kind, **fields}
        self.events.append(rec)
        if self._fh:
            self._fh.write(dumps(rec) + "\n")
        return rec

    def text(self) -> str:
        return "".join(dumps(e) + "\n" for e in self.events)

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None


def write_jsonl(events: list[dict], path: str | Path) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        for e in events:
            fh.write(dumps(e) + "\n")


def read_jsonl(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]
