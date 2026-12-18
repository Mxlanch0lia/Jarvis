"""Управление текущим медиаплеером через WinRT SMTC."""

from __future__ import annotations

import asyncio
import logging

from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager,
)

from jarvis.core import Result

from ._com import ensure_com

log = logging.getLogger(__name__)

_ACTIONS = ("play", "pause", "toggle", "next", "previous")


async def _control(action: str) -> Result:
    """Асинхронно отправляет команду текущему медиасеансу."""
    manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
    session = manager.get_current_session()
    if session is None:
        return Result(False, "Сейчас ничего не играет.")
    # play и pause вызываем явно, чтобы пауза не запускала стоящую музыку.
    if action == "play":
        ok = await session.try_play_async()
    elif action == "pause":
        ok = await session.try_pause_async()
    elif action == "toggle":
        ok = await session.try_toggle_play_pause_async()
    elif action == "next":
        ok = await session.try_skip_next_async()
    else:
        ok = await session.try_skip_previous_async()
    if not ok:
        log.info("плеер не ответил на действие %s", action)
        return Result(False, "Плеер не ответил.")
    log.info("управление плеером: %s", action)
    return Result(True, "")


def media(action: str) -> Result:
    """Выполняет действие плеера: play, pause, toggle, next или previous."""
    if not isinstance(action, str) or action not in _ACTIONS:
        return Result(False, "Не понял действие с плеером.")
    try:
        ensure_com()
        return asyncio.run(_control(action))
    except Exception:
        log.exception("не удалось выполнить действие плеера %s", action)
        return Result(False, "Не получилось управлять плеером.")
