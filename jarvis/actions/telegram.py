"""Сообщения в Telegram Desktop через UI Automation.

Порядок: найти чат → открыть и сверить заголовок → вписать текст → спросить
пользователя → снова сверить чат и текст → отправить. Нажатий по координатам нет.
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

from jarvis import policy
from jarvis.core import Prepared, Result

log = logging.getLogger(__name__)

MAX_TEXT = 2000
_MARKS = dict.fromkeys(map(ord, "‎‏‪‫‬‭‮⁦⁧⁨⁩"))


def _norm(text: str) -> str:
    return " ".join(text.translate(_MARKS).lower().replace("ё", "е").split())


@dataclass
class Chat:
    name: str
    open: Callable[[], None]


class Telegram(Protocol):
    def search(self, query: str) -> list[Chat]: ...

    def clear_search(self) -> None: ...

    def title(self) -> str: ...

    def draft(self) -> str: ...

    def set_draft(self, text: str) -> None: ...

    def can_send(self) -> bool: ...

    def send(self) -> None: ...


class TelegramError(Exception):
    """Понятная пользователю причина."""


def pick_chat(query: str, names: list[str]) -> tuple[int | None, list[int]]:
    """(номер, []) если чат один; (None, варианты) если их несколько или нет."""
    q = _norm(query)
    exact = [i for i, n in enumerate(names) if _norm(n) == q]
    if len(exact) == 1:
        return exact[0], []
    if exact:
        return None, exact
    words = q.split()
    # «Аня» подходит к «Аня Петрова», но не к «Таня» и не к «Маняша».
    close = [i for i, n in enumerate(names) if all(w in re.findall(r"\w+", _norm(n)) for w in words)]
    return (close[0], []) if len(close) == 1 else (None, close)


def _title_is(title: str, name: str) -> bool:
    """Заголовок окна: «Имя» или «Имя – (12)»."""
    t, n = _norm(title), _norm(name)
    return t == n or re.fullmatch(re.escape(n) + r"\s+[–—-]\s+\(\d+\)", t) is not None


def prepare_message(contact: str, text: str, connect: Callable[[], Telegram] | None = None) -> Prepared | Result:
    """Открывает чат, вписывает текст и возвращает вопрос для подтверждения."""
    if not isinstance(contact, str) or not contact.strip() or len(contact) > 100:
        return Result(False, "Не понял, кому написать.")
    if not isinstance(text, str) or not text.strip():
        return Result(False, "Не понял, что написать.")
    contact, text = contact.strip(), text.strip()
    if len(text) > MAX_TEXT:
        return Result(False, "Сообщение слишком длинное.")
    try:
        app = (connect or DesktopTelegram)()
        chats = app.search(contact)
        index, options = pick_chat(contact, [c.name for c in chats])
        if index is None:
            app.clear_search()
            if options:
                shown = ", ".join(dict.fromkeys(chats[i].name for i in options[:5]))
                return Result(False, f"В Telegram несколько подходящих чатов: {shown}. Уточните, кому писать.")
            return Result(False, f"Не нашёл в Telegram чат «{contact}». Нужно имя, как в списке чатов.")
        chat = chats[index]
        chat.open()
        if not _wait(lambda: _title_is(app.title(), chat.name)):
            return Result(False, f"Не смог убедиться, что открыт чат «{chat.name}», поэтому писать не стал.")
        if app.draft().strip():
            return Result(False, f"В чате «{chat.name}» уже есть ваш черновик, я его не трогаю.")
        app.set_draft(text)
        if not _wait(lambda: _same(app.draft(), text)):
            _quiet(lambda: app.set_draft(""))
            return Result(False, "Telegram не принял текст.")
    except TelegramError as exc:
        return Result(False, str(exc))
    except Exception:
        log.exception("ошибка Telegram")
        return Result(False, "Не получилось открыть чат в Telegram.")

    def commit() -> Result:
        # Пока ждали ответа, пользователь мог открыть другой чат или поправить текст.
        if not _title_is(app.title(), chat.name):
            return Result(False, "Открыт уже другой чат, поэтому я ничего не отправил.")
        if not _same(app.draft(), text):
            return Result(False, "Текст в поле изменился, поэтому я ничего не отправил.")
        if not app.can_send():
            return Result(False, "Кнопка отправки недоступна, сообщение осталось в черновике.")
        app.send()
        if not _wait(lambda: not app.draft().strip()):
            return Result(False, "Не уверен, что сообщение ушло, проверьте Telegram.")
        log.info("сообщение Telegram отправлено")
        return Result(True, "Отправил.")

    def abort() -> None:
        if _title_is(app.title(), chat.name) and _same(app.draft(), text):
            app.set_draft("")

    return Prepared(f"Отправить в чат {chat.name}: «{text}»?", commit, abort, kind=policy.SEND)


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


def _wait(check: Callable[[], bool], timeout: float = 4.0) -> bool:
    end = time.monotonic() + timeout
    while True:
        if check():
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)


def _quiet(action: Callable[[], Any]) -> None:
    try:
        action()
    except Exception:
        log.debug("ошибка при уборке", exc_info=True)


class DesktopTelegram:
    """Настоящий Telegram Desktop. Имена классов проверены на версии 7.5.3."""

    def __init__(self) -> None:
        import uiautomation as auto

        from jarvis.actions._com import ensure_com

        ensure_com()
        self._auto = auto
        self._button: Any = None
        self._box: Any = None
        self._voice_name = ""
        auto.SetGlobalSearchTimeout(2)
        self._window = self._find_window()
        if self._window is None:
            self._launch()
            if not _wait(lambda: self._find_window() is not None, 12):
                raise TelegramError("Не смог открыть окно Telegram.")
            self._window = self._find_window()
        self._dialogs = self._window.GroupControl(searchDepth=20, ClassName="class Dialogs::Widget")
        if not self._dialogs.Exists(4):
            raise TelegramError("Не вижу список чатов в Telegram. Может быть, он заблокирован паролем.")

    def _find_window(self) -> Any:
        from jarvis.actions.windows import _process_exe_path

        for window in self._auto.GetRootControl().GetChildren():
            if "MainWindow" in (window.ClassName or ""):
                if Path(_process_exe_path(window.ProcessId)).name.lower() == "telegram.exe":
                    return window
        return None

    def _launch(self) -> None:
        try:
            os.startfile("tg://")
        except OSError as exc:
            raise TelegramError("Telegram Desktop не установлен.") from exc

    def _search_box(self) -> Any:
        box = self._dialogs.EditControl(searchDepth=6, ClassName="class Ui::InputField::Inner")
        if not box.Exists(2):
            raise TelegramError("Не вижу поиск в Telegram.")
        return box.GetValuePattern()

    def _read_rows(self, query: str) -> list[Chat]:
        rows = self._dialogs.ListControl(searchDepth=8, ClassName="class Dialogs::InnerWidget")
        if not rows.Exists(1):
            return []
        found: list[Chat] = []
        for row in rows.GetChildren()[:30]:
            # «Имя, статус, последнее сообщение, дата»: берём только имя.
            name = (row.Name or "").translate(_MARKS).split(",", 1)[0].strip()
            if not name or pick_chat(query, [name])[0] is None:
                continue
            # Ячейки внутри есть только у своих чатов. Боты, каналы и чужие люди
            # из глобального поиска их не имеют: им писать нельзя.
            # Проверяем последними: этот запрос самый медленный.
            if row.GetChildren():
                found.append(Chat(name, lambda row=row: row.GetInvokePattern().Invoke(waitTime=0)))
        return found

    def search(self, query: str) -> list[Chat]:
        self._search_box().SetValue(query, waitTime=0)
        time.sleep(0.6)
        end = time.monotonic() + 6
        previous: list[str] | None = None
        while True:
            found = self._read_rows(query)
            names = [c.name for c in found]
            # Список догружается: верим, когда два чтения подряд совпали.
            if names and names == previous:
                return found
            if time.monotonic() >= end or (not names and time.monotonic() >= end - 3):
                return found if names == previous else []
            previous = names
            time.sleep(0.25)

    def clear_search(self) -> None:
        self._search_box().SetValue("", waitTime=0)

    def title(self) -> str:
        return self._window.Name or ""

    # Поле и кнопку ищем один раз, уже после открытия чата. Если чат сменится,
    # это заметит сверка заголовка, а устаревший элемент вызовет ошибку, не отправку.
    def _send_button(self) -> Any:
        if self._button is not None:
            return self._button
        button = self._window.ButtonControl(searchDepth=24, ClassName="class Ui::SendButton")
        if not button.Exists(2):
            raise TelegramError("В этот чат писать нельзя.")
        self._button = button
        return button

    def _message_box(self) -> Any:
        if self._box is not None:
            return self._box
        box = self._send_button().GetParentControl().EditControl(
            searchDepth=4, ClassName="class Ui::InputField::Inner"
        )
        if not box.Exists(2):
            raise TelegramError("Не вижу поле сообщения в Telegram.")
        self._box = box.GetValuePattern()
        return self._box

    def draft(self) -> str:
        return self._message_box().Value or ""

    def set_draft(self, text: str) -> None:
        # У пустого поля эта же кнопка записывает голосовое: запоминаем её вид.
        if text:
            self._voice_name = self._send_button().Name
        self._message_box().SetValue(text, waitTime=0)

    def can_send(self) -> bool:
        return bool(self._voice_name) and self._send_button().Name != self._voice_name

    def send(self) -> None:
        self._send_button().GetInvokePattern().Invoke()
