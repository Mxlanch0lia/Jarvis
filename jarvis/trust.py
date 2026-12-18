"""Программы и сайты, где пользователь разрешил обычные нажатия без вопроса.

Доверие выдаёт только голос пользователя, у модели такого инструмента нет.
На отправку, покупку, удаление и установку доверие не действует (safety.is_hard).
"""

from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)
_lock = threading.Lock()


def program(name: str) -> str:
    return f"программа:{' '.join(name.split()).casefold()}" if name.strip() else ""


def site(host: str) -> str:
    host = host.strip().casefold().removeprefix("www.")
    return f"сайт:{host}" if host else ""


def is_trusted(key: str) -> bool:
    from jarvis import prefs

    return bool(key) and key in prefs.current().trusted


def allow(key: str) -> None:
    _change(key, True)


def revoke(key: str) -> bool:
    return _change(key, False)


def _change(key: str, add: bool) -> bool:
    from jarvis import prefs

    with _lock:
        state = prefs.current()
        if not key or (key in state.trusted) == add:
            return False
        state.trusted = [*state.trusted, key] if add else [k for k in state.trusted if k != key]
        try:
            prefs.save_prefs(state)
        except OSError:
            log.warning("доверие не сохранено, действует до перезапуска")
    log.info("доверие %s", "выдано" if add else "отозвано")
    return True


def label(key: str) -> str:
    return key.partition(":")[2]
