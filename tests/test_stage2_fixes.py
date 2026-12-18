"""Ошибки, найденные при проверке этапа 2."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from jarvis import names
from jarvis.actions import apps
from jarvis.brain import Brain
from jarvis.core import Call, Registry
from jarvis.llm.base import AssistantTurn, Reply, ToolCall, Usage, UserTurn
from jarvis.llm.settings import default_settings
from jarvis.parser import parse


class FakeBudget:
    def add(self, *_: Any) -> None: ...

    def allowed(self, _limit: float) -> bool:
        return True


class Script:
    def __init__(self, *replies: Reply) -> None:
        self.replies = list(replies)
        self.seen: list[tuple[str, list[Any]]] = []

    def chat(self, system: str, turns: list[Any], *_: Any) -> Reply:
        self.seen.append((system, turns))
        return self.replies.pop(0)


def reply(text: str, stop: str = "end", calls: tuple[ToolCall, ...] = ()) -> Reply:
    return Reply(AssistantTurn(text, calls, raw=["raw"], raw_key="k"), Usage(), stop)


def brain(script: Script) -> Brain:
    return Brain(Registry(), default_settings(), lambda _p: script, FakeBudget())


def ask(b: Brain, text: str) -> str:
    return b.ask(text, lambda _t: None, lambda _t: None, lambda _t: None, threading.Event())


def alternates(turns: list[Any]) -> bool:
    kinds = [isinstance(t, UserTurn) for t in turns]
    return all(a != b for a, b in zip(kinds, kinds[1:]))


def test_refusal_leaves_no_trace() -> None:
    script = Script(reply("", "refusal"), reply("Привет."))
    b = brain(script)
    ask(b, "плохой вопрос")
    assert b.history == []
    ask(b, "привет")
    assert len(script.seen[1][1]) == 1


def test_length_keeps_text_without_raw() -> None:
    script = Script(reply("Длинный текст", "length"), reply("Ок."))
    b = brain(script)
    ask(b, "расскажи")
    assert b.history[-1] == AssistantTurn("Длинный текст")
    ask(b, "дальше")
    assert alternates(b.history)


def test_name_reaches_model() -> None:
    names.set_name("Пятница")
    try:
        script = Script(reply("Привет."))
        ask(brain(script), "как тебя зовут")
        assert script.seen[0][0].startswith("Ты Пятница,")
        assert "{name}" not in script.seen[0][0]
    finally:
        names.set_name(names.DEFAULT_NAME)


@pytest.mark.parametrize(
    ("said", "expected"),
    [("клод", "haiku"), ("claude", "haiku"), ("deepseek", "deepseek-go"), ("опус", "opus"), ("локальную модель", "ollama")],
)
def test_switch(said: str, expected: str) -> None:
    b = brain(Script())
    assert b.switch(said)
    assert b.settings.fast_id == expected
    assert b.switch("телевизор") is None


@pytest.mark.parametrize(
    ("text", "site", "query"),
    [
        ("Найди на ютубе обзор RTX 5070.", "youtube", "обзор RTX 5070"),
        ("Открой на YouTube рок и ролл", "youtube", "рок и ролл"),
        ("Найди в Steam Hades", "steam", "Hades"),
        ("Найди на картах аптеку", "maps", "аптеку"),
    ],
)
def test_site_search_phrases(text: str, site: str, query: str) -> None:
    assert parse(text) == [Call("site_search", {"site": site, "query": query})]


def test_site_search_opens_only_known_sites(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(apps.webbrowser, "open", lambda url: opened.append(url) or True)
    assert apps.site_search("youtube", "кот & пёс").ok
    assert opened == ["https://www.youtube.com/results?search_query=%D0%BA%D0%BE%D1%82+%26+%D0%BF%D1%91%D1%81"]
    assert not apps.site_search("evil.com", "x").ok
    assert len(opened) == 1


def test_paused_search_continues_with_same_turn() -> None:
    script = Script(reply("Сейчас посмотрю.", "pause"), reply("Счёт два один."))
    b = brain(script)
    assert ask(b, "какой счёт") == "Сейчас посмотрю. Счёт два один."
    assert script.seen[1][1][-1].raw == ["raw"]


def test_image_reaches_both_kinds_of_models() -> None:
    from jarvis.llm.anthropic_provider import AnthropicProvider
    from jarvis.llm.base import ModelProfile, ToolOutput, ToolTurn
    from jarvis.llm.openai_provider import OpenAIProvider

    turns = [ToolTurn((ToolOutput("1", "Снимок.", image=b"\xff\xd8"), ToolOutput("2", "Готово.")))]
    claude = AnthropicProvider(ModelProfile("a", "a", "anthropic", "m"), "k", client=object())._build_messages(turns)
    assert [b["type"] for b in claude[0]["content"][0]["content"]] == ["text", "image"]
    assert claude[0]["content"][1]["content"] == "Готово."
    other = OpenAIProvider(ModelProfile("b", "b", "openai", "m", "http://127.0.0.1/v1"), "")._build_messages("", turns)
    assert [m["role"] for m in other] == ["system", "tool", "tool", "user"]


def test_expensive_task_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    import jarvis.brain as brain_mod

    monkeypatch.setattr(brain_mod, "_TASK_MAX_CHARS", 50)
    call = ToolCall("1", "missing", {})
    b = brain(Script(*[reply("", "tools", (call,)) for _ in range(5)]))
    assert "слишком большой" in ask(b, "большая задача " * 5)
    assert isinstance(b.history[-1], AssistantTurn)


def spoken(*replies: Reply, text: str = "включи видео") -> tuple[list[str], str]:
    heard: list[str] = []
    b = brain(Script(*replies))
    answer = b.ask(text, lambda _t: None, heard.append, lambda _t: None, threading.Event())
    return heard, answer


def test_only_the_result_is_spoken() -> None:
    call = (ToolCall("1", "missing", {}),)
    heard, answer = spoken(
        reply("Сейчас открою Ютуб. Затем найду там строку поиска и введу запрос.", "tools", call),
        reply("Открыл. Теперь нажимаю на первое видео, чтобы оно запустилось.", "tools", call),
        reply("Видео включено."),
    )
    assert heard == ["Видео включено."] and answer == "Видео включено."


def test_plain_answer_is_still_spoken() -> None:
    assert spoken(reply("Столица Франции Париж. Это крупный город."), text="столица Франции")[0] == ["Столица Франции Париж.", "Это крупный город."]


def test_promise_without_action_is_pushed_once() -> None:
    script = Script(
        reply("Пока проверяю вкладки, затем открою первое видео."),
        reply("", "tools", (ToolCall("1", "missing", {}),)),
        reply("Видео открыто."),
    )
    heard: list[str] = []
    b = brain(script)
    assert b.ask("открой видео", lambda _t: None, heard.append, lambda _t: None, threading.Event()) == "Видео открыто."
    assert heard == ["Видео открыто."]
    stubborn = Script(reply("Сейчас открою."), reply("Сейчас открою."))
    assert ask(brain(stubborn), "открой") == "Сейчас открою." and len(stubborn.seen) == 2  # не больше одного раза


def test_question_is_not_a_promise() -> None:
    script = Script(reply("Какое видео включаю, первое или второе?"))
    assert "Какое" in ask(brain(script), "включи видео") and len(script.seen) == 1


def test_false_report_without_action_is_caught() -> None:
    """Ember отвечала «видео открыто», не вызвав ничего."""
    script = Script(reply("Вкладка развёрнута, видео открыто."), reply("", "tools", (ToolCall("1", "missing", {}),)), reply("Открыл."))
    assert ask(brain(script), "Открой в Хроме вкладку с Ютубом") == "Открыл." and len(script.seen) == 3
    honest = Script(reply("Не могу: такой вкладки нет."))
    assert ask(brain(honest), "Открой вкладку банка").startswith("Не могу") and len(honest.seen) == 1
    chat = Script(reply("Париж."))
    assert ask(brain(chat), "Столица Франции") == "Париж." and len(chat.seen) == 1
