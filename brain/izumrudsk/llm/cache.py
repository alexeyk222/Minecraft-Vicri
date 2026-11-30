"""Кэш ответов LLM в SQLite: повторный прогон не ходит в сеть."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any


def cache_key(model: str, messages: list[dict], schema: dict | None, seed: int | None) -> str:
    """sha256 от канонического JSON (модель, сообщения, схема, сид)."""
    blob = json.dumps([model, messages, schema, seed], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class LLMCache:
    """Хранит только успешные (прошедшие схему) ответы и их токены."""

    def __init__(self, path: str | Path = ":memory:"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS llm_cache ("
            "key TEXT PRIMARY KEY, model TEXT, response TEXT NOT NULL, "
            "tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0)"
        )
        self._db.commit()

    def get(self, key: str) -> dict[str, Any] | None:
        row = self._db.execute(
            "SELECT response, tokens_in, tokens_out FROM llm_cache WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        return {"data": json.loads(row[0]), "tokens_in": row[1], "tokens_out": row[2]}

    def put(self, key: str, model: str, data: Any, tokens_in: int = 0, tokens_out: int = 0) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO llm_cache (key, model, response, tokens_in, tokens_out) VALUES (?, ?, ?, ?, ?)",
            (key, model, json.dumps(data, ensure_ascii=False, sort_keys=True), int(tokens_in), int(tokens_out)),
        )
        self._db.commit()

    def __len__(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0]

    def close(self) -> None:
        self._db.close()
