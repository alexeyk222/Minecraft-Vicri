"""Тесты HTTP-клиента админки mob-talk (stage/admin_client.py) на имитаторе сервера (http.server в потоке)."""
from __future__ import annotations

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from izumrudsk.stage.admin_client import AdminClient, AdminError


class FakeMobTalk:
    """Имитатор админки mob-talk: /api/login и /api/server/command; принятые команды запоминает."""

    def __init__(self, password: str = "пароль-пароль"):
        self.password = password
        self.commands: list[str] = []
        self.logins = 0
        self.command_attempts = 0
        self.seen: list[dict] = []  # заголовки каждого запроса
        self.fail_5xx = 0       # столько следующих команд ответить 500
        self.expire_next = False  # следующая команда при валидной сессии → 401
        self.tokens: set[str] = set()
        self.server = None
        self.thread = None

    def start(self) -> str:
        emu = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # тишина в выводе тестов
                pass

            def _reply(self, status: int, body: dict, cookie: str | None = None):
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                if cookie:
                    self.send_header("Set-Cookie", cookie)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                emu.seen.append({k: self.headers.get(k) for k in ("X-MobTalk", "Cookie", "Content-Type")})
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.headers.get("X-MobTalk") != "1":
                    return self._reply(403, {"error": "csrf", "message": "нет заголовка X-MobTalk"})
                if self.path == "/api/login":
                    emu.logins += 1
                    if body.get("password") != emu.password:
                        return self._reply(401, {"error": "unauthorized", "message": "Неверный пароль"})
                    token = f"tok{emu.logins}"
                    emu.tokens.add(token)
                    return self._reply(200, {"user": "admin", "level": "ADMIN"},
                                       f"mt_session={token}; Path=/; HttpOnly; SameSite=Strict")
                if self.path == "/api/server/command":
                    emu.command_attempts += 1
                    cookie = (self.headers.get("Cookie") or "").split("=")
                    if len(cookie) < 2 or cookie[1] not in emu.tokens:
                        return self._reply(401, {"error": "unauthorized", "message": "Нужно войти."})
                    if emu.expire_next:  # сессию отозвали между запросами
                        emu.expire_next = False
                        emu.tokens.discard(cookie[1])
                        return self._reply(401, {"error": "unauthorized", "message": "Сессия истекла"})
                    if emu.fail_5xx > 0:
                        emu.fail_5xx -= 1
                        return self._reply(500, {"error": "internal", "message": "упс"})
                    emu.commands.append(str(body.get("command")))
                    return self._reply(200, {"ok": True, "result": 1, "output": ["say"]})
                return self._reply(404, {"error": "not_found", "message": "?"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def emu():
    fake = FakeMobTalk()
    base = fake.start()
    yield fake, base
    fake.stop()


def _client(base, **kw) -> AdminClient:
    kw.setdefault("sleep", lambda s: None)  # паузы не ждём по-настоящему
    kw.setdefault("clock", lambda: 0.0)  # часы стоят: каждый запрос, кроме первого, ждёт слот
    password = kw.pop("password", "пароль-пароль")
    return AdminClient(base, password, **kw)


def test_login_sends_header_and_gets_session(emu):
    fake, base = _c = emu
    client = _client(base)
    answer = client.login()
    assert answer["user"] == "admin"
    assert client.session and client.session.startswith("tok")
    headers = fake.seen[-1]
    assert headers["X-MobTalk"] == "1"
    assert headers["Content-Type"] == "application/json"


def test_wrong_password_is_fatal(emu):
    _, base = emu
    client = _client(base, password="не-то")
    with pytest.raises(AdminError) as e:
        client.login()
    assert e.value.status == 401


def test_command_carries_cookie_and_strips_slash(emu):
    fake, base = emu
    client = _client(base)
    client.login()
    answer = client.command("/say привет")
    assert answer == {"ok": True, "result": 1, "output": ["say"]}
    assert fake.commands[-1] == "say привет"
    assert f"mt_session={client.session}" in fake.seen[-1]["Cookie"]
    assert fake.seen[-1]["X-MobTalk"] == "1"


def test_auto_login_before_first_command(emu):
    fake, base = emu
    client = _client(base)  # без явного login()
    client.command("say раз")
    assert fake.logins >= 1
    assert fake.commands[-1] == "say раз"


def test_retries_on_5xx_then_succeeds(emu):
    fake, base = emu
    fake.fail_5xx = 2
    attempts0, logins0 = fake.command_attempts, fake.logins
    pauses: list[float] = []
    client = _client(base, rate=50.0, retries=3, backoff=0.1, sleep=pauses.append)
    answer = client.command("say после-сбоя")
    assert answer["ok"] is True
    assert fake.command_attempts - attempts0 == 3  # две неудачи и одна удача
    assert fake.logins == logins0 + 1  # auto-login перед первой командой
    # часы стоят: пауза троттлинга растёт со слотами, между ними — паузы отката 0.1 → 0.2
    assert pauses == [0.02, 0.1, 0.04, 0.2, 0.06]
    assert fake.commands[-1] == "say после-сбоя"


def test_gives_up_after_retries(emu):
    fake, base = emu
    fake.fail_5xx = 10
    client = _client(base, retries=2, backoff=0.0)
    with pytest.raises(AdminError) as e:
        client.command("say никогда")
    assert e.value.status == 500
    fake.fail_5xx = 0


def test_relogin_when_session_expired(emu):
    fake, base = emu
    client = _client(base)
    client.login()
    logins0 = fake.logins
    fake.expire_next = True
    answer = client.command("say после-перелогина")
    assert answer["ok"] is True
    assert fake.logins == logins0 + 1  # перелогинился и повторил команду
    assert fake.commands[-1] == "say после-перелогина"


def test_rate_limit_pauses_between_requests(emu):
    _, base = emu
    pauses: list[float] = []
    client = _client(base, rate=50.0, sleep=pauses.append)
    client.login()
    for i in range(5):
        client.command(f"say {i}")
    # часы стоят: первый запрос без паузы, дальше слоты 1/rate = 0.02, 0.04, …
    assert pauses == [round(0.02 * k, 10) for k in range(1, 6)]


def test_dry_run_prints_without_network(emu):
    fake, base = emu
    out = io.StringIO()
    client = AdminClient(base, "пароль-пароль", dry_run=True, sink=out)
    before = fake.command_attempts
    client.login()
    answer = client.command("summon villager")
    assert answer["dry_run"] is True
    assert fake.command_attempts == before  # ни одного запроса
    lines = out.getvalue().splitlines()
    assert lines == ["login (dry-run)", "summon villager"]


def test_dry_run_needs_no_password(monkeypatch):
    monkeypatch.delenv("IZUM_MC_PASSWORD", raising=False)
    client = AdminClient(dry_run=True)  # без пароля dry-run допустим
    assert client.command("say x")["dry_run"] is True


def test_password_required_without_dry_run(monkeypatch):
    monkeypatch.delenv("IZUM_MC_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="IZUM_MC_PASSWORD"):
        AdminClient()


def test_url_and_password_from_env(monkeypatch):
    monkeypatch.setenv("IZUM_MC_URL", "http://mc.example:8787")
    monkeypatch.setenv("IZUM_MC_PASSWORD", "секрет")
    client = AdminClient()
    assert client.url == "http://mc.example:8787"
    assert client.password == "секрет"


def test_empty_and_too_long_commands_rejected():
    client = AdminClient(dry_run=True)
    with pytest.raises(ValueError):
        client.command("   ")
    with pytest.raises(ValueError, match="длиннее"):
        client.command("say " + "о" * 1000)
