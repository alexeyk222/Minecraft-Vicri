"""Печати HMAC: изменение поля и чужой секрет ломают печать, порядок ключей не влияет, forge отвергается."""
from izumrudsk.mechanisms.defense.seals import Sealer, canonical, forge

SECRET = b"izumrudsk-registry-key-01"
DOC = {"id": "c0001", "order": "o1", "contractor": "a1", "price": 40,
       "terms": {"qty": 10, "dest": "v2"}}


def test_seal_and_verify():
    s = Sealer(SECRET)
    seal = s.seal(DOC)
    assert isinstance(seal, str) and len(seal) == 64
    assert s.verify(DOC, seal)
    # поле seal в документе исключается из канонизации: сверяется только аргумент печати
    assert s.verify({**DOC, "seal": "мусор"}, seal)
    assert s.verify({**DOC, "seal": seal}, "мусор") is False


def test_key_order_irrelevant():
    s = Sealer(SECRET)
    shuffled = {"terms": {"dest": "v2", "qty": 10}, "price": 40, "contractor": "a1",
                "order": "o1", "id": "c0001"}
    assert canonical(shuffled) == canonical(DOC)
    assert s.seal(shuffled) == s.seal(DOC)
    assert s.verify(shuffled, s.seal(DOC))


def test_modified_field_breaks_seal():
    s = Sealer(SECRET)
    seal = s.seal(DOC)
    assert not s.verify({**DOC, "price": 41}, seal)  # изменили цену
    assert not s.verify({**DOC, "terms": {**DOC["terms"], "qty": 11}}, seal)  # вложенное поле
    assert not s.verify({**DOC, "extra": 1}, seal)  # добавили поле
    assert not s.verify({k: v for k, v in DOC.items() if k != "price"}, seal)  # убрали поле


def test_foreign_secret_fails():
    seal = Sealer(SECRET).seal(DOC)
    other = Sealer(b"chuzhoi-sekret")
    assert not other.verify(DOC, seal)
    assert not Sealer(SECRET).verify(DOC, other.seal(DOC))


def test_forge_rejected():
    s = Sealer(SECRET)
    fake = forge(DOC)
    assert fake != s.seal(DOC)
    assert not s.verify(DOC, fake)
    assert not s.verify({**DOC, "seal": fake}, fake)  # подделка и в поле, и аргументом


def test_bad_inputs():
    assert not Sealer(SECRET).verify(DOC, None)
    assert not Sealer(SECRET).verify(DOC, 123)
    assert canonical({}) == b"{}"
    try:
        Sealer(b"")
    except ValueError:
        pass
    else:
        raise AssertionError("пустой секрет должен отвергаться")
    try:
        Sealer("строка")  # type: ignore[arg-type]
    except ValueError:
        pass
    else:
        raise AssertionError("секрет-строка должен отвергаться")
