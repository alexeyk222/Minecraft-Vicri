"""HTTP-клиент LLM на urllib: провайдеры vertex и openai_compat.

Транспорт, пауза и источник токена внедряются, поэтому тесты идут без сети.
Транспорт: transport(url, headers, body: bytes, timeout) -> (status, body: bytes);
сетевой сбой или таймаут — исключение OSError/TimeoutError.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from .budget import Budget
from .cache import LLMCache, cache_key
from .schema import extract_json, validate

Transport = Callable[[str, dict, bytes, float], tuple[int, bytes]]

PROVIDERS = ("vertex", "openai_compat")
DEFAULT_REGION = "us-central1"
DEFAULT_OPENAI_BASE = "https://openrouter.ai/api/v1"
DEFAULT_GCLOUD = "gcloud auth print-access-token"
TOKEN_TTL = 30 * 60  # секунд


class LLMError(Exception):
    """Ошибка провайдера: kind — вид исхода для трассы."""

    def __init__(self, kind: str, detail: str = "", attempts: int = 0):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail
        self.attempts = attempts


def urllib_transport(url: str, headers: dict, body: bytes, timeout: float) -> tuple[int, bytes]:
    """Настоящий транспорт: POST через urllib. HTTP-ошибки возвращаются статусом."""
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b""
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, TimeoutError):
            raise reason
        raise ConnectionError(str(reason)) from e


class TokenProvider:
    """Bearer-токен для Vertex: IZUM_LLM_TOKEN или вывод команды IZUM_GCLOUD.
    Токен из команды кэшируется на 30 минут."""

    def __init__(
        self,
        env: dict | None = None,
        runner: Callable[[list[str]], str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        ttl: float = TOKEN_TTL,
    ):
        self._env = os.environ if env is None else env
        self._runner = runner or self._run
        self._clock = clock
        self._ttl = ttl
        self._token: str | None = None
        self._at = 0.0

    @staticmethod
    def _run(argv: list[str]) -> str:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=True)
        return res.stdout

    def __call__(self) -> str:
        fixed = self._env.get("IZUM_LLM_TOKEN")
        if fixed:
            return fixed.strip()
        now = self._clock()
        if self._token is None or now - self._at >= self._ttl:
            cmd = self._env.get("IZUM_GCLOUD") or DEFAULT_GCLOUD
            argv = shlex.split(cmd)
            # допускаем путь к бинарю без подкоманды (как в .env.example): дополняем до "auth print-access-token"
            if len(argv) == 1 and os.path.basename(argv[0]).startswith("gcloud"):
                argv += DEFAULT_GCLOUD.split()[1:]
            token = self._runner(argv).strip()
            if not token:
                raise LLMError("auth", "пустой токен")
            self._token, self._at = token, now
        return self._token

    def invalidate(self) -> None:
        self._token = None


@dataclass
class CallResult:
    """Подробный исход вызова; complete() возвращает только data."""

    data: dict | None
    check: str  # ok | budget | auth | http | network | bad_response | invalid_json | schema
    cached: bool = False
    tokens_in: int = 0
    tokens_out: int = 0
    attempts: int = 0
    error: str | None = None
    errors: list[str] = field(default_factory=list)


class LLMClient:
    def __init__(
        self,
        provider: str = "vertex",
        model: str = "",
        *,
        project: str | None = None,
        region: str = DEFAULT_REGION,
        base_url: str = DEFAULT_OPENAI_BASE,
        api_key: str | None = None,
        transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        token_provider: Callable[[], str] | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
        backoff_base: float = 1.0,
        backoff_max: float = 30.0,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
        cache: LLMCache | None = None,
        budget: Budget | None = None,
    ):
        if provider not in PROVIDERS:
            raise ValueError(f"неизвестный провайдер: {provider}")
        if not model:
            raise ValueError("не задана модель (IZUM_LLM_MODEL)")
        if provider == "vertex" and not project:
            raise ValueError("для vertex нужен проект (GOOGLE_CLOUD_PROJECT)")
        self.provider = provider
        self.model = model
        self.project = project
        self.region = region
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.transport = transport or urllib_transport
        self.sleep = sleep
        self.token_provider = token_provider or (TokenProvider() if provider == "vertex" else None)
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.cache = cache
        self.budget = budget if budget is not None else Budget()

    @classmethod
    def from_env(cls, env: dict | None = None, **overrides: Any) -> "LLMClient":
        """Сборка из окружения: IZUM_LLM_PROVIDER, IZUM_LLM_MODEL, GOOGLE_CLOUD_PROJECT,
        GOOGLE_CLOUD_LOCATION, IZUM_LLM_API_KEY, IZUM_LLM_BASE_URL, IZUM_LLM_CACHE,
        IZUM_LLM_MAX_CALLS, IZUM_LLM_MAX_TOKENS, IZUM_LLM_TEMPERATURE."""
        env = os.environ if env is None else env

        def num(name: str, conv: Callable) -> Any:
            v = env.get(name)
            return conv(v) if v not in (None, "") else None

        kw: dict[str, Any] = {
            "provider": env.get("IZUM_LLM_PROVIDER") or "vertex",
            "model": env.get("IZUM_LLM_MODEL") or "",
            "project": env.get("GOOGLE_CLOUD_PROJECT"),
            "region": env.get("GOOGLE_CLOUD_LOCATION") or DEFAULT_REGION,
            "base_url": env.get("IZUM_LLM_BASE_URL") or DEFAULT_OPENAI_BASE,
            "api_key": env.get("IZUM_LLM_API_KEY"),
            "budget": Budget(num("IZUM_LLM_MAX_CALLS", int), num("IZUM_LLM_MAX_TOKENS", int)),
        }
        if (t := num("IZUM_LLM_TEMPERATURE", float)) is not None:
            kw["temperature"] = t
        cache_path = env.get("IZUM_LLM_CACHE", ".cache/llm.sqlite")
        if cache_path:
            kw["cache"] = LLMCache(cache_path)
        if kw["provider"] == "vertex" and "token_provider" not in overrides:
            kw["token_provider"] = TokenProvider(env=env)
        kw.update(overrides)
        return cls(**kw)

    # --- запросы провайдеров ---

    def _vertex_request(self, messages: list[dict], seed: int | None) -> tuple[str, dict, dict]:
        host = "aiplatform.googleapis.com" if self.region == "global" else f"{self.region}-aiplatform.googleapis.com"
        url = (
            f"https://{host}/v1/projects/{self.project}/locations/{self.region}"
            f"/publishers/google/models/{self.model}:generateContent"
        )
        system = [m["content"] for m in messages if m["role"] == "system"]
        contents = [
            {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
            for m in messages
            if m["role"] != "system"
        ]
        gen: dict[str, Any] = {"temperature": self.temperature, "responseMimeType": "application/json"}
        if seed is not None:
            gen["seed"] = seed
        if self.max_output_tokens:
            gen["maxOutputTokens"] = self.max_output_tokens
        body: dict[str, Any] = {"contents": contents, "generationConfig": gen}
        if system:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system)}]}
        headers = {"Content-Type": "application/json; charset=utf-8"}
        return url, headers, body

    def _openai_request(self, messages: list[dict], seed: int | None) -> tuple[str, dict, dict]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
        }
        if seed is not None:
            body["seed"] = seed
        if self.max_output_tokens:
            body["max_tokens"] = self.max_output_tokens
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return f"{self.base_url}/chat/completions", headers, body

    @staticmethod
    def _parse_vertex(resp: dict) -> tuple[str, int, int]:
        usage = resp.get("usageMetadata") or {}
        tin, tout = int(usage.get("promptTokenCount") or 0), int(usage.get("candidatesTokenCount") or 0)
        cands = resp.get("candidates") or []
        if not cands:
            raise LLMError("bad_response", f"нет candidates: {json.dumps(resp.get('promptFeedback'))[:200]}")
        parts = ((cands[0].get("content") or {}).get("parts")) or []
        # части-«размышления» моделей с thinking пропускаем
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        return text, tin, tout

    @staticmethod
    def _parse_openai(resp: dict) -> tuple[str, int, int]:
        usage = resp.get("usage") or {}
        tin, tout = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
        choices = resp.get("choices") or []
        if not choices:
            raise LLMError("bad_response", "нет choices")
        text = (choices[0].get("message") or {}).get("content") or ""
        return text, tin, tout

    # --- основной путь ---

    def _post(self, messages: list[dict], seed: int | None) -> tuple[str, int, int, int]:
        """HTTP с повторами. Возвращает (текст, токены вход, выход, попыток)."""
        if self.provider == "vertex":
            url, headers, body = self._vertex_request(messages, seed)
        else:
            url, headers, body = self._openai_request(messages, seed)
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        state = {"attempts": 0}
        try:
            return self._loop(url, headers, payload, state)
        except LLMError as e:
            e.attempts = state["attempts"]
            raise

    def _loop(self, url: str, headers: dict, payload: bytes, state: dict) -> tuple[str, int, int, int]:
        attempts = 0
        auth_retried = False
        last = ""
        while True:
            attempts += 1
            state["attempts"] = attempts
            h = dict(headers)
            if self.provider == "vertex":
                try:
                    h["Authorization"] = f"Bearer {self.token_provider()}"
                except LLMError:
                    raise
                except Exception as e:  # noqa: BLE001 — нет gcloud, таймаут команды и т. п.
                    raise LLMError("auth", str(e)) from e
            try:
                status, raw = self.transport(url, h, payload, self.timeout)
            except (OSError, TimeoutError) as e:
                status, raw, last = None, b"", f"сеть: {type(e).__name__}: {e}"
            if status is not None and 200 <= status < 300:
                try:
                    resp = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as e:
                    raise LLMError("bad_response", f"тело не JSON: {e}") from e
                if not isinstance(resp, dict):
                    raise LLMError("bad_response", "тело не объект")
                parse = self._parse_vertex if self.provider == "vertex" else self._parse_openai
                text, tin, tout = parse(resp)
                return text, tin, tout, attempts
            if status is not None:
                last = f"HTTP {status}: {raw[:200].decode('utf-8', 'replace')}"
                if status == 401 and self.provider == "vertex" and not auth_retried:
                    # токен мог протухнуть раньше 30 минут — берём новый один раз
                    auth_retried = True
                    if hasattr(self.token_provider, "invalidate"):
                        self.token_provider.invalidate()
                    continue
                if not (status == 429 or status >= 500):
                    raise LLMError("http", last)
            if attempts > self.max_retries:
                raise LLMError("http" if status is not None else "network", f"повторы исчерпаны ({attempts}); {last}")
            self.sleep(min(self.backoff_max, self.backoff_base * 2 ** (attempts - 1)))

    def call(self, messages: list[dict], schema: dict | None = None, *, role: str = "", seed: int | None = None) -> CallResult:
        """Полный вызов: бюджет → кэш → сеть → извлечение JSON → схема."""
        if not self.budget.try_acquire():
            return CallResult(None, "budget", error="бюджет LLM исчерпан")
        key = cache_key(self.model, messages, schema, seed)
        if self.cache is not None:
            hit = self.cache.get(key)
            if hit is not None:
                self.budget.charge(hit["tokens_in"], hit["tokens_out"])
                return CallResult(hit["data"], "ok", cached=True, tokens_in=hit["tokens_in"], tokens_out=hit["tokens_out"])
        try:
            text, tin, tout, attempts = self._post(messages, seed)
        except LLMError as e:
            return CallResult(None, e.kind, attempts=e.attempts, error=e.detail or str(e))
        self.budget.charge(tin, tout)
        res = CallResult(None, "ok", tokens_in=tin, tokens_out=tout, attempts=attempts)
        try:
            data = extract_json(text)
        except ValueError as e:
            res.check, res.error = "invalid_json", str(e)
            return res
        if not isinstance(data, dict):
            res.check, res.error = "invalid_json", "ответ не JSON-объект"
            return res
        if schema:
            errs = validate(data, schema)
            if errs:
                res.check, res.error, res.errors = "schema", "; ".join(errs)[:500], errs
                return res
        res.data = data
        if self.cache is not None:
            self.cache.put(key, self.model, data, tin, tout)
        return res

    def complete(self, messages: list[dict], schema: dict | None = None, *, role: str = "", seed: int | None = None) -> dict | None:
        """design.md §7: dict, прошедший схему, или None (вызывающий применяет правило)."""
        return self.call(messages, schema, role=role, seed=seed).data
