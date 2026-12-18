"""Тесты поставщиков моделей Anthropic и OpenAI без сети."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable

import anthropic
import httpx
import pytest

from jarvis.core import Result, Tool
from jarvis.llm.anthropic_provider import AnthropicProvider
from jarvis.llm.base import (
    AssistantTurn,
    Cancelled,
    LLMError,
    ModelProfile,
    Reply,
    ToolCall,
    ToolOutput,
    ToolTurn,
    Usage,
    UserTurn,
)
from jarvis.llm.factory import make_provider, test_profile
from jarvis.llm.openai_provider import OpenAIProvider


def _anthropic_profile(**overrides: Any) -> ModelProfile:
    data: dict[str, Any] = {
        "id": "haiku",
        "title": "Claude Haiku 5.5",
        "kind": "anthropic",
        "model": "claude-haiku-5-5",
        "effort": "low",
        "max_tokens": 2048,
    }
    data.update(overrides)
    return ModelProfile(**data)


def _openai_profile(**overrides: Any) -> ModelProfile:
    data: dict[str, Any] = {
        "id": "deepseek-go",
        "title": "DeepSeek (OpenCode Go)",
        "kind": "openai",
        "model": "deepseek-v4.1-flash",
        "base_url": "https://opencode.ai/inference/go/openai/v1",
        "effort": "medium",
    }
    data.update(overrides)
    return ModelProfile(**data)


def _tool(name: str = "check") -> Tool:
    return Tool(
        name=name,
        description="Проверочный инструмент",
        parameters={"type": "object", "properties": {"a": {"type": "string"}}},
        func=lambda **_: Result(True, "Готово."),
    )


class _FakeStream:
    """Фальшивый поток SDK: события, финальное сообщение и блокировка."""

    def __init__(
        self,
        events: list[Any],
        final: Any = None,
        *,
        entered: threading.Event | None = None,
        wait: threading.Event | None = None,
        release: threading.Event | None = None,
        error: Exception | None = None,
    ) -> None:
        self._events = events
        self._final = final
        self._entered = entered
        self._wait = wait
        self._release = release
        self._error = error
        self.closed = threading.Event()

    def __enter__(self) -> "_FakeStream":
        if self._entered is not None:
            self._entered.set()
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def __iter__(self):
        if self._wait is not None and self._release is not None:
            self._wait.set()
            self._release.wait(3.0)
            return
        if self._error is not None:
            raise self._error
        yield from self._events

    def close(self) -> None:
        self.closed.set()
        if self._release is not None:
            self._release.set()

    def get_final_message(self) -> Any:
        return self._final


class _FakeClient:
    """Фальшивый клиент Anthropic с перехватом параметров."""

    def __init__(
        self,
        *,
        events: list[Any] | None = None,
        final: Any = None,
        error: Exception | None = None,
        wait: threading.Event | None = None,
        release: threading.Event | None = None,
        entered: threading.Event | None = None,
        stream_error: Exception | None = None,
    ) -> None:
        self.params: dict[str, Any] = {}
        self.closed = threading.Event()
        self._events = events or []
        self._final = final
        self._error = error
        self._wait = wait
        self._release = release
        self._entered = entered
        self._stream_error = stream_error

        def stream(**kwargs: Any) -> Any:
            self.params = kwargs
            if self._stream_error is not None:
                raise self._stream_error
            return _FakeStream(
                self._events,
                self._final,
                entered=self._entered,
                wait=self._wait,
                release=self._release,
                error=self._error,
            )

        self.messages = SimpleNamespace(stream=stream)

    def close(self) -> None:
        self.closed.set()
        if self._release is not None:
            self._release.set()


def _final_message(
    content: list[Any],
    *,
    stop_reason: str = "end_turn",
    usage: Any = None,
) -> Any:
    if usage is None:
        usage = SimpleNamespace(
            input_tokens=10,
            output_tokens=5,
            cache_read_input_tokens=None,
            cache_creation_input_tokens=None,
        )
    return SimpleNamespace(content=content, stop_reason=stop_reason, usage=usage)


def _anthropic_text_events(*parts: str) -> list[Any]:
    return [
        SimpleNamespace(
            type="content_block_delta",
            delta=SimpleNamespace(type="text_delta", text=part),
        )
        for part in parts
    ]


# --- Anthropic -----------------------------------------------------------------


def test_anthropic_init_uses_sdk_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, Any]] = []

    class FakeAnthropic:
        def __init__(self, **kwargs: Any) -> None:
            captured.append(kwargs)

    monkeypatch.setattr(anthropic, "Anthropic", FakeAnthropic)
    AnthropicProvider(_anthropic_profile(), "sk-key")
    AnthropicProvider(_anthropic_profile(base_url="https://proxy.example/v1"), "sk-key")
    assert captured[0] == {"api_key": "sk-key", "timeout": 60, "max_retries": 2, "base_url": "https://api.anthropic.com"}
    assert captured[1]["base_url"] == "https://proxy.example/v1"
    assert captured[1]["timeout"] == 60
    assert captured[1]["max_retries"] == 2


def test_anthropic_request_params_and_text_stream() -> None:
    final = _final_message(
        [SimpleNamespace(type="text", text="Привет, мир")],
        usage=SimpleNamespace(
            input_tokens=12,
            output_tokens=7,
            cache_read_input_tokens=3,
            cache_creation_input_tokens=2,
        ),
    )
    client = _FakeClient(events=_anthropic_text_events("Привет, ", "мир"), final=final)
    provider = AnthropicProvider(_anthropic_profile(), "sk-key", client=client)
    chunks: list[str] = []
    reply = provider.chat(
        "Система",
        [UserTurn("Вопрос")],
        [_tool("check")],
        chunks.append,
        threading.Event(),
        "session-1",
    )
    assert chunks == ["Привет, ", "мир"]
    assert reply.stop == "end"
    assert reply.turn.text == "Привет, мир"
    assert reply.turn.calls == ()
    assert reply.turn.raw_key == _anthropic_profile().raw_key
    assert reply.turn.raw is final.content
    assert reply.usage == Usage(input=12, output=7, cache_read=3, cache_write=2)

    params = client.params
    assert params["model"] == "claude-haiku-5-5"
    assert params["max_tokens"] == 2048
    assert params["system"] == "Система"
    assert params["messages"] == [{"role": "user", "content": "Вопрос"}]
    assert params["cache_control"] == {"type": "ephemeral"}
    assert params["output_config"] == {"effort": "low"}
    assert params["tools"] == [
        {
            "name": "check",
            "description": "Проверочный инструмент",
            "input_schema": {"type": "object", "properties": {"a": {"type": "string"}}},
            "eager_input_streaming": True,
        },
        {"type": "web_search_20260318", "name": "web_search", "max_uses": 3},
    ]
    forbidden = {
        "temperature",
        "top_p",
        "top_k",
        "thinking",
        "tool_choice",
        "fallbacks",
        "prefill",
    }
    assert forbidden.isdisjoint(params)


def test_anthropic_effort_omitted_when_empty() -> None:
    final = _final_message([SimpleNamespace(type="text", text="ok")])
    client = _FakeClient(events=_anthropic_text_events("ok"), final=final)
    provider = AnthropicProvider(_anthropic_profile(effort=""), "sk-key", client=client)
    provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert "output_config" not in client.params
    assert "tools" not in client.params


def test_anthropic_usage_none_fields_become_zero() -> None:
    final = _final_message(
        [SimpleNamespace(type="text", text="ok")],
        usage=SimpleNamespace(
            input_tokens=4,
            output_tokens=None,
            cache_read_input_tokens=None,
            cache_creation_input_tokens=None,
        ),
    )
    client = _FakeClient(events=_anthropic_text_events("ok"), final=final)
    provider = AnthropicProvider(_anthropic_profile(), "sk-key", client=client)
    reply = provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert reply.usage == Usage(input=4, output=0, cache_read=0, cache_write=0)


def test_anthropic_messages_raw_reconstruction_and_tool_results() -> None:
    profile = _anthropic_profile()
    final = _final_message([SimpleNamespace(type="text", text="ok")])
    client = _FakeClient(events=_anthropic_text_events("ok"), final=final)
    provider = AnthropicProvider(profile, "sk-key", client=client)
    raw_blocks = [
        {"type": "thinking", "thinking": "думаю", "signature": "sig"},
        {"type": "text", "text": "было"},
        {"type": "tool_use", "id": "t1", "name": "check", "input": {"a": "1"}},
    ]
    other_call = ToolCall(id="t2", name="check", args={"a": "2"})
    turns = [
        AssistantTurn(text="сырое", calls=(other_call,), raw=raw_blocks, raw_key=profile.raw_key),
        AssistantTurn(text="", calls=(other_call,), raw=raw_blocks, raw_key="other|url|model"),
        AssistantTurn(
            text="ответ",
            calls=(ToolCall(id="t3", name="check", args={"a": "3"}),),
            raw_key="",
        ),
        ToolTurn(
            outputs=(
                ToolOutput("t1", "результат 1"),
                ToolOutput("t2", "ошибка 2", is_error=True),
            )
        ),
    ]
    provider.chat("s", turns, [], lambda _t: None, threading.Event(), "sid")
    messages = client.params["messages"]
    assert messages[0]["content"] is raw_blocks
    # При чужом raw блоки собираются заново, пустой текст не отправляется.
    assert messages[1] == {
        "role": "assistant",
        "content": [{"type": "tool_use", "id": "t2", "name": "check", "input": {"a": "2"}}],
    }
    assert messages[2] == {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "ответ"},
            {"type": "tool_use", "id": "t3", "name": "check", "input": {"a": "3"}},
        ],
    }
    # Все результаты инструментов в одном сообщении user.
    assert messages[3] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "результат 1", "is_error": False},
            {"type": "tool_result", "tool_use_id": "t2", "content": "ошибка 2", "is_error": True},
        ],
    }


def test_anthropic_tool_calls_and_bad_input() -> None:
    content = [
        SimpleNamespace(type="text", text="сейчас"),
        SimpleNamespace(type="tool_use", id="t1", name="check", input={"a": "1"}),
        SimpleNamespace(type="tool_use", id="t2", name="check", input=["плохо"]),
    ]
    final = _final_message(content, stop_reason="tool_use")
    client = _FakeClient(events=_anthropic_text_events("сейчас"), final=final)
    provider = AnthropicProvider(_anthropic_profile(), "sk-key", client=client)
    reply = provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert reply.stop == "tools"
    assert reply.turn.calls[0] == ToolCall(id="t1", name="check", args={"a": "1"})
    assert reply.turn.calls[1].id == "t2"
    assert reply.turn.calls[1].args == {}
    assert reply.turn.calls[1].error


@pytest.mark.parametrize(
    ("reason", "expected_stop"),
    [
        ("end_turn", "end"),
        ("stop_sequence", "end"),
        ("tool_use", "tools"),
        ("max_tokens", "length"),
        ("model_context_window_exceeded", "length"),
        ("refusal", "refusal"),
    ],
)
def test_anthropic_stop_reasons_and_truncated_calls(
    reason: str, expected_stop: str
) -> None:
    content = [
        SimpleNamespace(type="text", text="часть"),
        SimpleNamespace(type="tool_use", id="t1", name="check", input={"a": "1"}),
    ]
    final = _final_message(content, stop_reason=reason)
    client = _FakeClient(events=_anthropic_text_events("часть"), final=final)
    provider = AnthropicProvider(_anthropic_profile(), "sk-key", client=client)
    reply = provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert reply.stop == expected_stop
    if reason in ("max_tokens", "model_context_window_exceeded", "refusal"):
        assert reply.turn.calls == ()
    else:
        assert len(reply.turn.calls) == 1


def test_anthropic_broken_json_becomes_llm_error(caplog: pytest.LogCaptureFixture) -> None:
    client = _FakeClient(error=ValueError('битый JSON {"secret":"sk-secret"}'))
    provider = AnthropicProvider(_anthropic_profile(), "sk-secret", client=client)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(LLMError) as info:
            provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert "sk-secret" not in str(info.value)
    assert "sk-secret" not in caplog.text
    assert info.value.kind == "other"


def _anthropic_error(name: str, status: int, message: str = "err") -> Exception:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    if name == "APITimeoutError":
        return anthropic.APITimeoutError(request=request)
    if name == "APIConnectionError":
        return anthropic.APIConnectionError(request=request)
    response = httpx.Response(status, request=request)
    cls = getattr(anthropic, name)
    return cls(message, response=response, body={"error": message})


@pytest.mark.parametrize(
    ("factory_args", "kind", "message_part"),
    [
        (("AuthenticationError", 401, "bad key sk-secret"), "auth", "Ключ не подошёл"),
        (("PermissionDeniedError", 403, "denied sk-secret"), "auth", "Ключ не подошёл"),
        (("PaymentRequiredError", 402, "balance sk-secret"), "credits", "закончились деньги"),
        (("BadRequestError", 400, "Your credit balance is too low"), "credits", "закончились деньги"),
        (("RateLimitError", 429, "rate sk-secret"), "limit", "лимит"),
        (("OverloadedError", 529, "overloaded sk-secret"), "limit", "лимит"),
        (("NotFoundError", 404, "model sk-secret"), "bad_request", "Модель не найдена"),
        (("APITimeoutError", 408, "timeout sk-secret"), "network", "Нет связи"),
        (("APIConnectionError", 0, "conn sk-secret"), "network", "Нет связи"),
        (("InternalServerError", 500, "boom sk-secret"), "other", "500"),
    ],
)
def test_anthropic_error_mapping_and_no_key_leak(
    factory_args: tuple[str, int, str],
    kind: str,
    message_part: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    error = _anthropic_error(*factory_args)
    client = _FakeClient(stream_error=error)
    provider = AnthropicProvider(_anthropic_profile(), "sk-secret", client=client)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(LLMError) as info:
            provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert info.value.kind == kind
    assert message_part in str(info.value)
    assert "sk-secret" not in str(info.value)
    assert "sk-secret" not in caplog.text


def test_anthropic_cancel_before_start_and_during_wait() -> None:
    final = _final_message([SimpleNamespace(type="text", text="ok")])
    client = _FakeClient(events=_anthropic_text_events("ok"), final=final)
    provider = AnthropicProvider(_anthropic_profile(), "sk-key", client=client)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        provider.chat("s", [UserTurn("u")], [], lambda _t: None, cancel, "sid")
    assert client.params == {}

    entered = threading.Event()
    wait = threading.Event()
    release = threading.Event()
    waiting_client = _FakeClient(
        final=final, entered=entered, wait=wait, release=release
    )
    waiting_provider = AnthropicProvider(_anthropic_profile(), "sk-key", client=waiting_client)
    cancel = threading.Event()
    result: dict[str, Any] = {}

    def run() -> None:
        try:
            waiting_provider.chat(
                "s", [UserTurn("u")], [], lambda _t: None, cancel, "sid"
            )
        except BaseException as exc:  # noqa: BLE001 - сохраняем для проверки
            result["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    assert wait.wait(1.0)
    started = time.perf_counter()
    cancel.set()
    thread.join(2.0)
    elapsed = time.perf_counter() - started
    assert not thread.is_alive()
    assert elapsed < 0.5
    assert isinstance(result.get("error"), Cancelled)
    assert waiting_client.closed.is_set()
    assert not any(t.name == "jarvis-anthropic-cancel" and t.is_alive() for t in threading.enumerate())


# --- OpenAI --------------------------------------------------------------------


def _sse(*lines: Any, done: bool = True) -> bytes:
    chunks: list[str] = []
    for item in lines:
        if isinstance(item, str):
            chunks.append(item + "\n\n")
        else:
            chunks.append("data: " + json.dumps(item, ensure_ascii=False) + "\n\n")
    if done:
        chunks.append("data: [DONE]\n\n")
    return "".join(chunks).encode("utf-8")


def _openai_transport(
    body: bytes, *, status: int = 200, capture: dict[str, Any] | None = None
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            capture["request"] = request
            capture["json"] = json.loads(request.content.decode("utf-8"))
            capture["headers"] = dict(request.headers)
        return httpx.Response(
            status,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            content=body,
        )

    return httpx.MockTransport(handler)


def test_openai_request_format_sse_usage_and_reasoning() -> None:
    body = _sse(
        ": keep-alive",
        {"choices": [{"delta": {"role": "assistant", "reasoning_content": "думаю"}, "finish_reason": None}]},
        {"choices": [{"delta": {"content": "При"}, "finish_reason": None}]},
        {"choices": [{"delta": {"content": "вет"}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {
            "choices": [],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "prompt_tokens_details": {"cached_tokens": 30},
            },
        },
    )
    capture: dict[str, Any] = {}
    provider = OpenAIProvider(
        _openai_profile(), "sk-secret", transport=_openai_transport(body, capture=capture)
    )
    chunks: list[str] = []
    reply = provider.chat(
        "Система",
        [UserTurn("Вопрос")],
        [_tool("check")],
        chunks.append,
        threading.Event(),
        "session-42",
    )
    assert chunks == ["При", "вет"]
    assert reply.turn.text == "Привет"
    assert reply.turn.raw["reasoning_content"] == "думаю"
    assert reply.turn.raw["content"] == "Привет"
    assert reply.turn.raw_key == _openai_profile().raw_key
    assert reply.usage == Usage(input=70, output=20, cache_read=30, cache_write=0)
    assert reply.stop == "end"

    request: httpx.Request = capture["request"]
    assert str(request.url) == "https://opencode.ai/inference/go/openai/v1/chat/completions"
    headers = {k.lower(): v for k, v in capture["headers"].items()}
    assert headers["authorization"] == "Bearer sk-secret"
    assert headers["user-agent"] == "jarvis-assistant/0.2"
    assert headers["x-opencode-session"] == "session-42"
    payload = capture["json"]
    assert payload["model"] == "deepseek-v4.1-flash"
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["reasoning_effort"] == "medium"
    assert payload["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "check",
                "description": "Проверочный инструмент",
                "parameters": {"type": "object", "properties": {"a": {"type": "string"}}},
            },
        }
    ]
    assert payload["messages"][0] == {"role": "system", "content": "Система"}
    assert payload["messages"][1] == {"role": "user", "content": "Вопрос"}


def test_openai_request_without_key_or_effort_and_session_only_for_opencode() -> None:
    body = _sse(
        {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]},
    )
    capture: dict[str, Any] = {}
    profile = _openai_profile(
        base_url="http://127.0.0.1:11434/v1", effort="", needs_key=False
    )
    provider = OpenAIProvider(profile, "", transport=_openai_transport(body, capture=capture))
    provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "session-1")
    headers = {k.lower(): v for k, v in capture["headers"].items()}
    assert "authorization" not in headers
    assert "x-opencode-session" not in headers
    assert "reasoning_effort" not in capture["json"]
    assert "tools" not in capture["json"]

    capture2: dict[str, Any] = {}
    profile2 = _openai_profile(base_url="https://api.example.com/v1")
    provider2 = OpenAIProvider(
        profile2, "sk-key", transport=_openai_transport(body, capture=capture2)
    )
    provider2.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "session-9")
    headers2 = {k.lower(): v for k, v in capture2["headers"].items()}
    assert headers2["authorization"] == "Bearer sk-key"
    assert "x-opencode-session" not in headers2


def test_openai_tool_calls_chunks_ids_and_bad_arguments() -> None:
    body = _sse(
        {"choices": [{"delta": {"content": "зову"}, "finish_reason": None}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "check", "arguments": '{"a":'},
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '"1"}'}},
                            {
                                "index": 1,
                                "type": "function",
                                "function": {"name": "other", "arguments": "[1, 2]"},
                            },
                            {
                                "index": 2,
                                "function": {"name": "broken", "arguments": "{oops"},
                            },
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    )
    provider = OpenAIProvider(
        _openai_profile(), "sk-key", transport=_openai_transport(body)
    )
    reply = provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert reply.stop == "tools"
    assert reply.turn.text == "зову"
    calls = reply.turn.calls
    assert calls[0] == ToolCall(id="call_1", name="check", args={"a": "1"})
    assert calls[1].id and calls[1].name == "other"
    assert calls[1].args == {}
    assert calls[1].error
    assert calls[2].id and calls[2].name == "broken"
    assert calls[2].args == {}
    assert calls[2].error
    # id придуман для вызовов без id
    assert calls[1].id != calls[2].id
    raw_calls = reply.turn.raw["tool_calls"]
    assert raw_calls[0]["id"] == "call_1"
    assert raw_calls[0]["function"]["arguments"] == '{"a":"1"}'


def test_openai_stop_reason_stop_with_calls_is_tools_and_length_drops_calls() -> None:
    body = _sse(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "function": {"name": "check", "arguments": "{}"},
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
    )
    provider = OpenAIProvider(
        _openai_profile(), "sk-key", transport=_openai_transport(body)
    )
    reply = provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert reply.stop == "tools"
    assert len(reply.turn.calls) == 1

    body_len = _sse(
        {"choices": [{"delta": {"content": "обрезано"}, "finish_reason": None}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "function": {"name": "check", "arguments": "{}"},
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
        {"choices": [{"delta": {}, "finish_reason": "length"}]},
    )
    provider_len = OpenAIProvider(
        _openai_profile(), "sk-key", transport=_openai_transport(body_len)
    )
    reply_len = provider_len.chat(
        "s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid"
    )
    assert reply_len.stop == "length"
    assert reply_len.turn.calls == ()
    assert reply_len.turn.text == "обрезано"

    body_filter = _sse(
        {"choices": [{"delta": {"content": "нельзя"}, "finish_reason": "content_filter"}]}
    )
    provider_filter = OpenAIProvider(
        _openai_profile(), "sk-key", transport=_openai_transport(body_filter)
    )
    reply_f = provider_filter.chat(
        "s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid"
    )
    assert reply_f.stop == "refusal"
    assert reply_f.turn.calls == ()


def test_openai_messages_raw_and_tool_results() -> None:
    body = _sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})
    capture: dict[str, Any] = {}
    profile = _openai_profile()
    provider = OpenAIProvider(
        profile, "sk-key", transport=_openai_transport(body, capture=capture)
    )
    raw = {
        "role": "assistant",
        "content": "было",
        "reasoning_content": "думал",
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "check", "arguments": '{"a": "1"}'},
            }
        ],
    }
    turns = [
        AssistantTurn(text="", calls=(ToolCall("c1", "check", {"a": "1"}),), raw=raw, raw_key=profile.raw_key),
        AssistantTurn(
            text="",
            calls=(ToolCall("c2", "other", {"a": "2"}),),
            raw=raw,
            raw_key="другая|модель",
        ),
        ToolTurn(
            outputs=(
                ToolOutput("c1", "результат 1"),
                ToolOutput("c2", "ошибка", is_error=True),
            )
        ),
    ]
    provider.chat("sys", turns, [], lambda _t: None, threading.Event(), "sid")
    messages = capture["json"]["messages"]
    assert messages[0] == {"role": "system", "content": "sys"}
    assert messages[1] == raw
    assert messages[2] == {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "c2",
                "type": "function",
                "function": {"name": "other", "arguments": json.dumps({"a": "2"}, ensure_ascii=False)},
            }
        ],
    }
    assert messages[3] == {"role": "tool", "tool_call_id": "c1", "content": "результат 1"}
    assert messages[4] == {"role": "tool", "tool_call_id": "c2", "content": "ошибка"}


def test_openai_key_not_sent_over_insecure_transport() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, content=b"")

    provider = OpenAIProvider(
        _openai_profile(base_url="http://example.com/v1"),
        "sk-secret",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(LLMError) as info:
        provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert calls == []
    assert "sk-secret" not in str(info.value)
    assert info.value.kind == "bad_request"

    # С ключом на loopback можно, без ключа можно и на http.
    ok = _sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})
    captures: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        captures.append(request)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=ok
        )

    local = OpenAIProvider(
        _openai_profile(base_url="http://localhost:1234/v1"),
        "sk-secret",
        transport=httpx.MockTransport(ok_handler),
    )
    local.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert captures[0].headers["authorization"] == "Bearer sk-secret"
    no_key = OpenAIProvider(
        _openai_profile(base_url="http://example.com/v1"),
        "",
        transport=httpx.MockTransport(ok_handler),
    )
    no_key.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert "authorization" not in captures[1].headers


@pytest.mark.parametrize(
    ("status", "kind", "part"),
    [
        (401, "auth", "Ключ не подошёл"),
        (403, "auth", "Ключ не подошёл"),
        (402, "credits", "закончились деньги"),
        (429, "limit", "лимит"),
        (503, "limit", "лимит"),
        (529, "limit", "лимит"),
        (404, "bad_request", "Модель не найдена"),
        (500, "other", "500"),
        (302, "other", "302"),
    ],
)
def test_openai_status_errors_and_no_key_or_body_leak(
    status: int, kind: str, part: str, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            status,
            headers={"location": "https://evil.example/"},
            content=b'{"error": "sk-secret in body"}',
        )

    provider = OpenAIProvider(
        _openai_profile(), "sk-secret", transport=httpx.MockTransport(handler)
    )
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(LLMError) as info:
            provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert info.value.kind == kind
    assert part in str(info.value)
    assert "sk-secret" not in str(info.value)
    assert "sk-secret" not in caplog.text
    assert len(seen) == 1


def test_openai_stream_without_finish_reason_is_network_error() -> None:
    body = _sse(
        {"choices": [{"delta": {"content": "начало"}, "finish_reason": None}]},
        done=True,
    )
    provider = OpenAIProvider(
        _openai_profile(), "sk-key", transport=_openai_transport(body)
    )
    with pytest.raises(LLMError) as info:
        provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert info.value.kind == "network"

    # Обрыв соединения без finish_reason и без [DONE].
    broken = _sse({"choices": [{"delta": {"content": "x"}, "finish_reason": None}]}, done=False)
    provider2 = OpenAIProvider(
        _openai_profile(), "sk-key", transport=_openai_transport(broken)
    )
    with pytest.raises(LLMError) as info2:
        provider2.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert info2.value.kind == "network"


def test_openai_bad_json_and_transport_error() -> None:
    provider = OpenAIProvider(
        _openai_profile(),
        "sk-key",
        transport=_openai_transport(b"data: {not json}\n\n"),
    )
    with pytest.raises(LLMError) as info:
        provider.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert info.value.kind == "other"

    def raise_network(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("нет сети", request=request)

    provider2 = OpenAIProvider(
        _openai_profile(), "sk-key", transport=httpx.MockTransport(raise_network)
    )
    with pytest.raises(LLMError) as info2:
        provider2.chat("s", [UserTurn("u")], [], lambda _t: None, threading.Event(), "sid")
    assert info2.value.kind == "network"


class _BlockingStream(httpx.SyncByteStream):
    """Поток, который ждёт первый байт до закрытия."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.closed = threading.Event()

    def __iter__(self):
        self.started.set()
        self.release.wait(3.0)
        return iter(())

    def close(self) -> None:
        self.closed.set()
        self.release.set()


def test_openai_cancel_during_first_byte_wait() -> None:
    blocking = _BlockingStream()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=blocking,
        )

    provider = OpenAIProvider(
        _openai_profile(), "sk-key", transport=httpx.MockTransport(handler)
    )
    cancel = threading.Event()
    result: dict[str, Any] = {}

    def run() -> None:
        try:
            provider.chat("s", [UserTurn("u")], [], lambda _t: None, cancel, "sid")
        except BaseException as exc:  # noqa: BLE001 - сохраняем для проверки
            result["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    assert blocking.started.wait(1.0)
    started = time.perf_counter()
    cancel.set()
    thread.join(2.0)
    elapsed = time.perf_counter() - started
    assert not thread.is_alive()
    assert elapsed < 0.5
    assert isinstance(result.get("error"), Cancelled)
    assert blocking.closed.is_set()
    assert not any(t.name == "jarvis-openai-cancel" and t.is_alive() for t in threading.enumerate())


# --- factory -------------------------------------------------------------------


class _FakeProvider:
    def __init__(self, reply: Reply, error: Exception | None = None) -> None:
        self._reply = reply
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def chat(
        self,
        system: str,
        turns: list[Any],
        tools: list[Tool],
        on_text: Callable[[str], None],
        cancel: threading.Event,
        session_id: str,
    ) -> Reply:
        self.calls.append({"system": system, "turns": turns, "tools": tools})
        if self._error is not None:
            raise self._error
        return self._reply


def test_make_provider_kinds_and_missing_key() -> None:
    anthropic_profile = _anthropic_profile()
    openai_profile = _openai_profile()
    assert isinstance(make_provider(anthropic_profile, "sk-1"), AnthropicProvider)
    assert isinstance(make_provider(openai_profile, "sk-2"), OpenAIProvider)
    local = ModelProfile(
        id="ollama",
        title="Локальная (Ollama)",
        kind="openai",
        model="qwen3",
        base_url="http://127.0.0.1:11434/v1",
        needs_key=False,
    )
    assert isinstance(make_provider(local, None), OpenAIProvider)
    with pytest.raises(LLMError) as info:
        make_provider(anthropic_profile, None)
    assert info.value.kind == "auth"
    assert str(info.value) == (
        "Не задан ключ для модели Claude Haiku 5.5. Откройте настройки."
    )
    with pytest.raises(LLMError) as info2:
        make_provider(anthropic_profile, "   ")
    assert info2.value.kind == "auth"


def test_test_profile_messages_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = _anthropic_profile()
    call = ToolCall("c1", "check_connection", {})
    reply_with_call = Reply(
        turn=AssistantTurn(text="", calls=(call,), raw=None, raw_key=profile.raw_key),
        usage=Usage(),
        stop="tools",
    )
    fake = _FakeProvider(reply_with_call)
    monkeypatch.setattr("jarvis.llm.factory.make_provider", lambda p, k: fake)
    text = test_profile(profile, "sk-key")
    assert re.fullmatch(r"Работает: \d+,\d с, вызывает инструменты\.", text)
    assert len(fake.calls) == 1
    assert len(fake.calls[0]["tools"]) == 1
    assert fake.calls[0]["tools"][0].name

    reply_answer = Reply(
        turn=AssistantTurn(text="Привет", raw_key=profile.raw_key),
        usage=Usage(),
        stop="end",
    )
    fake2 = _FakeProvider(reply_answer)
    monkeypatch.setattr("jarvis.llm.factory.make_provider", lambda p, k: fake2)
    assert test_profile(profile, "sk-key") == "Отвечает, но инструменты не вызывает."

    error = LLMError("Ключ не подошёл. Проверьте его в настройках.", kind="auth")
    fake3 = _FakeProvider(reply_answer, error=error)
    monkeypatch.setattr("jarvis.llm.factory.make_provider", lambda p, k: fake3)
    with pytest.raises(LLMError) as info:
        test_profile(profile, "sk-key")
    assert info.value is error


def test_openai_call_without_arguments_is_valid() -> None:
    """«Который час»: пустая строка аргументов значит {}."""
    provider = OpenAIProvider(
        ModelProfile(id="x", title="x", kind="openai", model="m", base_url="http://127.0.0.1:1/v1"), ""
    )
    calls, _ = provider._finish_tool_calls({0: {"id": "1", "name": "time_now", "parts": []}})
    assert calls[0].args == {} and not calls[0].error


def test_searches_are_paid_and_pause_is_reported() -> None:
    usage = SimpleNamespace(
        input_tokens=0, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0,
        server_tool_use=SimpleNamespace(web_search_requests=2),
    )
    provider = AnthropicProvider(_anthropic_profile(), "k", client=object())
    final = SimpleNamespace(content=[SimpleNamespace(type="server_tool_use", id="s", name="web_search", input={})],
                            stop_reason="pause_turn", usage=usage)
    result = provider._extract_reply(final, lambda _t: None, False)
    assert result.stop == "pause" and result.turn.calls == ()
    priced = ModelProfile(id="x", title="x", kind="anthropic", model="m", price_input=1.0, price_output=1.0)
    assert priced.cost(result.usage) == pytest.approx(0.02)


def test_no_tool_name_clash_with_web_search() -> None:
    """API отклоняет запрос, если два инструмента называются одинаково."""
    from pathlib import Path

    from jarvis.actions import apps, register_all
    from jarvis.core import Registry

    original = apps.start_index
    apps.start_index = lambda: None
    try:
        registry = Registry()
        register_all(registry, lambda _t: None, Path("."))
    finally:
        apps.start_index = original
    assert "web_search" not in registry.names()


def test_text_before_search_is_separated() -> None:
    def text(piece: str) -> SimpleNamespace:
        return SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text=piece))

    def start(kind: str) -> SimpleNamespace:
        return SimpleNamespace(type="content_block_start", content_block=SimpleNamespace(type=kind))

    events = [start("text"), text("Сейчас посмотрю."), start("server_tool_use"), start("web_search_tool_result"),
              start("text"), text("Счёт "), start("text"), text("два один.")]
    client = _FakeClient(events=events, final=_final_message([SimpleNamespace(type="text", text="x")]))
    heard: list[str] = []
    AnthropicProvider(_anthropic_profile(), "k", client=client).chat(
        "", [UserTurn("счёт")], [], heard.append, threading.Event(), "s"
    )
    assert "".join(heard) == "Сейчас посмотрю. Счёт два один."
