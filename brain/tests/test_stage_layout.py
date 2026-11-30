"""Тесты раскладки мира на карту Minecraft (stage/layout.py)."""
from __future__ import annotations

import pytest

from izumrudsk.stage.layout import Layout, load_layout

# мир как в fair_small
SCENARIO = {
    "places": [
        {"id": "izumrudsk", "kind": "city", "raw": None, "pos": [0, 0]},
        {"id": "zernovka", "kind": "village", "raw": "grain", "pos": [6, 2]},
        {"id": "lesnoe", "kind": "village", "raw": "logs", "pos": [-5, 4]},
    ],
    "roads": [
        {"a": "izumrudsk", "b": "zernovka", "length": 5},
        {"a": "izumrudsk", "b": "lesnoe", "length": 5},
    ],
    "artels": [
        {"id": "a1", "home": "zernovka", "skills": {}},
        {"id": "a3", "home": "lesnoe", "skills": {}},
        {"id": "a6", "home": "lesnoe", "skills": {}},
    ],
}


def _layout(**cfg) -> Layout:
    return Layout(cfg, SCENARIO)


def test_places_scale_and_origin():
    lay = _layout(scale=24, origin=[100, -50])
    assert lay.place_xyz("izumrudsk") == (100.0, 64.0, -50.0)  # (0,0) → начало координат
    x, y, z = lay.place_xyz("zernovka")  # (6, 2) → +144, +48
    assert (x, z) == (244.0, -2.0)
    assert y == 64.0


def test_place_label_height():
    lay = _layout(label_dy=3)
    assert lay.label_xyz("izumrudsk")[1] == 67.0


def test_unknown_place_raises():
    with pytest.raises(ValueError, match="болото"):
        _layout().place_xyz("болото")


def test_road_is_straight_by_default():
    lay = _layout()
    pts = lay.road_points("izumrudsk", "zernovka")
    assert pts == [(0.0, 64.0, 0.0), (144.0, 64.0, 48.0)]


def test_road_waypoints_make_polyline():
    lay = _layout(road_waypoints={"izumrudsk-zernovka": [[3, 0]]})
    pts = lay.road_points("izumrudsk", "zernovka")
    assert len(pts) == 3
    assert pts[1] == (72.0, 64.0, 0.0)  # waypoint в единицах карты → в блоки


def test_along_walks_the_polyline():
    lay = _layout(road_waypoints={"izumrudsk-zernovka": [[6, 0]]})
    pts = lay.road_points("izumrudsk", "zernovka")
    assert lay.along(pts, 0.0) == pts[0]
    assert lay.along(pts, 1.0) == pts[-1]
    x, y, z = lay.along(pts, 0.5)  # середина общей длины: 144+48 = 192, половина = 96 → на первом отрезке
    assert (x, y, z) == (96.0, 64.0, 0.0)
    x, _, z = lay.along(pts, 0.9)  # 172.8 от старта: 144 по первому отрезку и 28.8 по второму
    assert (x, pytest.approx(z)) == (144.0, 28.8)


def test_ferry_is_capacity_one_edge():
    scenario = {**SCENARIO, "roads": [{"a": "izumrudsk", "b": "zernovka", "length": 5, "capacity": 1}]}
    lay = Layout({}, scenario)
    assert lay.ferry == ("izumrudsk", "zernovka")
    fx, fy, fz = lay.ferry_xyz()
    assert (fx, fz) == (72.0, 24.0)  # середина переправы


def test_no_ferry_in_plain_scenario():
    assert _layout().ferry is None


def test_artels_on_one_home_get_distinct_offsets():
    lay = _layout()
    assert lay.artels["a3"]["offset"] != lay.artels["a6"]["offset"]
    a3 = lay.artel_anchor("a3")
    a6 = lay.artel_anchor("a6")
    assert a3 != a6  # не сливаются в одну точку


def test_titles_and_labels():
    lay = _layout(place_titles={"izumrudsk": "Город"})
    assert lay.place_title("izumrudsk") == "Город"
    assert lay.place_title("zernovka") == "zernovka · зерно"
    assert lay.artel_label("a1", 300, "в пути") == "a1 · 300э · в пути"
    assert lay.artel_label("a1", None) == "a1 · — · свободен"


def test_entity_type_is_checked():
    with pytest.raises(ValueError, match="entity"):
        _layout(entity="creeper")


def test_load_layout_from_file():
    lay = load_layout("scenarios/stage_default.json")
    assert lay.scale == 24
    assert set(lay.places) == {"izumrudsk", "zernovka", "lesnoe", "rudnik", "polye"}
    assert set(lay.artels) == {"a1", "a2", "a3", "a4", "a5", "a6"}
    assert lay.place_title("izumrudsk") == "Изумрудск"  # названия мест из конфига
    assert lay.entity == "villager"
