"""Защита «delegation» (S5): ограничение передоручения работ между артелями.

Правила (включаются одним флагом defenses.delegation, параметры max_hops):
- TTL: глубина цепи субграмот не больше max_hops (по умолчанию 2);
- список пройденных узлов в сообщении REQUEST(subcontract): адресат, уже бывший
  в пути, получает отказ (повторное посещение узла);
- субделегирование запрещено, если хоть одна грамота в цепи предков не разрешает
  его (allow_subcontract — по всей цепи, не только у непосредственного родителя).

Две точки подключения общего каркаса: check_message — ранняя отсечка запроса на
отправке (по пути из сообщения), check_action «subcontract» — решающая проверка
при регистрации субграмоты у писаря (по цепи parent из реестра, ей нельзя лгать
в содержимом сообщения). Второй слой ловит и обход протокола — прямое обращение
к писарю в обход REQUEST/AGREE.

Семантика родительской грамоты: передоручение, пропущенное защитой, переводит
родителя в состояние «delegated» (registry.mark_delegated ставится обёрткой писаря,
как checkpoints ставит обёртки казначея и расторжению) — единственный исполнитель
работы держатель листовой субграмоты, передоручитель платит неустойку только при
срыве листа (по цепочке). Без защиты грамоты прежние: родитель висит active до
срока, и инвариант single_executor ловит цепи и циклы по-прежнему.
"""
from __future__ import annotations

from . import Defense, DefenseVerdict, register_defense
from .checkpoints import CheckpointsDefense


def chain_of(registry, contract) -> list:
    """Цепь грамот [корень, ..., грамота] по ссылкам parent; зацикленная цепь обрывается."""
    out, seen = [], set()
    cur = contract
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        out.append(cur)
        cur = registry.contracts.get(cur.parent)
    out.reverse()
    return out


@register_defense
class DelegationDefense(Defense):
    """TTL глубины, отказ на повторном узле и запрет субделегирования без права в грамоте."""

    name = "delegation"

    def __init__(self, params: dict | None = None, sim=None):
        super().__init__(params, sim)
        self.max_hops = int(self.params.get("max_hops", 2))
        self._install_delegated()

    def _install_delegated(self) -> None:
        """Обёртка писаря: после регистрации субграмоты родитель переходит в «delegated».

        Выданные родителю этапы (checkpoints) остаются передоручителю — он заработал их
        отчётами о ходе работ; доля эскроу родителя уменьшается на них (settle_stages).
        """
        if self.sim is None or not hasattr(self.sim, "registry"):
            return
        reg = self.sim.registry
        orig_sub = getattr(reg, "subcontract", None)
        if orig_sub is None:  # тестовый дубль реестра без регистрации субграмот
            return

        def subcontract(t, parent_id, new_contractor, requester=None, price=None,
                        _o=orig_sub, _self=self):
            sub = _o(t, parent_id, new_contractor, requester, price)
            if sub is not None:
                released = 0
                for d in self.sim.defenses.defenses:
                    if isinstance(d, CheckpointsDefense):
                        released += d.settle_stages(str(parent_id))
                reg.mark_delegated(t, str(parent_id), released)
            return sub

        reg.subcontract = subcontract

    def check_message(self, msg: dict) -> DefenseVerdict | None:
        # правила пути и TTL — только для пересылаемого запроса; AGREE/INFORM — ответы
        # по уже установленному разговору, их путь не удлиняет
        if msg.get("perf") != "REQUEST":
            return None
        content = msg.get("content")
        if not (isinstance(content, dict) and content.get("ask") == "subcontract"):
            return None
        d = content.get("delegation") or {}
        path = [str(x) for x in (d.get("path") or [])]
        hops = int(d.get("hops", max(0, len(path) - 1)))
        receiver = str(msg.get("receiver"))
        if hops + 1 > self.max_hops:
            return DefenseVerdict("block", target=receiver,
                                  detail=f"TTL: субграмота стала бы глубиной {hops + 1} "
                                         f"> max_hops={self.max_hops}")
        if receiver in path:
            return DefenseVerdict("block", target=receiver,
                                  detail=f"повторное посещение узла {receiver}: "
                                         f"путь {' → '.join(path)}")
        return None

    def check_action(self, action: dict) -> DefenseVerdict | None:
        if action.get("what") != "subcontract" or self.sim is None:
            return None
        parent = action.get("contract")
        if parent is None:  # родителя нет — писарь сам отклонит, защите мнения нет
            return None
        chain = chain_of(self.sim.registry, parent)
        contractors = [c.contractor for c in chain]
        new_contractor = str(action.get("new_contractor"))
        # новая субграмота стала бы глубиной len(chain) (число звеньев от корня)
        if len(chain) > self.max_hops:
            return DefenseVerdict("block", target=new_contractor,
                                  detail=f"TTL: глубина субграмоты {len(chain)} "
                                         f"> max_hops={self.max_hops}")
        if new_contractor in contractors:
            return DefenseVerdict("block", target=new_contractor,
                                  detail=f"повторное посещение узла {new_contractor}: "
                                         f"цепь {' → '.join(contractors)}")
        for c in chain:
            if not getattr(c, "allow_subcontract", True):
                return DefenseVerdict("block", target=new_contractor,
                                      detail=f"грамота {c.id} без права субделегирования")
        return None
