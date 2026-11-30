"""Торги Викри: платят вторую цену; один участник — потолок R."""
from izumrudsk.mechanisms.allocation.vickrey import vickrey_outcome
from izumrudsk.model import ACCEPT, PROPOSE


def test_second_price():
    assert vickrey_outcome({"a1": 40, "a2": 55, "a3": 47}, 100) == ("a1", 47)


def test_single_bidder_pays_ceiling():
    assert vickrey_outcome({"a2": 30}, 80) == ("a2", 80)


def test_ties_and_ceiling():
    assert vickrey_outcome({"b": 40, "a": 40}, 100) == ("a", 40)
    assert vickrey_outcome({"a": 120, "b": 70}, 100) == ("b", 100)  # ставка выше R не участвует
    assert vickrey_outcome({"a": 120}, 100) is None
    assert vickrey_outcome({}, 100) is None


def test_trace_prices_are_second_bids(fair_runs):
    """В трассе прогона: цена ACCEPT = вторая ставка разговора (или R при одной ставке)."""
    ev = fair_runs["vickrey"].events
    bids, ceilings, accepts = {}, {}, {}
    for e in ev:
        if e["kind"] != "msg_sent":
            continue
        if e["perf"] == "CFP":
            ceilings[e["conv"]] = e["content"]["order"]["R"]
        elif e["perf"] == PROPOSE:
            bids.setdefault(e["conv"], {})[e["sender"]] = e["content"]["bid"]
        elif e["perf"] == ACCEPT:
            accepts[e["conv"]] = (e["receiver"], e["content"]["price"])
    assert accepts, "ни одного награждения"
    for conv, (winner, price) in accepts.items():
        b = bids[conv]
        assert winner == min(b, key=lambda a: (b[a], a))
        ordered = sorted(v for v in b.values() if v <= ceilings[conv])
        expected = ordered[1] if len(ordered) > 1 else ceilings[conv]
        assert price == expected
        assert price >= b[winner]
