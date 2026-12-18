"""Настройки Jarvis: чтение config.toml из корня проекта."""

from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config.toml"
VALID_VOICES = ("aidar", "baya", "kseniya", "eugene", "xenia")


class ConfigError(Exception):
    """Ошибка в файле настроек config.toml."""


@dataclass
class Config:
    """Настройки приложения со значениями по умолчанию."""

    hotkey: str = "ctrl+j"
    microphone: str = ""
    voice: str = "eugene"
    speak: bool = True
    stt_model: str = "gigaam-v4-e2e-rnnt"
    stt_quantization: str = "int8"
    screenshots_dir: str = ""
    # Агент для больших задач с кодом: auto (Claude Code, если установлен, иначе OpenCode), claude, opencode.
    code_agent: str = "auto"
    code_model: str = "deepseek-v4.1-flash"  # модель OpenCode Go
    code_permission: str = "auto"  # режим разрешений Claude Code
    aliases: dict[str, str] = field(default_factory=dict)

    def screenshots_path(self) -> Path:
        """Папка для скриншотов: из настроек или Pictures/Jarvis."""
        if self.screenshots_dir.strip():
            return Path(self.screenshots_dir).expanduser()
        return Path.home() / "Pictures" / "Jarvis"


def _read_string(data: dict[str, Any], key: str, default: str) -> str:
    if key not in data:
        return default
    value = data[key]
    if not isinstance(value, str):
        raise ConfigError(f"Параметр «{key}» должен быть строкой.")
    return value


def load_config(path: Path | None = None) -> Config:
    """Читает config.toml; если файла нет, возвращает значения по умолчанию."""
    target = Path(path) if path is not None else CONFIG_PATH
    if not target.exists():
        log.debug("Файл настроек не найден: %s, использую значения по умолчанию", target)
        return Config()
    try:
        with target.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Не удалось разобрать {target.name}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Не удалось прочитать {target}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("Файл настроек должен содержать таблицу параметров.")

    config = Config(
        hotkey=_read_string(data, "hotkey", Config.hotkey),
        microphone=_read_string(data, "microphone", Config.microphone),
        voice=_read_string(data, "voice", Config.voice),
        speak=Config.speak,
        stt_model=_read_string(data, "stt_model", Config.stt_model),
        stt_quantization=_read_string(data, "stt_quantization", Config.stt_quantization),
        screenshots_dir=_read_string(data, "screenshots_dir", Config.screenshots_dir),
        code_agent=_read_string(data, "code_agent", Config.code_agent),
        code_model=_read_string(data, "code_model", Config.code_model),
        code_permission=_read_string(data, "code_permission", Config.code_permission),
    )
    if config.code_agent not in ("auto", "claude", "opencode"):
        raise ConfigError("Параметр «code_agent»: auto, claude или opencode.")
    if config.code_permission not in ("default", "acceptEdits", "plan", "auto", "dontAsk"):
        raise ConfigError("Параметр «code_permission»: default, acceptEdits, plan, auto или dontAsk.")
    if not config.hotkey.strip():
        raise ConfigError("Параметр «hotkey» не может быть пустым.")
    if config.voice not in VALID_VOICES:
        raise ConfigError(
            f"Неизвестный голос «{config.voice}». Допустимые: {', '.join(VALID_VOICES)}."
        )
    if "speak" in data:
        if not isinstance(data["speak"], bool):
            raise ConfigError("Параметр «speak» должен быть true или false.")
        config.speak = data["speak"]
    if "aliases" in data:
        aliases = data["aliases"]
        if not isinstance(aliases, dict):
            raise ConfigError("Раздел [aliases] должен быть таблицей «имя = программа».")
        result: dict[str, str] = {}
        for key, value in aliases.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ConfigError("В разделе [aliases] ключи и значения должны быть строками.")
            result[key] = value
        config.aliases = result
    return config
