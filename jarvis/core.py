"""Общий контракт: инструменты, их вызовы и результаты.

Голосовые команды (parser) и будущая LLM вызывают одни и те же инструменты
через Registry.run, поэтому подтверждение опасных действий нельзя обойти.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from jarvis import journal

log = logging.getLogger(__name__)

SAFE = "safe"  # выполняется сразу
CONFIRM = "confirm"  # только после явного «да» пользователя


@dataclass(frozen=True)
class Call:
    """Запрос на вызов инструмента."""

    tool: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Result:
    """Итог действия. speech произносится вслух; пустая строка: промолчать."""

    ok: bool
    speech: str = ""
    image: bytes | None = None  # JPEG для модели (снимок окна)


@dataclass(frozen=True)
class Prepared:
    """Действие, готовое к выполнению: вопрос называет то, что найдено на самом деле."""

    question: str
    commit: Callable[[], Result]
    abort: Callable[[], None] = lambda: None
    # Кому можно доверить такое без вопроса (trust.program/site); пусто: спрашивать всегда.
    trust: str = ""
    # Вид действия (policy.py): по нему решается, спрашивать ли. None: спрашивать всегда.
    kind: str | None = None
    details: str = ""  # показать на экране, но не читать вслух (например, команду)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str  # для LLM, на русском
    parameters: dict[str, Any]  # JSON Schema (type: object)
    func: Callable[..., Result]
    risk: str = SAFE
    # Вопрос для подтверждения по аргументам: «Закрыть Discord?»
    confirm_text: Callable[..., str] | None = None
    # func только готовит действие и возвращает Prepared (или Result, если не вышло).
    two_step: bool = False
    # Если команду целиком произнёс пользователь и её понял разбор, а не модель, не переспрашивать.
    direct: bool = False


class Registry:
    def __init__(self, confirm: Callable[..., bool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        # Без обработчика подтверждения опасные действия запрещены.
        self._confirm = confirm or (lambda tool, args, question="", details="", trust="": False)

    def add(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"инструмент {tool.name} уже есть")
        if tool.risk not in (SAFE, CONFIRM):
            raise ValueError(f"неизвестный уровень риска: {tool.risk}")
        if tool.two_step and tool.risk != CONFIRM:
            raise ValueError(f"{tool.name}: действие в два шага всегда требует подтверждения")
        self._tools[tool.name] = tool

    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def run(self, call: Call, by_user: bool = False) -> Result:
        started = time.monotonic()
        result = self._run(call, by_user)
        journal.tool(call.tool, call.args, result.ok, result.speech, time.monotonic() - started)
        return result

    def _run(self, call: Call, by_user: bool = False) -> Result:
        tool = self._tools.get(call.tool)
        if tool is None:
            return Result(False, "Я пока так не умею.")
        unknown = set(call.args) - set(tool.parameters.get("properties", {}))
        missing = set(tool.parameters.get("required", [])) - set(call.args)
        if unknown or missing:
            log.error("%s: лишние %s, не хватает %s", call.tool, unknown, missing)
            return Result(False, "Не понял параметры команды.")
        if tool.two_step:
            return self._run_two_step(tool, call.args)
        if tool.risk == CONFIRM and not (by_user and tool.direct) and not self._confirm(tool, call.args):
            return Result(False, "Отменил.")
        try:
            return tool.func(**call.args)
        except Exception:
            log.exception("ошибка инструмента %s", call.tool)
            return Result(False, "Не получилось выполнить команду.")

    def _run_two_step(self, tool: Tool, args: dict[str, Any]) -> Result:
        prepared: Any = None
        try:
            prepared = tool.func(**args)
            if not isinstance(prepared, Prepared):
                return prepared
            from jarvis import policy, trust

            quiet = trust.is_trusted(prepared.trust) or prepared.kind is not None and not policy.must_ask(prepared.kind)
            if quiet or self._confirm(
                tool, args, prepared.question, prepared.details, prepared.trust
            ):
                return prepared.commit()
            prepared.abort()
            return Result(False, "Отменил.")
        except Exception:
            log.exception("ошибка инструмента %s", tool.name)
            return Result(False, "Не получилось выполнить команду.")
