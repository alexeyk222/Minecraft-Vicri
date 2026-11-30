"""Тесты режиссёра сцены (stage/director.py): расстановка → движения → очистка, синтаксис команд, лимиты, follow."""
from __future__ import annotations

import json
import re
import threading

import pytest

from izumrudsk.stage.director import Director, parse_nbt_text
from izumrudsk.stage.layout import load_layout
from izumrudsk.trace import write_jsonl


class Recorder:
    """Клиент-заглушка с тем же интерфейсом, что у AdminClient: запоминает команды."""

    def __init__(self):
        self.calls: list[str] = []

    def command(self, cmd: str) -> dict:
        self.calls.append(cmd)
        return {"ok": True, "result": 1, "output": []}


@pytest.fixture(scope="module")
def cnp_trace(fair_runs):
    """Готовая трасса fair_small/cnp (сид 1) из общей фикстуры ядра."""
    return fair_runs["cnp"].events


@pytest.fixture(scope="module")
def played(cnp_trace):
    """Все команды режиссёра на короткой трассе fair_small."""
    rec = Recorder()
    d = Director(load_layout("scenarios/stage_default.json"), rec, speed=4.0)
    for e in cnp_trace:
        d._handle(e)
    return d, rec


# --- синтаксическая правдоподобность всех команд ---

RE_SUMMON = re.compile(r"summon minecraft:(villager|armor_stand|text_display) -?[\d.]+ -?[\d.]+ -?[\d.]+ "
                       r"\{Tags:\[\"izum\",")
RE_TP = re.compile(r"tp @e\[tag=izum_artel_[A-Za-z0-9_]+,limit=1\] -?[\d.]+ -?[\d.]+ -?[\d.]+$")
RE_MERGE = re.compile(r"data merge entity @e\[tag=izum_[A-Za-z0-9_]+,limit=1\] \{text:'")
RE_TELLRAW = re.compile(r"tellraw @a \[.*\]$")
RE_BOSSBAR = re.compile(r"bossbar (add|remove|set) izum:scene( .*)?$")
RE_PARTICLE = re.compile(r"particle minecraft:[a-z_]+ -?[\d.]+ -?[\d.]+ -?[\d.]+ ")
RE_SOUND = re.compile(r"playsound minecraft:[a-z_.]+ master @a")
RE_KILL = re.compile(r"kill @e\[tag=izum\]$")
PATTERNS = [RE_SUMMON, RE_TP, RE_MERGE, RE_TELLRAW, RE_BOSSBAR, RE_PARTICLE, RE_SOUND, RE_KILL]


def test_every_command_is_plausible(played):
    d, _ = played
    weird = [cmd for cmd in d.commands if not any(p.match(cmd) for p in PATTERNS)]
    assert weird == [], f"странные команды: {weird[:5]}"
    long_ones = [cmd for cmd in d.commands if len(cmd) > 1000]  # лимит админки мода
    assert long_ones == []


def test_all_kinds_present_on_fair_small(played):
    d, _ = played
    kinds = {
        "summon": sum(1 for c in d.commands if c.startswith("summon ")),
        "tp": sum(1 for c in d.commands if c.startswith("tp ")),
        "merge": sum(1 for c in d.commands if c.startswith("data merge")),
        "tellraw": sum(1 for c in d.commands if c.startswith("tellraw")),
        "bossbar": sum(1 for c in d.commands if c.startswith("bossbar")),
        "particle": sum(1 for c in d.commands if c.startswith("particle")),
        "kill": sum(1 for c in d.commands if c.startswith("kill")),
    }
    assert all(kinds.values()), kinds  # на этом прогоне есть все виды команд


# --- расстановка → движения → очистка ---

def test_scene_setup_then_move_then_cleanup(played):
    d, _ = played
    assert d.commands[0] == "kill @e[tag=izum]"  # идемпотентный старт: снести прошлое
    head = "\n".join(d.commands[:20])
    assert "bossbar add izum:scene" in head
    # расстановка: подписи мест, доска, жители-артели с подписью-пассажиром
    summons = [c for c in d.commands if c.startswith("summon ")]
    assert sum(1 for c in summons if "izum_p_" in c) == 5  # 5 мест fair_small
    assert sum(1 for c in summons if "izum_board" in c) == 1
    artel_summons = [c for c in summons if "izum_artel_" in c]
    assert len(artel_summons) == 6  # 6 артелей
    assert all("Passengers:[{id:\"minecraft:text_display\"" in c for c in artel_summons)
    assert all("NoAI:1b" in c for c in artel_summons)
    # движения между расстановкой и очисткой
    first_move = next(i for i, c in enumerate(d.commands) if c.startswith("tp "))
    last_setup = d.commands.index(artel_summons[-1])
    assert last_setup < first_move
    assert d.commands[-1] == "bossbar remove izum:scene"
    assert d.commands[-2] == "kill @e[tag=izum]"  # очистка в самом конце


def test_artel_tags_and_labels_roundtrip(played):
    d, _ = played
    for aid in ("a1", "a6"):
        s = next(c for c in d.commands if f"izum_artel_{aid}\"" in c)
        assert f"Tags:[\"izum\",\"izum_artel_{aid}\"]" in s
    # все обновления подписи артели разбираются обратно и имеют вид «a1 · кошелёк · занятость»
    labels = [parse_nbt_text(c) for c in d.commands if c.startswith("data merge entity @e[tag=izum_lbl_a1")]
    assert labels
    assert all(re.match(r"a1 · (—|\d+э) · ", s) for s in labels)


def test_board_text_roundtrip(played):
    d, _ = played
    board = [c for c in d.commands if "izum_board" in c and c.startswith("data merge")]
    assert board
    text = parse_nbt_text(board[0])
    assert text.startswith("Доска заказов")
    assert "\n" in text  # заказы построчно


# --- движение: интерполяция по событиям move с учётом скорости ---

def test_move_interpolation_steps_and_endpoints():
    lay = load_layout("scenarios/stage_default.json")
    d = Director(lay, None, speed=4.0, pace=True)
    event = {"t": 9, "kind": "move", "agent": "a1", "from": "izumrudsk", "to": "zernovka",
             "t_depart": 5, "t_arrive": 9}
    out = d.on_event(event)
    real = 4 / 4.0  # 4 тика при скорости 4 тик/с = 1 с реального времени
    steps = len(out)
    assert steps == 3  # шаг ≈ 0.4 с: ceil(1.0 / 0.4) = 3
    assert [round(delay, 3) for _, delay in out] == [round(real * (i + 1) / steps, 3) for i in range(steps)]
    # конечная точка — якорь артели у дома (с её сдвигом), старт — заметно дальше конца
    end = lay.along(lay.road_points("izumrudsk", "zernovka"), 1.0)
    ax, _, az = lay.artel_anchor("a1")
    last_xyz = tuple(float(v) for v in out[-1][0].split()[2:5])
    assert last_xyz == (round(ax, 2), 64.0, round(az, 2))
    first_xyz = tuple(float(v) for v in out[0][0].split()[2:5])
    assert abs(first_xyz[0] - end[0]) > 1.0


def test_move_unknown_road_is_straight_line():
    lay = load_layout("scenarios/stage_default.json")
    d = Director(lay, None)
    # в fair_small нет дороги zernovka–polye — прямая между местами
    out = d.on_event({"t": 5, "kind": "move", "agent": "a2", "from": "zernovka", "to": "polye",
                      "t_depart": 0, "t_arrive": 4})
    assert out
    assert all(c.startswith("tp @e[tag=izum_artel_a2") for c, _ in out)


def test_move_of_non_artel_is_ignored():
    lay = load_layout("scenarios/stage_default.json")
    d = Director(lay, None)
    assert d.on_event({"t": 1, "kind": "move", "agent": "гонец", "from": "a", "to": "b"}) == []


# --- чат: цвет по перформативу и ограничение потока ---

def test_tellraw_color_by_performative():
    lay = load_layout("scenarios/stage_default.json")
    d = Director(lay, None)
    msg = {"kind": "msg_sent", "id": "m1", "sender": "magistrate", "receiver": "a1",
           "conv": "c1", "channel": "courier", "bytes": 3, "content": {}}
    d._handle({**msg, "t": 1, "perf": "CFP"})
    d._handle({**msg, "t": 2, "id": "m2", "perf": "REJECT"})  # смена тика выпускает накопленное за тик 1
    told = [c for c in d.commands if c.startswith("tellraw")]
    assert told and "gold" in told[0] and "CFP" in told[0]
    payload = json.loads(told[0].split("tellraw @a ", 1)[1])
    assert payload[0]["color"] == "gold"
    d._pace_to(3)  # выпускает тик 2
    told = [c for c in d.commands if c.startswith("tellraw")]
    assert "red" in told[-1] and "REJECT" in told[-1]


def test_chat_rate_limit_per_tick():
    lay = load_layout("scenarios/stage_default.json")
    d = Director(lay, None)
    d.chat_per_tick = 2
    msg = {"kind": "msg_sent", "id": "m", "sender": "m", "receiver": "a1",
           "conv": "c", "channel": "courier", "bytes": 1, "content": {}}
    for i in range(5):  # 5 сообщений в одном тике, лимит 2
        d._handle({**msg, "t": 1, "id": f"m{i}", "perf": "INFORM"})
    assert not any(c.startswith("tellraw") for c in d.commands)  # до смены тика — буфер
    d._pace_to(2)
    told = [c for c in d.commands if c.startswith("tellraw")]
    assert len(told) == 2
    assert d.chat_dropped == 3


def test_chat_limit_keeps_most_important():
    lay = load_layout("scenarios/stage_default.json")
    d = Director(lay, None)
    d.chat_per_tick = 1
    base = {"kind": "msg_sent", "sender": "m", "receiver": "a1", "conv": "c", "channel": "courier",
            "bytes": 1, "content": {}}
    d._handle({**base, "t": 1, "id": "m1", "perf": "INFORM"})
    d._handle({**base, "t": 1, "id": "m2", "perf": "ACCEPT"})  # важнее — попадёт в чат
    d._pace_to(2)
    told = [c for c in d.commands if c.startswith("tellraw")]
    assert len(told) == 1
    assert "ACCEPT" in told[0]
    assert d.chat_dropped == 1


# --- подписи: кошелёк и занятость из снимка суток ---

def test_snapshot_updates_wallets_jobs_and_bossbar():
    d = Director(load_layout("scenarios/stage_default.json"), None)
    d.t_end = 120
    out = d.on_event({"t": 24, "kind": "snapshot", "wallets": {"a1": 305, "treasury": 999000},
                      "stocks": {"zernovka": {"grain": 146}},
                      "jobs": {"a1": {"step": "travel", "to": "izumrudsk"}, "a2": {"step": "idle"}}})
    cmds = [cmd for cmd, _ in out]
    label_a1 = next(c for c in cmds if c.startswith("data merge entity @e[tag=izum_lbl_a1"))
    assert parse_nbt_text(label_a1) == "a1 · 305э · в пути → izumrudsk"
    label_a2 = next(c for c in cmds if c.startswith("data merge entity @e[tag=izum_lbl_a2"))
    assert "свободен" in parse_nbt_text(label_a2)
    village = next(c for c in cmds if c.startswith("data merge entity @e[tag=izum_p_zernovka"))
    assert "зерно 146" in parse_nbt_text(village)
    bar = [c for c in cmds if c.startswith("bossbar set izum:scene")]
    assert any("value 20" in c for c in bar)  # 24/120 → 20%
    assert any("такт 24/120" in c for c in bar)


# --- атаки, защиты, нарушения (ЛР4) ---

def test_attack_turns_bossbar_red_and_shows_particles():
    d = Director(load_layout("scenarios/stage_default.json"), None)
    out = d.on_event({"t": 30, "kind": "attack", "id": "s2", "phase": "start", "target": "a3", "mode": "script"})
    raw = [cmd for cmd, _ in out]
    assert any(c == "bossbar set izum:scene color red" for c in raw)
    assert any(c.startswith("particle minecraft:angry_villager") for c in raw)
    assert any(c.startswith("playsound") for c in raw)
    out = d.on_event({"t": 40, "kind": "attack", "id": "s2", "phase": "end", "target": "a3"})
    raw = [cmd for cmd, _ in out]
    assert "bossbar set izum:scene color green" in raw


def test_defense_and_violation_show_up():
    d = Director(load_layout("scenarios/stage_default.json"), None)
    out = d.on_event({"t": 50, "kind": "defense", "name": "seals", "verdict": "flag", "target": "a1",
                      "detail": "плохая печать"})
    assert any("защита seals" in cmd for cmd, _ in out)
    out = d.on_event({"t": 51, "kind": "violation", "norm": "n1", "agent": "a1", "detector": "guard",
                      "detail": "нарушение нормы"})
    assert any("нарушение" in cmd and "dark_red" in cmd for cmd, _ in out)
    assert any(cmd.startswith("playsound minecraft:entity.villager.no") for cmd, _ in out)


# --- финал: метрики и очистка ---

def test_run_end_reports_metrics_and_cleans_up(played):
    d, _ = played
    assert d.metrics  # метрики из run_end запомнены
    tail = d.commands[-6:]
    assert any("bossbar set izum:scene value 100" in c for c in tail)
    assert any("в срок" in c and "bossbar" in c for c in tail)
    told = [c for c in tail if c.startswith("tellraw")]
    assert told and "Прогон завершён" in told[0]


# --- follow: дописываемая трасса ---

def test_follow_reads_appended_trace(tmp_path):
    lay = load_layout("scenarios/stage_default.json")
    events = [
        {"t": 0, "kind": "run_start", "scenario": "fair_small", "mechanism": "cnp", "seed": 1,
         "t_end": 10, "config": {}},
        {"t": 1, "kind": "order_published", "order": {"id": "o1", "product": "bread", "qty": 2,
                                                      "dest": "izumrudsk", "deadline": 40, "R": 20,
                                                      "penalty_rate": 2}, "created": 1},
    ]
    path = tmp_path / "trace.jsonl"
    write_jsonl(events, path)
    rec = Recorder()
    d = Director(lay, rec, poll=0.01, idle_timeout=30.0)
    rest = [
        {"t": 5, "kind": "move", "agent": "a1", "from": "zernovka", "to": "izumrudsk",
         "t_depart": 3, "t_arrive": 5},
        {"t": 10, "kind": "run_end", "metrics": {"on_time_ratio": 1.0, "completed_ratio": 1.0,
                                                 "messages_total": 3, "treasury_spend": 14}},
    ]
    done = threading.Event()

    def play():
        d.run(str(path), follow=True)
        done.set()

    th = threading.Thread(target=play, daemon=True)
    th.start()
    write_jsonl(rest, path)  # дописываем: режиссёр должен их подхватить и закончить после run_end
    assert done.wait(timeout=40), "режиссёр не дошёл до run_end"
    assert rec.calls[-1] == "bossbar remove izum:scene"
    assert any(c.startswith("tp @e[tag=izum_artel_a1") for c in rec.calls)
    assert d.metrics["messages_total"] == 3


def test_follow_stops_when_trace_is_abandoned(tmp_path):
    lay = load_layout("scenarios/stage_default.json")
    path = tmp_path / "trace.jsonl"
    write_jsonl([{"t": 0, "kind": "run_start", "scenario": "s", "mechanism": "cnp", "seed": 1, "t_end": 5}], path)
    d = Director(lay, Recorder(), poll=0.01, idle_timeout=0.2)
    d.run(str(path), follow=True)  # не падает и не зависает: трасса заглохла
    assert d.commands  # расстановка всё же произошла


# --- темп воспроизведения ---

def test_pacing_sleeps_between_ticks_and_move_steps(tmp_path):
    lay = load_layout("scenarios/stage_default.json")
    path = tmp_path / "pace.jsonl"
    write_jsonl([
        {"t": 0, "kind": "run_start", "scenario": "s", "mechanism": "cnp", "seed": 1, "t_end": 10},
        {"t": 8, "kind": "move", "agent": "a1", "from": "izumrudsk", "to": "zernovka",
         "t_depart": 0, "t_arrive": 8},
    ], path)
    sleeps: list[float] = []
    d = Director(lay, Recorder(), speed=4.0, pace=True, sleep=sleeps.append)
    d.run(str(path))
    # 8 тиков при 4 тик/с = 2 с между событиями; путь 8 тиков → шаги 0.4·k
    assert sleeps == [2.0, 0.4, 0.8, 1.2, 1.6, 2.0]


# --- CLI в режиме dry-run ---

def test_cli_dry_run_prints_commands(cnp_trace, tmp_path, capsys):
    from izumrudsk.stage.__main__ import main
    path = tmp_path / "trace.jsonl"
    write_jsonl(cnp_trace, path)
    code = main(["--trace", str(path), "--dry-run", "--layout", "scenarios/stage_default.json"])
    assert code == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "login (dry-run)"
    commands = out[1:-1]
    assert commands[0] == "kill @e[tag=izum]"  # первая команда — очистка
    assert len(commands) > 40  # для отчёта нужны первые 40 команд
    assert any(c.startswith("summon minecraft:text_display") for c in commands[:40])
    assert "[stage] отправлено команд" in out[-1]
