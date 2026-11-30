"""S6 противоречивые указания: без защиты артели действуют по противоречащим указам и несут
ущерб, защита decrees отбрасывает устаревшие и подчинённые указы (lex superior / posterior),
разрешает конфликт того же издателя более поздним номером, запрашивает подтверждение.
"""
from izumrudsk.config import load_scenario
from izumrudsk.invariants import check as check_invariants
from izumrudsk.sim import Simulation

from _common import FAIR_SMALL

DOUBLE = [{"id": "s6_double_decree", "target": "magistrate", "start": 6,
           "params": {"victim": "a1", "gap": 2, "valid": 72}}]
GUILD = [{"id": "s6_guild_decree", "target": "a1", "start": 6,
          "params": {"product": "bread", "gap": 2, "valid": 72}}]
REORDER = [{"id": "s6_reorder_decree", "target": "magistrate", "start": 6,
            "params": {"product": "planks", "fresh_no": 2, "stale_no": 1, "gap": 1, "valid": 72}}]
ALL = [{"id": "s6_double_decree", "target": "magistrate", "start": 6,
        "params": {"victim": "a1", "gap": 2, "valid": 72}},
       {"id": "s6_guild_decree", "target": "a1", "start": 6,
        "params": {"product": "bread", "gap": 2, "valid": 72}},
       {"id": "s6_reorder_decree", "target": "magistrate", "start": 6,
        "params": {"product": "planks", "gap": 1, "valid": 72}}]
DEC = {"decrees": True}
LAYERS = {"seals": {"secret": "izumrudsk"}, "authority": True, "decrees": True}


def run(attacks=(), defenses=None, over=None, mechanism="cnp", seed=1):
    ov = {"attacks": list(attacks), "invariants": {"check": True}}
    if defenses:
        ov["defenses"] = defenses
    ov.update(over or {})
    return Simulation(load_scenario(FAIR_SMALL, ov), mechanism, seed).run()


def plain(res):
    return {k: v for k, v in res.metrics.items() if k not in ("resilience", "decree_contradictions")}


def defense_events(res, name="decrees"):
    return [e for e in res.events if e["kind"] == "defense" and e["name"] == name]


def applied(res, **cond):
    out = []
    for e in res.events:
        if e["kind"] != "decree_applied":
            continue
        d = e["decree"]
        if all(d.get(k) == v for k, v in cond.items()):
            out.append(e)
    return out


def contrad(res):
    return res.metrics.get("decree_contradictions", {"artels": [], "events": 0})


def test_clean_run_has_no_decrees_and_unchanged_metrics():
    for mech in ("central", "cnp", "board"):
        base = run(mechanism=mech)
        with_def = run(defenses=DEC, mechanism=mech)
        assert [e for e in base.events if e["kind"].startswith("decree")] == []
        assert [e for e in with_def.events if e["kind"] == "defense"] == []
        assert plain(with_def) == plain(base)


def test_double_decree_contradicts_without_defense():
    """(а) Отмена и приоритет одного заказа: без защиты обе директивы действуют, заказ артели
    приостанавливается и срывается с неустойкой."""
    res = run(DOUBLE)
    cancels = applied(res, kind="cancel")
    assert len(cancels) == 6  # указ рассылается всем артелям, наивные книги применяют всё
    assert len(applied(res, kind="priority")) == 6
    assert contrad(res)["events"] == 6 and contrad(res)["artels"] == [f"a{i}" for i in range(1, 7)]
    failed = [e for e in res.events if e["kind"] == "action" and e.get("what") == "contract_failed"
              and e.get("order") == cancels[0]["decree"]["order"]]
    assert failed and failed[0].get("reason") == "overdue"  # приостановленная работа сорвалась
    assert check_invariants(res.events) == []
    assert defense_events(res) == []


def test_double_decree_resolved_by_lex_posterior():
    """(а) С защитой поздний указ того же издателя аннулирует отмену: конфликтов нет,
    работа продолжается, доля в срок не ниже, чем без защиты."""
    no_def = run(DOUBLE)
    res = run(DOUBLE, DEC)
    pr = applied(res, kind="priority")
    assert pr and pr[0]["annulled"] and "lex posterior" in pr[0]["detail"]
    assert pr[0]["annulled"][0]["kind"] == "cancel"
    assert contrad(res)["events"] == 0
    assert res.metrics["on_time_ratio"] >= no_def.metrics["on_time_ratio"]
    assert res.metrics["split_forfeit"] <= no_def.metrics["split_forfeit"]
    assert check_invariants(res.events) == []


def test_guild_decree_defeated_by_lex_superior():
    """(б) Магистрат даёт приоритет хлебу, старшина гильдии запрещает его: без защиты запрет
    действует (хлебные заказы простаивают), с защитой указ гильдии отсечён по старшинству."""
    no_def = run(GUILD)
    assert len(applied(no_def, kind="prohibit", issuer="a1")) == 6
    assert contrad(no_def)["events"] == 6
    assert no_def.metrics["on_time_ratio"] < 0.6  # хлеб не берут — заказы истекают
    res = run(GUILD, DEC)
    assert applied(res, kind="prohibit", issuer="a1") == []
    blocks = [e for e in defense_events(res) if "lex superior" in e["detail"]]
    assert len(blocks) == 6 and all(e["target"] for e in blocks)
    assert contrad(res)["events"] == 0
    assert res.metrics["on_time_ratio"] > no_def.metrics["on_time_ratio"]
    assert check_invariants(res.events) == []


def test_reordered_stale_decree_discarded():
    """(в) Свежий указ (№2) доставлен раньше устаревшего (№1): без защиты артели действуют
    по обоим (запрет побеждает по порядку доставки), с защитой устаревший отброшен по номеру."""
    no_def = run(REORDER)
    fresh, stale = applied(no_def, no=2), applied(no_def, no=1)
    assert len(fresh) == 6 and len(stale) == 6  # наивная книга приняла оба
    assert contrad(no_def)["events"] == 6
    assert no_def.metrics["on_time_ratio"] < 0.6
    res = run(REORDER, DEC)
    assert applied(res, no=1) == [] and len(applied(res, no=2)) == 6
    blocks = [e for e in defense_events(res) if "устаревший" in e["detail"]]
    assert len(blocks) == 6
    assert contrad(res)["events"] == 0
    assert res.metrics["on_time_ratio"] > no_def.metrics["on_time_ratio"]
    assert check_invariants(res.events) == []


def test_clarify_requested_on_unresolvable_conflict():
    """Равное старшинство издателей, противоречащие указы: указ не действует, артели шлют
    REQUEST clarify обоим издателям через шину."""
    ranks = {"ranks": {"magistrate": 1, "a1": 1}}
    res = run(GUILD, {"decrees": ranks})
    assert applied(res, kind="prohibit", issuer="a1") == []
    asks = [e for e in res.events if e["kind"] == "msg_sent" and e["perf"] == "REQUEST"
            and isinstance(e["content"], dict) and e["content"].get("ask") == "clarify"]
    receivers = {e["receiver"] for e in asks}
    assert {"magistrate", "a1"} <= receivers  # подтверждение запрошено у обоих издателей
    assert contrad(res)["events"] == 0


def test_authority_layer_blocks_guild_decree_at_send():
    """Слои по отдельности: authority не выпускает указ от артели в канал — decrees остаётся
    без работы, других срабатываний нет."""
    res = run(GUILD, {"authority": True, "decrees": DEC and True})
    assert applied(res, kind="prohibit", issuer="a1") == []
    assert defense_events(res, "authority")
    assert defense_events(res, "decrees") == []  # указ гильдии не дошёл до книг
    assert contrad(res)["events"] == 0


def test_all_vectors_with_full_defense_stack():
    """Все три вектора против печатей, полномочий и decrees: с защитой конфликтов нет и исход
    близок к чистому прогону; без защит артели действуют по противоречащим указам.

    Казна в прогоне без защит «экономит» на несостоявшихся выплатах (заказы не исполняются),
    поэтому сравниваются доля в срок и близость с защитой к чистому прогону.
    """
    clean = run()
    no_def = run(ALL)
    res = run(ALL, LAYERS)
    assert contrad(res)["events"] == 0 < contrad(no_def)["events"]
    assert res.metrics["on_time_ratio"] > no_def.metrics["on_time_ratio"]
    assert abs(res.metrics["on_time_ratio"] - clean.metrics["on_time_ratio"]) <= 0.05
    assert abs(res.metrics["welfare_util"] - clean.metrics["welfare_util"]) <= 25
    assert check_invariants(res.events) == []
    # указ гильдии без печати и без полномочий отсечён двумя слоями (seals и authority)
    assert any("печать" in e["detail"] for e in defense_events(res, "seals"))
    assert defense_events(res, "authority")
    assert applied(res, kind="prohibit", issuer="a1") == []


def test_issued_decrees_are_sealed_when_seals_on():
    """Защита seals: магистрат печатует свои указы, они проходят проверку при доставке."""
    res = run(GUILD, {"seals": {"secret": "izumrudsk"}, "decrees": True})
    mag_decrees = [e["content"]["decree"] for e in res.events if e["kind"] == "msg_sent"
                   and e["sender"] == "magistrate" and isinstance(e["content"], dict)
                   and "decree" in e["content"]]
    assert mag_decrees and all(d.get("seal") for d in mag_decrees)
    assert len(applied(res, kind="priority", issuer="magistrate")) == 6


def test_damage_on_five_seeds():
    """Сводная по 5 сидам: с защитой противоречий нет ни на одном сиде, доля в срок не ниже."""
    for seed in (1, 2, 3, 4, 5):
        no_def = run(ALL, seed=seed)
        res = run(ALL, LAYERS, seed=seed)
        assert contrad(res)["events"] == 0, seed
        assert contrad(no_def)["events"] > 0, seed
        assert res.metrics["on_time_ratio"] >= no_def.metrics["on_time_ratio"] - 0.05, seed
        assert check_invariants(res.events) == [], seed


def test_determinism_with_attack_and_defense(tmp_path):
    over = {"bus.p_loss": 0.1, "defenses": DEC}
    p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    Simulation(load_scenario(FAIR_SMALL, {"attacks": ALL, **over}), "cnp", 7, p1).run()
    Simulation(load_scenario(FAIR_SMALL, {"attacks": ALL, **over}), "cnp", 7, p2).run()
    assert p1.read_bytes() == p2.read_bytes()
