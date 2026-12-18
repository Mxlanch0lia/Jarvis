"""Поставщик моделей Anthropic через официальный SDK."""

from __future__ import annotations

import base64
import json
import logging
import threading
from typing import Any, Callable

import anthropic

from jarvis.core import Tool
from jarvis.llm.base import (
    AssistantTurn,
    Cancelled,
    LLMError,
    ModelProfile,
    Reply,
    ToolCall,
    ToolTurn,
    Turn,
    Usage,
    UserTurn,
)

log = logging.getLogger(__name__)

_STOP_REASONS = {
    "end_turn": "end",
    "stop_sequence": "end",
    "tool_use": "tools",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "refusal": "refusal",
    "pause_turn": "pause",
}


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """Достаёт поле из объекта или словаря."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


class AnthropicProvider:
    """Один запрос к Anthropic Messages API."""

    def __init__(self, profile: ModelProfile, api_key: str, *, client: Any | None = None) -> None:
        self._profile = profile
        self._api_key = api_key or ""
        self._owns_client = client is None
        self._client_closed = False
        self._client = client if client is not None else self._make_client()

    def _make_client(self) -> Any:
        """Создаёт клиент SDK."""
        params: dict[str, Any] = {
            "api_key": self._api_key,
            "timeout": 60,
            "max_retries": 2,
        }
        # Адрес задаём явно, чтобы ANTHROPIC_BASE_URL из окружения не увёл ключ в другое место.
        params["base_url"] = self._profile.base_url or "https://api.anthropic.com"
        return anthropic.Anthropic(**params)

    def _build_messages(self, turns: list[Turn]) -> list[dict[str, Any]]:
        """Переводит историю в формат Anthropic."""
        messages: list[dict[str, Any]] = []
        for turn in turns:
            if isinstance(turn, UserTurn):
                messages.append({"role": "user", "content": turn.text})
            elif isinstance(turn, AssistantTurn):
                if turn.raw_key == self._profile.raw_key and turn.raw is not None:
                    # Родные блоки (включая thinking) возвращаем как есть.
                    messages.append({"role": "assistant", "content": turn.raw})
                    continue
                blocks: list[dict[str, Any]] = []
                if turn.text:
                    blocks.append({"type": "text", "text": turn.text})
                for call in turn.calls:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call.id,
                            "name": call.name,
                            "input": call.args,
                        }
                    )
                if blocks:
                    messages.append({"role": "assistant", "content": blocks})
            elif isinstance(turn, ToolTurn):
                # Все результаты инструментов идут одним сообщением user.
                content = [
                    {
                        "type": "tool_result",
                        "tool_use_id": output.call_id,
                        "content": _tool_content(output),
                        "is_error": output.is_error,
                    }
                    for output in turn.outputs
                ]
                messages.append({"role": "user", "content": content})
        return messages

    def _build_params(
        self,
        system: str,
        turns: list[Turn],
        tools: list[Tool],
    ) -> dict[str, Any]:
        """Собирает параметры запроса без запрещённых полей."""
        params: dict[str, Any] = {
            "model": self._profile.model,
            "max_tokens": self._profile.max_tokens,
            "system": system,
            "messages": self._build_messages(turns),
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            params["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.parameters,
                    "eager_input_streaming": True,
                }
                for tool in tools
            ]
        if tools and not self._profile.base_url:
            # Поиск выполняет сервер Anthropic; у посредников его может не быть.
            params["tools"].append({"type": "web_search_20260318", "name": "web_search", "max_uses": 3})
        if self._profile.effort:
            params["output_config"] = {"effort": self._profile.effort}
        return params

    def _map_error(self, exc: Exception) -> LLMError:
        """Превращает ошибку SDK в понятный LLMError."""
        if isinstance(exc, LLMError):
            return exc
        if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
            return LLMError("Ключ не подошёл. Проверьте его в настройках.", kind="auth")
        if isinstance(exc, anthropic.PaymentRequiredError) or (
            isinstance(exc, anthropic.BadRequestError) and _has_credit_balance(exc)
        ):
            return LLMError("На балансе API закончились деньги.", kind="credits")
        if isinstance(exc, (anthropic.RateLimitError, anthropic.OverloadedError)):
            return LLMError(
                "Модель перегружена или превышен лимит запросов. Попробуйте позже.",
                kind="limit",
            )
        if isinstance(exc, anthropic.NotFoundError):
            return LLMError("Модель не найдена.", kind="bad_request")
        if isinstance(exc, (anthropic.APITimeoutError, anthropic.APIConnectionError)):
            return LLMError("Нет связи с моделью.", kind="network")
        if isinstance(exc, anthropic.APIStatusError):
            return LLMError(f"Ошибка модели, код {exc.status_code}.", kind="other")
        return LLMError("Ошибка модели.", kind="other")

    def _extract_reply(
        self, final: Any, on_text: Callable[[str], None], saw_text: bool
    ) -> Reply:
        """Собирает Reply из финального сообщения SDK."""
        content = _field(final, "content", []) or []
        texts: list[str] = []
        calls: list[ToolCall] = []
        for block in content:
            block_type = _field(block, "type")
            if block_type == "text":
                text = _field(block, "text", "")
                if isinstance(text, str) and text:
                    texts.append(text)
            elif block_type == "tool_use":
                call_id = str(_field(block, "id", "") or "")
                name = str(_field(block, "name", "") or "")
                raw_input = _field(block, "input", None)
                if isinstance(raw_input, dict):
                    calls.append(ToolCall(id=call_id, name=name, args=raw_input))
                else:
                    calls.append(
                        ToolCall(
                            id=call_id,
                            name=name,
                            args={},
                            error="Модель прислала неверные аргументы команды.",
                        )
                    )

        stop = _STOP_REASONS.get(str(_field(final, "stop_reason", "") or ""), "end")
        if stop in ("length", "refusal"):
            # Обрезанный или отклонённый вызов выполнять нельзя.
            calls = ()

        text = "".join(texts)
        if not saw_text and text:
            on_text(text)

        usage_obj = _field(final, "usage", None)
        usage = Usage(
            input=int(_field(usage_obj, "input_tokens", 0) or 0),
            output=int(_field(usage_obj, "output_tokens", 0) or 0),
            cache_read=int(_field(usage_obj, "cache_read_input_tokens", 0) or 0),
            cache_write=int(_field(usage_obj, "cache_creation_input_tokens", 0) or 0),
            searches=int(_field(_field(usage_obj, "server_tool_use", None), "web_search_requests", 0) or 0),
        )
        turn = AssistantTurn(
            text=text,
            calls=tuple(calls),
            raw=content,
            raw_key=self._profile.raw_key,
        )
        return Reply(turn=turn, usage=usage, stop=stop)

    def chat(
        self,
        system: str,
        turns: list[Turn],
        tools: list[Tool],
        on_text: Callable[[str], None],
        cancel: threading.Event,
        session_id: str,
    ) -> Reply:
        """Отправляет запрос и читает поток событий."""
        if cancel.is_set():
            raise Cancelled
        params = self._build_params(system, turns, tools)
        if self._client_closed and self._owns_client:
            self._client = self._make_client()
            self._client_closed = False

        stream_holder: dict[str, Any] = {}
        stop_watch = threading.Event()
        watchdog_fired = False

        def watch() -> None:
            nonlocal watchdog_fired
            # Опрос события отмены, чтобы вовремя закрыть поток или клиента.
            while not stop_watch.wait(0.05):
                if cancel.is_set():
                    watchdog_fired = True
                    stream = stream_holder.get("stream")
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                    try:
                        close = getattr(self._client, "close", None)
                        if callable(close):
                            close()
                    except Exception:
                        pass
                    return

        thread = threading.Thread(target=watch, name="jarvis-anthropic-cancel", daemon=True)
        thread.start()
        saw_text = False
        gap = False  # после последнего текста ещё не было разделителя
        try:
            try:
                manager = self._client.messages.stream(**params)
                with manager as stream:
                    stream_holder["stream"] = stream
                    for event in stream:
                        if cancel.is_set():
                            raise Cancelled
                        if (
                            gap
                            and _field(event, "type") == "content_block_start"
                            and _field(_field(event, "content_block"), "type") != "text"
                        ):
                            # Текст перед поиском закончен: пробел отделяет его от ответа
                            # и позволяет произнести «Сейчас посмотрю.» сразу.
                            on_text(" ")
                            gap = False
                        if _field(event, "type") == "content_block_delta":
                            delta = _field(event, "delta")
                            if _field(delta, "type") == "text_delta":
                                piece = _field(delta, "text", "")
                                if isinstance(piece, str) and piece:
                                    saw_text = gap = True
                                    on_text(piece)
                    if cancel.is_set():
                        raise Cancelled
                    final = stream.get_final_message()
                if cancel.is_set():
                    raise Cancelled
                reply = self._extract_reply(final, on_text, saw_text)
                if cancel.is_set():
                    raise Cancelled
                return reply
            except Cancelled:
                raise
            except ValueError:
                if cancel.is_set() or watchdog_fired:
                    raise Cancelled from None
                log.warning("Модель %s вернула ответ с битым JSON", self._profile.id)
                raise LLMError("Модель вернула некорректный ответ.") from None
            except Exception as exc:
                if cancel.is_set() or watchdog_fired:
                    raise Cancelled from None
                mapped = self._map_error(exc)
                log.warning("Ошибка запроса к модели %s: %s", self._profile.id, mapped.kind)
                raise mapped from None
        finally:
            stop_watch.set()
            thread.join()
            if watchdog_fired and self._owns_client:
                self._client_closed = True


def _tool_content(output: Any) -> Any:
    """Текст, а если есть снимок, то текст и картинка."""
    if output.image is None:
        return output.content
    data = base64.b64encode(output.image).decode("ascii")
    return [
        {"type": "text", "text": output.content},
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}},
    ]


def _has_credit_balance(exc: Exception) -> bool:
    """Проверяет, что ошибка 400 про закончившийся баланс."""
    parts = [str(exc)]
    body = getattr(exc, "body", None)
    if isinstance(body, str):
        parts.append(body)
    elif body is not None:
        try:
            parts.append(json.dumps(body, ensure_ascii=False, default=str))
        except Exception:
            pass
    return "credit balance" in " ".join(parts).lower()
