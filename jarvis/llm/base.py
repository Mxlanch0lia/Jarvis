"""Контракт между мозгом и моделями: история, ответы, ошибки.

История не зависит от поставщика: можно сменить модель посреди разговора.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, Union

from jarvis.core import Tool


# Anthropic: 10 долларов за 1000 поисков.
SEARCH_PRICE = 0.01


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]
    # Текст ошибки, если модель прислала негодный JSON; такой вызов не выполняют.
    error: str = ""


@dataclass(frozen=True)
class ToolOutput:
    call_id: str
    content: str
    is_error: bool = False
    image: bytes | None = None  # JPEG


@dataclass(frozen=True)
class UserTurn:
    text: str


@dataclass(frozen=True)
class AssistantTurn:
    text: str
    calls: tuple[ToolCall, ...] = ()
    # Родные блоки ответа (включая thinking): их возвращают без изменений,
    # но только той же модели. raw_key = ModelProfile.raw_key того, кто их создал.
    raw: Any = None
    raw_key: str = ""


@dataclass(frozen=True)
class ToolTurn:
    outputs: tuple[ToolOutput, ...]


Turn = Union[UserTurn, AssistantTurn, ToolTurn]


@dataclass(frozen=True)
class Usage:
    input: int = 0  # без кэша
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    searches: int = 0  # поисков в интернете на стороне поставщика


@dataclass(frozen=True)
class Reply:
    turn: AssistantTurn
    usage: Usage
    # "end" | "tools" | "length" (обрезано по длине) | "refusal" |
    # "pause" (поставщик ждёт того же запроса с этим ходом, чтобы продолжить)
    stop: str


@dataclass
class ModelProfile:
    """Подключённая модель. Цены в долларах за миллион токенов; None: неизвестны."""

    id: str
    title: str
    kind: str  # "anthropic" | "openai" (любой совместимый API, в том числе локальный)
    model: str
    base_url: str = ""
    needs_key: bool = True
    effort: str = ""  # пусто: не передавать
    max_tokens: int = 4096
    subscription: bool = False  # оплачено подпиской: в расходы не входит
    price_input: float | None = None
    price_output: float | None = None
    price_cache_read: float | None = None
    price_cache_write: float | None = None

    @property
    def raw_key(self) -> str:
        return f"{self.kind}|{self.base_url}|{self.model}"

    def cost(self, usage: Usage) -> float | None:
        """Стоимость запроса в долларах; None, если цена неизвестна."""
        if self.subscription:
            return 0.0
        search_cost = usage.searches * SEARCH_PRICE
        if self.price_input is None or self.price_output is None:
            return None
        read = self.price_input if self.price_cache_read is None else self.price_cache_read
        write = self.price_input if self.price_cache_write is None else self.price_cache_write
        return (
            usage.input * self.price_input
            + usage.output * self.price_output
            + usage.cache_read * read
            + usage.cache_write * write
        ) / 1_000_000 + search_cost


class LLMError(Exception):
    """Ошибка модели. Сообщение на русском, без ключей, годится для показа и озвучки."""

    def __init__(self, message: str, *, kind: str = "other") -> None:
        super().__init__(message)
        # "auth" | "credits" | "limit" | "network" | "bad_request" | "other"
        self.kind = kind


class Cancelled(Exception):
    """Пользователь прервал ответ."""


class Provider(Protocol):
    """Один запрос к модели. Инструменты выполняет мозг, не поставщик."""

    def chat(
        self,
        system: str,
        turns: list[Turn],
        tools: list[Tool],
        on_text: Callable[[str], None],
        cancel: threading.Event,
        session_id: str,
    ) -> Reply:
        """on_text получает куски текста по мере прихода.

        cancel проверяется на каждом событии и должен прерывать ожидание ответа
        не позже чем через 0.3 с: тогда Cancelled. Ошибки: только LLMError.
        """
        ...


@dataclass
class LLMSettings:
    profiles: list[ModelProfile] = field(default_factory=list)
    fast_id: str = ""  # разговор и простые задачи
    strong_id: str = ""  # сложное
    monthly_limit_usd: float = 5.0

    def get(self, profile_id: str) -> ModelProfile | None:
        return next((p for p in self.profiles if p.id == profile_id), None)
