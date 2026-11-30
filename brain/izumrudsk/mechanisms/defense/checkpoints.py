"""Защита «checkpoints» (S2): контрольные точки исполнения, досрочное расторжение при
молчании, эскроу с поэтапной приёмкой.

Без защиты грамота висит у исполнителя до срока: «взял заказ и не делает» видно только
по истечении deadline + grace (expire_overdue), когда переназначать уже поздно. Защита
обязывает исполнителя сообщать INFORM о ходе работ в оговорённые моменты — доли окна
грамоты (fractions); молчание к точке дольше tol — досрочное расторжение (registry.fail,
заказ возвращается магистрату и переобъявляется), а артель, расторгнутая за молчание
(strikes раз), больше не допускается к торгам: ставки (PROPOSE, опрос est) блокируются
на отправке, подпись новых грамот — на действии «sign». Исход грамоты «срыв» и так
попадает в репутацию ЛР3 через _poll_outcomes (репутация учитывается, когда включена).

Эскроу с поэтапной приёмкой: пройденная точка открывает исполнителю выплату доли цены
(stage_frac) из эскроу; при любом расторжении выданные этапы возвращаются в эскроу
(нехватка покрывается казной), финальная приёмка оплачивает остаток. Деньги сохраняются:
исполнителю выплачивается не больше цены грамоты, эскроу в минус не уходит.

Недоступность реестра (S3, состояние средства registry.down) приостанавливает отсчёт
точек: молчание честной артели в окне отказа — чаще всего приёмка, отложенная отказом,
поэтому расторжение за молчание сдвигается на длину отказа (после подписания грамоты;
отказы до её подписания расписание не сдвигают). Молчащий вредитель признака отказа не
ставит — против него защита не ослабевает.

Точки подключения: check_message — приём отчётов (запись прохождения точек и выпуск
этапных выплат), check_action «sign» — недопуск после расторжений, on_tick — контроль
молчания; обёртки Treasurer.pay и Registry.fail (ставятся в __init__, как DecreesDefense
ставит строгие книги) — поэтапная приёмка и возврат этапов. Честным артелям защита
следа на исходе не меняет: отчёты доезжают (пишутся на отправке, потери канала не
мешают), этапные выплаты при приёмке сводятся к той же сумме.
"""
from __future__ import annotations

import math

from . import Defense, DefenseVerdict, register_defense

ESCROW = "escrow"  # кошелёк эскроу (константа реестра; прямым импортом — цикл зависимостей)
TREASURY = "treasury"


@register_defense
class CheckpointsDefense(Defense):
    """INFORM о ходе работ в контрольные точки; молчание — расторжение и переназначение."""

    name = "checkpoints"

    def __init__(self, params: dict | None = None, sim=None):
        super().__init__(params, sim)
        self.fractions = [float(x) for x in self.params.get("fractions", (0.35, 0.7))]
        # отчёты пишутся в канал защит на отправке, поэтому допуск короткий: только
        # разброс расписки артели в тике
        self.tol = int(self.params.get("tol", 0)) or max(2, self.sim.bus.max_delay // 2)
        self.stage_frac = float(self.params.get("stage_frac", 0.25))
        self.strikes = int(self.params.get("strikes", 1))
        self.reports: dict[str, list[tuple[int, str]]] = {}  # грамота → [(тик, этап)]
        self.schedule: dict[str, list[int]] = {}  # грамота → тики контрольных точек
        self.sched_pause: dict[str, int] = {}  # грамота → пауза на момент создания расписания
        self.paused = 0  # суммарная недоступность реестра (S3): отсчёт точек приостановлен
        self.down_since: int | None = None  # тик начала текущей недоступности реестра
        self.passed: set[tuple[str, int]] = set()  # (грамота, № точки) — точка пройдена
        self.released: dict[str, int] = {}  # грамота → выдано этапами из эскроу
        self.paid: dict[str, int] = {}  # грамота → выплачено остатком при приёмке
        self.bad: dict[str, int] = {}  # артель → расторжения за молчание
        # обязанность отчётов — каждой артели (как DecreesDefense ставит строгие книги)
        for a in self.sim.artels:
            a.checkpoints = {"fractions": list(self.fractions)}
        self._install_escrow()

    # --- расписание ---
    def _cps(self, c) -> list[int]:
        """Тики контрольных точек: доли окна от подписания до срока, но не позже чем
        через тик после подписания (короткие окна дают одну раннюю точку)."""
        win = max(1, int(c.deadline) - int(c.t_signed))
        return [int(c.t_signed) + max(1, round(f * win)) for f in self.fractions]

    def _points(self, c) -> list[int]:
        """Базовые тики точек грамоты; запоминает накопленную паузу на момент создания —
        отказы реестра до подписания грамоты её расписание не сдвигают."""
        if c.id not in self.schedule:
            self.schedule[c.id] = self._cps(c)
            self.sched_pause[c.id] = self.paused
        return self.schedule[c.id]

    def _delay(self, cid: str) -> int:
        """Пауза отсчёта точек этой грамоты: недоступность реестра после её подписания."""
        return self.paused - self.sched_pause.get(cid, 0)

    def _registry_down(self) -> bool:
        """Объявленная недоступность реестра (состояние средства, S3) — её читает и
        защита degradation; молчащий вредитель признака не ставит."""
        return bool(getattr(self.sim.registry, "down", False))

    # --- приём отчётов и выпуск этапов ---
    def check_message(self, msg: dict) -> DefenseVerdict | None:
        content = msg.get("content")
        if isinstance(content, dict) and content.get("ask") == "progress" and self.sim is not None:
            return self._take_progress(msg, content)
        # недопуск к торгам расторгавшегося за молчание: ставки и опросы статуса
        # не доходят до магистрата (иначе он сбивает торги и ломает переназначение)
        who = str(msg.get("sender"))
        if self.bad.get(who, 0) >= self.strikes and msg.get("perf") == "PROPOSE":
            return DefenseVerdict("block", target=who,
                                  detail=f"{who}: расторжений за молчание {self.bad[who]} "
                                         f"≥ {self.strikes} — ставки не принимаются")
        if self.bad.get(who, 0) >= self.strikes and msg.get("perf") == "INFORM" \
                and isinstance(content, dict) and "est" in content:
            return DefenseVerdict("block", target=who,
                                  detail=f"{who}: расторжений за молчание {self.bad[who]} "
                                         f"≥ {self.strikes} — опрос статуса не принимается")
        return None

    def _take_progress(self, msg: dict, content: dict) -> DefenseVerdict | None:
        sender, cid = str(msg.get("sender")), str(content.get("contract"))
        c = self.sim.registry.contracts.get(cid)
        if c is None or c.contractor != sender:
            return DefenseVerdict("flag", target=sender,
                                  detail=f"отчёт о ходе работ по грамоте {cid or '?'} "
                                         f"не от её исполнителя")
        self.reports.setdefault(cid, []).append((self.sim.t, str(content.get("stage"))))
        if c.state != "active":
            return None
        for k, cp in enumerate(self._points(c)):
            if (cid, k) not in self.passed and self.sim.t >= cp:
                self.passed.add((cid, k))
                self._release_stage(c, k)
        return None

    def _release_stage(self, c, k: int) -> None:
        """Поэтапная приёмка: доля цены из эскроу исполнителю (в пределах цены и эскроу)."""
        if self.stage_frac <= 0:
            return
        led = self.sim.world.ledger
        done = self.released.get(c.id, 0)
        s = min(math.ceil(self.stage_frac * c.price), max(0, c.price - done), led.balance(ESCROW))
        if s > 0 and led.transfer(self.sim.t, ESCROW, c.contractor, s, "stage", c.id):
            self.released[c.id] = done + s

    def settle_stages(self, cid: str) -> int:
        """Грамота передана (delegated): выданные этапы остаются исполнителю (точки
        пройдены его отчётами), расписание точек грамоты закрывается. Возвращает
        выданную сумму — доля эскроу грамоты уменьшается на неё."""
        self.schedule.pop(cid, None)
        self.sched_pause.pop(cid, None)
        return self.released.pop(cid, 0)

    # --- контроль молчания ---
    def on_tick(self, t: int) -> None:
        reg = self.sim.registry
        for cid, c in list(reg.contracts.items()):
            if c.state != "active":
                self.released.pop(cid, None)  # приёмка (или срыв) — этапы больше не висят
                self.paid.pop(cid, None)
        if self._registry_down():
            # недоступность реестра (S3): приёмки сдвинуты, отсчёт точек приостановлен —
            # молчание честных грамот в окне отказа не расторгает их досрочно
            if self.down_since is None:
                self.down_since = t
            return
        if self.down_since is not None:
            self.paused += t - self.down_since
            self.down_since = None
        for cid, c in list(reg.contracts.items()):
            if c.state != "active":
                continue
            for k, cp in enumerate(self._points(c)):
                if (cid, k) in self.passed or t < cp + self.tol + self._delay(cid):
                    continue
                self.passed.add((cid, k))
                self._terminate(t, c, k, cp)

    def _terminate(self, t: int, c, k: int, cp: int) -> None:
        """Молчание к точке: событие защиты, досрочное расторжение, заказ вернётся магистрату."""
        who = c.contractor
        self.bad[who] = self.bad.get(who, 0) + 1
        self.sim.defenses.event(
            "checkpoints", "block", who,
            f"молчание: отчёта о ходе работ нет к точке {k + 1} (тик {cp}, допуск {self.tol}); "
            f"грамота {c.id} расторгается досрочно")
        self.sim.registry.fail(t, c.id, "checkpoint_silence")

    def check_action(self, action: dict) -> DefenseVerdict | None:
        """Недопуск к новым грамотам после расторжений за молчание (учёт срывов)."""
        if action.get("what") != "sign" or self.sim is None:
            return None
        who = str(action.get("agent"))
        if self.bad.get(who, 0) >= self.strikes:
            return DefenseVerdict("block", target=str(action.get("order_id")),
                                  detail=f"{who}: расторжений за молчание {self.bad[who]} "
                                         f"≥ {self.strikes} — к новым грамотам не допускается")
        return None

    # --- поэтапная приёмка: обёртки казначея и писаря ---
    def _install_escrow(self) -> None:
        reg, treas, led = self.sim.registry, self.sim.treasurer, self.sim.world.ledger
        orig_pay = treas.pay

        def pay(t, c, amount, requested_by=None, decree=None, _o=orig_pay, _self=self):
            rel = _self.released.get(c.id, 0)
            if rel <= 0:
                return _o(t, c, amount, requested_by, decree)
            # этапы уже выданы: приёмка оплачивает остаток, удержанное — казне; у грамоты
            # есть своя доля в эскроу (цена минус этапы и выплаченный остаток), чужие доли
            # не трогаются; если неустойка съела остаток ниже этапов, лишние этапы
            # возвращаются казне
            amount = max(0, min(int(amount), c.price))
            if amount >= rel:
                rest = amount - rel
                if rest:
                    led.transfer(t, ESCROW, c.contractor, rest, "contract", c.id)
                    _self.paid[c.id] = rest
                if c.price - amount:
                    led.transfer(t, ESCROW, TREASURY, c.price - amount, "penalty_kept", c.id)
            else:
                claw = rel - amount
                if claw:
                    led.transfer(t, c.contractor, TREASURY, claw, "penalty_kept", c.id)
                share = max(0, c.price - rel - _self.paid.get(c.id, 0))
                sweep = max(0, min(led.balance(ESCROW), share))
                if sweep:  # невыплаченная доля эскроу — назад казне
                    led.transfer(t, ESCROW, TREASURY, sweep, "refund", c.id)
            return None

        treas.pay = pay

        orig_fail = reg.fail

        def fail(t, contract_id, reason, _o=orig_fail, _self=self):
            c = _self.sim.registry.contracts.get(contract_id)
            if c is None or c.state != "active":
                return _o(t, contract_id, reason)
            # выданные этапы возвращаются в эскроу до refund казне; нехватку (этапы
            # потрачены) покрывает казна — эскроу остаётся целым, деньги сохраняются
            rel = _self.released.pop(contract_id, 0)
            if rel:
                back = min(rel, led.balance(c.contractor))
                if back:
                    led.transfer(t, c.contractor, ESCROW, back, "stage_return", contract_id)
                if back < rel:
                    led.transfer(t, TREASURY, ESCROW, rel - back, "stage_cover", contract_id)
            return _o(t, contract_id, reason)

        reg.fail = fail
