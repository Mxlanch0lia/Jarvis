"""Смена имени помощника."""

from pathlib import Path

import pytest

from jarvis import names
from jarvis.core import Call
from jarvis.dialog import yes_or_no
from jarvis.parser import parse
from jarvis.prefs import Prefs, load_prefs, save_prefs

LOUDER = [Call("volume_change", {"delta": 10})]


@pytest.fixture(autouse=True)
def restore() -> object:
    yield
    names.set_name(names.DEFAULT_NAME)


@pytest.mark.parametrize("text", ["Джарвис, погромче.", "Jarvis, погромче.", "Джарвиз, погромче.", "Погромче, Джарвис."])
def test_default_name(text: str) -> None:
    assert parse(text) == LOUDER


def test_new_name_replaces_old() -> None:
    names.set_name(names.check_name("пятница"))
    assert names.get_name() == "Пятница"
    assert parse("Пятница, погромче.") == LOUDER
    assert parse("Эй, Пятница, погромче.") == LOUDER
    assert parse("Friday, погромче.") == LOUDER
    assert yes_or_no("Да, Пятница.") is True
    assert parse("Джарвис, погромче.") is None


def test_two_words() -> None:
    names.set_name(names.check_name("Железный Дровосек"))
    assert parse("Железный дровосек, погромче.") == LOUDER


def test_name_inside_query_is_kept() -> None:
    assert parse("Загугли кто такой Джарвис в Мстителях") == [
        Call("browser_search", {"query": "кто такой Джарвис в Мстителях"})
    ]


@pytest.mark.parametrize("bad", ["", "Ян", "Открой", "Стоп", "Да", "Пауза", "R2D2", "Джарвис!", "а" * 30, "Один Два Три", "Громкость"])
def test_bad_names(bad: str) -> None:
    with pytest.raises(ValueError):
        names.check_name(bad)


def test_prefs_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "prefs.json"
    assert load_prefs(path, speak=False) == Prefs(speak=False)
    save_prefs(Prefs("Пятница", False, True), path)
    assert load_prefs(path) == Prefs("Пятница", False, True)
    path.write_text('{"name": "Открой", "subtitles": "да"}', "utf-8")
    assert load_prefs(path) == Prefs()
    path.write_text("{", "utf-8")
    assert load_prefs(path) == Prefs()
