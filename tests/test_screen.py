"""Универсальные окна (задание J): UIA и WinAPI подменяются подделками."""

from __future__ import annotations

import io
import itertools
import logging
from typing import Any

import pytest
from PIL import Image

from jarvis.actions import screen
from jarvis.core import CONFIRM, SAFE, Call, Prepared, Registry, Result, Tool

_rid_counter = itertools.count(1)


class FakeControl:
    def __init__(
        self,
        name: str = "",
        control_type: str = "ButtonControl",
        *,
        offscreen: bool = False,
        enabled: bool = True,
        password: bool = False,
        focused: bool = False,
        rect: tuple[int, int, int, int] = (0, 0, 100, 30),
        value_text: str | None = None,
        toggle_state_value: str | None = None,
        selected: bool | None = None,
    ) -> None:
        self.name = name
        self.control_type = control_type
        self.is_offscreen = offscreen
        self.is_enabled = enabled
        self.is_password = password
        self.is_focused = focused
        self.rect = rect
        self.value_text = value_text
        self.toggle_state_value = toggle_state_value
        self.selected = selected
        self._rid: tuple[int, ...] = (next(_rid_counter),)
        self._children: list[FakeControl] = []
        self._parent: FakeControl | None = None
        self.alive = True
        self.backend: FakeBackend | None = None

        self.attempts: list[str] = []
        self.invoke_result: bool | None = None
        self.toggle_result: bool | None = None
        self.select_result: bool | None = None
        self.expand_result: bool | None = None
        self.legacy_result: bool | None = None
        self.scroll_result: bool | None = None
        self.scroll_calls: list[str] = []

        self.value_reads = 0
        self.set_value_calls: list[str] = []
        self.set_value_ok = True
        self.set_value_stores = True
        self.focus_ok = True

    def add(self, *children: FakeControl) -> FakeControl:
        for child in children:
            child._parent = self
            self._children.append(child)
            child.backend = self.backend
        return self

    def link(self, backend: FakeBackend) -> None:
        stack = [self]
        while stack:
            node = stack.pop()
            node.backend = backend
            stack.extend(node._children)

    def runtime_id(self) -> tuple[int, ...]:
        return self._rid

    def children(self) -> list[FakeControl]:
        return list(self._children)

    def parent(self) -> FakeControl | None:
        return self._parent

    def is_alive(self) -> bool:
        return self.alive

    def value(self) -> str | None:
        self.value_reads += 1
        return self.value_text

    def set_value(self, text: str) -> bool:
        self.set_value_calls.append(text)
        if not self.set_value_ok or self.value_text is None:
            return False
        if self.set_value_stores:
            self.value_text = text
        return True

    def toggle_state(self) -> str | None:
        return self.toggle_state_value

    def is_selected(self) -> bool | None:
        return self.selected

    def _attempt(self, kind: str, result: bool | None) -> bool:
        if result is None:
            return False
        self.attempts.append(kind)
        return result

    def invoke(self) -> bool:
        return self._attempt("invoke", self.invoke_result)

    def toggle(self) -> bool:
        return self._attempt("toggle", self.toggle_result)

    def select(self) -> bool:
        return self._attempt("select", self.select_result)

    def expand_collapse(self) -> bool:
        return self._attempt("expand", self.expand_result)

    def legacy_default(self) -> bool:
        return self._attempt("legacy", self.legacy_result)

    def set_focus(self) -> bool:
        if not self.focus_ok:
            return False
        if self.backend is not None and self.backend.focus_on_set:
            self.backend.focused = self
        return True

    def scroll(self, direction: str) -> bool:
        self.scroll_calls.append(direction)
        return bool(self.scroll_result) if self.scroll_result is not None else False


class FakeBackend:
    def __init__(self) -> None:
        self.windows: list[screen.Window] = []
        self.foreground = 0
        self.rects: dict[int, tuple[int, int, int, int]] = {}
        self.roots: dict[int, FakeControl] = {}
        self.elevated_pids: set[int] = set()
        self.activate_ok = True
        self.activated: list[int] = []
        self.focused: FakeControl | None = None
        self.focus_on_set = True
        self.point_control: FakeControl | None = None
        self.point_controls: dict[tuple[int, int], FakeControl] = {}
        self.point_window: int | None = None
        self.point_windows: dict[tuple[int, int], int] = {}
        self.clicks: list[tuple[int, int]] = []
        self.click_ok = True
        self.key_calls: list[tuple[list[str], list[str]]] = []
        self.keys_ok = True
        self.typed: list[str] = []
        self.send_text_ok = True
        self.typing_target: FakeControl | None = None
        self.apply_typed_text = True
        self.wheel_calls: list[tuple[int, int, str]] = []
        self.wheel_ok = True
        self.captures: list[tuple[int, tuple[int, int, int, int]]] = []
        self.image: Image.Image | None = None

    def add_window(
        self,
        win: screen.Window,
        root: FakeControl,
        rect: tuple[int, int, int, int] = (0, 0, 800, 600),
    ) -> FakeControl:
        self.windows.append(win)
        self.roots[win.hwnd] = root
        self.rects[win.hwnd] = rect
        root.link(self)
        if not self.foreground:
            self.foreground = win.hwnd
        return root

    def list_windows(self) -> list[screen.Window]:
        return list(self.windows)

    def foreground_hwnd(self) -> int:
        return self.foreground

    def window_info(self, hwnd: int) -> screen.Window | None:
        for win in self.windows:
            if win.hwnd == hwnd:
                return win
        return None

    def window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        return self.rects.get(hwnd)

    def is_elevated(self, pid: int) -> bool:
        return pid in self.elevated_pids

    def activate(self, hwnd: int) -> bool:
        self.activated.append(hwnd)
        return self.activate_ok and self.window_info(hwnd) is not None

    def window_control(self, hwnd: int) -> FakeControl:
        if hwnd not in self.roots:
            raise RuntimeError("нет окна")
        return self.roots[hwnd]

    def focused_control(self) -> FakeControl | None:
        return self.focused

    def control_from_point(self, x: int, y: int) -> FakeControl | None:
        return self.point_controls.get((x, y), self.point_control)

    def window_at_point(self, x: int, y: int) -> int | None:
        return self.point_windows.get((x, y), self.point_window)

    def click(self, x: int, y: int) -> bool:
        self.clicks.append((x, y))
        return self.click_ok

    def press_keys(self, modifiers: list[str], keys: list[str]) -> bool:
        self.key_calls.append((list(modifiers), list(keys)))
        if self.typing_target is not None:
            if modifiers == ["ctrl"] and keys == ["a"]:
                if self.typing_target.value_text is not None:
                    self.typing_target.value_text = ""
        return self.keys_ok

    def send_text(self, text: str) -> bool:
        self.typed.append(text)
        if self.apply_typed_text and self.typing_target is not None:
            if self.typing_target.value_text is not None:
                self.typing_target.value_text += text
        return self.send_text_ok

    def wheel(self, x: int, y: int, direction: str) -> bool:
        self.wheel_calls.append((x, y, direction))
        return self.wheel_ok

    def capture_window(self, hwnd: int, rect: tuple[int, int, int, int]) -> Image.Image | None:
        self.captures.append((hwnd, rect))
        return self.image.copy() if self.image is not None else None


def make_window(
    hwnd: int = 10,
    pid: int = 100,
    program: str = "Telegram",
    title: str = "Чат",
    exe: str = r"C:\Apps\Telegram\Telegram.exe",
    *,
    backend: FakeBackend | None = None,
    children: list[FakeControl] | None = None,
    rect: tuple[int, int, int, int] = (0, 0, 800, 600),
) -> tuple[screen.Window, FakeControl]:
    win = screen.Window(hwnd, pid, exe, program, title)
    root = FakeControl("Окно", "WindowControl", rect=rect)
    if children:
        root.add(*children)
    if backend is not None:
        backend.add_window(win, root, rect)
    return win, root


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> tuple[FakeBackend, screen.Session]:
    backend = FakeBackend()
    session = screen.Session()
    monkeypatch.setattr(screen, "_backend", backend)
    monkeypatch.setattr(screen, "_session", session)
    return backend, session


# ---------------------------------------------------------------------------
# Регистрация инструментов
# ---------------------------------------------------------------------------


def test_tools_registration() -> None:
    tools = {tool.name: tool for tool in screen.tools()}
    assert list(tools) == [
        "window_read",
        "window_press",
        "window_type",
        "window_keys",
        "window_scroll",
        "window_look",
        "window_click_point",
    ]
    for tool in tools.values():
        assert tool.description
        assert tool.parameters["type"] == "object"
        assert "properties" in tool.parameters
        assert tool.risk in (SAFE, CONFIRM)
    assert tools["window_read"].risk == SAFE
    assert tools["window_type"].risk == SAFE
    assert tools["window_scroll"].risk == SAFE
    assert tools["window_look"].risk == SAFE
    for name in ("window_press", "window_keys", "window_click_point"):
        assert tools[name].risk == CONFIRM
        assert tools[name].two_step is True
    assert tools["window_read"].parameters["required"] == []
    assert tools["window_press"].parameters["required"] == ["id"]
    assert tools["window_type"].parameters["required"] == ["id", "text"]
    assert tools["window_keys"].parameters["required"] == []
    assert tools["window_scroll"].parameters["required"] == ["direction"]
    assert tools["window_click_point"].parameters["required"] == ["x", "y", "what"]
    assert "window_read" in tools["window_press"].description


def test_registry_confirm_flow(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    button = FakeControl("Отправить", rect=(0, 0, 50, 20))
    button.invoke_result = True
    make_window(backend=backend, children=[button])
    asked: list[str] = []

    def confirm(tool: Tool, args: dict[str, Any], question: str = "", details: str = "", trust: str = "") -> bool:
        asked.append(question)
        return True

    reg = Registry(confirm)
    for tool in screen.tools():
        reg.add(tool)
    assert reg.run(Call("window_read")).ok is True
    result = reg.run(Call("window_press", {"id": 1}))
    assert result.ok is True
    assert asked == ["Нажать «Отправить» в Telegram?"]
    assert button.attempts == ["invoke"]

    no_confirm = Registry()
    for tool in screen.tools():
        no_confirm.add(tool)
    assert no_confirm.run(Call("window_read")).ok is True
    blocked = no_confirm.run(Call("window_press", {"id": 1}))
    assert not blocked.ok
    assert button.attempts == ["invoke"]


# ---------------------------------------------------------------------------
# window_read
# ---------------------------------------------------------------------------


def test_read_active_skips_own_window_and_formats_elements(
    env: tuple[FakeBackend, screen.Session],
) -> None:
    backend, _ = env
    own = screen.Window(1, screen.os.getpid(), r"C:\Jarvis\jarvis.exe", "Jarvis", "Jarvis")
    backend.add_window(own, FakeControl("Jarvis root", "WindowControl"), (0, 0, 300, 200))
    password = FakeControl("Пароль", "EditControl", password=True, value_text="секрет", rect=(1, 1, 50, 20))
    elements = [
        FakeControl("Настройки", "ButtonControl"),
        FakeControl("Поиск", "EditControl", value_text="текст"),
        FakeControl("Звук", "CheckBoxControl", toggle_state_value="on"),
        FakeControl("Скрытая", "ButtonControl", offscreen=True),
        FakeControl("Недоступная", "ButtonControl", enabled=False),
        password,
        FakeControl("Ссылка", "HyperlinkControl"),
        FakeControl("Вкладка", "TabItemControl"),
        FakeControl("Пункт", "ListItemControl"),
        FakeControl("Меню", "MenuItemControl"),
        FakeControl("Выбор", "ComboBoxControl"),
        FakeControl("Громкость", "SliderControl"),
        FakeControl("Привет\nмир", "TextControl"),
    ]
    win, _ = make_window(hwnd=2, title="Настройки", backend=backend, children=elements)
    backend.foreground = 1  # Jarvis активно, его нужно пропустить

    result = screen.window_read()
    assert result.ok is True
    assert backend.activated == [2]
    lines = result.speech.splitlines()
    assert lines[0] == "Telegram — Настройки"
    assert lines[1] == "1 кнопка «Настройки»"
    assert lines[2] == "2 поле «Поиск» = «текст»"
    assert lines[3] == "3 флажок «Звук» включён"
    assert lines[4] == "4 кнопка «Недоступная» (недоступно)"
    assert lines[5] == "5 поле «Пароль» (заполняет пользователь)"
    assert lines[6] == "6 ссылка «Ссылка»"
    assert lines[7] == "7 вкладка «Вкладка»"
    assert lines[8] == "8 пункт списка «Пункт»"
    assert lines[9] == "9 пункт меню «Меню»"
    assert lines[10] == "10 комбобокс «Выбор»"
    assert lines[11] == "11 ползунок «Громкость»"
    assert lines[12] == "12 текст «Привет мир»"
    assert "Скрытая" not in result.speech
    assert password.value_reads == 0
    assert "секрет" not in result.speech


def test_read_by_program_or_title_and_multiple_windows(
    env: tuple[FakeBackend, screen.Session],
) -> None:
    backend, _ = env
    make_window(hwnd=1, program="Google Chrome", title="Новости", exe=r"C:\Chrome\chrome.exe", backend=backend)
    make_window(hwnd=2, program="Google Chrome", title="Отчёт", exe=r"C:\Chrome\chrome.exe", backend=backend)
    make_window(hwnd=3, program="Блокнот", title="Заметки", exe=r"C:\Windows\notepad.exe", backend=backend)

    result = screen.window_read("chrome")
    assert result.ok is False
    assert "Новости" in result.speech and "Отчёт" in result.speech
    assert backend.activated == []

    result = screen.window_read("Отчёт")
    assert result.ok is True
    assert backend.activated == [2]
    result = screen.window_read("блокнот")
    assert result.ok is True
    assert backend.activated == [2, 3]

    result = screen.window_read("нет такого")
    assert result.ok is False and result.speech


def test_read_refuses_blocked_and_admin_windows(
    env: tuple[FakeBackend, screen.Session],
) -> None:
    backend, _ = env
    make_window(hwnd=1, program="Командная строка", title="cmd", exe=r"C:\Windows\System32\cmd.exe", backend=backend)
    result = screen.window_read("cmd")
    assert result == Result(False, "С этой программой я не работаю.")
    assert backend.activated == []

    backend.windows.clear()
    backend.roots.clear()
    make_window(hwnd=2, program="Сложная программа", title="Окно", exe=r"C:\Apps\Admin\admin.exe", pid=200, backend=backend)
    backend.elevated_pids.add(200)
    result = screen.window_read("Сложная")
    assert result.ok is False
    assert "администратора" in result.speech
    assert backend.activated == []


def test_read_activation_and_window_vanished(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    make_window(hwnd=1, backend=backend)
    backend.activate_ok = False
    assert screen.window_read().ok is False
    backend.activate_ok = True
    backend.foreground = 999  # Jarvis или служебное окно, берётся первое чужое
    assert screen.window_read().ok is True


def test_read_limits_elements_text_nodes(
    env: tuple[FakeBackend, screen.Session],
) -> None:
    backend, _ = env
    buttons = [FakeControl(f"Кнопка {i}", "ButtonControl") for i in range(1, 161)]
    make_window(backend=backend, children=buttons)
    result = screen.window_read()
    lines = result.speech.splitlines()
    assert result.ok is True
    assert lines[-1].startswith("Список обрезан")
    assert any(line.startswith("150 кнопка") for line in lines)
    assert not any(line.startswith("151 ") for line in lines)

    backend.windows.clear()
    backend.roots.clear()
    texts = [FakeControl("я" * 250, "TextControl") for _ in range(25)]
    make_window(backend=backend, children=texts)
    result = screen.window_read()
    lines = result.speech.splitlines()
    assert result.ok is True
    assert lines[-1].startswith("Список обрезан")
    text_lines = [line for line in lines if " текст «" in line]
    assert len(text_lines) == 20
    assert all(len(line) <= 200 for line in text_lines)

    backend.windows.clear()
    backend.roots.clear()
    chain_root = FakeControl("root", "PaneControl")
    current = chain_root
    for _ in range(1600):
        child = FakeControl("", "PaneControl")
        current.add(child)
        current = child
    current.add(FakeControl("Глубоко", "ButtonControl"))
    make_window(backend=backend, children=[chain_root])
    result = screen.window_read()
    assert result.ok is True
    assert "Глубоко" not in result.speech
    assert result.speech.splitlines()[-1].startswith("Список обрезан")


def test_read_time_limit(env: tuple[FakeBackend, screen.Session], monkeypatch: pytest.MonkeyPatch) -> None:
    backend, _ = env
    make_window(backend=backend, children=[FakeControl("Кнопка", "ButtonControl")])
    calls = iter([0.0, 0.0, 10.0, 10.0, 10.0])
    monkeypatch.setattr(screen.time, "monotonic", lambda: next(calls, 10.0))
    result = screen.window_read()
    assert result.ok is True
    assert result.speech.splitlines()[-1].startswith("Список обрезан")


# ---------------------------------------------------------------------------
# window_press
# ---------------------------------------------------------------------------


def test_press_pattern_order_and_click_fallback(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    invoke = FakeControl("ОК", "ButtonControl")
    invoke.invoke_result = True
    toggle = FakeControl("Звук", "CheckBoxControl")
    toggle.invoke_result = None
    toggle.toggle_result = True
    select = FakeControl("Вкладка", "TabItemControl")
    select.select_result = True
    expand = FakeControl("Меню", "ButtonControl")
    expand.expand_result = True
    legacy = FakeControl("Старая", "ButtonControl")
    legacy.legacy_result = True
    clickable = FakeControl("Клик", "ButtonControl", rect=(10, 20, 110, 60))
    make_window(backend=backend, children=[invoke, toggle, select, expand, legacy, clickable])

    assert screen.window_read().ok is True
    assert screen.window_press(1).ok is True
    assert invoke.attempts == ["invoke"] and backend.clicks == []

    assert screen.window_read().ok is True
    assert screen.window_press(2).ok is True
    assert toggle.attempts == ["toggle"]

    assert screen.window_read().ok is True
    assert screen.window_press(3).ok is True
    assert select.attempts == ["select"]

    assert screen.window_read().ok is True
    assert screen.window_press(4).ok is True
    assert expand.attempts == ["expand"]

    assert screen.window_read().ok is True
    assert screen.window_press(5).ok is True
    assert legacy.attempts == ["legacy"]

    assert screen.window_read().ok is True
    assert screen.window_press(6).ok is True
    assert backend.clicks == [(60, 40)]


def test_press_click_failure_and_disabled_and_stale(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    disabled = FakeControl("Кнопка", "ButtonControl", enabled=False)
    button = FakeControl("ОК", "ButtonControl")
    button.invoke_result = True
    make_window(backend=backend, children=[disabled, button])
    assert screen.window_read().ok is True
    assert screen.window_press(1).ok is False
    assert button.attempts == []

    assert screen.window_press(1).ok is False
    assert screen.window_read().ok is True
    assert screen.window_press(99) == Result(False, "Список устарел, прочитай заново.")
    assert screen.window_press("1").ok is False  # type: ignore[arg-type]

    assert screen.window_press(2).ok is True
    # Номер верен, пока элемент жив и называется так же: пачка нажатий без перечитывания.
    assert screen.window_press(2).ok is True
    button.name = "Удалить всё"
    assert screen.window_press(2) == Result(False, "Список устарел, прочитай заново.")

    button2 = FakeControl("ОК", "ButtonControl")
    button2.invoke_result = False
    backend.windows.clear()
    backend.roots.clear()
    make_window(hwnd=20, backend=backend, children=[button2])
    assert screen.window_read().ok is True
    backend.click_ok = False
    assert screen.window_press(1).ok is False


def test_press_risky_prepared_question_and_commit(
    env: tuple[FakeBackend, screen.Session],
) -> None:
    backend, _ = env
    hidden = FakeControl("Скрыть", "ButtonControl")
    hidden.invoke_result = True
    submit = FakeControl("Отправить", "ButtonControl")
    submit.invoke_result = True
    unnamed = FakeControl("", "ButtonControl")
    unnamed.invoke_result = True
    make_window(program="Telegram", title="Чат", backend=backend, children=[hidden, submit, unnamed])
    assert screen.window_read().ok is True

    prepared = screen.window_press(2)
    assert isinstance(prepared, Prepared)
    assert prepared.question == "Нажать «Отправить» в Telegram?"
    assert submit.attempts == []
    assert prepared.commit() == Result(True, "Нажал «Отправить».")
    assert submit.attempts == ["invoke"]

    assert screen.window_read().ok is True
    prepared = screen.window_press(3)
    assert isinstance(prepared, Prepared)
    assert prepared.question == "Нажать «без названия» в Telegram?"


def test_press_commit_rechecks_element_and_window(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    submit = FakeControl("Отправить", "ButtonControl")
    submit.invoke_result = True
    make_window(backend=backend, children=[submit])
    assert screen.window_read().ok is True
    prepared = screen.window_press(1)
    assert isinstance(prepared, Prepared)
    submit.name = "Удалить"
    result = prepared.commit()
    assert result.ok is False and submit.attempts == []

    submit.name = "Отправить"
    assert screen.window_read().ok is True
    prepared = screen.window_press(1)
    assert isinstance(prepared, Prepared)
    submit.alive = False
    assert prepared.commit().ok is False and submit.attempts == []

    submit.alive = True
    assert screen.window_read().ok is True
    prepared = screen.window_press(1)
    assert isinstance(prepared, Prepared)
    backend.windows.clear()
    assert prepared.commit().ok is False and submit.attempts == []

    backend.add_window(screen.Window(10, 100, r"C:\Apps\Telegram\Telegram.exe", "Telegram", "Чат"), backend.roots[10])
    submit.alive = True
    assert screen.window_read().ok is True
    prepared = screen.window_press(1)
    assert isinstance(prepared, Prepared)
    assert screen.window_read().ok is True  # новый номер чтения делает старый снимок устаревшим
    assert prepared.commit() == Result(False, "Список устарел, прочитай заново.")
    assert submit.attempts == []


# ---------------------------------------------------------------------------
# window_type
# ---------------------------------------------------------------------------


def test_type_set_value_append_secret_and_limits(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    edit = FakeControl("Поиск", "EditControl", value_text="abc")
    password = FakeControl("Пароль", "EditControl", password=True, value_text="секрет")
    by_name = FakeControl("Код подтверждения", "EditControl", value_text="1234")
    button = FakeControl("ОК", "ButtonControl")
    make_window(backend=backend, children=[edit, password, by_name, button])
    assert screen.window_read().ok is True

    assert screen.window_type(1, "xyz", append=True) == Result(True, "Ввёл текст.")
    assert edit.value_text == "abcxyz"
    assert edit.set_value_calls == ["abcxyz"]
    assert screen.window_read().ok is True
    assert screen.window_type(1, "новый").ok is True
    assert edit.value_text == "новый"

    assert screen.window_read().ok is True
    assert screen.window_type(1, "я" * 5001).ok is False
    assert edit.set_value_calls[-1] == "новый"

    password.value_reads = 0
    assert screen.window_read().ok is True
    result = screen.window_type(2, "взлом")
    assert result == Result(False, "Это поле для пароля или платёжных данных, заполните его сами.")
    assert password.value_reads == 0 and password.set_value_calls == []

    assert screen.window_read().ok is True
    result = screen.window_type(3, "0000")
    assert result == Result(False, "Это поле для пароля или платёжных данных, заполните его сами.")
    assert by_name.value_reads == 0 and by_name.set_value_calls == []

    assert screen.window_read().ok is True
    assert screen.window_type(4, "текст").ok is False


def test_type_sendinput_fallback_and_focus_checks(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    edit = FakeControl("Поиск", "EditControl", value_text="старое")
    edit.set_value_ok = False
    make_window(backend=backend, children=[edit])
    backend.typing_target = edit
    assert screen.window_read().ok is True

    assert screen.window_type(1, "новый") == Result(True, "Ввёл текст.")
    assert edit.set_value_calls == ["новый"]
    assert backend.key_calls == [(["ctrl"], ["a"])]
    assert backend.typed == ["новый"]
    assert edit.value_text == "новый"

    # Фокус не подтвердился: ничего не вводим.
    backend.key_calls.clear()
    backend.typed.clear()
    edit.value_text = "старое"
    edit.set_value_ok = True
    edit.set_value_stores = False  # SetValue вернул True, но значение не изменилось
    assert screen.window_read().ok is True
    backend.focus_on_set = False
    backend.focused = None
    result = screen.window_type(1, "текст")
    assert result.ok is False
    assert backend.key_calls == [] and backend.typed == []

    # Перевод строки через SendInput не вводим.
    backend.focus_on_set = True
    backend.typed.clear()
    backend.key_calls.clear()
    assert screen.window_read().ok is True
    result = screen.window_type(1, "a\nb")
    assert result.ok is False
    assert backend.typed == [] and backend.key_calls == []


def test_type_append_fallback_moves_to_end(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    edit = FakeControl("Заметка", "EditControl", value_text="abc")
    edit.set_value_ok = False
    make_window(backend=backend, children=[edit])
    backend.typing_target = edit
    assert screen.window_read().ok is True
    assert screen.window_type(1, "def", append=True).ok is True
    assert backend.key_calls == [(["ctrl"], ["end"])]
    assert backend.typed == ["def"]
    assert edit.value_text == "abcdef"


# ---------------------------------------------------------------------------
# window_keys
# ---------------------------------------------------------------------------


def test_keys_validation_active_window_and_safe_keys(
    env: tuple[FakeBackend, screen.Session],
) -> None:
    backend, _ = env
    make_window(backend=backend, children=[FakeControl("Кнопка")])
    assert screen.window_keys("ctrl+f").ok is False  # ещё не читали
    assert screen.window_read().ok is True

    assert screen.window_keys("ctrl+unknown").ok is False
    assert screen.window_keys("").ok is False
    assert screen.window_keys("ctrl+").ok is False
    assert backend.key_calls == []

    backend.foreground = 555
    assert screen.window_keys("ctrl+f").ok is False
    assert backend.key_calls == []

    backend.foreground = 10
    assert screen.window_keys("ctrl+f") == Result(True, "Нажал Ctrl+F.")
    assert backend.key_calls == [(["ctrl"], ["f"])]

    assert screen.window_read().ok is True
    assert screen.window_keys("pagedown") == Result(True, "Нажал PageDown.")
    assert backend.key_calls[-1] == ([], ["pagedown"])


def test_keys_enter_in_search_is_safe_else_prepared(
    env: tuple[FakeBackend, screen.Session],
) -> None:
    backend, _ = env
    search = FakeControl("Поиск", "EditControl", value_text="")
    message = FakeControl("Сообщение", "EditControl", value_text="")
    make_window(backend=backend, children=[search, message])
    assert screen.window_read().ok is True
    backend.focused = search
    assert screen.window_keys("enter") == Result(True, "Нажал Enter.")
    assert backend.key_calls == [([], ["enter"])]

    assert screen.window_read().ok is True
    backend.focused = message
    prepared = screen.window_keys("enter")
    assert isinstance(prepared, Prepared)
    assert prepared.question == "Нажать Enter в Telegram?"
    assert backend.key_calls == [([], ["enter"])]
    assert prepared.commit() == Result(True, "Нажал Enter.")
    assert backend.key_calls[-1] == ([], ["enter"])

    assert screen.window_read().ok is True
    backend.focused = None
    prepared = screen.window_keys("alt+f4")
    assert isinstance(prepared, Prepared)
    assert prepared.question == "Нажать Alt+F4 в Telegram?"
    backend.foreground = 777
    assert prepared.commit().ok is False
    assert len(backend.key_calls) == 2

    backend.foreground = 10
    assert screen.window_read().ok is True
    prepared = screen.window_keys("alt+f4")
    assert isinstance(prepared, Prepared)
    backend.windows.clear()
    assert prepared.commit().ok is False
    assert len(backend.key_calls) == 2


def test_keys_always_releases_modifiers() -> None:
    class FakeAuto:
        class KeyboardEventFlag:
            KeyDown = 0
            KeyUp = 2
            KeyUnicode = 4
            ExtendedKey = 1

        def __init__(self) -> None:
            self.sent: list[tuple[int, int]] = []
            self.calls = 0

        def KeyboardInput(self, vk: int, scan: int, flags: int, time_: int = 0) -> tuple[int, int]:
            return (vk, flags)

        def SendInput(self, *events: tuple[int, int]) -> int:
            self.calls += 1
            self.sent.extend(events)
            # Третий вызов (нажатие основной клавиши после двух модификаторов) не проходит.
            return 0 if self.calls == 3 else 1

    fake_auto = FakeAuto()
    backend = screen.RealBackend.__new__(screen.RealBackend)
    backend._auto = fake_auto
    assert backend.press_keys(["ctrl", "shift"], ["f"]) is False
    # Отпускаем в обратном порядке: shift, затем ctrl.
    assert fake_auto.sent[-2] == (0x10, 2)
    assert fake_auto.sent[-1] == (0x11, 2)


# ---------------------------------------------------------------------------
# window_scroll
# ---------------------------------------------------------------------------


def test_scroll_pattern_ancestor_wheel_and_id_zero(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    child = FakeControl("Текст", "TextControl")
    parent = FakeControl("Список", "ListControl")
    parent.scroll_result = True
    parent.add(child)
    root_children = [parent, FakeControl("Поле", "EditControl", value_text="")]
    root = make_window(backend=backend, children=root_children, rect=(10, 20, 410, 320))[1]
    assert screen.window_read().ok is True

    assert screen.window_scroll("sideways").ok is False
    assert screen.window_scroll("down", 99).ok is False

    assert screen.window_scroll("down", 1).ok is True
    assert parent.scroll_calls == ["down"]

    # id=0 прокручивает корень окна.
    assert screen.window_read().ok is True
    root.scroll_result = True
    assert screen.window_scroll("up").ok is True
    assert root.scroll_calls[-1] == "up"

    # Нет ScrollPattern ни у элемента, ни у предков: колесо над элементом.
    child.scroll_result = None
    parent.scroll_result = None
    root.scroll_result = None
    assert screen.window_read().ok is True
    child.rect = (20, 40, 120, 80)
    assert screen.window_scroll("down", 1).ok is True
    assert backend.wheel_calls == [(70, 60, "down")]

    # id=0 без чтения: активное чужое окно, колесо по центру окна.
    backend.wheel_calls.clear()
    backend.wheel_ok = True
    assert screen.window_scroll("down").ok is True
    assert backend.wheel_calls == [(210, 170, "down")]

    backend.wheel_ok = False
    assert screen.window_scroll("down").ok is False


# ---------------------------------------------------------------------------
# window_look
# ---------------------------------------------------------------------------


def test_look_capture_jpeg_secret_blackout_and_speech(
    env: tuple[FakeBackend, screen.Session],
) -> None:
    backend, session = env
    secret = FakeControl("Пароль", "EditControl", password=True, value_text="секрет", rect=(200, 140, 300, 180))
    button = FakeControl("ОК", "ButtonControl")
    make_window(
        hwnd=5,
        program="Блокнот",
        title="Документ",
        rect=(100, 100, 500, 300),
        backend=backend,
        children=[button, secret],
    )
    backend.image = Image.new("RGB", (800, 400), (255, 255, 255))

    result = screen.window_look()
    assert result.ok is True
    assert result.image is not None
    assert result.speech == "Снимок окна Блокнот, 800×400."
    assert backend.captures == [(5, (100, 100, 500, 300))]
    assert secret.value_reads == 0
    decoded = Image.open(io.BytesIO(result.image))
    assert decoded.format == "JPEG" and decoded.size == (800, 400)
    # Секретное поле закрашено (масштаб 2: (200..400, 80..160) в пикселях снимка).
    assert sum(decoded.getpixel((250, 100))[:3]) < 45
    assert sum(decoded.getpixel((10, 10))[:3]) > 600
    assert session.look is not None and session.look.program == "Блокнот"


def test_look_resizes_long_side_and_refuses_focused_password(
    env: tuple[FakeBackend, screen.Session],
) -> None:
    backend, _ = env
    password = FakeControl("Пароль", "EditControl", password=True, value_text="секрет")
    make_window(hwnd=6, program="Рисование", title="Холст", rect=(0, 0, 2000, 1000), backend=backend, children=[password])
    backend.image = Image.new("RGB", (2000, 1000), (10, 20, 30))
    result = screen.window_look()
    assert result.ok is True and result.image is not None
    assert result.speech == "Снимок окна Рисование, 1280×640."
    decoded = Image.open(io.BytesIO(result.image))
    assert decoded.size == (1280, 640)

    backend.focused = password
    backend.captures.clear()
    result = screen.window_look()
    assert result.ok is False and result.image is None
    assert "пароля" in result.speech
    assert backend.captures == []

    backend.focused = None
    password.is_focused = True
    assert screen.window_look().ok is False
    assert backend.captures == []


def test_look_blocked_admin_and_capture_failure(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    make_window(hwnd=7, exe=r"C:\Windows\System32\cmd.exe", title="cmd", backend=backend)
    assert screen.window_look() == Result(False, "С этой программой я не работаю.")
    assert backend.captures == []

    backend.windows.clear()
    backend.roots.clear()
    make_window(hwnd=8, pid=300, exe=r"C:\Apps\Admin\admin.exe", title="Admin", backend=backend)
    backend.elevated_pids.add(300)
    result = screen.window_look()
    assert result.ok is False and "администратора" in result.speech
    assert backend.captures == []

    backend.windows.clear()
    backend.roots.clear()
    make_window(hwnd=9, backend=backend)
    backend.image = None
    assert screen.window_look().ok is False


# ---------------------------------------------------------------------------
# window_click_point
# ---------------------------------------------------------------------------


def _setup_look(backend: FakeBackend, *, image_size: tuple[int, int] = (400, 200)) -> FakeControl:
    win, _ = make_window(hwnd=30, program="Paint", title="Рисунок", rect=(100, 200, 500, 400), backend=backend)
    backend.image = Image.new("RGB", image_size, (128, 128, 128))
    result = screen.window_look()
    assert result.ok is True
    control = FakeControl("Кисть", "ButtonControl")
    control.link(backend)
    backend.point_control = control
    backend.point_window = win.hwnd
    return control


def test_click_point_maps_pixels_and_asks_real_name(
    env: tuple[FakeBackend, screen.Session],
) -> None:
    backend, session = env
    assert isinstance(screen.window_click_point(1, 1, "кнопка"), Result)
    control = _setup_look(backend)
    control.name = "Отправить"
    assert isinstance(screen.window_click_point(400, 10, "кнопка"), Result)  # вне снимка

    prepared = screen.window_click_point(100, 50, "что-то")
    assert isinstance(prepared, Prepared)
    # (100, 50) из 400×200 в окне (100,200)-(500,400) => (200, 250).
    assert prepared.question == "Нажать в Paint: Отправить?"
    assert backend.clicks == []
    assert prepared.commit() == Result(True, "Нажал в Paint.")
    assert backend.clicks == [(200, 250)]
    assert session.look is None

    control.name = ""
    assert screen.window_look().ok is True
    prepared = screen.window_click_point(100, 50, "карандаш")
    assert isinstance(prepared, Prepared)
    assert prepared.question == "Нажать в Paint: карандаш?"
    assert prepared.commit().ok is True
    assert backend.clicks[-1] == (200, 250)


def test_click_point_rechecks_window_rect_point_and_name(
    env: tuple[FakeBackend, screen.Session],
) -> None:
    backend, _ = env
    control = _setup_look(backend)
    control.name = "Отправить"
    backend.rects[30] = (101, 200, 501, 400)
    assert isinstance(screen.window_click_point(100, 50, "кнопка"), Result)

    backend.rects[30] = (100, 200, 500, 400)
    backend.point_window = 999
    assert isinstance(screen.window_click_point(100, 50, "кнопка"), Result)
    backend.point_window = 30

    prepared = screen.window_click_point(100, 50, "кнопка")
    assert isinstance(prepared, Prepared)
    backend.rects[30] = (120, 200, 520, 400)
    assert prepared.commit().ok is False
    assert backend.clicks == []

    backend.rects[30] = (100, 200, 500, 400)
    assert screen.window_look().ok is True
    prepared = screen.window_click_point(100, 50, "кнопка")
    assert isinstance(prepared, Prepared)
    control.name = "Ластик"
    assert prepared.commit().ok is False
    assert backend.clicks == []

    control.name = "Отправить"
    assert screen.window_look().ok is True
    prepared = screen.window_click_point(100, 50, "кнопка")
    assert isinstance(prepared, Prepared)
    assert screen.window_look().ok is True  # новый снимок делает старый устаревшим
    assert prepared.commit().ok is False
    assert backend.clicks == []


def test_click_point_scaled_image_mapping(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    _setup_look(backend, image_size=(2000, 1000))  # сжато до 1280×640
    assert screen.window_look().ok is True
    controller = backend.point_control
    assert controller is not None
    controller.name = "Отправить"
    prepared = screen.window_click_point(640, 320, "центр")
    assert isinstance(prepared, Prepared)
    assert prepared.commit().ok is True
    assert backend.clicks == [(300, 300)]


# ---------------------------------------------------------------------------
# Журнал
# ---------------------------------------------------------------------------


def test_logs_do_not_contain_titles_texts_or_names(
    env: tuple[FakeBackend, screen.Session], caplog: pytest.LogCaptureFixture
) -> None:
    backend, _ = env
    caplog.set_level(logging.DEBUG)
    secret_text = "Очень личный текст 123"
    secret_title = "Секретный заголовок окна"
    secret_name = "Секретная кнопка"
    edit = FakeControl("Поле", "EditControl", value_text=secret_text)
    button = FakeControl(secret_name, "ButtonControl")
    button.invoke_result = True
    make_window(
        hwnd=40,
        program="Блокнот",
        title=secret_title,
        exe=r"C:\Windows\notepad.exe",
        backend=backend,
        children=[edit, button],
    )
    assert screen.window_read().ok is True
    assert screen.window_press(2).ok is True  # безопасная кнопка
    assert screen.window_read().ok is True
    assert screen.window_type(1, "другой текст").ok is True
    assert screen.window_read().ok is True
    assert screen.window_keys("ctrl+f").ok is True
    backend.image = Image.new("RGB", (100, 100), (255, 255, 255))
    assert screen.window_look().ok is True
    for sensitive in (secret_text, secret_title, secret_name, "другой текст", "notepad.exe"):
        assert sensitive not in caplog.text


def test_typing_goes_to_cursor_but_not_into_password(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    field = FakeControl("Число", "EditControl")
    secret = FakeControl("Пароль", "EditControl", password=True)
    make_window(backend=backend, children=[field, secret])
    assert screen.window_read().ok
    backend.focused = field
    assert screen.window_keys(text="125*48").ok
    backend.focused = secret
    assert not screen.window_keys(text="qwerty").ok
    assert not screen.window_keys(keys="a", text="b").ok


def test_real_calls_exist_in_the_library() -> None:
    """Подделки не заметили обращения к несуществующим частям uiautomation."""
    import uiautomation as auto

    for name in ("ControlTypeNames", "GetFocusedControl", "ControlFromPoint", "ControlFromHandle"):
        assert hasattr(auto, name)
    assert hasattr(auto.Control, "GetChildren") and hasattr(auto.Control, "GetParentControl")


def test_click_on_harmless_named_point_does_not_ask(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    _setup_look(backend)  # под точкой элемент «Кисть»
    assert screen.window_click_point(100, 50, "что угодно").ok is True
    assert len(backend.clicks) == 1


def test_model_cannot_rename_the_point(env: tuple[FakeBackend, screen.Session]) -> None:
    """Имя берётся с экрана: слова модели «просто меню» не снимают вопрос с «Купить»."""
    backend, _ = env
    control = _setup_look(backend)
    control.name = "Купить"
    prepared = screen.window_click_point(100, 50, "просто меню")
    assert isinstance(prepared, Prepared) and "Купить" in prepared.question and prepared.trust == ""


def test_trust_key_only_for_mild_actions(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    mild, hard = FakeControl("Войти", "ButtonControl"), FakeControl("Удалить", "ButtonControl")
    make_window(backend=backend, children=[mild, hard])
    assert screen.window_read().ok
    first, second = screen.window_press(1), screen.window_press(2)
    assert isinstance(first, Prepared) and first.trust.startswith("программа:")
    assert isinstance(second, Prepared) and second.trust == ""


def test_read_finds_one_button_among_many(env: tuple[FakeBackend, screen.Session]) -> None:
    backend, _ = env
    many = [FakeControl(f"Игра {n}", "ButtonControl") for n in range(300)]
    make_window(backend=backend, children=[*many, FakeControl("LIBRARY", "ButtonControl")])
    assert "LIBRARY" not in screen.window_read().speech  # обычный список обрезан
    found = screen.window_read(find="library").speech
    assert "1 кнопка «LIBRARY»" in found and "Игра" not in found
    assert "LIBRARY" in screen.window_read(find="либрари").speech
    assert "Ничего с" in screen.window_read(find="корзина").speech
