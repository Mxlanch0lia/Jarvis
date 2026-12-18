"""Время, дата и таймеры."""

from __future__ import annotations

import logging
import threading
import winsound
from datetime import datetime
from typing import Callable

from jarvis.core import Result

log = logging.getLogger(__name__)

_WEEKDAYS = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)
_MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)

# Для дат нужны порядковые: «семнадцатое декабря».
_DAYS = (
    "первое", "второе", "третье", "четвёртое", "пятое", "шестое", "седьмое",
    "восьмое", "девятое", "десятое", "одиннадцатое", "двенадцатое",
    "тринадцатое", "четырнадцатое", "пятнадцатое", "шестнадцатое",
    "семнадцатое", "восемнадцатое", "девятнадцатое", "двадцатое",
    "двадцать первое", "двадцать второе", "двадцать третье",
    "двадцать четвёртое", "двадцать пятое", "двадцать шестое",
    "двадцать седьмое", "двадцать восьмое", "двадцать девятое",
    "тридцатое", "тридцать первое",
)


def plural(n: int, one: str, few: str, many: str) -> str:
    """Выбирает форму слова для числа: 1 минута, 2 минуты, 5 минут."""
    value = abs(n) % 100
    if 11 <= value <= 14:
        return many
    value %= 10
    if value == 1:
        return one
    if 2 <= value <= 4:
        return few
    return many


def duration_words(seconds: int) -> str:
    """Длительность в винительном падеже: «5 минут», «1 минуту 30 секунд»."""
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours} {plural(hours, 'час', 'часа', 'часов')}")
    if minutes:
        parts.append(f"{minutes} {plural(minutes, 'минуту', 'минуты', 'минут')}")
    if secs:
        parts.append(f"{secs} {plural(secs, 'секунду', 'секунды', 'секунд')}")
    return " ".join(parts)


def time_now() -> Result:
    """Сообщает текущее время словами-числами."""
    now = datetime.now()
    hours = plural(now.hour, "час", "часа", "часов")
    minutes = plural(now.minute, "минута", "минуты", "минут")
    return Result(True, f"Сейчас {now.hour} {hours} {now.minute} {minutes}.")


def date_today() -> Result:
    """Сообщает сегодняшнюю дату и день недели."""
    now = datetime.now()
    weekday = _WEEKDAYS[now.weekday()]
    month = _MONTHS[now.month - 1]
    return Result(True, f"Сегодня {weekday}, {_DAYS[now.day - 1]} {month}.")


class TimerManager:
    """Таймеры обратного отсчёта: несколько одновременно, под Lock."""

    def __init__(self, say: Callable[[str], None]) -> None:
        self._say = say
        self._lock = threading.Lock()
        self._timers: list[threading.Timer] = []

    def set_timer(self, seconds: int) -> Result:
        """Запускает таймер на seconds секунд (1..86400)."""
        if (
            not isinstance(seconds, int)
            or isinstance(seconds, bool)
            or not 1 <= seconds <= 86400
        ):
            return Result(False, "Таймер можно поставить от 1 секунды до 24 часов.")
        phrase = duration_words(seconds)

        def fire() -> None:
            try:
                winsound.MessageBeep()
            except Exception:
                log.exception("не удалось проиграть звук таймера")
            try:
                self._say(f"Таймер на {phrase} завершён.")
            except Exception:
                log.exception("не удалось озвучить срабатывание таймера")
            with self._lock:
                if timer in self._timers:
                    self._timers.remove(timer)

        timer = threading.Timer(seconds, fire)
        timer.daemon = True
        with self._lock:
            self._timers.append(timer)
        timer.start()
        log.info("таймер установлен на %s секунд", seconds)
        return Result(True, f"Таймер на {phrase} поставлен.")

    def cancel_all(self) -> Result:
        """Отменяет все активные таймеры."""
        with self._lock:
            timers = list(self._timers)
            self._timers.clear()
        if not timers:
            return Result(False, "Таймеров нет.")
        for timer in timers:
            timer.cancel()
        log.info("отменено таймеров: %s", len(timers))
        return Result(True, "Таймер отменён.")
