"""Напоминания на дату и время, в том числе повторяющиеся. Хранятся в reminders.json и
переживают перезапуск; пропущенные, пока компьютер был выключен, объявляются при запуске."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from jarvis import policy
from jarvis.config import PROJECT_ROOT
from jarvis.core import SAFE, Result, Tool

log = logging.getLogger(__name__)

PATH = PROJECT_ROOT / "reminders.json"
MAX_ITEMS = 100
MAX_TEXT = 300
REPEATS = ("none", "daily", "weekdays", "weekly")
_REPEAT_WORDS = {"daily": "каждый день", "weekdays": "по будням", "weekly": "каждую неделю"}
_WEEKDAYS = ("понедельник", "вторник", "среду", "четверг", "пятницу", "субботу", "воскресенье")
_ASKED_TO_CANCEL = r"отмен|удал|убер|сотри|снеси|не напомин|не надо напомин|забудь|выключи"
_GRACE = timedelta(minutes=2)  # опоздание до 2 минут (сон, загрузка) ещё не «пропущено»


def parse_time(value: str) -> datetime | None:
    value = (value or "").strip().replace("T", " ")
    for pattern in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M"):
        try:
            return datetime.strptime(value, pattern)
        except ValueError:
            continue
    return None


def next_time(at: datetime, repeat: str, now: datetime) -> datetime | None:
    """Следующий раз после now для повторяющегося напоминания."""
    if repeat == "none":
        return None
    step = timedelta(weeks=1) if repeat == "weekly" else timedelta(days=1)
    nxt = at
    if nxt <= now:
        skipped = (now - nxt) // step
        nxt += step * skipped
    while nxt <= now or (repeat == "weekdays" and nxt.weekday() >= 5):
        nxt += step
    return nxt


def when_words(at: datetime, now: datetime, repeat: str = "none") -> str:
    clock = f"в {at:%H:%M}"
    if repeat == "daily":
        return f"каждый день {clock}"
    if repeat == "weekdays":
        return f"по будням {clock}"
    if repeat == "weekly":
        return f"каждую {_WEEKDAYS[at.weekday()]} {clock}" if at.weekday() in (2, 4, 5) else f"каждый {_WEEKDAYS[at.weekday()]} {clock}"
    days = (at.date() - now.date()).days
    if days == 0:
        return f"сегодня {clock}"
    if days == 1:
        return f"завтра {clock}"
    if days == 2:
        return f"послезавтра {clock}"
    return f"{at:%d.%m.%Y} {clock}"


class Reminders:
    """Хранилище и фоновый поток, который объявляет напоминания вовремя."""

    def __init__(
        self,
        say: Callable[[str], None],
        path: Path | None = None,
        clock: Callable[[], datetime] = datetime.now,
        beep: Callable[[], None] | None = None,
        tick: float = 15.0,
        first_delay: float = 10.0,
    ) -> None:
        self._first_delay = first_delay
        self._say, self._path, self._now, self._tick = say, path or PATH, clock, tick
        self._beep = beep or _beep
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- хранение ---------------------------------------------------------------

    def _load(self) -> list[dict[str, str]]:
        try:
            data: Any = json.loads(self._path.read_text("utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            log.warning("файл напоминаний повреждён")
            return []
        if not isinstance(data, list):
            return []
        good = []
        for item in data:
            if (isinstance(item, dict) and isinstance(item.get("text"), str) and parse_time(str(item.get("at", "")))
                    and item.get("repeat", "none") in REPEATS):
                good.append(item)
        return good

    def _save(self, items: list[dict[str, str]]) -> None:
        temp = self._path.with_suffix(".tmp")
        temp.write_text(json.dumps(items, ensure_ascii=False, indent=1), "utf-8")
        os.replace(temp, self._path)

    # --- инструменты --------------------------------------------------------------

    def add(self, text: str, at: str = "", repeat: str = "none", in_minutes: float | None = None) -> Result:
        text = " ".join(str(text or "").split())[:MAX_TEXT]
        if not text:
            return Result(False, "О чём напомнить?")
        repeat = repeat or "none"
        if repeat not in REPEATS:
            return Result(False, "repeat: none, daily, weekdays или weekly.")
        now = self._now().replace(second=0, microsecond=0) if in_minutes is None else self._now()
        if in_minutes is not None:
            if isinstance(in_minutes, bool) or not isinstance(in_minutes, (int, float)) or not 0 < in_minutes <= 60 * 24 * 366:
                return Result(False, "in_minutes: от 1 минуты до года.")
            when = (self._now() + timedelta(minutes=in_minutes)).replace(microsecond=0)
        else:
            parsed = parse_time(at)
            if parsed is None:
                return Result(False, "Время нужно в виде ГГГГ-ММ-ДД ЧЧ:ММ.")
            when = parsed
        current = self._now()
        if repeat != "none":
            when = next_time(when, repeat, current - timedelta(seconds=1)) or when
        elif when <= current:
            return Result(False, f"Это время уже прошло: сейчас {current:%d.%m.%Y %H:%M}.")
        if when > current + timedelta(days=366 * 2):
            return Result(False, "Не дальше двух лет вперёд.")
        with self._lock:
            items = self._load()
            if len(items) >= MAX_ITEMS:
                return Result(False, "Напоминаний уже слишком много, удалите старые.")
            items.append({"id": uuid.uuid4().hex[:8], "text": text, "at": when.strftime("%Y-%m-%d %H:%M:%S"), "repeat": repeat})
            try:
                self._save(items)
            except OSError:
                return Result(False, "Не получилось сохранить напоминание.")
        self._wake.set()
        log.info("напоминание добавлено")
        _ = now
        return Result(True, f"Напомню {when_words(when, current, repeat)}: {text}")

    def listing(self) -> Result:
        with self._lock:
            items = sorted(self._load(), key=lambda i: i["at"])
        if not items:
            return Result(True, "Напоминаний нет.")
        now = self._now()
        lines = [f"{when_words(parse_time(i['at']) or now, now, i.get('repeat', 'none'))}: {i['text']}" for i in items]
        return Result(True, "Напоминания:\n" + "\n".join(lines[:30]))

    def cancel(self, query: str) -> Result:
        if not policy.user_asked(_ASKED_TO_CANCEL):
            return Result(False, "Отменяю напоминания только по просьбе пользователя.")
        query = str(query or "").strip()
        if not query:
            return Result(False, "Какое напоминание отменить?")
        with self._lock:
            items = self._load()
            if query.casefold() in ("все", "всё", "all"):
                kept, removed = [], items
            else:
                from jarvis.actions.files import _alike

                def score(item: dict[str, str]) -> float:
                    a, b = query.casefold(), item["text"].casefold()
                    return 1.0 if a in b or b in a else _alike(query, item["text"])

                ranked = sorted(items, key=score, reverse=True)
                if not ranked or score(ranked[0]) < 0.5:
                    known = "; ".join(i["text"] for i in sorted(items, key=lambda i: i["at"])[:15]) or "их нет"
                    return Result(False, f"Не нашёл такое напоминание. Есть: {known}.")
                removed = [ranked[0]]
                kept = [i for i in items if i is not ranked[0]]
            try:
                self._save(kept)
            except OSError:
                return Result(False, "Не получилось изменить напоминания.")
        if not removed:
            return Result(True, "Напоминаний и так нет.")
        if len(removed) == 1 and query.casefold() not in ("все", "всё", "all"):
            return Result(True, f"Отменил: {removed[0]['text']}")
        return Result(True, f"Отменил все напоминания: {len(removed)}.")

    # --- срабатывание ---------------------------------------------------------------

    def check(self, first: bool = False) -> None:
        """Объявить наступившие. first: при запуске, опоздавшие сильнее чем на 2 минуты пропущены."""
        now = self._now()
        due: list[str] = []
        missed: list[str] = []
        with self._lock:
            items = sorted(self._load(), key=lambda i: i["at"])  # называть по порядку времени
            kept = []
            for item in items:
                at = parse_time(item["at"])
                assert at is not None
                if at > now:
                    kept.append(item)
                    continue
                (missed if first and now - at > _GRACE else due).append(item["text"])
                following = next_time(at, item.get("repeat", "none"), now)
                if following is not None:
                    kept.append({**item, "at": following.strftime("%Y-%m-%d %H:%M:%S")})
            if not due and not missed:
                return
            try:
                self._save(kept)
            except OSError:
                log.warning("напоминания не сохранены после срабатывания")
        for text in due:
            self._fire(f"Напоминаю: {text}")
        if missed:
            unique = list(dict.fromkeys(missed))
            self._fire("Пока я был выключен, пропущены напоминания: " + "; ".join(unique[:10]) + ".")

    def _fire(self, text: str) -> None:
        try:
            self._beep()
        except Exception:
            log.exception("звук напоминания")
        try:
            self._say(text)
        except Exception:
            log.exception("напоминание не объявлено")

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="jarvis-reminders", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        first = True
        if self._stop.wait(self._first_delay):
            return
        while not self._stop.is_set():
            try:
                self.check(first)
            except Exception:
                log.exception("ошибка проверки напоминаний")
            first = False
            self._wake.wait(self._tick)
            self._wake.clear()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()


def _beep() -> None:
    import winsound

    winsound.MessageBeep(winsound.MB_ICONASTERISK)


def tools(reminders: Reminders) -> list[Tool]:
    return [
        Tool(
            "remind",
            "Поставить напоминание: «напомни завтра в 9 про собеседование», «каждый день в 8 напоминай выпить таблетки», "
            "«через 20 минут напомни выключить духовку». text: что сказать, коротко и по сути, обращаясь к пользователю "
            "(«Выключить духовку»). at: местные дата и время 'ГГГГ-ММ-ДД ЧЧ:ММ', считай от текущих даты и времени в "
            "начале сообщения пользователя. Для «через N минут/часов» вместо at дай in_minutes. "
            "repeat: none (по умолчанию), daily, weekdays (пн-пт), weekly. Если время не названо, спроси.",
            {"type": "object", "properties": {
                "text": {"type": "string"}, "at": {"type": "string"},
                "in_minutes": {"type": "number"}, "repeat": {"type": "string", "enum": list(REPEATS)},
            }, "required": ["text"]},
            reminders.add, SAFE,
        ),
        Tool("reminders_list", "Список будущих напоминаний.", {"type": "object", "properties": {}, "required": []},
             reminders.listing, SAFE),
        Tool(
            "reminder_cancel",
            "Отменить напоминание по просьбе пользователя. query: о чём оно (часть текста), или «все».",
            {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
            reminders.cancel, SAFE,
        ),
    ]


_ = re
