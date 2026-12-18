"""Живые фразы, на которых первая версия разбора ошибалась."""

import pytest

from jarvis.core import Call
from jarvis.parser import parse
from jarvis.speech_text import for_tts


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Сделай звук на 30%.", Call("volume_set", {"percent": 30})),
        ("Выключи музыку.", Call("media", {"action": "pause"})),
        ("Включи следующую песню.", Call("media", {"action": "next"})),
        ("Включи предыдущий трек.", Call("media", {"action": "previous"})),
        ("Найди в интернете, как приготовить борщ.", Call("browser_search", {"query": "как приготовить борщ"})),
        ("Слушай, открой Телеграм.", Call("open_app", {"name": "Телеграм"})),
        ("Эй, Джарвис, сделай скриншот экрана.", Call("screenshot")),
        ("Джарвис, слушай, погромче.", Call("volume_change", {"delta": 10})),
        ("Загугли слушай песня.", Call("browser_search", {"query": "слушай песня"})),
        ("Открой браузер.", Call("open_site", {"site": "google"})),
    ],
)
def test_live_phrases(text: str, expected: Call) -> None:
    assert parse(text) == [expected]


@pytest.mark.parametrize("text", ["Слушай.", "Ну так.", "Слушай, не открывай Discord.", "Включи"])
def test_not_commands(text: str) -> None:
    assert parse(text) is None


def test_accusative() -> None:
    assert for_tts("Таймер на 1 минуту 21 секунду поставлен.") == (
        "Таймер на одну минуту двадцать одну секунду поставлен."
    )
    assert for_tts("Сейчас 14 часов 1 минута.") == "Сейчас четырнадцать часов одна минута."
