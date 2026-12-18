"""Хранение ключей моделей в системном хранилище через keyring."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

import keyring
from keyring.errors import PasswordDeleteError

from jarvis.llm.base import LLMError, ModelProfile

log = logging.getLogger(__name__)

SERVICE = "Jarvis"


def key_slot(profile: ModelProfile) -> str:
    """Слот ключа: общий для Anthropic без base_url, иначе хост base_url."""
    base_url = profile.base_url.strip()
    if profile.kind == "anthropic" and not base_url:
        return "anthropic"
    host = urlsplit(base_url).hostname if base_url else None
    if not host and base_url:
        host = base_url.split("/", 1)[0].split(":", 1)[0]
    if host:
        return host.lower()
    return profile.id or "default"


def get_key(profile: ModelProfile) -> str | None:
    """Возвращает сохранённый ключ профиля или None."""
    try:
        return keyring.get_password(SERVICE, key_slot(profile))
    except Exception:
        log.warning("Хранилище ключей недоступно при чтении")
        raise LLMError("Не удалось прочитать ключ из хранилища.", kind="other") from None


def set_key(profile: ModelProfile, value: str | None) -> None:
    """Сохраняет ключ без пробелов; пустое значение удаляет ключ."""
    slot = key_slot(profile)
    text = (value or "").strip()
    if not text:
        try:
            keyring.delete_password(SERVICE, slot)
        except PasswordDeleteError:
            return
        except Exception:
            log.warning("Хранилище ключей недоступно при удалении")
            raise LLMError("Не удалось удалить ключ из хранилища.", kind="other") from None
        return
    try:
        keyring.set_password(SERVICE, slot, text)
    except Exception:
        log.warning("Хранилище ключей недоступно при записи")
        raise LLMError("Не удалось сохранить ключ в хранилище.", kind="other") from None


def has_key(profile: ModelProfile) -> bool:
    """Есть ли сохранённый ключ у профиля."""
    key = get_key(profile)
    return bool(key and key.strip())
