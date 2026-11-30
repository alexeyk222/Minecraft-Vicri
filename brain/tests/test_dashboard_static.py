"""Регрессионные проверки статики панели: дешёвые страховки от возврата уже найденных дефектов.
"""
from __future__ import annotations

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "izumrudsk" / "dashboard" / "static"


def css() -> str:
    return (STATIC / "style.css").read_text(encoding="utf-8")


def app() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def charts() -> str:
    return (STATIC / "charts.js").read_text(encoding="utf-8")


def html() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def test_hidden_overrides_display():
    # дефект 1: display:flex у #modal перебивал атрибут hidden — модалка была видна всегда
    assert "[hidden]" in css() and "display: none" in css()
    rule = css().split("[hidden]", 1)[1].split("}", 1)[0]
    assert "none" in rule and "important" in rule
    # секции и модалка по-прежнему объявлены с display — правило выше обязано их прятать
    assert "#modal" in css() and "display: flex" in css()


def test_table_headers_no_object():
    # дефект 2: массив узлов подставлялся как строка («[object HTMLTableCellElement]»)
    assert "children.flat(Infinity)" in app()


def test_open_run_no_stale_scope():
    # дефект 3: ReferenceError «meta is not defined» на экране «Прогон»
    assert "setTick(meta." not in app()
    assert "setTick(S.meta.t_end, true)" in app()


def test_timebar_glyphs_available():
    # дефект 5: ⏮/⏭/⏸ рисуются «квадратиками» (нет таких глифов в шрифтах среды)
    for g in ("⏮", "⏭", "⏸"):
        assert g not in app()
    assert '"◀"' in app() and '"▶"' in app()


def test_compare_canvas_full_width():
    # дефект 4a: canvas «Сравнения» был узким (без CSS-ширины)
    assert "canvas#compare-canvas" in css() and "width: 100%" in css()
    assert 'id="compare-canvas" style' not in html()  # inline-стиль не должен возвращаться


def test_bar_layout_pure_function():
    # дефект 4b: подписи столбиков накладывались; раскладка теперь проверяемая
    assert "function groupedBarLayout" in charts()
    assert "rects" in charts()  # прямоугольники текстов для проверки наложений
    # группировка по значению оси и легенда по сериям приходят из renderCompare
    assert "barChart(canvas, { groups" in app()
    assert "legend: true" in app()


def test_mech_colors_fixed():
    assert "MECH_COLORS" in charts() and "function mechColor" in charts()
    for mech in ("central", "cnp", "vickrey", "board", "random"):
        assert f"{mech}:" in charts()


def test_metric_names_russian():
    assert "METRIC_RU" in app() and "metricRu" in app()
    assert '"on_time_ratio"' in app() and "доля заказов в срок" in app()


def test_d1_tabs_and_endpoints():
    # вкладки «Проверка» и «Бок о бок», реестры для «Запуска»
    h = html()
    assert 'data-tab="check"' in h and 'data-tab="side"' in h
    assert 'id="panel-lr3"' in h and 'id="inv-table"' in h and 'id="alert-feed"' in h
    a = app()
    for fn in ("initCheck", "runInvariants", "initSide", "sideSeek", "drawConflict",
               "renderConflictPanel", "openRunAt"):
        assert f"function {fn}" in a
    assert "/api/registries" in a and "/api/scenario/" in a
