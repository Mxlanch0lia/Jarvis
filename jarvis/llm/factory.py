"""Создание поставщиков моделей и проверка подключения."""

from __future__ import annotations

import logging
import threading
import time

from jarvis.core import Result, Tool
from jarvis.llm.anthropic_provider import AnthropicProvider
from jarvis.llm.base import LLMError, ModelProfile, Provider, UserTurn
from jarvis.llm.openai_provider import OpenAIProvider

log = logging.getLogger(__name__)


def make_provider(profile: ModelProfile, key: str | None) -> Provider:
    """Создаёт поставщика по типу профиля."""
    clean_key = (key or "").strip()
    if profile.needs_key and not clean_key:
        raise LLMError(
            f"Не задан ключ для модели {profile.title or profile.id}. Откройте настройки.",
            kind="auth",
        )
    if profile.kind == "anthropic":
        return AnthropicProvider(profile, clean_key)
    if profile.kind == "openai":
        return OpenAIProvider(profile, clean_key)
    raise LLMError(f"Неизвестный тип модели: {profile.kind}.", kind="bad_request")


def _test_tool() -> Tool:
    """Один простой инструмент для проверки вызова инструментов."""
    return Tool(
        name="check_connection",
        description=(
            "Проверочный инструмент. Вызови его с пустыми аргументами, "
            "чтобы подтвердить, что вызов инструментов работает."
        ),
        parameters={"type": "object", "properties": {}, "required": []},
        func=lambda **_: Result(True, "Готово."),
    )


def test_profile(profile: ModelProfile, key: str | None) -> str:
    """Делает короткий запрос и сообщает, вызывает ли модель инструменты."""
    provider = make_provider(profile, key)
    cancel = threading.Event()
    started = time.perf_counter()
    try:
        reply = provider.chat(
            "Это техническая проверка связи. Обязательно вызови инструмент "
            "check_connection и не пиши длинного ответа.",
            [UserTurn("Проверка связи. Вызови инструмент check_connection.")],
            [_test_tool()],
            lambda _chunk: None,
            cancel,
            "jarvis-check",
        )
    except LLMError:
        raise
    except Exception:
        log.warning("Не удалось проверить модель %s", profile.id)
        raise LLMError("Не удалось проверить модель.", kind="other") from None
    elapsed = time.perf_counter() - started
    if reply.turn.calls:
        seconds = f"{elapsed:.1f}".replace(".", ",")
        return f"Работает: {seconds} с, вызывает инструменты."
    return "Отвечает, но инструменты не вызывает."


# Чтобы pytest не принимал импортированную функцию за тест.
test_profile.__test__ = False  # type: ignore[attr-defined]
