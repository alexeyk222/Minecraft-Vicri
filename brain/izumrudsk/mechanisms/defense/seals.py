"""Печати грамот и сообщений: HMAC-SHA256 по каноническому JSON.

Только стандартная библиотека (hmac, hashlib, json), без импорта симулятора и реестра.
Сценарий S4 (поддельная печать) проверяется через `forge` — печать без секрета.
"""
from __future__ import annotations

import hashlib
import hmac
import json

SEAL_FIELD = "seal"


def canonical(doc: dict) -> bytes:
    """Канонический вид документа: без поля печати, ключи отсортированы (включая вложенные), без пробелов."""
    payload = {k: v for k, v in doc.items() if k != SEAL_FIELD}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class Sealer:
    """Писарь с секретом: ставит печать и проверяет её сравнением за постоянное время."""

    def __init__(self, secret: bytes):
        if not isinstance(secret, (bytes, bytearray)) or not secret:
            raise ValueError("секрет — непустые байты")
        self._key = bytes(secret)

    def seal(self, doc: dict) -> str:
        """Печать HMAC-SHA256 канонического документа без поля seal (hex-строка)."""
        return hmac.new(self._key, canonical(doc), hashlib.sha256).hexdigest()

    def verify(self, doc: dict, seal: str) -> bool:
        """Проверка печати; поле seal в самом документе игнорируется (не участвует в канонизации)."""
        if not isinstance(seal, str):
            return False
        try:
            return hmac.compare_digest(self.seal(doc), seal)
        except TypeError:  # не-ASCII строка вместо печати
            return False


def forge(doc: dict) -> str:
    """Поддельная печать без секрета — для сценариев атак; verify её не принимает."""
    return hashlib.sha256(canonical(doc)).hexdigest()
