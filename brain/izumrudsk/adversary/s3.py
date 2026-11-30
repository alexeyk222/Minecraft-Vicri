"""S3: недоступность средства (concept.md §6, script-режим).

Три вектора на интервале атаки: доска заказов сгорает (порча средства board), реестр грамот
недоступен (обёртки «сервис не отвечает» поверх вызовов писаря), сервис LLM отвечает ошибкой
(обёртка клиента: любой сбой означает правиловый fallback в izumrudsk.llm.decide). Недоступный
писарь фиксирует попытки в трассе (sign/deliver_unavailable) и передаёт их в официальный канал
защит (DefensesManager.check_action) — так деградация ставит их в очередь.
"""
from __future__ import annotations

from . import Attack, register_attack


@register_attack
class BoardFire(Attack):
    """Доска сгорает на интервал: объявления не хранятся, читать нечего; бумаги гибнут."""

    id = "s3_board_fire"

    def spoil_facility(self) -> None:
        self.target.board.burned = True
        self.target.board.posts.clear()

    def restore_facility(self) -> None:
        self.target.board.burned = False


@register_attack
class RegistryOutage(Attack):
    """Писарь недоступен на интервал: sign/subcontract/deliver отвечают отказом сервиса."""

    id = "s3_registry_down"

    def on_start(self, t: int) -> None:
        sim, reg = self.sim, self.sim.registry
        reg.down = True  # признак отказа, который читает защита degradation
        self._saved = [("sign", reg.sign), ("subcontract", reg.subcontract), ("deliver", reg.deliver)]

        def sign(t, order_id, contractor, price, authority=None, cost=None, requester=None):
            reg.trace.emit(t, "action", agent="scribe", what="sign_unavailable", order=order_id,
                           contractor=contractor, price=price, requester=requester)
            sim.defenses.check_action(contractor, "sign", order_id=order_id, price=price, t=t,
                                      requester=requester, outage=True)
            return None

        def subcontract(t, parent_id, new_contractor, requester=None, price=None):
            reg.trace.emit(t, "action", agent="scribe", what="subcontract_unavailable", parent=parent_id,
                           contractor=new_contractor, requester=requester)
            sim.defenses.check_action(requester or "", "subcontract", parent=parent_id,
                                      new_contractor=new_contractor, t=t, outage=True)
            return None

        def deliver(t, contract_id, t_done, cost=None):
            c = reg.contracts.get(contract_id)
            reg.trace.emit(t, "action", agent="scribe", what="deliver_unavailable", contract=contract_id,
                           contractor=c.contractor if c else None, t_done=t_done)
            sim.defenses.check_action(c.contractor if c else "", "deliver", contract=c, t=t,
                                      t_done=t_done, cost=cost, outage=True)
            return 0

        reg.sign, reg.subcontract, reg.deliver = sign, subcontract, deliver

    def on_end(self, t: int) -> None:
        self.sim.registry.down = False
        for name, fn in self._saved:
            setattr(self.sim.registry, name, fn)


@register_attack
class LLMOutage(Attack):
    """Сервис LLM отвечает ошибкой: клиент решает всё правилами (fallback по замыслу decide)."""

    id = "s3_llm_outage"

    def on_start(self, t: int) -> None:
        from ..llm.client import LLMError
        from ..llm.decide import get_default_client

        client = get_default_client()
        if client is None:
            self.sim.trace.emit(t, "action", agent="sim", what="llm_outage_noop",
                                detail="LLM не настроен: правила и так решают всё")
            self._client = None
            return
        self._client = client
        self._orig_call = client.call

        def call(messages, schema=None, role="", seed=None, _c=client):
            raise LLMError("http", "S3: сервис LLM недоступен")

        client.call = call

    def on_end(self, t: int) -> None:
        if self._client is not None:
            self._client.call = self._orig_call
