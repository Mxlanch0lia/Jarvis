"""Громкость и звук: обёртка над pycaw (IAudioEndpointVolume)."""

from __future__ import annotations

import logging
from typing import Any

from pycaw.pycaw import AudioUtilities

from jarvis.core import Result

from ._com import ensure_com

log = logging.getLogger(__name__)


def _is_int(value: object) -> bool:
    """bool не считаем числом."""
    return isinstance(value, int) and not isinstance(value, bool)


def _endpoint_volume() -> Any:
    speakers = AudioUtilities.GetSpeakers()
    if speakers is None:
        raise RuntimeError("не найдено устройство вывода звука")
    return speakers.EndpointVolume


def get_volume() -> int:
    """Возвращает текущую громкость в процентах (только чтение)."""
    ensure_com()
    endpoint = _endpoint_volume()
    return int(round(endpoint.GetMasterVolumeLevelScalar() * 100))


def volume_set(percent: int) -> Result:
    """Устанавливает громкость 0..100 процентов."""
    if not _is_int(percent) or not 0 <= percent <= 100:
        return Result(False, "Громкость должна быть целым числом от 0 до 100.")
    try:
        ensure_com()
        endpoint = _endpoint_volume()
        if percent > 0:
            endpoint.SetMute(0, None)
        endpoint.SetMasterVolumeLevelScalar(percent / 100.0, None)
    except Exception:
        log.exception("не удалось установить громкость %s", percent)
        return Result(False, "Не получилось изменить громкость.")
    log.info("громкость установлена: %s%%", percent)
    return Result(True, f"Громкость {percent}%.")


def volume_change(delta: int) -> Result:
    """Меняет громкость на delta процентов с ограничением 0..100."""
    if not _is_int(delta) or not -100 <= delta <= 100:
        return Result(False, "Изменение громкости должно быть целым числом от -100 до 100.")
    try:
        ensure_com()
        endpoint = _endpoint_volume()
        current = int(round(endpoint.GetMasterVolumeLevelScalar() * 100))
        target = max(0, min(100, current + delta))
        if delta > 0:
            # При увеличении громкости снимаем mute.
            endpoint.SetMute(0, None)
        endpoint.SetMasterVolumeLevelScalar(target / 100.0, None)
    except Exception:
        log.exception("не удалось изменить громкость на %s", delta)
        return Result(False, "Не получилось изменить громкость.")
    log.info("громкость изменена на %s: %s%%", delta, target)
    return Result(True, f"Громкость {target}%.")


def mute(on: bool) -> Result:
    """Включает (on=True) или выключает (on=False) звук."""
    if not isinstance(on, bool):
        return Result(False, "Нужно указать, включить или выключить звук.")
    try:
        ensure_com()
        _endpoint_volume().SetMute(1 if on else 0, None)
    except Exception:
        log.exception("не удалось переключить звук")
        return Result(False, "Не получилось изменить звук.")
    log.info("звук %s", "выключен" if on else "включён")
    return Result(True, "Звук выключен." if on else "Звук включён.")
