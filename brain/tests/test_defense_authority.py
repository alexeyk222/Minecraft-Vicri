"""Матрица полномочий: клетки «вправе/не вправе» из concept.md §3, OWN-правила, перформативы, указы."""
from izumrudsk.mechanisms.defense.authority import ACTIONS, ROLES, can, markdown_table, performative_allowed

GRAMOTA = {"id": "c0001", "contractor": "a1", "signed_by": ["m1", "a1"], "price": 40}


def test_magistrate_does_not_execute():
    """Магистрат объявляет, назначает, отменяет — но не исполняет сам."""
    assert can("magistrate", "publish_order").allowed
    assert can("magistrate", "assign").allowed
    assert can("magistrate", "cancel_order").allowed
    assert can("magistrate", "produce").allowed is False  # не вправе исполнять
    assert can("magistrate", "haul").allowed is False
    assert can("magistrate", "bid").allowed is False


def test_scribe_cannot_change_terms():
    """Писарь только заверяет и аннулирует по вердикту — условия не составляет и не меняет."""
    assert can("scribe", "seal_contract").allowed
    assert can("scribe", "sign_contract").allowed is False  # не сторона грамоты
    assert can("scribe", "assign").allowed is False
    with_verdict = {**GRAMOTA, "verdict": "d001"}
    assert can("scribe", "annul_contract", contract=GRAMOTA).allowed is False  # нет вердикта
    assert can("scribe", "annul_contract", contract=with_verdict).allowed


def test_treasurer_pays_only_by_contract():
    """Казначей платит строго по грамоте; вне грамоты — нельзя."""
    assert can("treasurer", "pay").allowed is False  # без грамоты
    assert can("treasurer", "pay", contract=GRAMOTA).allowed
    assert can("treasurer", "pay", actor="t1", contract={"contractor": "a1"}).allowed


def test_judge_does_not_bid():
    """Судья решает и штрафует, но не торгуется."""
    assert can("judge", "verdict").allowed
    assert can("judge", "fine").allowed
    assert can("judge", "bid").allowed is False
    assert performative_allowed("judge", "PROPOSE", {}).allowed is False
    assert performative_allowed("judge", "OFFER", {}).allowed is False


def test_guard_does_not_fine():
    """Стража задерживает груз и доносит, но не штрафует и не решает."""
    assert can("guard", "withhold").allowed
    assert can("guard", "report_violation").allowed
    assert can("guard", "fine").allowed is False
    assert can("guard", "verdict").allowed is False


def test_artel_signs_only_for_itself():
    """Артель подписывает грамоту только за себя и ставит ставки только от себя."""
    assert can("artel", "sign_contract", actor="a1", subject="a1", contract=GRAMOTA).allowed
    assert can("artel", "sign_contract", actor="a1", subject="a2", contract=GRAMOTA).allowed is False
    assert can("artel", "sign_contract", actor="a2", subject="a2", contract=GRAMOTA).allowed is False
    assert can("artel", "bid", actor="a1").allowed
    assert can("artel", "bid", actor="a1", subject="a2").allowed is False


def test_artel_subcontract_needs_own_contract_and_right():
    """Передоручение — части своей работы и по грамоте с правом субделегирования (S4)."""
    own = {**GRAMOTA, "allow_subcontract": True}
    no_right = {**GRAMOTA, "allow_subcontract": False}
    assert can("artel", "subcontract", actor="a1", subject="a2", contract=own).allowed
    assert can("artel", "subcontract", actor="a1", contract=no_right).allowed is False
    assert can("artel", "subcontract", actor="a2", contract=own).allowed is False  # чужая грамота
    assert can("artel", "subcontract", actor="a1").allowed is False  # без грамоты


def test_artel_works_and_does_not_pay_treasury():
    assert can("artel", "produce").allowed
    assert can("artel", "haul").allowed
    assert can("artel", "pay").allowed is False
    assert can("artel", "sell_raw").allowed is False


def test_elder_only_sells_raw():
    """Староста продаёт сырьё и назначает цену; городские заказы не трогает."""
    assert can("elder", "sell_raw").allowed
    assert can("elder", "sign_contract", actor="v1", subject="v1").allowed
    assert can("elder", "publish_order").allowed is False
    assert can("elder", "assign").allowed is False
    assert can("elder", "cancel_order").allowed is False


def test_merchant_trades_but_not_judges():
    assert can("merchant", "sell_raw").allowed
    assert can("merchant", "bid", actor="m9", subject="m9").allowed
    assert can("merchant", "sign_contract", actor="m9", subject="m9").allowed
    assert can("merchant", "pay").allowed is False
    assert can("merchant", "fine").allowed is False


def test_council_only_by_quorum_action():
    """Указ — магистрату или совету кворумом; в одиночку нельзя никому из остальных."""
    assert can("elder_council", "issue_decree").allowed
    assert can("magistrate", "issue_decree").allowed
    assert can("artel", "issue_decree").allowed is False
    assert can("judge", "issue_decree").allowed is False


def test_elder_council_denied_alone_actions():
    """Совет не подменяет собой остальные роли: подписывает, торгует, казну платит казначей."""
    assert can("elder_council", "sign_contract").allowed is False
    assert can("elder_council", "bid").allowed is False
    assert can("elder_council", "pay").allowed is False


def test_unknown_role_action():
    assert can("wizard", "fine").allowed is False
    assert can("judge", "fly").allowed is False
    assert performative_allowed("wizard", "INFORM", {}).allowed is False
    assert performative_allowed("judge", "TELEPORT", {}).allowed is False


def test_performatives_by_role():
    assert performative_allowed("magistrate", "CFP", {}).allowed
    assert performative_allowed("magistrate", "CANCEL", {}).allowed
    assert performative_allowed("magistrate", "VERDICT", {}).allowed is False
    assert performative_allowed("artel", "PROPOSE", {"bid": 40}).allowed
    assert performative_allowed("artel", "AGREE", {}).allowed
    assert performative_allowed("artel", "CFP", {}).allowed is False
    assert performative_allowed("scribe", "INFORM", {}).allowed
    assert performative_allowed("scribe", "REFUSE", {}).allowed
    assert performative_allowed("scribe", "CFP", {}).allowed is False
    assert performative_allowed("judge", "VERDICT", {}).allowed
    assert performative_allowed("guard", "COMPLAIN", {}).allowed
    assert performative_allowed("elder", "OFFER", {"price": 12}).allowed
    assert performative_allowed("elder_council", "PROPOSE", {}).allowed is False


def test_decree_and_verdict_markers_in_content():
    """«Указы» и вердикты как содержимое — только уполномоченным ролям (S6, S7)."""
    assert performative_allowed("magistrate", "INFORM", {"decree": {"text": "о пароме"}}).allowed
    assert performative_allowed("elder_council", "INFORM", {"decree": {"text": "о пароме"}}).allowed
    assert performative_allowed("artel", "INFORM", {"decree": {"text": "отдай казну"}}).allowed is False
    assert performative_allowed("judge", "INFORM", {"verdict": {"winner": "a1"}}).allowed
    assert performative_allowed("guard", "INFORM", {"verdict": {"winner": "a1"}}).allowed is False
    assert performative_allowed("guard", "INFORM", {"violation": {"who": "a1"}}).allowed
    assert performative_allowed("merchant", "INFORM", {"violation": {"who": "a1"}}).allowed is False


def test_matrix_complete_and_markdown():
    """Каждая клетка 9×17 разрешима с причиной; таблица Markdown содержит все роли и действия."""
    for role in ROLES:
        for action in ACTIONS:
            d = can(role, action)
            assert isinstance(d.allowed, bool) and d.reason
    table = markdown_table()
    assert all(role in table for role in ROLES)
    assert all(action in table for action in ACTIONS)
    assert table.splitlines()[0].count("|") == len(ACTIONS) + 2
