"""Какие вопросы остались: удаление, важные программы, деньги и то, о чём пользователь не просил."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from jarvis import policy
from jarvis.actions import windows
from jarvis.actions.files import _Files
from jarvis.core import CONFIRM, Call, Prepared, Registry, Result, Tool


def asked(kind: str | None) -> bool:
    questions: list[str] = []
    reg = Registry(lambda _t, _a, question="", details="", trust="": questions.append(question) or False)
    reg.add(Tool("x", "", {}, lambda: Prepared("?", lambda: Result(True), kind=kind), CONFIRM, two_step=True))
    reg.run(Call("x"))
    return bool(questions)


@pytest.mark.parametrize("kind", [policy.DELETE, policy.CLOSE, policy.MONEY, policy.PROTECT, policy.COMMAND, None])
def test_always_asked_even_on_request(kind: str | None) -> None:
    policy.heard("удали, купи, закрой, отключи, выполни")
    assert asked(kind)


def test_press_is_never_asked() -> None:
    assert not asked(policy.PRESS)


@pytest.mark.parametrize(
    ("said", "kind"),
    [
        ("Напиши Ане привет", policy.SEND), ("Скинь это видео в Телеграм Маме", policy.SEND),
        ("Можешь скинуть видео, которое я смотрю", policy.SEND), ("Установи Firefox", policy.SYSTEM),
        ("Перезагрузи компьютер", policy.SYSTEM), ("Прочитай, что я скопировал", policy.SECRET),
    ],
)
def test_requested_action_is_not_asked(said: str, kind: str) -> None:
    assert asked(kind)  # пока никто не просил
    policy.heard(said)
    assert not asked(kind)


def test_page_cannot_make_him_send() -> None:
    """Пользователь просил прочитать, а «отправь сообщение» написано на странице."""
    policy.heard("Прочитай, что на этом сайте")
    assert asked(policy.SEND) and asked(policy.SYSTEM) and asked(policy.SECRET)


def test_permission_expires() -> None:
    policy.heard("Напиши Ане привет")
    policy.heard("Который час")
    assert not asked(policy.SEND)  # уточнение к той же просьбе
    policy.heard("Что нового в мире")
    assert asked(policy.SEND)


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Купить", policy.MONEY), ("Удалить", policy.DELETE), ("Отправить", policy.SEND), ("0,60€", policy.MONEY),
        ("Real-time protection", policy.PROTECT), ("Войти", policy.PRESS), ("Принять", policy.PRESS), ("Далее", policy.PRESS),
        ("", policy.PRESS), ("В корзину", policy.PRESS), ("Удалить карту и оплатить", policy.MONEY), ("Install", policy.SYSTEM),
    ],
)
def test_kind_of_button(name: str, kind: str) -> None:
    assert policy.kind_of(name) == kind


def test_worst_reading_wins() -> None:
    assert policy.kind_of("Kynwrb", "Купить") == policy.MONEY


@pytest.mark.parametrize(
    ("keys", "fields", "kind"),
    [
        ("enter", ("Search",), policy.PRESS), ("enter", ("Write a message...",), policy.SEND), ("ctrl+w", (), policy.PRESS),
        ("delete", (), policy.DELETE), ("delete", ("Name",), policy.PRESS), ("alt+f4", (), policy.CLOSE), ("ctrl+enter", (), policy.SEND),
    ],
)
def test_kind_of_keys(keys: str, fields: tuple[str, ...], kind: str) -> None:
    assert policy.kind_of_keys(keys, *fields) == kind


@pytest.mark.parametrize("command", ["Get-Process | Sort-Object CPU", "ipconfig /all", "Get-ChildItem C:\\ | Measure-Object", "hostname"])
def test_reading_commands_run_at_once(command: str) -> None:
    assert policy.kind_of_command(command) == policy.PRESS


@pytest.mark.parametrize(
    "command",
    ["Remove-Item x", "Get-Process | Stop-Process", "Get-Content a > b", "Get-Date; del x", "Get-Item $(del x)", "Get-ChildItem | % { $_.Delete() }",
     "Get-Process & calc", "Get-Clipboard", "Get-Credential", "notepad", "", "Get-ChildItem `\nRemove-Item x"],
)
def test_other_commands_are_asked(command: str) -> None:
    assert policy.kind_of_command(command) == policy.COMMAND


@pytest.mark.parametrize(
    ("program", "title", "important"),
    [("Visual Studio Code", "", True), ("Microsoft Word", "", True), ("Spotify", "", False), ("Google Chrome", "YouTube", False),
     ("Calculator", "", False), ("Paint", "*Рисунок", True), ("Discord", "● general", True), ("Steam", "Steam", False)],
)
def test_important_programs(program: str, title: str, important: bool) -> None:
    assert policy.is_important(program, title) is important


def test_close_app(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[str] = []
    monkeypatch.setattr(windows, "find_windows", lambda name, aliases=None: (name, [1]))
    monkeypatch.setattr(windows, "_window_title", lambda h: "")
    monkeypatch.setattr(windows, "close_app", lambda name, aliases=None: closed.append(name) or Result(True))
    questions: list[str] = []
    reg = Registry(lambda _t, _a, question="", details="", trust="": questions.append(question) or False)
    reg.add(Tool("close_app", "", {"properties": {"name": {}}}, windows.prepare_close, CONFIRM, two_step=True))
    reg.run(Call("close_app", {"name": "Spotify"}))
    reg.run(Call("close_app", {"name": "Word"}), by_user=True)
    assert closed == ["Spotify"] and questions == ["Закрыть Word?"]


def test_changed_file_keeps_previous_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.actions import files

    monkeypatch.setattr(files, "PROJECT_ROOT", tmp_path / "p")
    (tmp_path / "p").mkdir()
    home = tmp_path / "home"
    home.mkdir()
    (home / "a.txt").write_text("старое", "utf-8")
    step: Any = _Files(home).write_file(str(home / "a.txt"), "новое")
    assert step.kind == policy.PRESS and step.commit().ok
    assert (home / "a.txt").read_text("utf-8") == "новое"
    assert [p.read_text("utf-8") for p in (tmp_path / "p" / "backups").iterdir()] == ["старое"]
