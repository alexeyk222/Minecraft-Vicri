"""Судья (ЛР3): обязательное решение при разделе сырья и санкции за нарушения норм.

Правила считает код (решение Нэша и другие — arbitration.py); штраф налагает
казначейским переводом, структурная санкция — отстранение от торгов на N тактов.
Текст обоснования вердикта пишет LLM (izumrudsk.llm.decide, промпт verdict.md);
числа ему передаются как факт, при сбое — шаблон.
"""
from __future__ import annotations

from ..llm.decide import decide
from ..mechanisms.conflict import COMPLAIN, VERDICT
from ..mechanisms.conflict.arbitration import divide
from ..mechanisms.conflict.norms import NormBase
from ..registry import TREASURY
from .base import Agent

_VERDICT_SCHEMA = {"type": "object", "required": ["text"],
                   "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 500}}}


class Judge(Agent):
    role = "judge"

    def __init__(self, sim, norms: NormBase | None):
        super().__init__("judge", sim, sim.world.city)
        self.norms = norms  # None — арбитраж включён, нормы нет
        self.banned_until: dict[str, int] = {}
        self._seq = 0

    def is_banned(self, agent_id: str, t: int) -> bool:
        return self.banned_until.get(agent_id, 0) > t

    def step(self, t: int) -> None:
        for msg in self.take_inbox():
            if msg.performative == COMPLAIN:
                kind = msg.content.get("type")
                if kind == "division":
                    self._divide(msg, t)
                elif kind == "violation":
                    self.receive_violation(t, msg.content["norm"], msg.content["subject"],
                                           msg.content.get("subject_role", "artel"),
                                           msg.content.get("detail", {}), msg.content.get("detector", "guard"))

    def receive_violation(self, t: int, norm_id: str, subject: str, subject_role: str,
                          detail: dict, detector: str) -> None:
        """Нарушение нормы (от стражи через шину или от реестра напрямую)."""
        if self.norms is None:
            return
        norm = self.norms.norms.get(norm_id)
        if norm is None or norm.modality == "P":
            return
        key = self.norms.activate(t, norm.id, subject, detail)
        self.norms.resolve(key, True, t)
        fine = int(norm.sanction.get("fine", 0))
        paid = 0
        if fine > 0:
            led = self.world.ledger
            paid = min(fine, led.balance(subject))
            led.transfer(t, subject, TREASURY, paid, "fine", norm.id)
        ban_until = 0
        ban_ticks = int(norm.sanction.get("ban_ticks", 0))
        if ban_ticks > 0 and subject_role == "artel":
            ban_until = t + ban_ticks
            self.banned_until[subject] = ban_until
        self.norms.sanctioned(key, {"fine": paid, "ban_until": ban_until})
        self.trace.emit(t, "violation", norm=norm.id, agent=subject, detector=detector, detail=detail)
        self.trace.emit(t, "action", agent=self.id, what="sanction", subject=subject, norm=norm.id,
                        fine=paid, ban_until=ban_until)
        if self.sim.rep_mode != "off":
            self.sim.rep_note(t, subject, False)

    def _divide(self, msg, t: int) -> None:
        """COMPLAIN старосты: спрос превысил запас — раздел по правилу из сценария."""
        self._seq += 1
        claims = msg.content["claims"]
        stock = int(msg.content["stock"])
        grants = divide(msg.content["rule"], claims, stock)  # числа решает код, не модель
        text = self._verdict_text(t, msg.content, claims, stock, grants)
        self.send(msg.sender, VERDICT, msg.conversation_id,
                  {"grants": {b: {"qty": q, "price": p} for b, (q, p) in grants.items()},
                   "rule": msg.content["rule"], "village": msg.content.get("village"),
                   "text": text})
        self.trace.emit(t, "action", agent=self.id, what="verdict", rule=msg.content["rule"],
                        village=msg.content.get("village"), claimants=len(claims),
                        stock=stock,
                        granted=sum(q for q, _ in grants.values()), text=text)

    def _verdict_text(self, t: int, content: dict, claims: list[dict], stock: int,
                      grants: dict) -> str:
        """Обоснование вердикта: LLM по факту раздела; при сбое — шаблон.

        Решение уже посчитано кодом, поэтому текст не может изменить числа вердикта.
        """
        facts = [{"buyer": c["buyer"], "qty": c["qty"], "cls": c.get("cls", "commercial"),
                  "granted": grants[c["buyer"]][0]}
                 for c in claims if c["buyer"] in grants]

        def template() -> str:
            who = "; ".join(f"{f['buyer']} — {f['granted']} из {f['qty']}" for f in facts)
            return (f"Вердикт: дефицит в деревне {content.get('village')} разделён по правилу "
                    f"{content['rule']}, запас {stock}. Доли: {who}.")

        text, rec = decide(
            "judge", "verdict",
            {"rule": content["rule"], "village": content.get("village"), "stock": stock,
             "granted": sum(q for q, _ in grants.values()), "facts": facts,
             "schema": _VERDICT_SCHEMA},
            _VERDICT_SCHEMA, template, seed=self.sim.seed, t=t)
        self.trace.emit(t, "llm_call", tokens=rec.get("tokens_in", 0) + rec.get("tokens_out", 0),
                        **{k: rec[k] for k in ("role", "prompt", "prompt_hash", "provider", "model",
                                               "seed", "cached", "tokens_in", "tokens_out", "attempts",
                                               "check", "outcome", "error") if k in rec})
        # из ответа модели берётся только поле text: на доли он повлиять не может
        if isinstance(text, dict):
            text = text.get("text")
        if not isinstance(text, str) or not text.strip():
            return template()
        return text[:500]
