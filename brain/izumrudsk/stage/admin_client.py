"""HTTP-клиент админки mob-talk (этап A): POST /api/login, затем POST /api/server/command.

Точный контракт мода: вход по паролю, сессия в cookie mt_session; все POST несут заголовок X-MobTalk: 1;
тело команды {"command": "..."} (ведущий «/» допустим), ответ {"ok": bool, "result": int, "output": [...]}.
Только стандартная библиотека. Пароль и адрес — из переменных окружения, в git секретов нет.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request

COOKIE = "mt_session"
PORT_DEFAULT = 8787
MAX_LEN = 1000  # админка отклоняет команды длиннее 1000 символов
_RE_COOKIE = re.compile(rf"{COOKIE}=([^;\s]+)")


class AdminError(RuntimeError):
    """Ошибка стороны сервера: статус, код ошибки и сообщение админки."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"HTTP {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


class AdminClient:
    """login() один раз, command() — много. Повтор при 5xx и истёкшей сессии,
    ограничение частоты (не чаще rate команд в секунду), dry-run — только печать."""

    def __init__(self, url: str | None = None, password: str | None = None, *,
                 dry_run: bool = False, rate: float = 20.0, timeout: float = 10.0,
                 retries: int = 3, backoff: float = 0.5, sleep=time.sleep,
                 clock=time.monotonic, sink=None):
        self.url = (url or os.environ.get("IZUM_MC_URL") or f"http://127.0.0.1:{PORT_DEFAULT}").rstrip("/")
        self.password = password if password is not None else os.environ.get("IZUM_MC_PASSWORD")
        self.dry_run = bool(dry_run)
        self.rate = float(rate)
        self.timeout = float(timeout)
        self.retries = int(retries)
        self.backoff = float(backoff)
        self._sleep = sleep
        self._clock = clock
        self._sink = sink  # куда печатать в dry-run (по умолчанию stdout)
        self._next_slot = 0.0  # время monotonic, раньше которого не отправляем
        self.session: str | None = None
        self.requests = 0  # фактические HTTP-запросы (для тестов и диагностики)
        if not self.dry_run and not self.password:
            raise RuntimeError("пароль админки не задан: заполните переменную IZUM_MC_PASSWORD")

    # --- публичный интерфейс ---

    def login(self) -> dict:
        """Вход по паролю; токен сессии берём из Set-Cookie."""
        if self.dry_run:
            self._print("login (dry-run)")
            return {"dry_run": True}
        self._throttle()
        status, body, headers = self._post("/api/login", {"password": self.password})
        if status != 200:
            raise AdminError(status, str(body.get("error", "?")), str(body.get("message", "вход не удался")))
        token = _extract_cookie(headers)
        if token is None:
            raise AdminError(status, "no_session", "сервер не вернул cookie сессии")
        self.session = token
        return body

    def command(self, text: str) -> dict:
        """Серверная команда (с «/» или без); в dry-run — только печать."""
        text = text.strip()
        if text.startswith("/"):
            text = text[1:]
        if not text:
            raise ValueError("пустая команда")
        if len(text) > MAX_LEN:
            raise ValueError(f"команда длиннее {MAX_LEN} символов ({len(text)})")
        if self.dry_run:
            self._print(text)
            return {"ok": True, "result": 1, "output": [], "dry_run": True}
        if self.session is None:
            self.login()
        return self._command_once(text)

    # --- низкий уровень ---

    def _command_once(self, text: str) -> dict:
        status, body = 0, {}
        for attempt in range(self.retries + 1):
            self._throttle()
            status, body, _ = self._post("/api/server/command", {"command": text})
            if status == 200:
                return body
            if status == 401:  # сессия истекла — один перелогин и повтор
                self.login()
                continue
            if status >= 500 and attempt < self.retries:
                self._sleep(self.backoff * (2 ** attempt))
                continue
            raise AdminError(status, str(body.get("error", "?")), str(body.get("message", "")))
        raise AdminError(status, str(body.get("error", "?")), str(body.get("message", "")))

    def _throttle(self) -> None:
        """Ограничение частоты: слот 1/rate на каждый реальный запрос."""
        now = self._clock()
        wait = self._next_slot - now
        if wait > 0:
            self._sleep(wait)
        self._next_slot = max(self._clock(), self._next_slot) + 1.0 / self.rate

    def _post(self, path: str, payload: dict) -> tuple[int, dict, dict]:
        """POST c JSON-телом; возвращает (статус, разобранное тело, заголовки ответа)."""
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "X-MobTalk": "1"}
        if self.session and path != "/api/login":
            headers["Cookie"] = f"{COOKIE}={self.session}"
        req = urllib.request.Request(self.url + path, data=data, method="POST", headers=headers)
        self.requests += 1
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, _parse_body(r.read()), _headers_map(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, _parse_body(e.read()), _headers_map(e.headers)
        except urllib.error.URLError as e:
            raise AdminError(0, "connection", f"нет связи с {self.url}: {e.reason}") from e

    def _print(self, line: str) -> None:
        print(line, file=self._sink)


def _parse_body(raw: bytes) -> dict:
    try:
        body = json.loads(raw.decode("utf-8") or "{}")
        return body if isinstance(body, dict) else {}
    except json.JSONDecodeError:
        return {}


def _headers_map(h) -> dict:
    """Заголовки как dict, все Set-Cookie через перевод строки (dict() терял бы дубли)."""
    out = dict(h)
    values = h.get_all("Set-Cookie") if hasattr(h, "get_all") else None
    if values:
        out["Set-Cookie"] = "\n".join(values)
    return out


def _extract_cookie(headers: dict) -> str | None:
    for value in headers.get("Set-Cookie", "").splitlines() or [""]:
        m = _RE_COOKIE.search(value)
        if m:
            return m.group(1)
    return None
