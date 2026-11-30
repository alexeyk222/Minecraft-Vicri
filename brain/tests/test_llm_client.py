import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from izumrudsk.llm import Budget, LLMCache, LLMClient, TokenProvider

SCHEMA = {
    "type": "object",
    "required": ["bid"],
    "properties": {"bid": {"type": "number", "minimum": 0}},
}
MSGS = [{"role": "system", "content": "правила"}, {"role": "user", "content": "ставка?"}]


def vertex_body(text, tin=11, tout=3):
    return json.dumps({
        "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}],
        "usageMetadata": {"promptTokenCount": tin, "candidatesTokenCount": tout},
    }).encode()


class FakeTransport:
    """Очередь ответов: (status, bytes) или исключение."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": headers, "body": json.loads(body), "timeout": timeout})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def make(transport, **kw):
    sleeps = []
    kw.setdefault("token_provider", lambda: "tok")
    c = LLMClient(
        "vertex", "gemini-test", project="proj", region="europe-west4",
        transport=transport, sleep=sleeps.append, timeout=7, **kw,
    )
    return c, sleeps


def test_vertex_success_request_format():
    tr = FakeTransport((200, vertex_body('{"bid": 12}')))
    c, sleeps = make(tr)
    assert c.complete(MSGS, SCHEMA, role="artel", seed=5) == {"bid": 12}
    call = tr.calls[0]
    assert call["url"] == (
        "https://europe-west4-aiplatform.googleapis.com/v1/projects/proj/locations/europe-west4"
        "/publishers/google/models/gemini-test:generateContent"
    )
    assert call["headers"]["Authorization"] == "Bearer tok"
    assert call["timeout"] == 7
    body = call["body"]
    assert body["contents"] == [{"role": "user", "parts": [{"text": "ставка?"}]}]
    assert body["systemInstruction"] == {"parts": [{"text": "правила"}]}
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["seed"] == 5
    assert "temperature" in body["generationConfig"]
    assert sleeps == []
    assert c.budget.tokens_in == 11 and c.budget.tokens_out == 3


def test_vertex_skips_thought_parts_and_joins():
    body = json.dumps({"candidates": [{"content": {"parts": [
        {"text": "размышляю", "thought": True}, {"text": '{"bid":'}, {"text": " 3}"}]}}]}).encode()
    c, _ = make(FakeTransport((200, body)))
    assert c.complete(MSGS, SCHEMA) == {"bid": 3}


def test_openai_compat_format():
    resp = json.dumps({"choices": [{"message": {"content": '{"bid": 4}'}}],
                       "usage": {"prompt_tokens": 5, "completion_tokens": 2}}).encode()
    tr = FakeTransport((200, resp))
    c = LLMClient("openai_compat", "some/model", base_url="https://example.test/api/v1/", api_key="k",
                  transport=tr, sleep=lambda s: None)
    res = c.call(MSGS, SCHEMA, seed=1)
    assert res.data == {"bid": 4} and (res.tokens_in, res.tokens_out) == (5, 2)
    call = tr.calls[0]
    assert call["url"] == "https://example.test/api/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer k"
    assert call["body"]["messages"] == MSGS and call["body"]["seed"] == 1
    assert call["body"]["response_format"] == {"type": "json_object"}


def test_429_then_success_with_backoff():
    tr = FakeTransport((429, b"slow down"), (503, b""), (200, vertex_body('{"bid": 1}')))
    c, sleeps = make(tr, backoff_base=0.5)
    res = c.call(MSGS, SCHEMA)
    assert res.data == {"bid": 1} and res.attempts == 3
    assert sleeps == [0.5, 1.0]


def test_network_error_is_retried():
    tr = FakeTransport(TimeoutError("timed out"), (200, vertex_body('{"bid": 2}')))
    c, sleeps = make(tr)
    assert c.complete(MSGS, SCHEMA) == {"bid": 2} and len(sleeps) == 1


def test_retries_exhausted_returns_none():
    tr = FakeTransport(*[(429, b"")] * 4)
    c, sleeps = make(tr, max_retries=3, backoff_base=1, backoff_max=3)
    res = c.call(MSGS, SCHEMA)
    assert res.data is None and res.check == "http" and res.attempts == 4
    assert sleeps == [1, 2, 3]  # пауза ограничена сверху
    assert not tr.responses


def test_4xx_not_retried():
    tr = FakeTransport((400, b"bad request"))
    c, sleeps = make(tr)
    res = c.call(MSGS, SCHEMA)
    assert res.data is None and res.check == "http" and sleeps == [] and len(tr.calls) == 1


def test_401_refreshes_token_once():
    tokens = iter(["old", "new"])

    class TP:
        def __call__(self):
            return self.cur

        def invalidate(self):
            self.cur = next(tokens)

    tp = TP()
    tp.cur = next(tokens)
    tr = FakeTransport((401, b""), (200, vertex_body('{"bid": 1}')))
    c, _ = make(tr, token_provider=tp)
    assert c.complete(MSGS, SCHEMA) == {"bid": 1}
    assert [x["headers"]["Authorization"] for x in tr.calls] == ["Bearer old", "Bearer new"]


def test_invalid_json_and_schema_and_empty_candidates():
    c, _ = make(FakeTransport((200, vertex_body("не знаю"))))
    assert c.call(MSGS, SCHEMA).check == "invalid_json"
    c, _ = make(FakeTransport((200, vertex_body('{"bid": -1}'))))
    r = c.call(MSGS, SCHEMA)
    assert r.check == "schema" and r.data is None and r.tokens_in == 11
    c, _ = make(FakeTransport((200, b'{"promptFeedback": {"blockReason": "SAFETY"}}')))
    assert c.call(MSGS, SCHEMA).check == "bad_response"
    c, _ = make(FakeTransport((200, b"<html>")))
    assert c.call(MSGS, SCHEMA).check == "bad_response"


def test_cache_second_call_skips_transport(tmp_path):
    cache = LLMCache(tmp_path / "llm.sqlite")
    tr = FakeTransport((200, vertex_body('{"bid": 8}')))
    c, _ = make(tr, cache=cache)
    first = c.call(MSGS, SCHEMA, seed=3)
    second = c.call(MSGS, SCHEMA, seed=3)
    assert first.data == second.data == {"bid": 8}
    assert not first.cached and second.cached and len(tr.calls) == 1
    # другой сид — другой ключ — снова сеть
    tr.responses.append((200, vertex_body('{"bid": 9}')))
    assert c.complete(MSGS, SCHEMA, seed=4) == {"bid": 9} and len(tr.calls) == 2
    # кэш переживает переоткрытие файла
    cache.close()
    c2, _ = make(FakeTransport(), cache=LLMCache(tmp_path / "llm.sqlite"))
    assert c2.call(MSGS, SCHEMA, seed=3).cached


def test_cache_does_not_store_failures():
    cache = LLMCache()
    tr = FakeTransport((200, vertex_body('{"bid": -5}')), (200, vertex_body('{"bid": 5}')))
    c, _ = make(tr, cache=cache)
    assert c.complete(MSGS, SCHEMA) is None
    assert c.complete(MSGS, SCHEMA) == {"bid": 5} and len(tr.calls) == 2 and len(cache) == 1


def test_budget_calls_limit():
    tr = FakeTransport(*[(200, vertex_body('{"bid": 1}'))] * 3)
    c, _ = make(tr, budget=Budget(max_calls=2))
    assert c.complete(MSGS, SCHEMA, seed=1) == {"bid": 1}
    assert c.complete(MSGS, SCHEMA, seed=2) == {"bid": 1}
    r = c.call(MSGS, SCHEMA, seed=3)
    assert r.data is None and r.check == "budget" and len(tr.calls) == 2
    assert c.budget.exhausted


def test_budget_tokens_limit_counts_cache_hits():
    cache = LLMCache()
    tr = FakeTransport((200, vertex_body('{"bid": 1}', tin=60, tout=10)))
    c, _ = make(tr, cache=cache, budget=Budget(max_tokens=100))
    assert c.complete(MSGS, SCHEMA) == {"bid": 1}
    assert c.call(MSGS, SCHEMA).cached  # 140 токенов >= 100 после второго
    assert c.call(MSGS, SCHEMA).check == "budget"
    assert c.budget.snapshot()["tokens_in"] == 120


def test_token_provider_env_and_cache():
    runs = []
    now = [0.0]

    def runner(argv):
        runs.append(argv)
        return f"t{len(runs)}\n"

    tp = TokenProvider(env={"IZUM_GCLOUD": "mygcloud auth print-access-token"}, runner=runner, clock=lambda: now[0])
    assert tp() == "t1" and tp() == "t1"
    now[0] = 29 * 60
    assert tp() == "t1"
    now[0] = 30 * 60
    assert tp() == "t2"
    assert runs[0] == ["mygcloud", "auth", "print-access-token"]
    assert TokenProvider(env={"IZUM_LLM_TOKEN": " fixed "}, runner=runner)() == "fixed"
    default = TokenProvider(env={}, runner=runner, clock=lambda: 0.0)
    default()
    assert runs[-1] == ["gcloud", "auth", "print-access-token"]


def test_from_env_and_validation(tmp_path):
    env = {"IZUM_LLM_PROVIDER": "vertex", "IZUM_LLM_MODEL": "m", "GOOGLE_CLOUD_PROJECT": "p",
           "GOOGLE_CLOUD_LOCATION": "global", "IZUM_LLM_CACHE": "", "IZUM_LLM_MAX_CALLS": "7",
           "IZUM_LLM_TOKEN": "x"}
    tr = FakeTransport((200, vertex_body('{"bid": 1}')))
    c = LLMClient.from_env(env, transport=tr, sleep=lambda s: None)
    assert c.cache is None and c.budget.max_calls == 7
    c.complete(MSGS, SCHEMA)
    assert tr.calls[0]["url"].startswith("https://aiplatform.googleapis.com/v1/projects/p/locations/global/")
    assert tr.calls[0]["headers"]["Authorization"] == "Bearer x"
    with pytest.raises(ValueError):
        LLMClient.from_env({"IZUM_LLM_CACHE": ""})
    with pytest.raises(ValueError):
        LLMClient("vertex", "m")
