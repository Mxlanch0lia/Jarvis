"""Большие задачи с кодом: Джарвис передаёт их агенту и сообщает голосом, когда готово.

Агент: Claude Code, если он установлен (он сам раздаёт работу воркерам OpenCode по
правилам из CLAUDE.md пользователя), иначе OpenCode с подпиской Go. Работает в фоне,
в папке проекта внутри C:\\Projects, по одной задаче за раз.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from jarvis import journal, policy
from jarvis.config import PROJECT_ROOT
from jarvis.core import CONFIRM, SAFE, Prepared, Result, Tool

log = logging.getLogger(__name__)

PROJECTS = Path("C:/Projects")
LIMIT_SECONDS = 60 * 60
OPENCODE = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "ai.opencode.desktop" / "resources" / "opencode-cli.exe"
_FOLDER_NAME = re.compile(r"^[\w .()-]{1,60}$")
_LABELS = {"claude": "Claude Code", "opencode": "OpenCode"}
_GUIDE = (
    "Эту задачу пользователь продиктовал голосом помощнику Jarvis. Он не видит твою работу и не может "
    "ответить по ходу. Сделай её полностью и проверь: тесты, сборка или запуск. Не трогай файлы вне этой папки. "
    "Если без ответа пользователя дальше нельзя, остановись и задай один короткий вопрос. "
    "Последнее сообщение: 2-4 коротких предложения по-русски без markdown: что сделано, где лежит, "
    "как запустить, или твой вопрос. Его прочитают вслух.\n\nЗадача:\n"
)
_ANSWER = "Ответ пользователя на твой вопрос или продолжение задачи (последнее сообщение снова 2-4 предложения):\n"


def find_claude() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    default = Path.home() / ".local" / "bin" / "claude.exe"
    return str(default) if default.exists() else None


def pick_agent(setting: str) -> str | None:
    if setting in ("auto", "claude") and find_claude():
        return "claude"
    if setting in ("auto", "opencode") and OPENCODE.exists():
        return "opencode"
    return None


def resolve_project(name: str, new: bool, root: Path = PROJECTS) -> Path | str:
    """Папка проекта внутри C:\\Projects или текст ошибки."""
    from jarvis.actions.files import _alike

    raw = (name or "").strip().strip('"')
    if not raw:
        return "Не понял, в каком проекте."
    base = root.resolve()
    if raw.casefold() == "jarvis" or _alike(raw, "Jarvis") >= 0.75:
        return "Свой собственный код я не меняю."
    if Path(raw).is_absolute():
        target = Path(raw).resolve()
    else:
        existing = [p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name.casefold() != "jarvis"] if base.is_dir() else []
        ranked = sorted(existing, key=lambda p: 1.0 if p.name.casefold() == raw.casefold() else _alike(p.name, raw), reverse=True)
        if ranked and (ranked[0].name.casefold() == raw.casefold() or _alike(ranked[0].name, raw) >= 0.75):
            target = ranked[0]
        elif new:
            if not _FOLDER_NAME.fullmatch(raw) or raw.strip(". ") != raw.strip():
                return "Неподходящее имя для папки проекта."
            target = base / raw
        else:
            shown = ", ".join(p.name for p in ranked[:15]) or "пусто"
            return f"Не нашёл проект «{raw}». Есть: {shown}. Для нового проекта вызови с new=true."
    if target == base or base not in target.parents:
        return "Проекты бывают только внутри C:\\Projects."
    if target.relative_to(base).parts[0].casefold() == "jarvis":
        return "Свой собственный код я не меняю."
    return target


@dataclass
class Job:
    project: Path
    task: str
    agent: str
    started: float
    process: Any = None
    log_path: Path | None = None
    session: str = ""
    result: str = ""
    ok: bool = False
    done: bool = False
    stopped: bool = False


def parse_claude(output: str) -> tuple[str, str, bool]:
    """(текст, номер сессии, ошибка) из --output-format json."""
    candidates = [output.strip()] + [line.strip() for line in reversed(output.splitlines())]
    for chunk in candidates:
        if not chunk.startswith("{"):
            continue
        try:
            data = json.loads(chunk)
        except ValueError:
            continue
        if isinstance(data, dict) and ("result" in data or "is_error" in data):
            return str(data.get("result") or ""), str(data.get("session_id") or ""), bool(data.get("is_error"))
    return "", "", True


def parse_opencode(output: str) -> tuple[str, str, bool]:
    texts: list[str] = []
    errors: list[str] = []
    session = ""
    for line in output.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        session = session or str(event.get("sessionID") or "")
        if event.get("type") == "text" and (event.get("part") or {}).get("text"):
            texts.append(event["part"]["text"])
        elif event.get("type") == "error":
            errors.append(str((event.get("error") or {}).get("message") or "ошибка"))
    if texts:
        return texts[-1].strip(), session, False
    return "; ".join(errors), session, True


def _short(text: str, limit: int = 350) -> str:
    from jarvis.sentences import strip_markdown

    clean = strip_markdown(text)
    if len(clean) <= limit:
        return clean
    cut = clean[:limit]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[: end + 1] if end > 80 else cut.rstrip() + "…"


def _kill_tree(process: Any) -> None:
    subprocess.run(
        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
        capture_output=True, timeout=15, check=False, creationflags=subprocess.CREATE_NO_WINDOW,
    )


class Coder:
    """Одна фоновая задача за раз. Результат объявляется через say."""

    def __init__(
        self,
        say: Callable[[str], None],
        agent: str = "auto",
        opencode_model: str = "deepseek-v4.1-flash",
        permission_mode: str = "auto",
        logs: Path = PROJECT_ROOT / "logs" / "agents",
        projects: Path = PROJECTS,
        runner: Callable[..., Any] = subprocess.Popen,
        kill: Callable[[Any], None] = _kill_tree,
        limit: float = LIMIT_SECONDS,
    ) -> None:
        self._say, self._setting, self._model, self._mode = say, agent, opencode_model, permission_mode
        self._logs, self._projects, self._run, self._kill, self._limit = logs, projects, runner, kill, limit
        self._lock = threading.Lock()
        self.job: Job | None = None

    def _busy(self) -> bool:
        return self.job is not None and not self.job.done

    def start(self, project: str, task: str, new: bool = False, follow_up: bool = False) -> Result | Prepared:
        if not isinstance(task, str) or not task.strip() or len(task) > 8000:
            return Result(False, "Нужно понятное задание до 8000 знаков.")
        with self._lock:
            if self._busy():
                assert self.job is not None
                minutes = int((time.monotonic() - self.job.started) // 60)
                return Result(False, f"Уже идёт задача в проекте {self.job.project.name}, {minutes} мин. Дождись её или останови.")
        agent = pick_agent(self._setting)
        if agent is None:
            return Result(False, "Не нашёл агента для кода: нужен Claude Code или OpenCode.")
        folder = resolve_project(project, bool(new), self._projects)
        if isinstance(folder, str):
            return Result(False, folder)
        session = ""
        if follow_up:
            last = self.job
            if last is None or last.project != folder or last.agent != agent or not last.session:
                return Result(False, "Продолжать нечего: в этом проекте ещё не было задачи. Передай как новую.")
            session = last.session
        label = _LABELS[agent]
        return Prepared(
            f"Передать задачу {label} в проект {folder.name}?",
            lambda: self._launch(folder, task.strip(), agent, session),
            details=task.strip()[:600],
            kind=policy.CODE,
        )

    def _command(self, agent: str, prompt: str, session: str, title: str) -> list[str]:
        if agent == "claude":
            command = [find_claude() or "claude", "-p", "--output-format", "json", "--permission-mode", self._mode, "--max-turns", "150"]
            return command + (["--resume", session] if session else []) + [prompt]
        command = [str(OPENCODE), "run", "--model", f"opencode-go/{self._model}", "--format", "json", "--auto", "--title", title]
        return command + (["--session", session] if session else []) + [prompt]

    def _launch(self, folder: Path, task: str, agent: str, session: str) -> Result:
        with self._lock:
            if self._busy():
                return Result(False, "Уже идёт другая задача.")
            try:
                folder.mkdir(exist_ok=True)
                self._logs.mkdir(parents=True, exist_ok=True)
            except OSError:
                return Result(False, "Не получилось создать папку проекта.")
            log_path = self._logs / f"{datetime.now():%Y-%m-%d %H-%M-%S} {folder.name}.log"
            prompt = (_ANSWER if session else _GUIDE) + task
            env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")}
            output = open(log_path, "wb")  # noqa: SIM115 - закрывает поток наблюдения
            try:
                process = self._run(
                    self._command(agent, prompt, session, f"Jarvis: {task[:40]}"),
                    cwd=str(folder), stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                    env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except OSError:
                output.close()
                log.exception("агент не запустился")
                return Result(False, f"{_LABELS[agent]} не запустился.")
            job = Job(folder, task, agent, time.monotonic(), process, log_path, session)
            self.job = job
        journal.write("агент", f"{_LABELS[agent]} в {folder.name}: {task}")
        log.info("агент запущен: %s", agent)
        threading.Thread(target=self._watch, args=(job, output), name="jarvis-coder", daemon=True).start()
        return Result(True, f"Передал задачу {_LABELS[agent]} в проект {folder.name}. Скажу, когда будет готово.")

    def _watch(self, job: Job, output: Any) -> None:
        timed_out = False
        try:
            job.process.wait(timeout=self._limit)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill(job.process)
        finally:
            output.close()
        assert job.log_path is not None
        raw = job.log_path.read_text("utf-8", errors="replace")
        text, session, error = (parse_claude if job.agent == "claude" else parse_opencode)(raw)
        job.session = session or job.session
        job.result = text
        job.ok = not error and not timed_out and not job.stopped and bool(text)
        job.done = True
        journal.write("агент", f"{job.project.name}: {'готово' if job.ok else 'не вышло'}. {text}", 1500)
        log.info("агент закончил: %s", "успех" if job.ok else "ошибка")
        if job.stopped:
            return
        if timed_out:
            self._say(f"Задача в проекте {job.project.name} шла больше часа, я её остановил.")
        elif job.ok:
            self._say(f"Задача в проекте {job.project.name} готова. {_short(text)}")
        else:
            reason = _short(text, 200) or "без объяснения"
            self._say(f"Агент в проекте {job.project.name} не справился: {reason}")

    def status(self) -> Result:
        job = self.job
        if job is None:
            return Result(True, "Задач для агента не было.")
        label = _LABELS[job.agent]
        if not job.done:
            minutes = int((time.monotonic() - job.started) // 60)
            return Result(True, f"{label} работает в проекте {job.project.name} уже {minutes} мин. Задача: {job.task[:300]}")
        state = "остановлена" if job.stopped else "готово" if job.ok else "не вышло"
        return Result(True, f"Последняя задача в проекте {job.project.name} ({label}): {state}.\n{job.result[:3000]}\nПолный журнал: {job.log_path}")

    def stop(self) -> Result:
        job = self.job
        if job is None or job.done:
            return Result(True, "Агент сейчас ничего не делает.")
        job.stopped = True
        self._kill(job.process)
        return Result(True, f"Остановил агента в проекте {job.project.name}.")

    def shutdown(self) -> None:
        if self._busy():
            self.stop()


def tools(coder: Coder) -> list[Tool]:
    return [
        Tool(
            "code_task",
            "Передать большую задачу с кодом агенту (написать программу, бота, сайт, скрипт, починить или доработать "
            "проект). Агент работает в фоне в папке проекта в C:\\Projects и сам сообщит, когда закончит. "
            "Мелочи делай своими инструментами. task: задание словами пользователя, подробно, ничего не выдумывая. "
            "project: имя папки проекта; new=true, если проекта ещё нет. Ответ на вопрос агента: follow_up=true "
            "и тот же проект (его можно узнать через code_task_status).",
            {"type": "object", "properties": {
                "project": {"type": "string"}, "task": {"type": "string"},
                "new": {"type": "boolean"}, "follow_up": {"type": "boolean"},
            }, "required": ["project", "task"]},
            coder.start, CONFIRM, two_step=True,
        ),
        Tool("code_task_status", "Как идёт или чем закончилась задача агента, его последний ответ.",
             {"type": "object", "properties": {}, "required": []}, coder.status, SAFE),
        Tool("code_task_stop", "Остановить работающего агента.",
             {"type": "object", "properties": {}, "required": []}, coder.stop, SAFE),
    ]
