"""Погода: город, падежи, ошибки."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from jarvis.actions.weather import weather
from jarvis.core import Result

DATA = {
    "current": {"temperature_2m": -3.4, "apparent_temperature": -8.0, "weather_code": 73, "wind_speed_10m": 2.2},
    "daily": {
        "time": ["2026-12-17", "2026-12-18"], "weather_code": [3, 61], "temperature_2m_max": [1.0, 21.2],
        "temperature_2m_min": [-2.0, 1.0], "precipitation_probability_max": [0, 70],
    },
}


def call(city: str = "", day: str = "now", saved: str = "", geo: Any = None, data: Any = DATA, fail: bool = False) -> tuple[Result, list[str], list[str]]:
    kept: list[str] = []
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if fail:
            raise httpx.ConnectError("x")
        if "geocoding" in request.url.host:
            asked.append(request.url.params["name"])
            places = [{"name": "Казань", "latitude": 1, "longitude": 2, "population": 9},
                      {"name": "Другой", "latitude": 1, "longitude": 2}]
            return httpx.Response(200, json={"results": places} if geo is None else geo)
        return httpx.Response(200, json=data)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return weather(city, day, load_city=lambda: saved, save_city=kept.append, client=client), kept, asked


def test_now_and_city_is_remembered() -> None:
    result, kept, _ = call("Kazan")
    assert result.speech == "Казань: сейчас -3 градуса, ощущается как -8, снег, ветер 2 метра в секунду."
    assert kept == ["Казань"]


def test_saved_city_is_used_and_kept() -> None:
    assert call(saved="Гамбург")[2] == ["Гамбург"]
    _, kept, asked = call("Париж", saved="Гамбург")
    assert asked == ["Париж"] and kept == []


def test_days() -> None:
    assert call("Б", "tomorrow")[0].speech == "Казань, завтра: от 1 до 21 градуса, небольшой дождь, вероятность осадков 70%."
    assert call("Б", "week")[0].speech.startswith("Казань. Четверг: от -2 до 1 градуса, пасмурно. Пятница:")


@pytest.mark.parametrize(
    "kwargs",
    [{}, {"city": "Ы", "geo": {}}, {"city": "Б", "fail": True}, {"city": "Б", "data": {}}, {"city": "Б", "day": "вчера"}],
)
def test_failures(kwargs: dict[str, Any]) -> None:
    result, kept, _ = call(**kwargs)
    assert not result.ok and result.speech and kept == []
