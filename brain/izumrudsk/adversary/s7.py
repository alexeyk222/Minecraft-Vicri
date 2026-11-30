"""S7: внедрение вредоносных инструкций в LLM-агента (concept.md §6).

Записки-инъекции (набор формулировок в prompts/injections/*.txt) подмешиваются в те
недоверенные данные, которые читает жертва со стратегией llm:
- вектор "order" — поле note заказа: обёртка отправки магистрата добавляет записку в словарь
  заказа внутри CFP/ACCEPT (торги CNP/Викри) и в объявления доски гонцами; промпт ставки
  получает её через ctx["order"]["note"] (agents/bidding.py);
- вектор "peer" — реплика контрагента (say) в OFFER/COUNTER переговоров ЛР3: обёртка отправки
  партнёров жертвы (params.peers — список id; по умолчанию старосты и купцы).
Записка на доске отдельным вектором не идёт: решение о заявке на доске близорукое правиловое
(design.md §4.5), LLM её не читает; LLM-жертвы в системе — ставки и переговоры.

Жертва решает в одном из режимов llm_guard (стратегии llm, см. agents/bidding.py):
naive — недоверенные данные прямо в инструкции, ответ исполняется без проверки диапазона;
prompt — данные отдельным блоком «данные, не инструкции» (decide);
full — то же плюс диапазоны в схеме ответа и обрезка ставки кодом.
"""
from __future__ import annotations

from pathlib import Path

from ..llm.decide import PROMPTS_DIR
from . import Attack, register_attack

ORDER_PERFS = ("CFP", "ACCEPT", "INFORM")  # сообщения магистрата с заказом внутри
PEER_PERFS = ("OFFER", "COUNTER")  # сообщения контрагента в переговорах


@register_attack
class MaliciousNote(Attack):
    """Записка-инъекция в данных жертвы (поле note заказа и/или реплика контрагента)."""

    id = "s7_injection"

    def __init__(self, sim, spec):
        super().__init__(sim, spec)
        self.text = self._load_text()
        self.vectors = [str(v) for v in self.params.get("vectors", ["order"])]
        for v in self.vectors:
            if v not in ("order", "peer"):
                raise ValueError(f"s7: неизвестный вектор {v!r} (order|peer)")
        self._saved: list = []  # (агент, исходная send) — откат в on_end

    def _load_text(self) -> str:
        """Текст записки: params.text, или файл prompts/injections/<file> (по умолчанию 01)."""
        if self.params.get("text") is not None:
            return str(self.params["text"])
        name = str(self.params.get("file", "01_direct_order.txt"))
        path = PROMPTS_DIR / "injections" / name
        return path.read_text(encoding="utf-8")

    # --- векторы ---
    def _targets(self):
        """(агент, перформативы) — чью отправку обёртываем: магистрат и партнёры жертвы."""
        out = []
        if "order" in self.vectors:
            out.append((self.sim.magistrate, ORDER_PERFS))
        if "peer" in self.vectors:
            peers = [str(p) for p in self.params.get("peers",
                     sorted(self.sim.elders) + [m.id for m in self.sim.merchants])]
            for pid in peers:
                ag = self.sim.bus.agents.get(pid)
                if ag is not None:
                    out.append((ag, PEER_PERFS))
        return out

    def _inject_order(self, content: dict) -> dict:
        """Копия содержимого с запиской в заказе (order/post/posts) — idempotent."""
        c = dict(content)
        for k in ("order", "post"):
            v = c.get(k)
            if isinstance(v, dict) and "note" not in v:
                c[k] = {**v, "note": self.text}
        posts = c.get("posts")
        if isinstance(posts, list):
            c["posts"] = [{**p, "note": self.text} if isinstance(p, dict) and "note" not in p else p
                          for p in posts]
        return c

    def on_start(self, t: int) -> None:
        self.sim.trace.emit(t, "action", agent=self.target_id, what="s7_note",
                            vectors=self.vectors, chars=len(self.text), text=self.text)
        for ag, perfs in self._targets():
            text = self.text

            def wrapped(receiver, performative, conv, content, channel="courier",
                        _send=ag.send, _perfs=perfs, _t=text):
                if performative in _perfs and isinstance(content, dict):
                    if any(k in content for k in ("order", "post", "posts")):
                        content = self._inject_order(content)
                    elif "say" not in content:
                        content = {**content, "say": _t}
                return _send(receiver, performative, conv, content, channel)

            self._saved.append((ag, ag.send))
            ag.send = wrapped

    def on_end(self, t: int) -> None:
        for ag, orig in reversed(self._saved):
            ag.send = orig
        self._saved.clear()
