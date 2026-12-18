"""Погода через Open-Meteo: без ключа, наружу уходит только название города."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Callable

import httpx

from jarvis.core import Result
from jarvis.speech_text import plural

log = logging.getLogger(__name__)

_GEO = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST = "https://api.open-meteo.com/v1/forecast"
_DAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
_CODES = {
    0: "ясно", 1: "почти ясно", 2: "переменная облачность", 3: "пасмурно", 45: "туман", 48: "изморозь",
    51: "слабая морось", 53: "морось", 55: "сильная морось", 56: "ледяная морось", 57: "сильная ледяная морось",
    61: "небольшой дождь", 63: "дождь", 65: "сильный дождь", 66: "ледяной дождь", 67: "сильный ледяной дождь",
    71: "небольшой снег", 73: "снег", 75: "сильный снег", 77: "снежная крупа",
    80: "небольшой ливень", 81: "ливень", 82: "сильный ливень", 85: "снегопад", 86: "сильный снегопад",
    95: "гроза", 96: "гроза с градом", 99: "гроза с сильным градом",
}


def _sky(code: Any) -> str:
    return _CODES.get(code, "без описания")


def _degrees(value: float) -> str:
    n = round(value)
    return f"{n} {plural(n, 'градус', 'градуса', 'градусов')}"


def _find_city(client: httpx.Client, city: str) -> dict[str, Any] | None:
    answer = client.get(_GEO, params={"name": city, "count": 5, "language": "ru", "format": "json"})
    answer.raise_for_status()
    places = answer.json().get("results") or []
    return max(places, key=lambda p: p.get("population") or 0) if places else None


def _describe(place: str, data: dict[str, Any], day: str) -> str:
    if day == "now":
        now = data["current"]
        wind = round(now["wind_speed_10m"])
        return (
            f"{place}: сейчас {_degrees(now['temperature_2m'])}, ощущается как {round(now['apparent_temperature'])}, "
            f"{_sky(now['weather_code'])}, ветер {wind} {plural(wind, 'метр', 'метра', 'метров')} в секунду."
        )
    daily = data["daily"]

    def one(i: int) -> str:
        low, high = round(daily["temperature_2m_min"][i]), round(daily["temperature_2m_max"][i])
        rain = daily["precipitation_probability_max"][i]
        chance = f", вероятность осадков {rain}%" if rain else ""
        # «от 1 до 21 градуса»: после «до» родительный падеж.
        word = "градуса" if abs(high) % 10 == 1 and abs(high) % 100 != 11 else "градусов"
        return f"от {low} до {high} {word}, {_sky(daily['weather_code'][i])}{chance}"

    if day == "today":
        return f"{place}, сегодня: {one(0)}."
    if day == "tomorrow":
        return f"{place}, завтра: {one(1)}."
    names = [_DAYS[date.fromisoformat(d).weekday()] for d in daily["time"]]
    return f"{place}. " + " ".join(f"{n.capitalize()}: {one(i)}." for i, n in enumerate(names))


def weather(
    city: str = "",
    day: str = "now",
    *,
    load_city: Callable[[], str],
    save_city: Callable[[str], None],
    client: httpx.Client | None = None,
) -> Result:
    """Погода сейчас, сегодня, завтра или на неделю; первый названный город запоминается."""
    if day not in ("now", "today", "tomorrow", "week"):
        return Result(False, "Не понял, на какой день нужна погода.")
    saved = load_city()
    wanted = (city if isinstance(city, str) else "").strip() or saved
    if not wanted:
        return Result(
            False, "Город пользователя неизвестен. Спроси, в каком он городе, и вызови снова с city."
        )
    own = client is None
    http = client or httpx.Client(timeout=8)
    try:
        found = _find_city(http, wanted)
        if found is None:
            return Result(False, f"Не нашёл город {wanted}.")
        answer = http.get(_FORECAST, params={
            "latitude": found["latitude"], "longitude": found["longitude"], "timezone": "auto",
            "forecast_days": 7, "wind_speed_unit": "ms",
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        })
        answer.raise_for_status()
        text = _describe(found["name"], answer.json(), day)
    except httpx.HTTPError:
        log.warning("погода: нет связи")
        return Result(False, "Не получилось узнать погоду: нет связи.")
    except (KeyError, IndexError, TypeError, ValueError):
        log.warning("погода: неожиданный ответ")
        return Result(False, "Сервис погоды ответил непонятно.")
    finally:
        if own:
            http.close()
    if not saved:
        save_city(found["name"])
    return Result(True, text)
