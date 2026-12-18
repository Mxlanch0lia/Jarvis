"""Журнал диалога для разбора ошибок: только на этом ПК, выключается в меню."""

from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
from typing import Any

from jarvis.config import PROJECT_ROOT

PATH = PROJECT_ROOT / "logs" / "dialog.log"
# Содержимое этих ответов не записываем: там бывают пароли и личные тексты.
_PRIVATE = {"clipboard_get", "clipboard_set", "read_file", "window_read", "browser_read", "browser_open", "run_powershell"}

_log = logging.getLogger("jarvis.dialog_journal")
_log.propagate = False
_enabled = False


def set_enabled(enabled: bool) -> None:
    global _enabled
    _enabled = bool(enabled)
    if _enabled and not _log.handlers:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(PATH, maxBytes=500_000, backupCount=1, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%d.%m %H:%M:%S"))
        _log.addHandler(handler)
        _log.setLevel(logging.INFO)


def write(who: str, text: str, limit: int = 600) -> None:
    if _enabled:
        line = " ".join(str(text).split())
        _log.info("%s: %s", who, line[:limit] + ("…" if len(line) > limit else ""))


def tool(name: str, args: dict[str, Any], ok: bool, speech: str, seconds: float) -> None:
    if not _enabled:
        return
    shown = "(текст не записан)" if name == "clipboard_set" else json.dumps(args, ensure_ascii=False, default=str)[:300]
    answer = f"({len(speech)} знаков)" if ok and name in _PRIVATE else speech
    write("  действие", f"{name} {shown} → {'ок' if ok else 'НЕТ'} {answer} [{seconds:.1f} с]", 700)
