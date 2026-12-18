"""Окна рабочего стола и скриншоты."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import comtypes.client
from PIL import ImageGrab

from jarvis.core import Result

from ._com import ensure_com

log = logging.getLogger(__name__)

_ACTIONS = ("minimize", "restore")


def windows_desktop(action: str) -> Result:
    """Сворачивает все окна (minimize) или восстанавливает их (restore)."""
    if not isinstance(action, str) or action not in _ACTIONS:
        return Result(False, "Не понял действие с окнами.")
    try:
        ensure_com()
        shell = comtypes.client.CreateObject("Shell.Application")
        if action == "minimize":
            shell.MinimizeAll()
        else:
            shell.UndoMinimizeALL()
    except Exception:
        log.exception("не удалось выполнить действие с окнами: %s", action)
        return Result(False, "Не получилось выполнить действие с окнами.")
    log.info("рабочий стол: %s", action)
    return Result(True, "Готово.")


def _unique_path(directory: Path, stem: str) -> Path:
    """Подбирает имя файла, не перезаписывая существующий."""
    candidate = directory / f"{stem}.png"
    counter = 2
    while candidate.exists():
        candidate = directory / f"{stem} ({counter}).png"
        counter += 1
    return candidate


def screenshot(screenshots_dir: Path) -> Result:
    """Сохраняет снимок всех экранов в screenshots_dir."""
    try:
        directory = Path(screenshots_dir)
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H-%M-%S")
        path = _unique_path(directory, f"Jarvis {stamp}")
        image = ImageGrab.grab(all_screens=True)
        image.save(path)
    except Exception:
        log.exception("не удалось сделать скриншот")
        return Result(False, "Не получилось сделать скриншот.")
    log.info("скриншот сохранён: %s", path)
    return Result(True, "Скриншот сохранён.")
