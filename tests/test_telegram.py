"""Сообщения в Telegram: ничего не уходит без «да» и не в тот чат."""

from __future__ import annotations

from typing import Any

import pytest

from jarvis.actions import telegram
from jarvis.actions.telegram import Chat, pick_chat
from jarvis.core import CONFIRM, SAFE, Call, Prepared, Registry, Result, Tool


class Fake:
    def __init__(self, *names: str) -> None:
        self.names = names
        self.current = "Работа – (3)"
        self.box = ""
        self.sent: list[tuple[str, str]] = []
        self.opens_wrong = False
        self.sendable = True

    def search(self, query: str) -> list[Chat]:
        return [Chat(n, lambda n=n: self._open(n)) for n in self.names]

    def _open(self, name: str) -> None:
        if not self.opens_wrong:
            self.current = f"‎{name} – (12)"

    def clear_search(self) -> None: ...

    def title(self) -> str:
        return self.current

    def draft(self) -> str:
        return self.box

    def set_draft(self, text: str) -> None:
        self.box = text

    def can_send(self) -> bool:
        return self.sendable

    def send(self) -> None:
        self.sent.append((self.current, self.box))
        self.box = ""


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telegram, "_wait", lambda check, timeout=0: check())


def run(fake: Fake, answer: bool, contact: str = "Мама", text: str = "Привет", during: Any = None) -> tuple[Result, list[str]]:
    asked: list[str] = []

    def confirm(_tool: Tool, _args: dict[str, Any], question: str = "", details: str = "", trust: str = "") -> bool:
        asked.append(question)
        assert fake.sent == []
        if during:
            during()
        return answer

    reg = Registry(confirm)
    reg.add(Tool("telegram_message", "", {"properties": {"contact": {}, "text": {}}, "required": ["contact", "text"]},
                 lambda contact, text: telegram.prepare_message(contact, text, lambda: fake), CONFIRM, two_step=True))
    return reg.run(Call("telegram_message", {"contact": contact, "text": text})), asked


def test_yes_sends_to_found_chat() -> None:
    fake = Fake("Мама", "Мама Димы")
    result, asked = run(fake, True)
    assert result == Result(True, "Отправил.")
    assert asked == ["Отправить в чат Мама: «Привет»?"]
    assert fake.sent == [("‎Мама – (12)", "Привет")]


def test_no_sends_nothing_and_cleans_up() -> None:
    fake = Fake("Мама")
    result, _ = run(fake, False)
    assert result == Result(False, "Отменил.")
    assert fake.sent == [] and fake.box == ""


def test_question_shows_real_chat_name() -> None:
    _, asked = run(Fake("Аня Петрова", "Таня"), False, contact="Аня")
    assert asked == ["Отправить в чат Аня Петрова: «Привет»?"]


@pytest.mark.parametrize("names", [("Аня Петрова", "Аня Смирнова"), ("Таня", "Маняша"), ()])
def test_unclear_contact_is_not_guessed(names: tuple[str, ...]) -> None:
    fake = Fake(*names)
    result, asked = run(fake, True, contact="Аня")
    assert not result.ok and asked == [] and fake.sent == [] and fake.box == ""


def test_wrong_chat_opened() -> None:
    fake = Fake("Мама")
    fake.opens_wrong = True
    result, asked = run(fake, True)
    assert not result.ok and asked == [] and fake.box == ""


def test_existing_draft_is_kept() -> None:
    fake = Fake("Мама")
    fake.box = "недописанное"
    result, asked = run(fake, True)
    assert not result.ok and asked == [] and fake.box == "недописанное"


def test_chat_changed_while_waiting() -> None:
    fake = Fake("Мама")
    result, _ = run(fake, True, during=lambda: setattr(fake, "current", "Начальник"))
    assert not result.ok and fake.sent == []


def test_text_changed_while_waiting() -> None:
    fake = Fake("Мама")
    result, _ = run(fake, True, during=lambda: setattr(fake, "box", "Привет!!! и ещё"))
    assert not result.ok and fake.sent == [] and fake.box == "Привет!!! и ещё"


def test_voice_button_is_never_pressed() -> None:
    fake = Fake("Мама")
    fake.sendable = False
    result, _ = run(fake, True)
    assert not result.ok and fake.sent == []


def test_pick_chat() -> None:
    assert pick_chat("артём", ["Артем"]) == (0, [])
    assert pick_chat("Мама", ["Мама", "Мама"]) == (None, [0, 1])


def test_title_must_match_whole_name() -> None:
    assert telegram._title_is("‎Мама – (2)", "Мама")
    assert not telegram._title_is("Мама Димы – (2)", "Мама")


def test_two_step_requires_confirm() -> None:
    with pytest.raises(ValueError):
        Registry().add(Tool("x", "", {}, lambda: Prepared("", lambda: Result(True), lambda: None), SAFE, two_step=True))


def test_without_confirm_handler_nothing_is_sent() -> None:
    fake = Fake("Мама")
    reg = Registry()
    reg.add(Tool("t", "", {}, lambda: telegram.prepare_message("Мама", "Привет", lambda: fake), CONFIRM, two_step=True))
    assert not reg.run(Call("t")).ok
    assert fake.sent == [] and fake.box == ""
