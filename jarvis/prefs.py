"""То, что меняют из меню: имя, субтитры, озвучка. Важнее config.toml."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from jarvis.config import PROJECT_ROOT
from jarvis.names import DEFAULT_NAME

log = logging.getLogger(__name__)

PREFS_PATH = PROJECT_ROOT / "prefs.json"


@dataclass
class Prefs:
    name: str = DEFAULT_NAME
    subtitles: bool = True
    speak: bool = True
    city: str = ""
    trusted: list[str] = field(default_factory=list)  # см. trust.py
    learn: bool = True  # подводить итоги разговоров и запоминать полезное
    wake: bool = False  # слушать имя без клавиши: микрофон открыт постоянно
    journal: bool = True  # записывать диалог на этом ПК


def load_prefs(path: Path | None = None, *, speak: bool = True) -> Prefs:
    """Читает настройки; негодные значения заменяет стандартными."""
    from jarvis.names import check_name

    prefs = Prefs(speak=speak)
    target = path or PREFS_PATH
    try:
        data = json.loads(target.read_text("utf-8"))
    except FileNotFoundError:
        return prefs
    except (OSError, ValueError):
        log.warning("Не удалось прочитать %s", target.name)
        return prefs
    if not isinstance(data, dict):
        return prefs
    for key in ("subtitles", "speak", "journal", "wake", "learn"):
        if isinstance(data.get(key), bool):
            setattr(prefs, key, data[key])
    if isinstance(data.get("trusted"), list):
        prefs.trusted = [t for t in data["trusted"] if isinstance(t, str)][:200]
    if isinstance(data.get("city"), str):
        prefs.city = data["city"][:100]
    if isinstance(data.get("name"), str):
        try:
            prefs.name = check_name(data["name"])
        except ValueError:
            log.warning("Имя в %s не подходит", target.name)
    return prefs


def save_prefs(prefs: Prefs, path: Path | None = None) -> None:
    target = path or PREFS_PATH
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(asdict(prefs), ensure_ascii=False, indent=2), "utf-8")
    os.replace(temp, target)


# Город спрашивает погода из рабочего потока, остальное меняет меню.
_active: Prefs | None = None


def use(prefs: Prefs) -> None:
    """Делает настройки общими для программы, чтобы меню и погода не затирали друг друга."""
    global _active
    _active = prefs


def current() -> Prefs:
    global _active
    if _active is None:
        _active = load_prefs()
    return _active


def load_city() -> str:
    return (_active or load_prefs()).city


def save_city(city: str) -> None:
    prefs = _active or load_prefs()
    prefs.city = city
    try:
        save_prefs(prefs)
    except OSError:
        log.warning("Город не сохранён")
