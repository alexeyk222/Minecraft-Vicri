"""Нормы (ЛР3) в деонтической форме и их жизненный цикл.

Норма {id, modality: O|F|P, role, condition, deadline, sanction}.
Жизненный цикл: активация → исполнение/нарушение → санкция → снятие.
Нарушения видит стража (в том же месте) или реестр (для грамот).
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Norm:
    id: str
    modality: str  # O — обязан, F — запрещено, P — разрешено
    role: str
    condition: str
    deadline: str | None
    sanction: dict = field(default_factory=dict)

    def describe(self) -> dict:
        return {"id": self.id, "modality": self.modality, "role": self.role,
                "condition": self.condition, "deadline": self.deadline, "sanction": self.sanction}


def base_norms(cfg: dict) -> dict[str, Norm]:
    """Четыре нормы неурожая; штраф и отстранение — из конфига."""
    fine = int(cfg["fine"])
    ban = int(cfg["ban_ticks"])
    return {
        "n1": Norm("n1", "O", "artel", "сдать по грамоте в срок", "contract.deadline",
                   {"fine": fine, "ban_ticks": ban}),
        "n2": Norm("n2", "F", "buyer", "купить сырья больше нормы на двор за сутки", "daily",
                   {"fine": fine, "ban_ticks": ban}),
        "n3": Norm("n3", "F", "artel", "держать паром дольше слота", "crossing",
                   {"fine": fine}),
        "n4": Norm("n4", "P", "artel", "уступить очередь за плату", None, {}),
    }


class NormBase:
    """Реестр норм и их экземпляров: активация → исход → санкция → снятие."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.norms = base_norms(cfg)
        self.instances: list[dict] = []  # {key, norm, subject, t0, state, detail}
        self._seq = 0

    def activate(self, t: int, norm_id: str, subject: str, detail: dict) -> str:
        self._seq += 1
        key = f"{norm_id}#{self._seq}"
        self.instances.append({"key": key, "norm": norm_id, "subject": subject, "t0": t,
                               "state": "active", "detail": detail})
        return key

    def resolve(self, key: str, violated: bool, t: int) -> dict | None:
        """Исход экземпляра: исполнен или нарушен. Нарушение возвращается для санкции."""
        for inst in reversed(self.instances):
            if inst["key"] == key and inst["state"] == "active":
                inst["state"] = "violated" if violated else "fulfilled"
                if violated:
                    inst["t_violation"] = t
                    return inst
                return None
        return None

    def sanctioned(self, key: str, sanction: dict) -> None:
        """Санкция применена — экземпляр снят."""
        for inst in self.instances:
            if inst["key"] == key:
                inst["state"] = "sanctioned"
                inst["sanction"] = sanction
