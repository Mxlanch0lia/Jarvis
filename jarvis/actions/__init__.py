"""Регистрация всех действий Jarvis в Registry."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from jarvis.core import CONFIRM, Registry, Result, SAFE, Tool

from jarvis import memory, prefs

from . import coder as coder_mod
from . import reminders as reminders_mod
from . import browser, files, screen, system, tabs, vision, apps, clock, desktop, media, telegram, volume, weather, windows

log = logging.getLogger(__name__)


def register_all(
    registry: Registry,
    say: Callable[[str], None],
    screenshots_dir: Path,
    aliases: dict[str, str] | None = None,
    web: browser.BrowserSession | None = None,
    coder: coder_mod.Coder | None = None,
    reminders: reminders_mod.Reminders | None = None,
) -> browser.BrowserSession:
    """Регистрирует 16 инструментов действий; close_app требует подтверждения."""
    shots_dir = Path(screenshots_dir)
    timers = clock.TimerManager(say)
    web = web or browser.BrowserSession()
    # Индекс программ грузится в фоне один раз, чтобы open_app не ждал при первом вызове.
    apps.start_index()

    def _open_app(name: str, new_window: bool = False) -> Result:
        return apps.open_app(name, aliases=aliases, new_window=new_window is True)

    def _open_site(site: str) -> Result:
        return apps.open_site(site)

    def _web_search(query: str) -> Result:
        return apps.web_search(query)

    def _volume_set(percent: int) -> Result:
        return volume.volume_set(percent)

    def _volume_change(delta: int) -> Result:
        return volume.volume_change(delta)

    def _mute(on: bool) -> Result:
        return volume.mute(on)

    def _media(action: str) -> Result:
        return media.media(action)

    def _windows_desktop(action: str) -> Result:
        return desktop.windows_desktop(action)

    def _screenshot() -> Result:
        return desktop.screenshot(shots_dir)

    def _timer_set(seconds: int) -> Result:
        return timers.set_timer(seconds)

    def _timer_cancel() -> Result:
        return timers.cancel_all()

    def _time_now() -> Result:
        return clock.time_now()

    def _date_today() -> Result:
        return clock.date_today()

    def _list_windows() -> Result:
        return windows.list_windows()

    def _open_folder(name: str) -> Result:
        return windows.open_folder(name)

    def _close_app(name: str) -> Result:
        return windows.prepare_close(name, aliases=aliases)

    registry.add(
        Tool(
            name="open_app",
            description=(
                "Открыть программу. Если она уже открыта, показывает её окно; новое окно только с new_window."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Название программы, например Discord или Блокнот.",
                    },
                    "new_window": {"type": "boolean", "description": "Пользователь просит именно новое окно."},
                },
                "required": ["name"],
            },
            func=_open_app,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="open_site",
            description="Открыть сайт по известному имени (youtube, github) или домену (github.com).",
            parameters={
                "type": "object",
                "properties": {
                    "site": {
                        "type": "string",
                        "description": "Известное имя сайта или домен без схемы.",
                    },
                },
                "required": ["site"],
            },
            func=_open_site,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="browser_search",
            description="Открыть в браузере страницу Google с результатами, когда пользователь хочет посмотреть сам.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Поисковый запрос.",
                    },
                },
                "required": ["query"],
            },
            func=_web_search,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="site_search",
            description="Открыть в браузере страницу с результатами поиска на известном сайте.",
            parameters={
                "type": "object",
                "properties": {
                    "site": {"type": "string", "enum": sorted(apps._SITE_SEARCH)},
                    "query": {"type": "string", "description": "Что искать."},
                },
                "required": ["site", "query"],
            },
            func=apps.site_search,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="window_control",
            description=(
                "Окно уже открытой программы: focus показать, maximize на весь экран, minimize свернуть, "
                "close_one закрыть одно верхнее окно (остальные останутся; всю программу закрывает close_app)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Название программы."},
                    "action": {"type": "string", "enum": ["focus", "maximize", "minimize", "close_one"]},
                },
                "required": ["name", "action"],
            },
            func=lambda name, action: windows.window_control(name, action, aliases),
            risk=CONFIRM,
            two_step=True,
        )
    )
    registry.add(
        Tool(
            name="weather",
            description="Узнать погоду. Без city берётся город пользователя.",
            parameters={
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "Город в именительном падеже, если назван."},
                    "day": {"type": "string", "enum": ["now", "today", "tomorrow", "week"]},
                },
                "required": [],
            },
            func=lambda city="", day="now": weather.weather(
                city, day, load_city=prefs.load_city, save_city=prefs.save_city
            ),
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="telegram_message",
            description=(
                "Написать сообщение в Telegram. Программа сама найдёт чат и спросит подтверждение "
                "перед отправкой."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "contact": {"type": "string", "description": "Имя чата, как в списке Telegram."},
                    "text": {"type": "string", "description": "Текст сообщения дословно."},
                },
                "required": ["contact", "text"],
            },
            func=telegram.prepare_message,
            risk=CONFIRM,
            two_step=True,
        )
    )
    registry.add(
        Tool(
            name="volume_set",
            description="Установить громкость звука от 0 до 100 процентов.",
            parameters={
                "type": "object",
                "properties": {
                    "percent": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 100,
                        "description": "Громкость в процентах, 0..100.",
                    },
                },
                "required": ["percent"],
            },
            func=_volume_set,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="volume_change",
            description="Изменить громкость на указанное число процентов (от -100 до 100).",
            parameters={
                "type": "object",
                "properties": {
                    "delta": {
                        "type": "integer",
                        "minimum": -100,
                        "maximum": 100,
                        "description": "Изменение громкости в процентах, -100..100.",
                    },
                },
                "required": ["delta"],
            },
            func=_volume_change,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="mute",
            description="Включить или выключить звук.",
            parameters={
                "type": "object",
                "properties": {
                    "on": {
                        "type": "boolean",
                        "description": "True — выключить звук, False — включить.",
                    },
                },
                "required": ["on"],
            },
            func=_mute,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="media",
            description="Управлять воспроизведением музыки или видео.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["play", "pause", "toggle", "next", "previous"],
                        "description": "Действие плеера: play, pause, toggle, next, previous.",
                    },
                },
                "required": ["action"],
            },
            func=_media,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="windows_desktop",
            description="Свернуть все окна (minimize) или восстановить их (restore).",
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["minimize", "restore"],
                        "description": "Действие с окнами: minimize или restore.",
                    },
                },
                "required": ["action"],
            },
            func=_windows_desktop,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="screenshot",
            description="Сделать скриншот всех экранов и сохранить его.",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
            },
            func=_screenshot,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="timer_set",
            description="Поставить таймер на указанное число секунд (от 1 до 86400).",
            parameters={
                "type": "object",
                "properties": {
                    "seconds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 86400,
                        "description": "Длительность таймера в секундах, 1..86400.",
                    },
                },
                "required": ["seconds"],
            },
            func=_timer_set,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="timer_cancel",
            description="Отменить все запущенные таймеры.",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
            },
            func=_timer_cancel,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="time_now",
            description="Сообщить текущее время.",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
            },
            func=_time_now,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="date_today",
            description="Сообщить сегодняшнюю дату и день недели.",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
            },
            func=_date_today,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="list_windows",
            description="Показать список открытых на компьютере программ.",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
            },
            func=_list_windows,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="open_folder",
            description="Открыть системную папку: загрузки, рабочий стол, документы, изображения, музыку, видео или папку со скриншотами.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "enum": [
                            "downloads",
                            "desktop",
                            "documents",
                            "pictures",
                            "music",
                            "videos",
                            "jarvis_screenshots",
                        ],
                        "description": "Название папки: downloads, desktop, documents, pictures, music, videos или jarvis_screenshots.",
                    },
                },
                "required": ["name"],
            },
            func=_open_folder,
            risk=SAFE,
        )
    )
    registry.add(
        Tool(
            name="close_app",
            description="Закрыть запущенную программу по её названию, отправив окнам команду закрытия.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Название программы, например Discord.",
                    },
                },
                "required": ["name"],
            },
            func=_close_app,
            risk=CONFIRM,
            two_step=True,
        )
    )
    coder = coder or coder_mod.Coder(say)
    reminders = reminders or reminders_mod.Reminders(say)
    for tool in (*vision.tools(), *tabs.tools(), *screen.tools(), *files.tools(Path.home()), *system.tools(), *browser.tools(web),
                 *memory.tools(), *coder_mod.tools(coder), *reminders_mod.tools(reminders)):
        registry.add(tool)
    return web
