"""Доверие: меньше вопросов, но не об отправке, покупке и удалении."""

from __future__ import annotations

from typing import Any

import pytest

from jarvis import prefs, safety, trust
from jarvis.actions.ocr import Line, merge
from jarvis.core import CONFIRM, Call, Prepared, Registry, Result, Tool
from jarvis.dialog import meta_command, stop_asking, yes_or_no
from jarvis.parser import parse


def make(key: str) -> tuple[Registry, list[str]]:
    asked: list[str] = []

    def confirm(_t: Any, _a: Any, question: str = "", details: str = "", trust_key: str = "") -> bool:
        asked.append(question)
        return False

    reg = Registry(confirm)
    reg.add(Tool("press", "", {}, lambda: Prepared("Нажать?", lambda: Result(True, "Нажал."), trust=key), CONFIRM, two_step=True))
    return reg, asked


def test_trusted_program_is_not_asked() -> None:
    key = trust.program("Steam")
    reg, asked = make(key)
    assert not reg.run(Call("press")).ok and len(asked) == 1
    trust.allow(key)
    assert reg.run(Call("press")).ok and len(asked) == 1
    assert prefs.load_prefs().trusted == [key]  # пережило перезапуск
    trust.revoke(key)
    assert not reg.run(Call("press")).ok and len(asked) == 2


def test_hard_action_is_asked_even_if_all_trusted() -> None:
    trust.allow(trust.program("Steam"))
    reg, asked = make("")
    assert not reg.run(Call("press")).ok and len(asked) == 1


@pytest.mark.parametrize("name", ["Send", "Купить", "Удалить", "Оплатить", "Install", "0,60€", "$4.99", "59 руб", "Confirm"])
def test_hard(name: str) -> None:
    assert safety.is_hard(name) and safety.is_risky(name)


@pytest.mark.parametrize("name", ["Войти", "Accept", "Allow", "Share", "Наушники Sony 49 €", "PLAY", ""])
def test_not_hard(name: str) -> None:
    assert not safety.is_hard(name)


@pytest.mark.parametrize("text", ["Да, больше не спрашивай.", "да и больше никогда не спрашивай", "Больше не спрашивай", "Да, всегда разрешай без вопросов"])
def test_yes_forever(text: str) -> None:
    assert stop_asking(text)


@pytest.mark.parametrize("text", ["Да", "Нет, больше не спрашивай", "Не спрашивай ерунду", "Нет"])
def test_not_forever(text: str) -> None:
    assert not stop_asking(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Больше не спрашивай в Стиме", ("trust", "стиме")), ("Доверяй Spotify", ("trust", "spotify")),
        ("Не доверяй Spotify", ("untrust", "spotify")), ("Снова спрашивай в Стиме", ("untrust", "стиме")),
        ("Больше не доверяй сайту ozon.ru", None),
    ],
)
def test_voice_commands(text: str, expected: Any) -> None:
    result = meta_command(text)
    assert result == expected if expected else result and result[0] == "untrust"


def test_model_has_no_trust_tool(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.actions import apps, register_all

    monkeypatch.setattr(apps, "start_index", lambda: None)
    reg = Registry()
    register_all(reg, lambda _t: None, tmp_path)
    assert not [n for n in reg.names() if "trust" in n]


def test_close_by_voice_needs_no_second_yes() -> None:
    done: list[str] = []
    reg = Registry()
    reg.add(Tool("close_app", "", {"properties": {"name": {}}}, lambda name: done.append(name) or Result(True), CONFIRM,
                 lambda name: name, direct=True))
    assert not reg.run(Call("close_app", {"name": "X"})).ok and done == []  # решила модель
    assert reg.run(Call("close_app", {"name": "X"}), by_user=True).ok and done == ["X"]  # сказал пользователь


@pytest.mark.parametrize("text", ["Закрой вкладку", "Закрой одно окно хрома", "Закрой всё", "Не закрывай Steam", "Закрой дверь"])
def test_not_a_program(text: str) -> None:
    assert parse(text) is None


def test_close_program() -> None:
    assert parse("Закрой Discord.") == [Call("close_app", {"name": "Discord"})]


def test_ocr_picks_human_reading() -> None:
    box = (0, 0, 100, 20)
    assert merge([Line("KOPOf1b rP93HYJIEK", box)], [Line("КОРОЛЬ ГРЯЗНУЛЕК", box)])[0].text == "КОРОЛЬ ГРЯЗНУЛЕК"
    assert merge([Line("COMMUNITY", box)], [Line("СОММИМТУ", box)])[0].text == "COMMUNITY"
    line = merge([Line("Kynwrb", box)], [Line("Купить", box)])[0]
    assert "Купить" in (line.text, line.other)  # опасное слово не теряется ни в каком случае


def test_yes_still_strict() -> None:
    assert yes_or_no("Да, подожди") is None
