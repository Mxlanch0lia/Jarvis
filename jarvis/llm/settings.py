"""Настройки моделей: чтение и атомарная запись settings.json."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from jarvis.config import PROJECT_ROOT
from jarvis.llm.base import LLMSettings, ModelProfile

log = logging.getLogger(__name__)

SETTINGS_PATH = PROJECT_ROOT / "settings.json"
VALID_KINDS = ("anthropic", "openai")


class SettingsError(Exception):
    """Ошибка файла настроек моделей."""


def default_settings() -> LLMSettings:
    """Настройки по умолчанию."""
    profiles = [
        ModelProfile(
            id="haiku",
            title="Claude Haiku 5.5",
            kind="anthropic",
            model="claude-haiku-5-5",
            effort="low",
            price_input=0.10,
            price_output=0.50,
            price_cache_read=0.01,
            price_cache_write=0.125,
        ),
        ModelProfile(
            id="sonnet",
            title="Claude Sonnet 5.5",
            kind="anthropic",
            model="claude-sonnet-5-5",
            effort="medium",
            max_tokens=16000,
            price_input=2.0,
            price_output=10.0,
            price_cache_read=0.10,
            price_cache_write=2.50,
        ),
        ModelProfile(
            id="opus",
            title="Claude Opus 5.5",
            kind="anthropic",
            model="claude-opus-5-5",
            effort="medium",
            max_tokens=16000,
            price_input=4.0,
            price_output=20.0,
            price_cache_read=0.20,
            price_cache_write=5.0,
        ),
        ModelProfile(
            id="deepseek-go",
            title="DeepSeek (OpenCode Go)",
            kind="openai",
            model="deepseek-v4.1-flash",
            base_url="https://opencode.ai/inference/go/openai/v1",
            effort="low",
            subscription=True,
        ),
        ModelProfile(
            id="ember-go",
            title="Muse Ember 1.1 (OpenCode Go)",
            kind="openai",
            model="muse-ember-1.1",
            base_url="https://opencode.ai/inference/go/openai/v1",
            effort="low",  # на minimal обещает действия, но не всегда их выполняет
            subscription=True,
        ),
        ModelProfile(
            id="ollama",
            title="Локальная (Ollama)",
            kind="openai",
            model="qwen3",
            base_url="http://127.0.0.1:11434/v1",
            needs_key=False,
            subscription=True,
        ),
    ]
    return LLMSettings(
        profiles=profiles,
        fast_id="haiku",
        strong_id="sonnet",
        monthly_limit_usd=5.0,
    )


def _require_str(
    data: dict[str, Any], key: str, *, default: str | None = None, required: bool = False
) -> str:
    """Читает строковое поле с проверкой типа."""
    if key not in data:
        if required:
            raise SettingsError(f"В настройках не хватает поля «{key}».")
        return "" if default is None else default
    value = data[key]
    if not isinstance(value, str):
        raise SettingsError(f"Поле «{key}» должно быть строкой.")
    return value


def _require_bool(data: dict[str, Any], key: str, default: bool) -> bool:
    """Читает логическое поле с проверкой типа."""
    if key not in data:
        return default
    value = data[key]
    if not isinstance(value, bool):
        raise SettingsError(f"Поле «{key}» должно быть true или false.")
    return value


def _require_int(data: dict[str, Any], key: str, default: int) -> int:
    """Читает целое положительное поле, не считая bool числом."""
    if key not in data:
        return default
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsError(f"Поле «{key}» должно быть целым числом.")
    if value <= 0:
        raise SettingsError(f"Поле «{key}» должно быть больше нуля.")
    return value


def _require_price(data: dict[str, Any], key: str) -> float | None:
    """Читает цену или None."""
    if key not in data or data[key] is None:
        return None
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(f"Поле «{key}» должно быть числом или пустым.")
    if value < 0:
        raise SettingsError(f"Поле «{key}» не может быть отрицательным.")
    return float(value)


def _require_limit(data: dict[str, Any], key: str, default: float) -> float:
    """Читает месячный лимит."""
    if key not in data:
        return default
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(f"Поле «{key}» должно быть числом.")
    if value < 0:
        raise SettingsError(f"Поле «{key}» не может быть отрицательным.")
    return float(value)


def _read_profile(raw: Any, index: int) -> ModelProfile:
    """Читает один профиль модели."""
    if not isinstance(raw, dict):
        raise SettingsError(f"Профиль №{index + 1} должен быть объектом.")
    profile_id = _require_str(raw, "id", required=True)
    title = _require_str(raw, "title", required=True)
    kind = _require_str(raw, "kind", required=True)
    model = _require_str(raw, "model", required=True)
    if not profile_id.strip():
        raise SettingsError(f"У профиля №{index + 1} пустой id.")
    if kind not in VALID_KINDS:
        raise SettingsError(f"Неизвестный тип модели «{kind}».")
    return ModelProfile(
        id=profile_id,
        title=title,
        kind=kind,
        model=model,
        base_url=_require_str(raw, "base_url", default=""),
        needs_key=_require_bool(raw, "needs_key", True),
        effort=_require_str(raw, "effort", default=""),
        max_tokens=_require_int(raw, "max_tokens", 4096),
        subscription=_require_bool(raw, "subscription", False),
        price_input=_require_price(raw, "price_input"),
        price_output=_require_price(raw, "price_output"),
        price_cache_read=_require_price(raw, "price_cache_read"),
        price_cache_write=_require_price(raw, "price_cache_write"),
    )


def load_settings(path: Path | str = SETTINGS_PATH) -> LLMSettings:
    """Читает settings.json; испорченный файл не трогает."""
    target = Path(path)
    if not target.exists():
        return default_settings()
    try:
        with target.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        log.warning("Не удалось прочитать настройки моделей из %s", target.name)
        raise SettingsError(
            f"Не удалось прочитать настройки из {target.name}: файл повреждён."
        ) from None
    if not isinstance(data, dict):
        raise SettingsError("Файл настроек должен содержать объект.")

    defaults = default_settings()
    if "profiles" in data:
        raw_profiles = data["profiles"]
        if not isinstance(raw_profiles, list):
            raise SettingsError("Поле «profiles» должно быть списком.")
        profiles = [_read_profile(item, i) for i, item in enumerate(raw_profiles)]
        seen: set[str] = set()
        for profile in profiles:
            if profile.id in seen:
                raise SettingsError(f"Профиль с id «{profile.id}» повторяется.")
            seen.add(profile.id)
    else:
        profiles = defaults.profiles

    # Модели, появившиеся в новых версиях, добавляем один раз: удалённые не возвращаем.
    known = data.get("known_defaults")
    known_ids = set(known) if isinstance(known, list) else {"haiku", "sonnet", "opus", "deepseek-go", "ollama"}
    have = {profile.id for profile in profiles}
    profiles += [p for p in defaults.profiles if p.id not in known_ids and p.id not in have]

    return LLMSettings(
        profiles=profiles,
        fast_id=_require_str(data, "fast_id", default=defaults.fast_id),
        strong_id=_require_str(data, "strong_id", default=defaults.strong_id),
        monthly_limit_usd=_require_limit(
            data, "monthly_limit_usd", defaults.monthly_limit_usd
        ),
    )


def _profile_to_dict(profile: ModelProfile) -> dict[str, Any]:
    """Только известные поля профиля; ключей здесь нет."""
    return {
        "id": profile.id,
        "title": profile.title,
        "kind": profile.kind,
        "model": profile.model,
        "base_url": profile.base_url,
        "needs_key": profile.needs_key,
        "effort": profile.effort,
        "max_tokens": profile.max_tokens,
        "subscription": profile.subscription,
        "price_input": profile.price_input,
        "price_output": profile.price_output,
        "price_cache_read": profile.price_cache_read,
        "price_cache_write": profile.price_cache_write,
    }


def save_settings(settings: LLMSettings, path: Path | str = SETTINGS_PATH) -> None:
    """Атомарно сохраняет настройки во временный файл рядом и os.replace."""
    target = Path(path)
    payload = {
        "profiles": [_profile_to_dict(profile) for profile in settings.profiles],
        "fast_id": settings.fast_id,
        "strong_id": settings.strong_id,
        "monthly_limit_usd": settings.monthly_limit_usd,
        "known_defaults": [profile.id for profile in default_settings().profiles],
    }
    tmp_name = ""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=f"{target.name}.", suffix=".tmp"
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
        tmp_name = ""
    except OSError:
        log.warning("Не удалось сохранить настройки моделей")
        raise SettingsError("Не удалось сохранить настройки моделей.") from None
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
