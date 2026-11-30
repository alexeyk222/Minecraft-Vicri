"""Минимальный валидатор JSON-схемы и извлечение JSON из ответа модели.

Поддерживается: type (строка или список), required, properties, additionalProperties (bool),
enum, minimum/maximum, exclusiveMinimum/exclusiveMaximum, items, minItems/maxItems,
minLength/maxLength. Прочие ключевые слова игнорируются.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

_TYPES = ("object", "array", "string", "number", "integer", "boolean", "null")


def _is_type(value: Any, name: str) -> bool:
    """Проверка одного типа JSON. bool не считается числом."""
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    if isinstance(value, bool):
        return False
    if name == "number":
        return isinstance(value, (int, float)) and not (isinstance(value, float) and not math.isfinite(value))
    if name == "integer":
        return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value) and value.is_integer())
    raise ValueError(f"неизвестный тип в схеме: {name}")


def validate(value: Any, schema: dict, path: str = "$") -> list[str]:
    """Возвращает список ошибок (пустой — значение подходит)."""
    errors: list[str] = []
    if not schema:
        return errors

    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        for t in types:
            if t not in _TYPES:
                raise ValueError(f"неизвестный тип в схеме: {t}")
        if not any(_is_type(value, t) for t in types):
            errors.append(f"{path}: ожидался тип {'|'.join(types)}, получено {type(value).__name__}")
            return errors  # дальше проверять бессмысленно

    if "enum" in schema:
        # сравнение с учётом типа: True не равно 1
        if not any(type(value) is type(e) and value == e for e in schema["enum"]) and not (
            _is_type(value, "number") and any(_is_type(e, "number") and value == e for e in schema["enum"])
        ):
            errors.append(f"{path}: значение {value!r} не из перечня {schema['enum']!r}")

    if _is_type(value, "number"):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} меньше минимума {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} больше максимума {schema['maximum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errors.append(f"{path}: {value} не больше {schema['exclusiveMinimum']}")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            errors.append(f"{path}: {value} не меньше {schema['exclusiveMaximum']}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: строка короче {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: строка длиннее {schema['maxLength']}")

    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: нет обязательного поля {key!r}")
        for key, sub in props.items():
            if key in value:
                errors.extend(validate(value[key], sub, f"{path}.{key}"))
        extra = schema.get("additionalProperties", True)
        if extra is False:
            for key in value:
                if key not in props:
                    errors.append(f"{path}: лишнее поле {key!r}")
        elif isinstance(extra, dict):
            for key in value:
                if key not in props:
                    errors.extend(validate(value[key], extra, f"{path}.{key}"))

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: элементов меньше {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: элементов больше {schema['maxItems']}")
        if isinstance(schema.get("items"), dict):
            for i, item in enumerate(value):
                errors.extend(validate(item, schema["items"], f"{path}[{i}]"))

    return errors


def is_valid(value: Any, schema: dict) -> bool:
    return not validate(value, schema)


def _no_constants(name: str) -> Any:
    raise ValueError(f"недопустимая константа JSON: {name}")


def _loads(text: str) -> Any:
    return json.loads(text, parse_constant=_no_constants)


_FENCE = re.compile(r"```[ \t]*(?:json|JSON)?[ \t]*\n(.*?)```", re.DOTALL)


def extract_json(text: str) -> Any:
    """Достаёт JSON из ответа модели: чистый JSON, блок в markdown-ограждении
    или первый разбираемый объект/массив внутри текста. Иначе ValueError."""
    if not isinstance(text, str):
        raise ValueError("ответ не строка")
    s = text.strip()
    if not s:
        raise ValueError("пустой ответ")
    try:
        return _loads(s)
    except ValueError:
        pass
    for m in _FENCE.finditer(s):
        try:
            return _loads(m.group(1).strip())
        except ValueError:
            continue
    decoder = json.JSONDecoder(parse_constant=_no_constants)
    for i, ch in enumerate(s):
        if ch in "{[":
            try:
                obj, _ = decoder.raw_decode(s, i)
                return obj
            except ValueError:
                continue
    raise ValueError("в ответе нет разбираемого JSON")
