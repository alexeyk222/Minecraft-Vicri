"""Переговоры (ЛР3): доли Рубинштейна, стратегии, протокол, LLM-обёртка."""
import math
from types import SimpleNamespace

from izumrudsk.config import load_scenario
from izumrudsk.sim import Simulation
from izumrudsk.mechanisms.conflict.negotiation import (
    ConcedingBuyer,
    ConcedingSeller,
    EquilibriumBuyer,
    EquilibriumSeller,
    NegotiationClient,
    NegotiationServer,
    StubbornBuyer,
    StubbornSeller,
    equilibrium_price,
    rubinstein_share,
    make_buyer_strategy,
    make_seller_strategy,
)
from izumrudsk.mechanisms.conflict.llm_negotiator import LLMNegotiator


def msg(perf, content, conv="nego|a|e|1", sender="a"):
    return SimpleNamespace(performative=perf, content=content, conversation_id=conv, sender=sender,
                           t_sent=0)


def talk(v, r, db, ds, buyer, seller, k=8, limit=40):
    """Прогон торга по правилам протокола без шины (быстрые сообщения)."""
    client = NegotiationClient("nego|a|e|1", "e", "grain", 10, buyer, v, r, db, ds, k, 0)
    server = NegotiationServer(seller, ds, db, k)
    out = None
    for _ in range(limit):
        to, perf, content = client.open_offer()
        reply = server.on_offer(msg(perf, content), r, v)
        m = msg(reply[1], reply[2])
        nxt = client.on_reply(m)
        if client.state in ("deal", "fail"):
            out = (client.state, client.deal_price, client.round)
            break
        for _ in range(limit):
            reply = server.on_accept(msg(nxt[1], nxt[2]), r, v) if nxt[1] == "ACCEPT" \
                else server.on_offer(msg(nxt[1], nxt[2]), r, v)
            m = msg(reply[1], reply[2])
            nxt = client.on_reply(m)
            if client.state in ("deal", "fail"):
                out = (client.state, client.deal_price, client.round)
                break
        if out:
            break
    return out if out else (client.state, client.deal_price, client.round)


def test_rubinstein_share_known():
    assert abs(rubinstein_share(0.9, 0.9) - 0.1 / 0.19) < 1e-12
    assert abs(rubinstein_share(1.0, 0.5) - 1.0) < 1e-12  # δ₁=1: предлагающий забирает весь излишек
    assert rubinstein_share(0.5, 1.0) == 0.0  # δ₂=1: отвечающий ждёт до бесконечности


def test_equilibrium_price_theory():
    # покупатель предлагает продавцу дисконтированную долю ответчика
    p = equilibrium_price(100, 40, 0.9, 0.8)
    assert abs(p - (40 + 0.8 * 0.1 / (1 - 0.72) * 60)) < 1e-9


def test_equilibrium_vs_equilibrium_deals_in_first_round():
    """Требование задачи: два равновесных игрока соглашаются в первом раунде на теоретической доле."""
    for db, ds in ((0.9, 0.9), (0.8, 0.95), (0.6, 0.7)):
        state, price, rounds = talk(100, 40, db, ds, EquilibriumBuyer(), EquilibriumSeller())
        theory = equilibrium_price(100, 40, db, ds)
        assert state == "deal", (db, ds, state)
        assert rounds == 0
        assert abs(price - round(theory)) <= 1


def test_stubborn_vs_stubborn_no_deal():
    state, price, _ = talk(100, 40, 0.9, 0.9, StubbornBuyer(), StubbornSeller())
    assert state == "fail" and price is None


def test_conceding_vs_stubborn_deals_near_seller_demand():
    state, price, _ = talk(100, 10, 0.9, 0.9, ConcedingBuyer(), StubbornSeller())
    assert state == "deal"
    assert 10 < price <= 100  # упрямый продавец получает своё, но не выше оценки покупателя


def test_equilibrium_buyer_against_conceding_seller():
    state, price, rounds = talk(100, 20, 0.9, 0.9, EquilibriumBuyer(), ConcedingSeller())
    assert state == "deal"
    assert 20 <= price <= 100 and rounds <= 8


def test_strategy_factories():
    assert make_buyer_strategy("equilibrium").name == "equilibrium"
    assert make_seller_strategy("stubborn").name == "stubborn"
    assert isinstance(make_buyer_strategy("llm"), LLMNegotiator)
    try:
        make_buyer_strategy("nope")
        raise AssertionError("должна быть ошибка")
    except ValueError:
        pass


def test_llm_negotiator_validates_and_falls_back():
    fb = EquilibriumBuyer()
    s = LLMNegotiator(buyer=True, fallback=fb, llm_call=lambda ctx: {"action": "offer", "price": 999})
    ctx = {"round": 0, "v": 100, "r": 40, "delta_self": 0.9, "delta_other": 0.9, "K": 4}
    assert s.open(ctx) == fb.open(ctx)  # цена вне диапазона → правило
    assert s.fallbacks == 1
    s = LLMNegotiator(buyer=True, fallback=fb, llm_call=lambda ctx: {"action": "offer", "price": 50})
    assert s.open(ctx) == 50 and s.fallbacks == 0
    s = LLMNegotiator(buyer=True, fallback=fb, llm_call=lambda ctx: {"answer": "пойдёт"})
    assert s.open(ctx) == fb.open(ctx) and s.fallbacks == 1


def test_llm_negotiator_callbacks_record_and_say():
    """Колбэки трассы: запись llm_call и реплика say у прошедших проверку ответов."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from izumrudsk.llm import LLMClient, set_default_client
    from test_llm_client import FakeTransport, vertex_body

    records, answers = [], []
    s = LLMNegotiator(buyer=True, fallback=EquilibriumBuyer())
    s.on_record = records.append
    s.on_answer = lambda kind, vars_, ans: answers.append((kind, ans))
    tr = FakeTransport((200, vertex_body('{"action": "offer", "price": 50, "say": "даю пятьдесят"}')))
    set_default_client(LLMClient("vertex", "m", project="p", transport=tr,
                                 sleep=lambda x: None, token_provider=lambda: "t"))
    try:
        ctx = {"round": 0, "v": 100, "r": 40, "delta_self": 0.9, "delta_other": 0.9,
               "K": 4, "conv": "nego|a1|e|1"}
        assert s.open(ctx) == 50  # цена в диапазоне — принимается
    finally:
        set_default_client(None)
    assert len(records) == 1 and records[0]["role"] == "artel_negotiator"
    assert records[0]["outcome"] == "llm" and records[0]["prompt"] == "negotiate"
    assert answers == [("open", {"action": "offer", "price": 50, "say": "даю пятьдесят"})]

    # отклонённый проверкой кода ответ: on_record есть, on_answer не вызывается
    answers.clear()
    tr2 = FakeTransport((200, vertex_body('{"action": "offer", "price": 999}')))
    s2 = LLMNegotiator(buyer=True, fallback=EquilibriumBuyer())
    s2.on_record = records.append
    s2.on_answer = lambda kind, vars_, ans: answers.append((kind, ans))
    set_default_client(LLMClient("vertex", "m", project="p", transport=tr2,
                                 sleep=lambda x: None, token_provider=lambda: "t"))
    try:
        ctx = {"round": 0, "v": 100, "r": 40, "delta_self": 0.9, "delta_other": 0.9,
               "K": 4, "conv": "nego|a1|e|1"}
        assert s2.open(ctx) == EquilibriumBuyer().open(ctx)
    finally:
        set_default_client(None)
    assert records[-1]["check"] == "constraint" and records[-1]["outcome"] == "fallback"
    assert answers == []


def test_seller_llm_renders_prompt_and_answers():
    """Продавец-LLM через настоящий decide(): промпт рендерится (valuation есть у обеих сторон),
    ответ доходит до проверки кода, а не падает на build_messages."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from izumrudsk.llm import LLMClient, set_default_client
    from test_llm_client import FakeTransport, vertex_body

    records = []
    s = LLMNegotiator(buyer=False, fallback=EquilibriumSeller())
    s.on_record = records.append
    tr = FakeTransport((200, vertex_body('{"action": "accept", "say": "по рукам"}')))
    set_default_client(LLMClient("vertex", "m", project="p", transport=tr,
                                 sleep=lambda x: None, token_provider=lambda: "t"))
    try:
        ctx = {"round": 0, "v": 3, "r": 1, "delta_self": 0.9, "delta_other": 0.8,
               "K": 3, "conv": "nego|a1|e|1"}
        assert s.respond(ctx, 2) is True
        # у ответа модели нет цены → код берёт значение правиловой стратегии
        assert s.counter(ctx, 2) == EquilibriumSeller().counter(ctx, 2)
        assert records[0]["check"] == "ok" and records[0]["outcome"] == "llm"
    finally:
        set_default_client(None)
    assert not [r for r in records if r["check"] == "prompt"], "промпт продавца не рендерится"


# --- предмет торга — партия; allowed_actions в промпте ---


def test_lot_plan_scaling_and_cap():
    """party ≤ 1 — прежний торг за единицу; party > 1 — цены за весь лот, излишек целый."""
    from izumrudsk.mechanisms.conflict.negotiation import lot_plan

    assert lot_plan(1, 6, 3, 1) == (6, 3, 1, 0)
    assert lot_plan(0, 6, 3, 1) == (6, 3, 1, 0)
    assert lot_plan(20, 6, 3, 1) == (20, 60, 20, 20)
    assert lot_plan(20, 20, 3, 1, cap=8) == (8, 24, 8, 8)
    _, v, r, _ = lot_plan(20, 6, 3, 1)
    assert v - r >= 20  # излишек ≥ 20 шагов целочисленной сетки цен


def test_party_protocol_price_follows_rubinstein_on_delta_grid():
    """При излишке 60 ≥ 20 шагов сделка в раунде 0 точно по формуле Рубинштейна для всей сетки δ."""
    import math

    deltas = [0.6, 0.8, 0.9, 0.95]
    for db in deltas:
        for ds in deltas:
            state, price, rounds = talk(100, 40, db, ds, EquilibriumBuyer(), EquilibriumSeller())
            theory = equilibrium_price(100, 40, db, ds)
            assert state == "deal" and rounds == 0, (db, ds, state, rounds)
            assert price == min(100, math.ceil(theory)), (db, ds, price, theory)


def test_party_sim_deals_units_and_integer_money():
    """famine с партией 20: сделки идут, в событиях units/total, деньги целые и сохраняются."""
    res = Simulation(load_scenario("scenarios/famine.json", {
        "conflict.negotiation.enabled": True,
        "conflict.negotiation.party": 20,
        "villages.stock0": 150,
        "villages.cap": 300,
    }), "cnp", 1).run()
    deals = [e for e in res.events if e.get("what") in ("neg_deal", "neg_deal_artel")]
    assert len(deals) >= 3, "партийных сделок нет"
    for e in deals:
        assert e["units"] == 20
        assert e["total"] == round(e["price"] * 20, 2)
        assert 1.0 <= e["price"] / e["theory"] <= 1.06  # ceil теоретической цены партии
    snaps = [e for e in res.events if e["kind"] == "snapshot"]
    assert len({s["money_total"] for s in snaps}) == 1  # деньги сохраняются
    assert all(isinstance(v, int) for s in snaps for v in s["wallets"].values())


def test_llm_negotiator_passes_allowed_actions():
    """Код передаёт в промпт allowed_actions шага: offer на ход, accept/reject на ответ."""
    seen = {}

    def fake_call(variables):
        seen.update(variables)
        offer = variables["allowed_actions"] == ["offer"]
        return {"action": "offer" if offer else "accept", "price": 50}

    s = LLMNegotiator(buyer=True, fallback=EquilibriumBuyer(), llm_call=fake_call)
    ctx = {"round": 1, "v": 100, "r": 40, "delta_self": 0.9, "delta_other": 0.9, "K": 3,
           "conv": "nego|a|e|1", "units": 20}
    assert s.respond(ctx, 50) is True
    assert seen["allowed_actions"] == ["accept", "reject"]
    assert s.open(ctx) == 50  # оффер принято: цена в диапазоне
    assert seen["allowed_actions"] == ["offer"] and seen["units"] == 20


def test_allowed_actions_reach_rendered_prompt_via_transport():
    """Подставной транспорт: список разрешённых действий доходит до текста промпта."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from izumrudsk.llm import LLMClient, set_default_client
    from test_llm_client import FakeTransport, vertex_body

    tr = FakeTransport((200, vertex_body('{"action": "accept", "say": "ок"}')))
    set_default_client(LLMClient("vertex", "m", project="p", transport=tr,
                                 sleep=lambda x: None, token_provider=lambda: "t"))
    s = LLMNegotiator(buyer=True, fallback=EquilibriumBuyer())
    try:
        ctx = {"round": 0, "v": 100, "r": 40, "delta_self": 0.9, "delta_other": 0.9,
               "K": 3, "conv": "nego|a1|e|1", "units": 20}
        assert s.respond(ctx, 50) is True
    finally:
        set_default_client(None)
    body = tr.calls[0]["body"]
    text = body["systemInstruction"]["parts"][0]["text"] + "\n" + body["contents"][0]["parts"][0]["text"]
    assert "allowed_actions" in text
    assert '["accept", "reject"]' in text  # список из кода, не перечисление всех действий
    assert '{"action": "accept", "say": "По рукам."}' in text  # пример ответа в промпте
