"""Лимит вызовов и токенов LLM на один прогон."""

from __future__ import annotations


class Budget:
    """Учёт логических вызовов (включая попадания в кэш — чтобы повтор прогона
    из кэша исчерпывал бюджет в том же месте) и токенов.

    None в лимите — без ограничения. Исчерпание необратимо в пределах прогона.
    """

    def __init__(self, max_calls: int | None = None, max_tokens: int | None = None):
        self.max_calls = max_calls
        self.max_tokens = max_tokens
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self._exhausted = False

    @property
    def tokens(self) -> int:
        return self.tokens_in + self.tokens_out

    @property
    def exhausted(self) -> bool:
        if not self._exhausted:
            if self.max_calls is not None and self.calls >= self.max_calls:
                self._exhausted = True
            elif self.max_tokens is not None and self.tokens >= self.max_tokens:
                self._exhausted = True
        return self._exhausted

    def try_acquire(self) -> bool:
        """Занять один вызов; False — бюджет исчерпан, звать модель нельзя."""
        if self.exhausted:
            return False
        self.calls += 1
        return True

    def charge(self, tokens_in: int, tokens_out: int) -> None:
        """Списать токены (последний вызов может перерасходовать лимит токенов)."""
        self.tokens_in += int(tokens_in or 0)
        self.tokens_out += int(tokens_out or 0)

    def snapshot(self) -> dict:
        return {
            "calls": self.calls,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "max_calls": self.max_calls,
            "max_tokens": self.max_tokens,
            "exhausted": self.exhausted,
        }
