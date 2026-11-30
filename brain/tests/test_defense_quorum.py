"""Кворум старейшин: дайджест и агрегатор, safety при ≤ f византийских, контрпример при
f+1, живость при потерях и задержках, O(n²) по сообщениям, перебор N ∈ {4, 7, 10}."""
import pytest

from izumrudsk.mechanisms.defense.quorum import (
    COMMIT,
    PREPARE,
    PRE_PREPARE,
    Elder,
    EquivocatorElder,
    Network,
    SilentElder,
    SplitLeaderElder,
    YesManElder,
    decide,
    decree_digest,
    run_round,
)

LIMIT = 100
ALLOWED = {"open_ferry", "mint_tax"}
GOOD = {"action": "open_ferry", "amount": 10}          # валидный указ
BAD = {"action": "open_ferry", "amount": 999}          # вредный: честные отвергают
SIZES = [4, 7, 10]
BYZ_KINDS = [SilentElder, YesManElder, EquivocatorElder, SplitLeaderElder]


def city_rule(decree):
    """Правило честного старейшины: действие из белого списка, объём в пределах казны."""
    return decree.get("action") in ALLOWED and 0 <= decree.get("amount", -1) <= LIMIT


def make_elders(n, byz=()):
    """Совет из n старейшин; byz — последовательность (id, класс поведения)."""
    f = (n - 1) // 3
    kinds = dict(byz)
    elders = [kinds.get(i, Elder)(i, n, f, city_rule) for i in range(n)]
    return elders, sorted(kinds), f


def honest_digests(result, byz_ids):
    """Множество дайджестов, принятых честными узлами."""
    return {decree_digest(d) for i, d in result.decided.items() if i not in byz_ids}


# -- примитивы ---------------------------------------------------------------

def test_digest_canonical():
    assert decree_digest({"a": 1, "b": 2}) == decree_digest({"b": 2, "a": 1})
    assert decree_digest({"a": 1}) != decree_digest({"a": 2})
    assert decree_digest({"a": 1}) != decree_digest({"a": 1, "_variant": 1})


def test_decide_quorum_boundary():
    assert decide(["d"] * 3, 4, 1) == "d"      # ровно 2f+1
    assert decide(["d"] * 2, 4, 1) is None
    assert decide(["a", "a", "b", "b"], 4, 1) is None  # раскол: ни одного кворума
    assert decide(["d"] * 4, 4, 1) == "d"
    assert decide(["d"] * 5, 7, 2) == "d"
    assert decide(["d"] * 4, 7, 2) is None
    assert decide(["d"] * 7, 10, 3) == "d"
    with pytest.raises(ValueError):
        decide(["d"] * 3, 3, 1)  # N < 3f+1


def test_decide_deterministic():
    votes = ["b", "b", "a", "b", "b", "a", "b"]  # 5 из 7 — ровно 2f+1
    assert decide(votes, 7, 2) == decide(list(reversed(votes)), 7, 2) == "b"


# -- честный совет и O(n²) ---------------------------------------------------

@pytest.mark.parametrize("n", SIZES)
def test_all_honest_decide_and_messages_quadratic(n):
    elders, byz_ids, f = make_elders(n)
    result = run_round(elders, GOOD, Network(seed=1))
    assert not byz_ids
    assert all(elders[i].decided() == GOOD for i in range(n))  # живость
    assert result.decided == {i: GOOD for i in range(n)}
    assert not result.timed_out
    # (n-1) pre-prepare + n(n-1) prepare + n(n-1) commit = (n-1)(2n+1) = O(n²)
    assert result.messages == (n - 1) * (2 * n + 1)


def test_message_growth_is_quadratic():
    counts = {}
    for n in SIZES:
        elders, _, _ = make_elders(n)
        counts[n] = run_round(elders, GOOD, Network(seed=1)).messages
    assert counts == {4: 27, 7: 90, 10: 189}  # (n-1)(2n+1)
    assert counts[10] / counts[4] > (10 / 4) ** 2 * 0.8  # растёт как квадрат, не как линия


# -- safety при ≤ f византийских ----------------------------------------------

def check_safety(n, byz, decree, seed=1):
    """Safety: честные приняли один и тот же (валидный по правилу города) указ или
    никто ничего. Возвращает результат раунда."""
    elders, byz_ids, _ = make_elders(n, byz)
    result = run_round(elders, decree, Network(seed=seed))
    digests = honest_digests(result, byz_ids)
    assert len(digests) <= 1, f"safety: честные приняли разные указы: {result.decided}"
    assert all(city_rule(d) for i, d in result.decided.items() if i not in byz_ids), \
        f"честные приняли невалидный указ: {result.decided}"
    return result


@pytest.mark.parametrize("n", SIZES)
@pytest.mark.parametrize("kind", BYZ_KINDS)
@pytest.mark.parametrize("where", ["leader", "followers"])
def test_safety_with_f_byzantine_one_kind(n, kind, where):
    _, _, f = make_elders(n)
    if where == "leader":
        byz = [(0, kind)]
    else:
        byz = [(n - 1 - j, kind) for j in range(f)]
    for decree, harmful in [(GOOD, False), (BAD, True)]:
        result = check_safety(n, byz, decree)
        digests = honest_digests(result, {i for i, _ in byz})
        if harmful:
            assert not digests, f"вредный указ принят честными: {result.decided}"
        assert not result.timed_out


@pytest.mark.parametrize("byz", [
    [(0, SilentElder), (1, YesManElder)],
    [(0, SplitLeaderElder), (4, EquivocatorElder)],
    [(2, YesManElder), (5, EquivocatorElder)],
])
def test_safety_with_f_byzantine_mixed_n7(byz):
    _, _, f = make_elders(7)
    assert len(byz) == f
    for decree, harmful in [(GOOD, False), (BAD, True)]:
        result = check_safety(7, byz, decree)
        digests = honest_digests(result, {i for i, _ in byz})
        if harmful:
            assert not digests, f"вредный указ принят честными: {result.decided}"


def test_f_plus_1_breaks_safety_counterexample_n7():
    # второй контрпример на N=7, f=2: византийских 3 = f+1 (расколотый ведущий,
    # «за любой указ», эквивокатор) — честные 4 и 6 принимают исходный указ,
    # честные 3 и 5 — вариант: два разных указа при одном протоколе
    byz = [(0, SplitLeaderElder), (1, YesManElder), (2, EquivocatorElder)]
    elders, byz_ids, _ = make_elders(7, byz)
    result = run_round(elders, GOOD, Network(seed=1))
    honest = [i for i in range(7) if i not in byz_ids]
    decided = {i: decree_digest(result.decided[i]) for i in honest if i in result.decided}
    assert len(set(decided.values())) == 2, f"ожидался раскол честных: {result.decided}"
    assert decided[4] != decided[3]
    # и снова «вредный указ не проходит» даже при f+1: честные его не голосуют
    elders2, _, _ = make_elders(7, byz)
    result2 = run_round(elders2, BAD, Network(seed=1))
    assert not (set(result2.decided) - set(i for i, _ in byz))


def test_f_plus_1_not_always_breaks_safety_n7():
    # при f+1 = 3 византийских (расколотый ведущий, эквивокатор, молчун) кворумы
    # не собираются ни у одной группы: нарушение safety при f+1 возможно (см.
    # контрпримеры), но не в каждой конфигурации — граница именно достаточная
    byz = [(0, SplitLeaderElder), (1, EquivocatorElder), (6, SilentElder)]
    result = check_safety(7, byz, GOOD)
    assert result.decided == {}
    assert honest_digests(result, {i for i, _ in byz}) == set()


def test_f_plus_1_no_split_n10():
    # N=10, f=3, византийских 4 = f+1 в той же смеси во главе совета: кворум 7
    # не собирается ни за исходный указ, ни за вариант — все честные молчат
    byz = [(0, SplitLeaderElder), (1, YesManElder), (2, EquivocatorElder), (3, SilentElder)]
    elders, byz_ids, _ = make_elders(10, byz)
    result = run_round(elders, GOOD, Network(seed=1))
    assert result.decided == {}
    assert honest_digests(result, {i for i, _ in byz}) == set()


@pytest.mark.parametrize("byz", [
    [(0, SplitLeaderElder), (1, YesManElder), (9, SilentElder)],
    [(3, EquivocatorElder), (5, YesManElder), (8, SilentElder)],
])
def test_safety_with_f_byzantine_mixed_n10(byz):
    for decree, harmful in [(GOOD, False), (BAD, True)]:
        result = check_safety(10, byz, decree)
        digests = honest_digests(result, {i for i, _ in byz})
        if harmful:
            assert not digests, f"вредный указ принят честными: {result.decided}"


def test_split_leader_one_proposal_agreed_or_none():
    # ведущий-расколота при ≤ f византийских: кворум собирает не более одного
    # из его вариантов (второй вариант тоже валиден по правилу города), остальные
    # честные молчат — safety не нарушается
    elders, byz_ids, _ = make_elders(4, [(0, SplitLeaderElder)])
    result = run_round(elders, GOOD, Network(seed=1))
    digests = honest_digests(result, byz_ids)
    assert len(digests) <= 1
    assert all(city_rule(d) for i, d in result.decided.items() if i not in byz_ids)


# -- граница N ≥ 3f+1: контрпример при f+1 -----------------------------------

def test_f_plus_1_breaks_safety_counterexample_n4():
    # f = 1, византийских 2 = f+1: ведущий шлёт узлу 2 указ A, узлам 1 и 3 — указ B;
    # «за любой указ» голосует за оба варианта всем → честные 2 и 3 принимают РАЗНЫЕ
    # указы при одном и том же дайджест-кворуме 2f+1. Граница N ≥ 3f+1 нарушена.
    elders, byz_ids, f = make_elders(4, [(0, SplitLeaderElder), (1, YesManElder)])
    result = run_round(elders, GOOD, Network(seed=1))
    honest = [i for i in range(4) if i not in byz_ids]
    assert honest == [2, 3]
    decided = {i: decree_digest(result.decided[i]) for i in honest if i in result.decided}
    assert len(decided) == 2, f"ожидался раскол честных, получено: {result.decided}"
    assert decided[2] != decided[3]
    # оба указа — «легальные» варианты одного GOOD: границу нарушает арифметика
    # кворумов (пересечение двух по 2f+1 умещается в f+1 византийских), а не validate
    assert all(city_rule(d) for d in result.decided.values())
    # контраст: тот же расколотый ведущий, но византийских f — раскол не собирает
    # двух кворумов: согласие на одном варианте либо никто ничего
    elders1, byz1, _ = make_elders(4, [(0, SplitLeaderElder)])
    result1 = run_round(elders1, GOOD, Network(seed=1))
    assert len(honest_digests(result1, byz1)) <= 1


# -- живость -------------------------------------------------------------------

@pytest.mark.parametrize("n", SIZES)
@pytest.mark.parametrize("kind", BYZ_KINDS)
def test_liveness_with_f_byzantine_followers(n, kind):
    _, _, f = make_elders(n)
    byz = [(n - 1 - j, kind) for j in range(f)]
    elders, byz_ids, _ = make_elders(n, byz)
    result = run_round(elders, GOOD, Network(seed=1))
    assert all(elders[i].decided() == GOOD for i in range(n) if i not in byz_ids)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_liveness_with_losses_n7(seed):
    # один византийский (меньше f): честных 6, каждому нужно 4 чужих COMMIT из 5 —
    # при малых потерях (p=0.02) запас есть; при p=0.1 живость уже валится (см. отчёт)
    byz = [(6, SilentElder)]
    elders, byz_ids, _ = make_elders(7, byz)
    result = run_round(elders, GOOD, Network(seed=seed, p_loss=0.02, max_delay=5))
    assert result.messages > 0 and not result.timed_out
    assert all(elders[i].decided() == GOOD for i in range(7) if i not in byz_ids)


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("p_loss", [0.0, 0.05])
def test_liveness_n10_losses_and_delays(seed, p_loss):
    # один византийский из f: честных 9, нужно 6 из 8 чужих COMMIT — запас на потери
    byz = [(9, SilentElder)]
    elders, byz_ids, _ = make_elders(10, byz)
    result = run_round(elders, GOOD, Network(seed=seed, p_loss=p_loss, max_delay=6))
    assert all(elders[i].decided() == GOOD for i in range(10) if i not in byz_ids)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_liveness_border_f_byz_with_small_losses_n10(seed):
    # граница: при ровно f византийских и малых потерях (p=0.02) решение обычно
    # достигается — запас нулевой, отдельные сиды могут его сорвать (см. отчёт)
    byz = [(7, SilentElder), (8, EquivocatorElder), (9, YesManElder)]
    elders, byz_ids, _ = make_elders(10, byz)
    result = run_round(elders, GOOD, Network(seed=seed, p_loss=0.02, max_delay=6))
    assert all(elders[i].decided() == GOOD for i in range(10) if i not in byz_ids)


def test_silent_leader_no_decision():
    # нет смены view: молчащий ведущий убивает живость раунда, но не safety
    elders, byz_ids, _ = make_elders(4, [(0, SilentElder)])
    result = run_round(elders, GOOD, Network(seed=1))
    assert result.decided == {}
    assert honest_digests(result, byz_ids) == set()


# -- воспроизводимость ---------------------------------------------------------

def test_run_reproducible_by_seed():
    results = []
    for _ in range(2):
        elders, _, _ = make_elders(7, [(3, EquivocatorElder), (5, YesManElder)])
        results.append(run_round(elders, GOOD, Network(seed=42, p_loss=0.2, max_delay=4)))
    assert results[0] == results[1]


def test_message_types_flow_in_phases():
    # у честного узла на PRE-PREPARE отвечают PREPARE и COMMIT, по одному каждому
    elders, _, _ = make_elders(4)
    out = elders[2].on_message(
        {"type": PRE_PREPARE, "sender": 0, "receiver": 2,
         "digest": decree_digest(GOOD), "decree": GOOD})
    kinds = [(m["type"], m["receiver"]) for m in out]
    assert kinds == [(PREPARE, 0), (PREPARE, 1), (PREPARE, 3),
                     (COMMIT, 0), (COMMIT, 1), (COMMIT, 3)]
    assert elders[2].on_message({"type": PREPARE, "sender": 1, "receiver": 2,
                                 "digest": "x", "decree": None}) == []
    assert elders[2].on_message({"type": COMMIT, "sender": 1, "receiver": 2,
                                 "digest": "x", "decree": None}) == []
    assert elders[2].decided() is None  # кворума по «x» нет, указ неизвестен — решения нет
