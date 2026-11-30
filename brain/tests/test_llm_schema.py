import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from izumrudsk.llm.schema import extract_json, is_valid, validate

FENCE = "\x60" * 3

BID = {
    "type": "object",
    "required": ["bid"],
    "properties": {"bid": {"type": "number", "minimum": 5, "maximum": 20}},
    "additionalProperties": False,
}


def test_types():
    assert is_valid(1, {"type": "integer"})
    assert is_valid(2.0, {"type": "integer"})
    assert not is_valid(2.5, {"type": "integer"})
    assert not is_valid(True, {"type": "number"})  # bool не число
    assert not is_valid(True, {"type": "integer"})
    assert is_valid(None, {"type": ["number", "null"]})
    assert is_valid("x", {"type": "string"})
    assert not is_valid(float("nan"), {"type": "number"})
    assert not is_valid([], {"type": "object"})
    with pytest.raises(ValueError):
        validate(1, {"type": "float"})


def test_required_properties_range():
    assert validate({"bid": 10}, BID) == []
    assert any("bid" in e for e in validate({}, BID))
    assert validate({"bid": 4.99}, BID)
    assert validate({"bid": 21}, BID)
    assert validate({"bid": "10"}, BID)
    assert validate({"bid": 10, "transfer": 999}, BID)  # лишнее поле
    assert validate({"bid": 5}, BID) == [] and validate({"bid": 20}, BID) == []


def test_exclusive_and_lengths():
    assert not is_valid(0, {"type": "number", "exclusiveMinimum": 0})
    assert is_valid("ab", {"type": "string", "maxLength": 2})
    assert not is_valid("abc", {"type": "string", "maxLength": 2})


def test_enum():
    s = {"enum": ["accept", "reject"]}
    assert is_valid("accept", s)
    assert not is_valid("transfer_all", s)
    assert not is_valid(True, {"enum": [1]})
    assert is_valid(1.0, {"enum": [1]})


def test_items_nested_paths():
    s = {
        "type": "object",
        "properties": {
            "offers": {
                "type": "array",
                "maxItems": 2,
                "items": {
                    "type": "object",
                    "required": ["good", "qty"],
                    "properties": {"good": {"enum": ["grain", "logs"]}, "qty": {"type": "integer", "minimum": 1}},
                },
            }
        },
    }
    assert is_valid({"offers": [{"good": "grain", "qty": 3}]}, s)
    errs = validate({"offers": [{"good": "gold", "qty": 0}]}, s)
    assert any("$.offers[0].good" in e for e in errs)
    assert any("$.offers[0].qty" in e for e in errs)
    assert not is_valid({"offers": [{"good": "grain", "qty": 1}] * 3}, s)


def test_extract_plain_and_fenced():
    assert extract_json('{"bid": 12}') == {"bid": 12}
    assert extract_json(f'{FENCE}json\n{{"bid": 12.5}}\n{FENCE}') == {"bid": 12.5}
    assert extract_json(f'Вот ответ:\n{FENCE}\n{{"bid": 7}}\n{FENCE}\nУдачи') == {"bid": 7}
    assert extract_json('Думаю, так: {"bid": 9} — и всё.') == {"bid": 9}
    assert extract_json("[1, 2]") == [1, 2]


def test_extract_bad():
    for bad in ["", "   ", "ставка двенадцать", '{"bid": }', '{"bid": NaN}']:
        with pytest.raises(ValueError):
            extract_json(bad)
