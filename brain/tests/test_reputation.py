"""Репутация (ЛР3): бета-модель, забывание, центральный реестр и слухи, допуск к заказам."""
from types import SimpleNamespace

from izumrudsk.config import load_scenario
from izumrudsk.mechanisms.allocation.central import CentralManager
from izumrudsk.mechanisms.allocation.cnp import AuctionManager
from izumrudsk.mechanisms.allocation.vickrey import VickreyManager
from izumrudsk.mechanisms.conflict.reputation import (
    CentralLedger,
    GossipLedger,
    beta_e,
    gossip_weight,
    price_factor,
)
from izumrudsk.sim import Simulation


def test_beta_known_values():
    assert abs(beta_e(0, 0) - 0.5) < 1e-12
    assert abs(beta_e(3, 1) - 4 / 6) < 1e-12
    assert beta_e(10, 0) > beta_e(5, 0) > beta_e(0, 0) > beta_e(0, 5)


def test_decay_forgets():
    st = GossipLedger(0.5)
    st.observe("a1", True)
    st.observe("a1", True)
    e0 = st.e("a1")
    st.decay()
    assert st.e("a1") < e0  # старые успехи забываются
    for _ in range(60):
        st.decay()
    assert "a1" not in st.rec  # исчезнувшие записи удаляются


def test_central_and_gossip_same_interface():
    for store in (CentralLedger(0.1), GossipLedger(0.1)):
        store.observe("a1", True)
        assert 0 < store.e("a1") < 1
        recs = store.take_records(4)
        assert recs and recs[0]["subject"] == "a1"
        other = GossipLedger(0.1)
        other.merge(recs, 0.5)
        assert other.e("a1") > 0.5  # половина записей свидетеля с успехом поднимает оценку


def test_gossip_weight_from_receiver_view():
    recv = GossipLedger(0.1)
    recv.observe("w1", False)  # свидетель с плохой репутацией
    recv.observe("w2", True)
    assert gossip_weight(recv, "w1") < gossip_weight(recv, "w2")
    assert gossip_weight(recv, "w1") >= 0.05  # зажим снизу, чтобы не терялась связь


def test_central_cuts_off_opportunists():
    sc = load_scenario("scenarios/famine.json", {
        "conflict.reputation.mode": "central",
        "conflict.opportunists": 0.4,
    })
    sim = Simulation(sc, "cnp", 1)
    res = sim.run()
    m = res.metrics
    assert m.get("cutoff_tick", 10 ** 6) < sim.scenario.t_end  # отсечение началось до конца прогона
    assert m.get("cutoff_share", 0) >= 0.4  # провинившиеся оппортунисты отсечены
    blocks = [e for e in res.events if e.get("what") == "rep_block"]
    assert blocks  # недопуск виден в трассе


def test_reputation_off_no_blocks():
    sc = load_scenario("scenarios/famine.json", {"conflict.opportunists": 0.4})
    res = Simulation(sc, "cnp", 3).run()
    assert not [e for e in res.events if e.get("what") == "rep_block"]


def test_gossip_mode_passes_rumors():
    sc = load_scenario("scenarios/famine.json", {
        "conflict.reputation.mode": "gossip",
        "conflict.opportunists": 0.4,
        "conflict.reputation.p_gossip": 1.0,
    })
    sim = Simulation(sc, "cnp", 3)
    res = sim.run()
    rumors = [e for e in res.events if e["kind"] == "msg_sent" and e["perf"] == "RUMOR"]
    assert rumors  # слухи ходят по шине и считаются сообщениями
    assert sim.gossip["magistrate"].rec  # у магистрата есть записи о нарушителях
    m = res.metrics
    assert "cutoff_tick" in m


# --- режим use='price': делить цену на E при сравнении ставок ---

def _manager(cls, e_of):
    """Менеджер аукциона с подставной репутацией (без полной симуляции)."""
    e_fn = e_of if callable(e_of) else (lambda a, d=e_of: d[a])
    sim = SimpleNamespace(bus=SimpleNamespace(max_delay=3), rep_mode="central",
                          rep_cfg={"use": "price", "e_min": 0.45}, rep_e=e_fn)
    agent = SimpleNamespace(sim=sim)
    mech = SimpleNamespace(params={})
    return cls(mech, agent)


def _order(deadline=50, ceiling=200):
    return SimpleNamespace(id="o1", deadline=deadline, ceiling=ceiling)


def test_price_factor_modes():
    sim = SimpleNamespace(rep_mode="central", rep_cfg={"use": "price"}, rep_e=lambda a: 0.5)
    assert price_factor(sim, "a1") == 2.0
    sim = SimpleNamespace(rep_mode="central", rep_cfg={"use": "access"}, rep_e=lambda a: 0.5)
    assert price_factor(sim, "a1") == 1.0
    sim = SimpleNamespace(rep_mode="off", rep_cfg={"use": "price"}, rep_e=lambda a: 0.1)
    assert price_factor(sim, "a1") == 1.0


def test_cnp_choose_divides_price_by_reputation():
    m = _manager(AuctionManager, {"a1": 0.5, "a2": 1.0})  # a1 нарушитель, a2 честный
    st = {"order": _order(), "R": 100,
          "bids": {"a1": {"price": 40, "eta": 10}, "a2": {"price": 60, "eta": 10}}}
    # a1 дешевле, но 40/0.5 = 80 > 60/1.0 — побеждает честная артель; платит свою цену
    assert m.choose(st) == ("a2", 60)
    st["bids"]["a1"]["price"] = 20  # 20/0.5 = 40 < 60 — уже выгоднее
    assert m.choose(st) == ("a1", 20)
    m = _manager(AuctionManager, lambda a: 1.0)
    st = {"order": _order(), "R": 100, "bids": {"a1": {"price": 40, "eta": 10}}}
    assert m.choose(st) == ("a1", 40)  # один заявщик — платят его цену


def test_vickrey_choose_reputation_winner_pays_second_bid():
    m = _manager(VickreyManager, {"a1": 0.5, "a2": 1.0})  # a1 нарушитель: фактор 1/E = 2
    st = {"order": _order(), "R": 100, "bids": {"a1": {"bid": 40}, "a2": {"bid": 41}}}
    # эффективные 80 против 41 — выигрывает a2; платит вторую заявку 40
    assert m.choose(st) == ("a2", 40)
    st["bids"] = {"a1": {"bid": 30}, "a2": {"bid": 70}}
    # 60 против 70 — побеждает дешёвая заявка нарушителя a1; вторая заявка 70 выше его
    # ставки, выплата ограничена ставкой победителя
    assert m.choose(st) == ("a1", 30)
    st["bids"] = {"a1": {"bid": 45}, "a2": {"bid": 90}}
    # 90 против 90 при равенстве эффективных цен: ключ (eff, bid, id) выбирает a1
    assert m.choose(st) == ("a1", 45)
    st["bids"] = {"a1": {"bid": 85}, "a2": {"bid": 90}}
    # 170 против 90 — репутация вытесняет нарушителя: побеждает a2
    assert m.choose(st) == ("a2", 85)


def test_central_matrix_divides_cost_by_reputation():
    m = _manager(CentralManager, {"a1": 0.5, "a2": 1.0})
    o = _order(deadline=100)
    replies = {"a1": {"est": {"o1": [40, 10, 10]}}, "a2": {"est": {"o1": [60, 10, 10]}}}
    cols, matrix = m.build_matrix([o], replies)
    assert [c[0] for c in cols] == ["a1", "a1", "a2", "a2"]  # до q=2 слотов на артель
    # cost/E: 40/0.5 = 80 против 60 — матрица различает репутацию, без неё было бы 40 против 60
    assert matrix[0][0] == 80 and abs(matrix[0][2] - 60) < 1e-9


def test_price_mode_starves_without_banning():
    """Режим цены/E не отстраняет, но оппортунисты получают меньше заказов."""
    sc = load_scenario("scenarios/famine.json", {
        "conflict.reputation.mode": "central",
        "conflict.reputation.use": "price",
        "conflict.opportunists": 0.5,
        "days": 8,
    })
    sim = Simulation(sc, "cnp", 1)
    res = sim.run()
    assert not [e for e in res.events if e.get("what") == "rep_block"]  # недопуска нет
    m = res.metrics
    assert "opp_order_share" in m and 0 <= m["opp_order_share"] < 1
    assert m["cutoff_share"] == 0  # никого не отсекают — вытеснение ценой
    # у оппортунистов репутация ниже, чем у честных артелей
    e_opp = min(sim.rep_e(a) for a in sim.opportunists)
    e_honest = max(sim.rep_e(a) for a in sim.artels if a.id not in sim.opportunists)
    assert e_opp < e_honest
