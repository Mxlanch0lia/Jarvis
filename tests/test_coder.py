"""Агент для кода: без настоящих агентов и без настоящей папки C:\\Projects."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from jarvis import policy
from jarvis.actions import coder
from jarvis.core import CONFIRM, Call, Prepared, Registry, Result, Tool


class Process:
    def __init__(self, out: Any, text: str, delay: float = 0.0, hang: bool = False) -> None:
        self.pid, self._out, self._text, self._delay, self._hang = 1, out, text, delay, hang
        self.killed = False

    def wait(self, timeout: float) -> int:
        if self._hang:
            end = time.time() + timeout
            while not self.killed and time.time() < end:
                time.sleep(0.01)
            if not self.killed:
                raise subprocess.TimeoutExpired("agent", timeout)
            return 1
        time.sleep(self._delay)
        self._out.write(self._text.encode("utf-8"))
        self._out.flush()
        return 0


class Rig:
    def __init__(self, tmp: Path, agent: str = "opencode", text: str = "", hang: bool = False, limit: float = 5) -> None:
        self.projects = tmp / "Projects"
        (self.projects / "Jarvis").mkdir(parents=True)
        (self.projects / "ApartmentBot").mkdir()
        self.said: list[str] = []
        self.commands: list[tuple[list[str], dict[str, Any]]] = []
        self.process: Process | None = None
        self.text, self.hang = text, hang
        self.c = coder.Coder(self.said.append, agent, logs=tmp / "logs", projects=self.projects, runner=self.run,
                             kill=self.kill, limit=limit)

    def run(self, command: list[str], **kwargs: Any) -> Process:
        self.commands.append((command, kwargs))
        self.process = Process(kwargs["stdout"], self.text, 0.05, self.hang)
        return self.process

    def kill(self, process: Process) -> None:
        process.killed = True

    def finish(self) -> None:
        end = time.time() + 5
        while (self.c.job is None or not self.c.job.done) and time.time() < end:
            time.sleep(0.01)
        time.sleep(0.05)


@pytest.fixture(autouse=True)
def agents(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exe = tmp_path / "opencode-cli.exe"
    exe.write_text("")
    monkeypatch.setattr(coder, "OPENCODE", exe)
    monkeypatch.setattr(coder, "find_claude", lambda: None)


OPENCODE_OUT = "\n".join(json.dumps(e, ensure_ascii=False) for e in [
    {"type": "step_start", "sessionID": "ses_1"},
    {"type": "text", "sessionID": "ses_1", "part": {"text": "Читаю проект."}},
    {"type": "text", "sessionID": "ses_1", "part": {"text": "Бот готов: **bot.py**. Запуск: python bot.py."}},
])


def test_task_runs_and_is_announced(tmp_path: Path) -> None:
    r = Rig(tmp_path, text=OPENCODE_OUT)
    step = r.c.start("апартмент бот", "Сделай бота для поиска квартир")
    assert isinstance(step, Prepared) and step.kind == policy.CODE and "ApartmentBot" in step.question
    assert step.commit().ok
    command, kwargs = r.commands[0]
    assert kwargs["cwd"] == str(r.projects / "ApartmentBot") and "--auto" in command
    assert "ANTHROPIC_API_KEY" not in kwargs["env"] and command[-1].endswith("Сделай бота для поиска квартир")
    r.finish()
    assert r.said == ["Задача в проекте ApartmentBot готова. Бот готов: bot.py. Запуск: python bot.py."]
    assert "готово" in r.c.status().speech and r.c.job is not None and r.c.job.session == "ses_1"


def test_follow_up_continues_session(tmp_path: Path) -> None:
    r = Rig(tmp_path, text=OPENCODE_OUT)
    assert not r.c.start("ApartmentBot", "ответ", follow_up=True).ok  # продолжать нечего
    r.c.start("ApartmentBot", "Сделай бота").commit()
    r.finish()
    r.c.start("ApartmentBot", "Используй SQLite", follow_up=True).commit()
    command = r.commands[1][0]
    assert command[command.index("--session") + 1] == "ses_1"


def test_claude_is_preferred(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coder, "find_claude", lambda: "C:/claude.exe")
    out = json.dumps({"type": "result", "result": "Готово, тесты прошли.", "session_id": "abc", "is_error": False})
    r = Rig(tmp_path, agent="auto", text=out)
    r.c.start("ApartmentBot", "Почини тесты").commit()
    r.finish()
    command = r.commands[0][0]
    assert command[:2] == ["C:/claude.exe", "-p"] and "--permission-mode" in command and "auto" in command
    assert r.said[0].endswith("Готово, тесты прошли.") and r.c.job.session == "abc"  # type: ignore[union-attr]


def test_failure_is_reported(tmp_path: Path) -> None:
    r = Rig(tmp_path, text=json.dumps({"type": "error", "error": {"message": "Нет доступа к модели"}}))
    r.c.start("ApartmentBot", "Сделай").commit()
    r.finish()
    assert r.said == ["Агент в проекте ApartmentBot не справился: Нет доступа к модели"]


def test_one_task_at_a_time_and_stop(tmp_path: Path) -> None:
    r = Rig(tmp_path, hang=True)
    r.c.start("ApartmentBot", "Долгая задача").commit()
    busy = r.c.start("ApartmentBot", "Ещё одна")
    assert isinstance(busy, Result) and not busy.ok and "Уже идёт" in busy.speech
    assert "работает" in r.c.status().speech
    assert r.c.stop().ok and r.process is not None and r.process.killed
    r.finish()
    assert r.said == []  # остановил сам пользователь: объявлять нечего


def test_time_limit(tmp_path: Path) -> None:
    r = Rig(tmp_path, hang=True, limit=0.2)
    r.c.start("ApartmentBot", "Вечная задача").commit()
    r.finish()
    assert r.process is not None and r.process.killed and "больше часа" in r.said[0]


@pytest.mark.parametrize(
    ("name", "new", "problem"),
    [("Jarvis", False, "Свой собственный код"), ("C:/Windows", False, "только внутри"), ("..", True, "Неподходящее"),
     ("Новый проект/../../x", True, "Неподходящее"), ("Неизвестный", False, "Есть: ApartmentBot"), ("", False, "Не понял")],
)
def test_project_limits(tmp_path: Path, name: str, new: bool, problem: str) -> None:
    r = Rig(tmp_path)
    result = r.c.start(name, "задача", new=new)
    assert isinstance(result, Result) and not result.ok and problem in result.speech and r.commands == []


def test_new_project_folder(tmp_path: Path) -> None:
    r = Rig(tmp_path, text=OPENCODE_OUT)
    r.c.start("Telegram бот", "Сделай бота", new=True).commit()
    assert (r.projects / "Telegram бот").is_dir()
    r.finish()


def test_rule_for_code() -> None:
    import importlib

    import jarvis.policy as real

    rule = importlib.reload(real)
    rule.forget()
    assert rule.must_ask(rule.CODE)
    rule.heard("Сделай мне бота для поиска квартир")
    assert not rule.must_ask(rule.CODE)


def test_no_agent_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coder, "OPENCODE", tmp_path / "нет.exe")
    result = Rig(tmp_path).c.start("ApartmentBot", "задача")
    assert isinstance(result, Result) and not result.ok and "Не нашёл агента" in result.speech


def test_registered_for_the_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.actions import apps, register_all

    monkeypatch.setattr(apps, "start_index", lambda: None)
    registry = Registry()
    register_all(registry, lambda _t: None, tmp_path)
    tool = registry.get("code_task")
    assert tool is not None and tool.risk == CONFIRM and tool.two_step
    assert {"code_task_status", "code_task_stop", "remember", "forget"} <= set(registry.names())
    _ = Tool, Call
