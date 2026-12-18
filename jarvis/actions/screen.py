"""Любые окна Windows через UI Automation: чтение, нажатия, ввод, прокрутка и снимки.

Безопасность решает код: опасные нажатия и клавиши спрашивают подтверждение,
секретные поля не читаются и не заполняются, а номера элементов живут только
до первого изменяющего действия.
"""

from __future__ import annotations

import ctypes
import io
import logging
import os
import time
from difflib import SequenceMatcher
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from PIL import Image, ImageDraw, ImageGrab

from jarvis import policy, safety, trust
from jarvis.actions import ocr
from jarvis.actions._com import ensure_com
from jarvis.core import CONFIRM, SAFE, Prepared, Result, Tool

log = logging.getLogger(__name__)

MAX_READ_SECONDS = 4.0
MAX_READ_NODES = 1500
MAX_ELEMENTS = 150
MAX_TEXT_TOTAL = 4000
MAX_TEXT_LINE = 200
MAX_LINE = 200
MAX_TYPE = 5000
FEW_ELEMENTS = 8
SETTLE_SECONDS = 0.8
MAX_JPEG_SIDE = 1280
JPEG_QUALITY = 80

STALE = "Список устарел, прочитай заново."
SECRET_FIELD = "Это поле для пароля или платёжных данных, заполните его сами."
BLOCKED = "С этой программой я не работаю."
ADMIN = "Это окно запущено от имени администратора, поэтому я с ним не работаю."

_KIND = {
    "ButtonControl": "кнопка",
    "SplitButtonControl": "кнопка",
    "HyperlinkControl": "ссылка",
    "EditControl": "поле",
    "CheckBoxControl": "флажок",
    "RadioButtonControl": "переключатель",
    "TabItemControl": "вкладка",
    "ListItemControl": "пункт списка",
    "MenuItemControl": "пункт меню",
    "TreeItemControl": "пункт дерева",
    "ComboBoxControl": "комбобокс",
    "SliderControl": "ползунок",
    "TextControl": "текст",
}

_MODIFIERS = {"ctrl", "alt", "shift", "win"}
_MODIFIER_VK = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}
_EXTENDED = {"insert", "delete", "home", "end", "pageup", "pagedown", "left", "up", "right", "down"}
_KEY_VK: dict[str, int] = {
    "enter": 0x0D,
    "esc": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
}
for _i in range(1, 25):
    _KEY_VK[f"f{_i}"] = 0x70 + _i - 1
for _ch in "abcdefghijklmnopqrstuvwxyz0123456789":
    _KEY_VK[_ch] = ord(_ch.upper())


def _auto() -> Any:
    """uiautomation импортируется лениво, чтобы тесты не трогали COM."""
    import uiautomation

    return uiautomation


def _clean(text: Any) -> str:
    if text is None:
        return ""
    return " ".join(str(text).split())


def _clip(text: str, limit: int = MAX_LINE) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return "…"
    return text[: limit - 1] + "…"


def _display_name(name: str) -> str:
    return name or "без названия"


# ---------------------------------------------------------------------------
# Абстракция над UIA и WinAPI: тесты подменяют её полностью
# ---------------------------------------------------------------------------


class Control(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def control_type(self) -> str: ...

    @property
    def is_offscreen(self) -> bool: ...

    @property
    def is_enabled(self) -> bool: ...

    @property
    def is_password(self) -> bool: ...

    @property
    def is_focused(self) -> bool: ...

    @property
    def rect(self) -> tuple[int, int, int, int]: ...

    def runtime_id(self) -> tuple[int, ...] | None: ...

    def children(self) -> list[Control]: ...

    def parent(self) -> Control | None: ...

    def is_alive(self) -> bool: ...

    def value(self) -> str | None: ...

    def set_value(self, text: str) -> bool: ...

    def toggle_state(self) -> str | None: ...

    def is_selected(self) -> bool | None: ...

    def toggle(self) -> bool: ...

    def select(self) -> bool: ...

    def expand_collapse(self) -> bool: ...

    def legacy_default(self) -> bool: ...

    def invoke(self) -> bool: ...

    def set_focus(self) -> bool: ...

    def scroll(self, direction: str) -> bool: ...


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    exe: str
    program: str
    title: str


class Backend(Protocol):
    def list_windows(self) -> list[Window]: ...

    def foreground_hwnd(self) -> int: ...

    def window_info(self, hwnd: int) -> Window | None: ...

    def window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None: ...

    def is_elevated(self, pid: int) -> bool: ...

    def activate(self, hwnd: int) -> bool: ...

    def window_control(self, hwnd: int) -> Control: ...

    def focused_control(self) -> Control | None: ...

    def control_from_point(self, x: int, y: int) -> Control | None: ...

    def window_at_point(self, x: int, y: int) -> int | None: ...

    def click(self, x: int, y: int) -> bool: ...

    def press_keys(self, modifiers: list[str], keys: list[str]) -> bool: ...

    def send_text(self, text: str) -> bool: ...

    def wheel(self, x: int, y: int, direction: str) -> bool: ...

    def capture_window(self, hwnd: int, rect: tuple[int, int, int, int]) -> Any | None: ...


# ---------------------------------------------------------------------------
# Настоящая обёртка над uiautomation
# ---------------------------------------------------------------------------


class RealControl:
    """Контрол UIA с безопасными вызовами: ошибки COM не роняют инструмент."""

    def __init__(self, control: Any) -> None:
        self._c = control

    @property
    def name(self) -> str:
        try:
            return str(self._c.Name or "")
        except Exception:
            return ""

    @property
    def control_type(self) -> str:
        try:
            auto = _auto()
            return str(auto.ControlTypeNames.get(int(self._c.ControlType), ""))
        except Exception:
            return ""

    @property
    def is_offscreen(self) -> bool:
        try:
            return bool(self._c.IsOffscreen)
        except Exception:
            return True

    @property
    def is_enabled(self) -> bool:
        try:
            return bool(self._c.IsEnabled)
        except Exception:
            return False

    @property
    def is_password(self) -> bool:
        try:
            return bool(self._c.IsPassword)
        except Exception:
            return False

    @property
    def is_focused(self) -> bool:
        try:
            return bool(self._c.HasKeyboardFocus)
        except Exception:
            return False

    @property
    def rect(self) -> tuple[int, int, int, int]:
        try:
            r = self._c.BoundingRectangle
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
        except Exception:
            return (0, 0, 0, 0)

    def runtime_id(self) -> tuple[int, ...] | None:
        try:
            return tuple(int(x) for x in self._c.GetRuntimeId())
        except Exception:
            return None

    def children(self) -> list[Control]:
        try:
            return [RealControl(child) for child in self._c.GetChildren()]
        except Exception:
            log.debug("не удалось прочитать элементы окна", exc_info=True)
            return []

    def parent(self) -> Control | None:
        try:
            parent = self._c.GetParentControl()
            return RealControl(parent) if parent is not None else None
        except Exception:
            return None

    def is_alive(self) -> bool:
        try:
            _ = self._c.ControlType
            return True
        except Exception:
            return False

    def _pattern(self, name: str) -> Any:
        try:
            auto = _auto()
            return self._c.GetPattern(getattr(auto.PatternId, name))
        except Exception:
            return None

    def value(self) -> str | None:
        try:
            pattern = self._pattern("ValuePattern")
            if pattern is None:
                return None
            value = pattern.Value
            return None if value is None else str(value)
        except Exception:
            return None

    def set_value(self, text: str) -> bool:
        try:
            pattern = self._pattern("ValuePattern")
            if pattern is None or pattern.IsReadOnly:
                return False
            return bool(pattern.SetValue(text, waitTime=0))
        except Exception:
            return False

    def toggle_state(self) -> str | None:
        try:
            pattern = self._pattern("TogglePattern")
            if pattern is None:
                return None
            state = int(pattern.ToggleState)
            return {0: "off", 1: "on", 2: "indeterminate"}.get(state)
        except Exception:
            return None

    def is_selected(self) -> bool | None:
        try:
            pattern = self._pattern("SelectionItemPattern")
            if pattern is None:
                return None
            return bool(pattern.IsSelected)
        except Exception:
            return None

    def toggle(self) -> bool:
        try:
            pattern = self._pattern("TogglePattern")
            if pattern is None:
                return False
            return bool(pattern.Toggle(waitTime=0))
        except Exception:
            return False

    def select(self) -> bool:
        try:
            pattern = self._pattern("SelectionItemPattern")
            if pattern is None:
                return False
            return bool(pattern.Select(waitTime=0))
        except Exception:
            return False

    def expand_collapse(self) -> bool:
        try:
            pattern = self._pattern("ExpandCollapsePattern")
            if pattern is None:
                return False
            state = int(pattern.ExpandCollapseState)
            if state == 1:
                return bool(pattern.Collapse(waitTime=0))
            if state in (0, 2):
                return bool(pattern.Expand(waitTime=0))
            return False
        except Exception:
            return False

    def legacy_default(self) -> bool:
        try:
            pattern = self._pattern("LegacyIAccessiblePattern")
            if pattern is None:
                return False
            return bool(pattern.DoDefaultAction(waitTime=0))
        except Exception:
            return False

    def invoke(self) -> bool:
        try:
            pattern = self._pattern("InvokePattern")
            if pattern is None:
                return False
            return bool(pattern.Invoke(waitTime=0))
        except Exception:
            return False

    def set_focus(self) -> bool:
        try:
            return bool(self._c.SetFocus())
        except Exception:
            return False

    def scroll(self, direction: str) -> bool:
        try:
            pattern = self._pattern("ScrollPattern")
            if pattern is None or not pattern.VerticallyScrollable:
                return False
            auto = _auto()
            horizontal = auto.ScrollAmount.NoAmount
            vertical = auto.ScrollAmount.LargeDecrement if direction == "up" else auto.ScrollAmount.LargeIncrement
            return bool(pattern.Scroll(horizontal, vertical, waitTime=0))
        except Exception:
            return False


_POINT = wintypes.POINT


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wintypes.DWORD)]


class LabelControl:
    """Надпись, прочитанная с экрана: для программ, которые не показывают Windows свои кнопки."""

    control_type = "OcrLabel"
    is_offscreen = False
    is_enabled = True
    is_password = False
    is_focused = False

    def __init__(self, backend: "RealBackend", hwnd: int, line: ocr.Line, rect: tuple[int, int, int, int]) -> None:
        self._backend, self._hwnd = backend, hwnd
        self.name, self.other, self.rect = _clean(line.text), _clean(line.other), rect

    def is_alive(self) -> bool:
        """Перед нажатием перечитывает это место экрана: надпись должна быть та же."""
        if self._backend.foreground_hwnd() != self._hwnd:
            return False
        left, top, right, bottom = self.rect
        near = self._backend.labels_near((left + right) // 2, (top + bottom) // 2, (right - left) // 2 + 60)
        wanted = {t.casefold() for t in (self.name, self.other) if t}
        return any(
            SequenceMatcher(None, w, t.casefold()).ratio() >= 0.7
            for line in near for t in (line.text, line.other) if t for w in wanted
        )

    def runtime_id(self) -> None:
        return None

    def children(self) -> list[Control]:
        return []

    def parent(self) -> None:
        return None

    def value(self) -> None:
        return None

    def toggle_state(self) -> None:
        return None

    def is_selected(self) -> None:
        return None

    # Остальные способы недоступны, поэтому сработает щелчок по центру надписи.
    def _no(self, *_: Any) -> bool:
        return False

    set_value = toggle = select = expand_collapse = legacy_default = invoke = set_focus = scroll = _no


class RealBackend:
    """WinAPI и UI Automation. Ничего не логирует и не печатает."""

    def __init__(self) -> None:
        ensure_com()
        self._auto = _auto()
        self._auto.SetGlobalSearchTimeout(2)
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        self._gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._setup_signatures()

    def _setup_signatures(self) -> None:
        u = self._user32
        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = wintypes.HWND
        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsWindow.restype = wintypes.BOOL
        u.IsIconic.argtypes = [wintypes.HWND]
        u.IsIconic.restype = wintypes.BOOL
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.BringWindowToTop.argtypes = [wintypes.HWND]
        u.BringWindowToTop.restype = wintypes.BOOL
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetWindowRect.restype = wintypes.BOOL
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u.AttachThreadInput.restype = wintypes.BOOL
        u.WindowFromPoint.argtypes = [_POINT]
        u.WindowFromPoint.restype = wintypes.HWND
        u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u.GetAncestor.restype = wintypes.HWND
        u.GetWindowDC.argtypes = [wintypes.HWND]
        u.GetWindowDC.restype = wintypes.HDC
        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.ReleaseDC.restype = ctypes.c_int
        u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        u.PrintWindow.restype = wintypes.BOOL
        k = self._kernel32
        k.GetCurrentThreadId.argtypes = []
        k.GetCurrentThreadId.restype = wintypes.DWORD
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        a = self._advapi32
        a.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        a.OpenProcessToken.restype = wintypes.BOOL
        a.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        a.GetTokenInformation.restype = wintypes.BOOL
        g = self._gdi32
        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateCompatibleDC.restype = wintypes.HDC
        g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.DeleteObject.restype = wintypes.BOOL
        g.DeleteDC.argtypes = [wintypes.HDC]
        g.DeleteDC.restype = wintypes.BOOL
        g.GetDIBits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.UINT,
        ]
        g.GetDIBits.restype = ctypes.c_int

    def list_windows(self) -> list[Window]:
        from jarvis.actions import windows as winmod

        result: list[Window] = []
        for hwnd in winmod._enum_windows():
            try:
                if not winmod._is_visible(hwnd) or winmod._is_cloaked(hwnd):
                    continue
                title = _clean(winmod._window_title(hwnd))
                if not title:
                    continue
                if winmod._window_class(hwnd) in winmod._SKIP_CLASSES:
                    continue
                pid = int(winmod._window_pid(hwnd))
                exe = winmod._process_exe_path(pid)
                if not exe:
                    continue
                program = winmod._app_display_name(exe)
                if not program:
                    continue
                result.append(Window(int(hwnd), pid, exe, program, title))
            except Exception:
                continue
        return result

    def foreground_hwnd(self) -> int:
        try:
            return int(self._user32.GetForegroundWindow() or 0)
        except Exception:
            return 0

    def labels(self, hwnd: int) -> list[LabelControl]:
        """Надписи окна с координатами на экране."""
        rect = self.window_rect(hwnd)
        if rect is None or self.foreground_hwnd() != hwnd:
            return []
        image = ImageGrab.grab(bbox=rect, all_screens=True)
        out = []
        for line in ocr.read(image):
            l, t, r, b = line.box
            if len(line.text.strip()) > 1:
                out.append(LabelControl(self, hwnd, line, (rect[0] + l, rect[1] + t, rect[0] + r, rect[1] + b)))
        return out

    def labels_near(self, x: int, y: int, reach: int = 160) -> list[ocr.Line]:
        """Надписи, накрывающие точку. Кусок берём с запасом: совсем мелкие OCR не читает."""
        reach = max(160, reach)
        box = (x - reach, y - 50, x + reach, y + 50)
        lines = ocr.read(ImageGrab.grab(bbox=box, all_screens=True))
        px, py = reach, 50
        return [n for n in lines if n.box[0] - 14 <= px <= n.box[2] + 14 and n.box[1] - 12 <= py <= n.box[3] + 12]

    def find_by_name(self, query: str) -> int | None:
        """Верхнее окно программы по имени, в том числе русскому («хром», «стим»)."""
        from jarvis.actions import windows as winmod

        try:
            found = winmod.find_windows(query)[1]
        except Exception:
            return None
        return found[0] if found else None

    def window_info(self, hwnd: int) -> Window | None:
        from jarvis.actions import windows as winmod

        try:
            if not self._user32.IsWindow(wintypes.HWND(hwnd)):
                return None
            if not winmod._is_visible(hwnd) or winmod._is_cloaked(hwnd):
                return None
            pid = int(winmod._window_pid(hwnd))
            exe = winmod._process_exe_path(pid)
            if not exe:
                return None
            if Path(exe).stem.casefold() == "applicationframehost":
                # Программа из Microsoft Store: имя берём настоящее, защиту Windows закрываем.
                program, app_id = winmod._store_app(hwnd)
                if "sechealthui" in app_id.casefold():
                    exe = "sechealthui.exe"
            else:
                program = winmod._app_display_name(exe)
            if not program:
                return None
            title = _clean(winmod._window_title(hwnd))
            # Окно Steam принадлежит «Steam Client WebHelper»: показываем настоящее имя.
            for app in winmod.apps.get_apps(timeout=3) or []:
                if app.name.casefold() == title.casefold():
                    program = app.name
            return Window(int(hwnd), pid, exe, program, title)
        except Exception:
            return None

    def window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        rect = wintypes.RECT()
        try:
            if not self._user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
                return None
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        except Exception:
            return None

    def is_elevated(self, pid: int) -> bool:
        handle = self._kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            # Не можем открыть процесс — считаем окно недоступным.
            return True
        try:
            token = wintypes.HANDLE()
            if not self._advapi32.OpenProcessToken(handle, 0x0008, ctypes.byref(token)):
                return True
            try:
                elevation = _TOKEN_ELEVATION()
                returned = wintypes.DWORD(0)
                ok = self._advapi32.GetTokenInformation(
                    token,
                    20,
                    ctypes.byref(elevation),
                    ctypes.sizeof(elevation),
                    ctypes.byref(returned),
                )
                if not ok:
                    return True
                return bool(elevation.TokenIsElevated)
            finally:
                self._kernel32.CloseHandle(token)
        except Exception:
            return True
        finally:
            self._kernel32.CloseHandle(handle)

    def activate(self, hwnd: int) -> bool:
        u = self._user32
        try:
            h = wintypes.HWND(hwnd)
            if not u.IsWindow(h):
                return False
            if u.IsIconic(h):
                u.ShowWindow(h, 9)  # SW_RESTORE
            fg = u.GetForegroundWindow()
            fg_tid = u.GetWindowThreadProcessId(fg, None) if fg else 0
            cur_tid = self._kernel32.GetCurrentThreadId()
            attached = False
            if fg_tid and fg_tid != cur_tid:
                attached = bool(u.AttachThreadInput(cur_tid, fg_tid, True))
            try:
                u.BringWindowToTop(h)
                u.SetForegroundWindow(h)
            finally:
                if attached:
                    u.AttachThreadInput(cur_tid, fg_tid, False)
            return bool(u.IsWindow(h))
        except Exception:
            return False

    def window_control(self, hwnd: int) -> Control:
        control = self._auto.ControlFromHandle(int(hwnd))
        if control is None:
            raise RuntimeError("нет доступа к окну")
        return RealControl(control)

    def focused_control(self) -> Control | None:
        try:
            control = self._auto.GetFocusedControl()
            return RealControl(control) if control is not None else None
        except Exception:
            return None

    def control_from_point(self, x: int, y: int) -> Control | None:
        try:
            control = self._auto.ControlFromPoint(int(x), int(y))
            return RealControl(control) if control is not None else None
        except Exception:
            return None

    def window_at_point(self, x: int, y: int) -> int | None:
        try:
            hwnd = self._user32.WindowFromPoint(_POINT(int(x), int(y)))
            if not hwnd:
                return None
            root = self._user32.GetAncestor(hwnd, 2)  # GA_ROOT
            return int(root or hwnd)
        except Exception:
            return None

    def click(self, x: int, y: int) -> bool:
        try:
            self._auto.Click(int(x), int(y), waitTime=0)
            return True
        except Exception:
            return False

    def _key_event(self, vk: int, up: bool, extended: bool) -> Any:
        auto = self._auto
        flags = auto.KeyboardEventFlag.KeyUp if up else auto.KeyboardEventFlag.KeyDown
        if extended:
            flags |= auto.KeyboardEventFlag.ExtendedKey
        return auto.KeyboardInput(vk, 0, flags)

    def press_keys(self, modifiers: list[str], keys: list[str]) -> bool:
        auto = self._auto
        held: list[tuple[int, bool]] = []
        ok = True

        def down(name: str, vk: int, extended: bool) -> bool:
            if auto.SendInput(self._key_event(vk, False, extended)) == 0:
                return False
            held.append((vk, extended))
            return True

        def up(vk: int, extended: bool) -> None:
            try:
                auto.SendInput(self._key_event(vk, True, extended))
            except Exception:
                pass
            try:
                held.remove((vk, extended))
            except ValueError:
                pass

        try:
            for name in modifiers:
                if not down(name, _MODIFIER_VK[name], False):
                    ok = False
                    break
            if ok:
                time.sleep(0.01)
            if ok:
                for name in keys:
                    vk = _KEY_VK[name]
                    extended = name in _EXTENDED
                    if not down(name, vk, extended):
                        ok = False
                        break
                    time.sleep(0.01)
                    up(vk, extended)
                time.sleep(0.01)
        except Exception:
            ok = False
        finally:
            # Отпускаем всё, что осталось зажатым.
            for vk, extended in reversed(held):
                try:
                    auto.SendInput(self._key_event(vk, True, extended))
                except Exception:
                    pass
        return ok

    def send_text(self, text: str) -> bool:
        auto = self._auto
        try:
            for ch in text:
                if ch in "\r\n":
                    return False
                raw = ch.encode("utf-16-le")
                for i in range(0, len(raw), 2):
                    code = raw[i] | (raw[i + 1] << 8)
                    down = auto.KeyboardInput(
                        0,
                        code,
                        auto.KeyboardEventFlag.KeyUnicode | auto.KeyboardEventFlag.KeyDown,
                    )
                    up = auto.KeyboardInput(
                        0,
                        code,
                        auto.KeyboardEventFlag.KeyUnicode | auto.KeyboardEventFlag.KeyUp,
                    )
                    if auto.SendInput(down, up) == 0:
                        return False
            return True
        except Exception:
            return False

    def wheel(self, x: int, y: int, direction: str) -> bool:
        try:
            auto = self._auto
            if not auto.SetCursorPos(int(x), int(y)):
                return False
            if direction == "up":
                auto.WheelUp(3, waitTime=0)
            else:
                auto.WheelDown(3, waitTime=0)
            return True
        except Exception:
            return False

    def _print_window(self, hwnd: int, rect: tuple[int, int, int, int]) -> Image.Image | None:
        left, top, right, bottom = rect
        width, height = right - left, bottom - top
        if width <= 0 or height <= 0:
            return None
        u, g = self._user32, self._gdi32
        hwnd_dc = None
        mem_dc = None
        bitmap = None
        old = None
        try:
            hwnd_dc = u.GetWindowDC(wintypes.HWND(hwnd))
            if not hwnd_dc:
                return None
            mem_dc = g.CreateCompatibleDC(hwnd_dc)
            if not mem_dc:
                return None
            bitmap = g.CreateCompatibleBitmap(hwnd_dc, width, height)
            if not bitmap:
                return None
            old = g.SelectObject(mem_dc, bitmap)
            if not u.PrintWindow(wintypes.HWND(hwnd), mem_dc, 2):  # PW_RENDERFULLCONTENT
                return None
            header = _BITMAPINFOHEADER()
            header.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            header.biWidth = width
            header.biHeight = -height  # сверху вниз
            header.biPlanes = 1
            header.biBitCount = 32
            header.biCompression = 0
            buffer = ctypes.create_string_buffer(width * height * 4)
            lines = g.GetDIBits(mem_dc, bitmap, 0, height, buffer, ctypes.byref(header), 0)
            if lines == 0:
                return None
            image = Image.frombuffer("RGB", (width, height), buffer, "raw", "BGRX", 0, 1).copy()
            return image
        except Exception:
            return None
        finally:
            try:
                if old and mem_dc:
                    g.SelectObject(mem_dc, old)
                if bitmap:
                    g.DeleteObject(bitmap)
                if mem_dc:
                    g.DeleteDC(mem_dc)
                if hwnd_dc:
                    u.ReleaseDC(wintypes.HWND(hwnd), hwnd_dc)
            except Exception:
                pass

    def capture_window(self, hwnd: int, rect: tuple[int, int, int, int]) -> Any | None:
        image = self._print_window(hwnd, rect)
        if image is not None and image.getbbox() is not None:
            return image
        try:
            from PIL import ImageGrab

            left, top, right, bottom = rect
            if right <= left or bottom <= top:
                return None
            return ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
        except Exception:
            return None


# ---------------------------------------------------------------------------
# Сессия со снимком элементов и последним снимком экрана
# ---------------------------------------------------------------------------


@dataclass
class Element:
    num: int
    control: Control
    name: str
    kind: str
    control_type: str
    secret: bool
    enabled: bool


@dataclass
class LookState:
    hwnd: int
    pid: int
    program: str
    rect: tuple[int, int, int, int]
    width: int
    height: int
    look_no: int


@dataclass
class Session:
    read_no: int = 0
    hwnd: int = 0
    pid: int = 0
    program: str = ""
    title: str = ""
    elements: dict[int, Element] = field(default_factory=dict)
    window_control: Control | None = None
    labels_secret: bool = False
    acted_at: float = -1000.0
    look_no: int = 0
    look: LookState | None = None


_session = Session()
_backend: Backend | None = None


def _get_backend() -> Backend:
    global _backend
    if _backend is None:
        _backend = RealBackend()
    return _backend


def reset_state() -> None:
    """Сбросить сессию (удобно для тестов)."""
    global _session, _backend
    _session = Session()
    _backend = None


def _clear_snapshot(session: Session) -> None:
    session.read_no += 1
    session.hwnd = 0
    session.pid = 0
    session.program = ""
    session.title = ""
    session.elements = {}
    session.window_control = None


def _invalidate(session: Session) -> None:
    """После действия устарел только снимок. Номера ведут к самим элементам, и перед
    каждым действием проверяется, что элемент жив и называется так же."""
    session.look = None
    session.acted_at = time.monotonic()


# ---------------------------------------------------------------------------
# Безопасные помощники
# ---------------------------------------------------------------------------


def _safe_bool(obj: Any, attr: str, default: bool) -> bool:
    try:
        return bool(getattr(obj, attr))
    except Exception:
        return default


def _safe_str(obj: Any, attr: str, default: str = "") -> str:
    try:
        value = getattr(obj, attr)
        return default if value is None else str(value)
    except Exception:
        return default


def _safe_call(func: Callable[..., Any], *args: Any) -> bool:
    try:
        return bool(func(*args))
    except Exception:
        return False


def _same_control(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return False
    if a is b:
        return True
    try:
        ra = a.runtime_id()
        rb = b.runtime_id()
    except Exception:
        return False
    return bool(ra) and ra == rb


def _focus_on(backend: Backend, control: Control) -> bool:
    if _safe_bool(control, "is_focused", False):
        return True
    try:
        focused = backend.focused_control()
    except Exception:
        focused = None
    return _same_control(focused, control)


def _is_own(win: Window) -> bool:
    if win.pid == os.getpid():
        return True
    stem = Path(win.exe).stem.casefold() if win.exe else ""
    program = win.program.casefold()
    return "jarvis" in stem or "jarvis" in program


def _blocked_or_admin(win: Window, backend: Backend) -> Result | None:
    if safety.is_blocked_program(win.exe) or safety.is_blocked_program(win.program):
        log.info("отказ: заблокированная программа")
        return Result(False, BLOCKED)
    try:
        elevated = backend.is_elevated(win.pid)
    except Exception:
        elevated = True
    if elevated:
        log.info("отказ: окно с правами администратора")
        return Result(False, ADMIN)
    return None


def _select_window(window: str, backend: Backend) -> Window | Result:
    try:
        all_windows = backend.list_windows()
    except Exception:
        return Result(False, "Не получилось получить список окон.")
    windows = [w for w in all_windows if not _is_own(w)]
    query = _clean(window)
    if not query:
        try:
            fg = backend.foreground_hwnd()
        except Exception:
            fg = 0
        for w in windows:
            if w.hwnd == fg:
                return w
        # Активно окно Jarvis или служебное: берём верхнее чужое окно.
        if windows:
            return windows[0]
        return Result(False, "Не вижу подходящего окна.")
    q = query.casefold()
    found: list[Window] = []
    for w in windows:
        stem = Path(w.exe).stem.casefold() if w.exe else ""
        if q in w.program.casefold() or (stem and q in stem) or q in w.title.casefold():
            found.append(w)
    finder = getattr(backend, "find_by_name", None)
    if len(found) != 1 and finder is not None:
        # Программа названа целиком: берём её верхнее окно, а не переспрашиваем.
        top = finder(query)
        for w in windows:
            if w.hwnd == top:
                return w
    if not found:
        return Result(False, "Не нашёл такое окно.")
    if len(found) == 1:
        return found[0]
    shown: list[str] = []
    for w in found[:8]:
        shown.append(_clip(f"{w.program} — {w.title}", 80))
    if len(found) > 8:
        shown.append(f"и ещё {len(found) - 8}")
    return Result(False, "Нашёл несколько окон: " + "; ".join(shown) + ". Уточни, какое нужно.")


def _resolve_element(
    session: Session, num: Any, backend: Backend
) -> tuple[Element, Window] | Result:
    if not isinstance(num, int) or isinstance(num, bool):
        return Result(False, "Не понял номер элемента.")
    if session.read_no == 0 or not session.elements:
        return Result(False, STALE)
    element = session.elements.get(num)
    if element is None:
        return Result(False, STALE)
    try:
        current = backend.window_info(session.hwnd)
    except Exception:
        current = None
    if current is None or current.pid != session.pid:
        return Result(False, STALE)
    denied = _blocked_or_admin(current, backend)
    if denied is not None:
        return denied
    control = element.control
    if not _safe_call(control.is_alive):
        log.info("элемент исчез")
        return Result(False, STALE)
    now_name = _clean(_safe_str(control, "name", ""))
    if now_name != element.name:
        log.info("имя элемента изменилось")
        return Result(False, STALE)
    return element, current


def _controlled_name(control: Control) -> str:
    return _clean(_safe_str(control, "name", ""))


def _is_secret_control(control: Control) -> bool:
    if _safe_bool(control, "is_password", False):
        return True
    ctype = _safe_str(control, "control_type", "")
    name = _controlled_name(control)
    if ctype in ("EditControl", "ComboBoxControl") and safety.is_secret(name):
        return True
    return False


def _walk(
    root: Control,
    deadline: float,
    visitor: Callable[[Control], bool],
    max_nodes: int = MAX_READ_NODES,
) -> bool:
    """Обход дерева control view. False означает, что обход прерван лимитом."""
    try:
        stack: list[Control] = list(reversed(root.children()))
    except Exception:
        return True
    visited = 0
    while stack:
        if time.monotonic() >= deadline or visited >= max_nodes:
            return False
        control = stack.pop()
        visited += 1
        try:
            if not visitor(control):
                return False
        except Exception:
            continue
        try:
            children = control.children()
        except Exception:
            children = []
        if children:
            stack.extend(reversed(children))
    return True


def _fits(name: str, find: str) -> bool:
    """Подходит ли надпись под искомое слово, в том числе на слух: «либрари» → LIBRARY."""
    from jarvis.actions.files import _sound

    low = name.casefold()
    if find.casefold() in low:
        return True
    heard = _sound(find)
    return len(heard) > 3 and heard in _sound(name)


def _collect_elements(root: Control, deadline: float, find: str = "") -> tuple[list[Element], list[str], bool]:
    elements: list[Element] = []
    lines: list[str] = []
    text_total = 0
    truncated = False
    stop = False

    def visit(control: Control) -> bool:
        nonlocal text_total, truncated, stop
        if stop:
            return False
        ctype = _safe_str(control, "control_type", "")
        kind = _KIND.get(ctype)
        if kind is None:
            return True
        if _safe_bool(control, "is_offscreen", True):
            return True
        name = _clean(_safe_str(control, "name", ""))
        if find and not _fits(name, find):
            return True
        enabled = _safe_bool(control, "is_enabled", True)
        secret = ctype in ("EditControl", "ComboBoxControl") and (
            _safe_bool(control, "is_password", False) or safety.is_secret(name)
        )
        if ctype == "TextControl":
            text = name
            if not text:
                return True
            if text_total >= MAX_TEXT_TOTAL:
                truncated = True
                return True
            remaining = MAX_TEXT_TOTAL - text_total
            limit = min(MAX_TEXT_LINE, remaining)
            if limit <= 0:
                truncated = True
                return True
            taken = text[:limit]
            text_total += len(taken)
            if len(text) > limit:
                truncated = True
            shown = taken + ("…" if len(text) > limit else "")
            if len(elements) >= MAX_ELEMENTS:
                truncated = True
                stop = True
                return False
            num = len(elements) + 1
            line = _clip(f"{num} текст «{shown}»", MAX_LINE)
            if line != f"{num} текст «{shown}»":
                truncated = True
            elements.append(Element(num, control, name, kind, ctype, False, enabled))
            lines.append(line)
            return True

        if len(elements) >= MAX_ELEMENTS:
            truncated = True
            stop = True
            return False
        num = len(elements) + 1
        shown_name = _display_name(name)
        line: str
        if secret:
            line = f"{num} поле «{shown_name}» (заполняет пользователь)"
        elif ctype == "EditControl":
            value = None
            try:
                value = control.value()
            except Exception:
                value = None
            if value is not None:
                cleaned = _clean(value)
                clipped = cleaned[:MAX_TEXT_LINE]
                if len(cleaned) > MAX_TEXT_LINE:
                    clipped += "…"
                    truncated = True
                line = f"{num} поле «{shown_name}» = «{clipped}»"
            else:
                line = f"{num} поле «{shown_name}»"
        elif ctype == "CheckBoxControl":
            state = ""
            try:
                state = control.toggle_state() or ""
            except Exception:
                state = ""
            state_ru = {"on": "включён", "off": "выключен", "indeterminate": "частично"}.get(state, "")
            line = f"{num} флажок «{shown_name}»" + (f" {state_ru}" if state_ru else "")
        elif ctype == "RadioButtonControl":
            selected = None
            try:
                selected = control.is_selected()
            except Exception:
                selected = None
            suffix = ""
            if selected is True:
                suffix = " выбран"
            elif selected is False:
                suffix = " не выбран"
            line = f"{num} переключатель «{shown_name}»{suffix}"
        else:
            line = f"{num} {kind} «{shown_name}»"
        if not enabled and ctype != "TextControl":
            line += " (недоступно)"
        clipped_line = _clip(line, MAX_LINE)
        if clipped_line != line:
            truncated = True
        elements.append(Element(num, control, name, kind, ctype, secret, enabled))
        lines.append(clipped_line)
        return True

    completed = _walk(root, deadline, visit)
    if not completed:
        truncated = True
    return elements, lines, truncated


def _scan_secret_rects(
    root: Control, deadline: float, backend: Backend
) -> tuple[list[tuple[int, int, int, int]], bool]:
    rects: list[tuple[int, int, int, int]] = []
    focused_secret = False
    focused = None
    if backend is not None:
        try:
            focused = backend.focused_control()
        except Exception:
            focused = None

    def visit(control: Control) -> bool:
        nonlocal focused_secret
        if _is_secret_control(control):
            rect = control.rect
            if rect and rect[2] > rect[0] and rect[3] > rect[1]:
                rects.append(rect)
            if _safe_bool(control, "is_focused", False):
                focused_secret = True
            if focused is not None and _same_control(focused, control):
                focused_secret = True
        return True

    _walk(root, deadline, visit)
    if focused is not None and _is_secret_control(focused):
        focused_secret = True
    return rects, focused_secret


# ---------------------------------------------------------------------------
# Инструменты
# ---------------------------------------------------------------------------


def window_read(window: str = "", find: str = "") -> Result:
    if not isinstance(window, str) or not isinstance(find, str):
        return Result(False, "Не понял, какое окно открыть.")
    find = find.strip()
    backend = _get_backend()
    session = _session
    _clear_snapshot(session)
    selected = _select_window(window, backend)
    if isinstance(selected, Result):
        return selected
    denied = _blocked_or_admin(selected, backend)
    if denied is not None:
        return denied
    try:
        activated = backend.activate(selected.hwnd)
    except Exception:
        activated = False
    if not activated:
        return Result(False, "Не получилось вывести окно вперёд.")
    try:
        current = backend.window_info(selected.hwnd)
    except Exception:
        current = None
    if current is None or current.pid != selected.pid:
        return Result(False, "Окно закрылось, пока я его открывал.")
    denied = _blocked_or_admin(current, backend)
    if denied is not None:
        return denied
    try:
        root = backend.window_control(current.hwnd)
    except Exception:
        log.info("ошибка доступа к окну при чтении")
        return Result(False, "Не получилось получить доступ к окну. Возможно, оно запущено от имени администратора.")
    # После нажатия окну нужно время перерисоваться, иначе прочитаем старое.
    fresh = time.monotonic() - session.acted_at
    if 0 <= fresh < SETTLE_SECONDS:
        time.sleep(SETTLE_SECONDS - fresh)
    deadline = time.monotonic() + MAX_READ_SECONDS
    elements, lines, truncated = _collect_elements(root, deadline, find)
    labels: list[Any] = []
    if len(elements) < (1 if find else FEW_ELEMENTS) and hasattr(backend, "labels"):
        # Программа не показывает свои кнопки: читаем надписи с экрана, это бесплатно.
        try:
            labels = backend.labels(current.hwnd)
            if find:
                labels = [c for c in labels if _fits(c.name, find) or _fits(c.other, find)]
        except Exception:
            log.warning("не удалось прочитать надписи окна", exc_info=True)
        for control in labels[:MAX_ELEMENTS]:
            num = len(elements) + 1
            elements.append(Element(num, control, control.name, "надпись", control.control_type, False, True))
            lines.append(_clip(f"{num} надпись «{control.name}»", MAX_LINE))
        truncated = truncated or len(labels) > MAX_ELEMENTS
    session.labels_secret = any(safety.is_secret(c.name, c.other) for c in labels)
    program = current.program or selected.program
    title = current.title or selected.title
    speech_lines = [_clip(f"{program} — {title}" if title else program, MAX_LINE)]
    if labels:
        speech_lines.append("Надписи прочитаны с экрана, нажимать их можно по номеру. Печатать: нажми поле, затем window_keys с text.")
    if lines:
        speech_lines.extend(lines)
    else:
        speech_lines.append(f"Ничего с «{find}» не видно." if find else "Полезных элементов не видно.")
    if truncated:
        speech_lines.append("Список обрезан. Нужное можно найти через find.")
    session.hwnd = current.hwnd
    session.pid = current.pid
    session.program = program
    session.title = title
    session.elements = {el.num: el for el in elements}
    session.window_control = root
    if session.look is not None and (session.look.hwnd != current.hwnd or session.look.pid != current.pid):
        session.look = None
    log.info("прочитано элементов окна: %s", len(elements))
    return Result(True, "\n".join(speech_lines))


def _perform_press(backend: Backend, control: Control) -> bool:
    if _safe_call(control.invoke):
        return True
    if _safe_call(control.toggle):
        return True
    if _safe_call(control.select):
        return True
    if _safe_call(control.expand_collapse):
        return True
    if _safe_call(control.legacy_default):
        return True
    rect = control.rect
    if not rect or rect[2] <= rect[0] or rect[3] <= rect[1]:
        return False
    x = (rect[0] + rect[2]) // 2
    y = (rect[1] + rect[3]) // 2
    try:
        return bool(backend.click(x, y))
    except Exception:
        return False


def _finish_press(backend: Backend, session: Session, element: Element) -> Result:
    ok = _perform_press(backend, element.control)
    if ok:
        _invalidate(session)
        log.info("нажатие элемента")
        name = _display_name(element.name)
        return Result(True, f"Нажал «{name}».")
    return Result(False, "Не получилось нажать элемент.")


def window_press(id: int) -> Result | Prepared:
    backend = _get_backend()
    session = _session
    resolved = _resolve_element(session, id, backend)
    if isinstance(resolved, Result):
        return resolved
    element, win = resolved
    if not element.enabled:
        return Result(False, "Элемент недоступен.")
    # Щелчок по файлу в Проводнике открывает его, а это может быть программа.
    opens_file = Path(win.exe).name.lower() == "explorer.exe" and element.control_type in (
        "ListItemControl", "DataItemControl", "TreeItemControl"
    )
    other = str(getattr(element.control, "other", "") or "")
    risky = safety.is_risky(element.name) or (bool(other) and safety.is_risky(other))
    hard = opens_file or safety.is_hard(element.name) or safety.is_hard(other)
    if not opens_file and not risky:
        return _finish_press(backend, session, element)
    read_no = session.read_no
    hwnd = session.hwnd
    pid = session.pid
    program = session.program or win.program

    def commit() -> Result:
        if session.read_no != read_no or session.hwnd != hwnd or session.pid != pid:
            return Result(False, STALE)
        try:
            current = backend.window_info(hwnd)
        except Exception:
            current = None
        if current is None or current.pid != pid:
            return Result(False, "Окно изменилось, поэтому я ничего не нажал.")
        denied = _blocked_or_admin(current, backend)
        if denied is not None:
            return denied
        if not _safe_call(element.control.is_alive):
            return Result(False, STALE)
        if _controlled_name(element.control) != element.name:
            return Result(False, STALE)
        if not _safe_bool(element.control, "is_enabled", True):
            return Result(False, "Элемент стал недоступен, я ничего не нажал.")
        return _finish_press(backend, session, element)

    key = "" if hard else trust.program(program)
    return Prepared(f"Нажать «{_display_name(element.name)}» в {program}?", commit, trust=key,
                    kind=policy.SYSTEM if opens_file else policy.kind_of(element.name, other))


def window_type(id: int, text: str, append: bool = False) -> Result:
    backend = _get_backend()
    session = _session
    if not isinstance(text, str):
        return Result(False, "Не понял текст.")
    if len(text) > MAX_TYPE:
        return Result(False, "Текст слишком длинный.")
    if not isinstance(append, bool):
        append = bool(append)
    resolved = _resolve_element(session, id, backend)
    if isinstance(resolved, Result):
        return resolved
    element, _win = resolved
    if not element.enabled:
        return Result(False, "Элемент недоступен.")
    if (
        element.secret
        or _safe_bool(element.control, "is_password", False)
        or safety.is_secret(element.name)
        or safety.is_secret(_controlled_name(element.control))
    ):
        log.info("ввод в секретное поле отклонён")
        return Result(False, SECRET_FIELD)
    if element.control_type not in ("EditControl", "DocumentControl", "ComboBoxControl"):
        return Result(False, "Это не поле для ввода.")

    desired: str | None
    if append:
        existing = None
        try:
            existing = element.control.value()
        except Exception:
            existing = None
        desired = None if existing is None else existing + text
    else:
        desired = text

    if desired is not None:
        set_ok = _safe_call(element.control.set_value, desired)
        if set_ok:
            try:
                current_value = element.control.value()
            except Exception:
                current_value = None
            if current_value == desired:
                _invalidate(session)
                log.info("текст введён в поле")
                return Result(True, "Ввёл текст.")

    # Запасной путь: фокус и посимвольный ввод SendInput Unicode.
    if "\n" in text or "\r" in text:
        return Result(False, "В это поле не получается ввести текст с переводом строки.")
    if not _safe_call(element.control.set_focus):
        return Result(False, "Не получилось перевести фокус в поле, текст не введён.")
    if not _focus_on(backend, element.control):
        return Result(False, "Не получилось убедиться, что фокус в нужном поле, текст не введён.")
    if append:
        if not _safe_call(backend.press_keys, ["ctrl"], ["end"]):
            return Result(False, "Не получилось перевести курсор в конец поля.")
    else:
        if not _safe_call(backend.press_keys, ["ctrl"], ["a"]):
            return Result(False, "Не получилось выделить текст в поле.")
    if not _focus_on(backend, element.control):
        return Result(False, "Фокус ушёл из поля, текст не введён.")
    if text:
        try:
            sent = bool(backend.send_text(text))
        except Exception:
            sent = False
        if not sent:
            return Result(False, "Не получилось ввести текст.")
    if desired is not None:
        try:
            current_value = element.control.value()
        except Exception:
            current_value = None
        if current_value is not None and current_value != desired:
            return Result(False, "Текст в поле не совпал с ожидаемым, проверь ввод.")
    _invalidate(session)
    log.info("текст введён через SendInput")
    return Result(True, "Ввёл текст.")


def _parse_keys(keys: str) -> tuple[list[str], list[str]] | None:
    if not isinstance(keys, str) or not keys.strip():
        return None
    normalized = safety.normalize_keys(keys)
    if not normalized:
        return None
    parts = normalized.split("+")
    if any(not part for part in parts):
        return None
    modifiers: list[str] = []
    main: list[str] = []
    for part in parts:
        if part in _MODIFIERS:
            if part in modifiers:
                return None
            modifiers.append(part)
        elif part in _KEY_VK:
            main.append(part)
        else:
            return None
    if not main:
        return None
    return modifiers, main


_KEY_DISPLAY = {
    "ctrl": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
    "win": "Win",
    "enter": "Enter",
    "esc": "Esc",
    "tab": "Tab",
    "space": "Space",
    "backspace": "Backspace",
    "delete": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pagedown": "PageDown",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
}


def _friendly_keys(normalized: str) -> str:
    parts = []
    for part in normalized.split("+"):
        if part in _KEY_DISPLAY:
            parts.append(_KEY_DISPLAY[part])
        elif part.startswith("f") and part[1:].isdigit():
            parts.append(part.upper())
        else:
            parts.append(part.upper())
    return "+".join(parts)


def _focused_field_names(backend: Backend) -> tuple[str, ...]:
    try:
        focused = backend.focused_control()
    except Exception:
        focused = None
    if focused is None:
        return ()
    name = _clean(_safe_str(focused, "name", ""))
    return (name,) if name else ()


def _safe_focused(backend: Backend) -> Control | None:
    try:
        return backend.focused_control()
    except Exception:
        return None


def _send_keys_now(backend: Backend, session: Session, modifiers: list[str], main: list[str]) -> bool:
    try:
        ok = bool(backend.press_keys(modifiers, main))
    except Exception:
        ok = False
    return ok


def _type_into_focused(backend: Backend, session: Session, text: str) -> Result:
    """Печатает в то место окна, где сейчас курсор."""
    if len(text) > MAX_TYPE or "\n" in text or "\r" in text:
        return Result(False, "Слишком длинный текст или перевод строки: используй window_type.")
    denied = _keys_target_problem(backend, session)
    if denied is not None:
        return denied
    focused = _safe_focused(backend)
    if focused is None:
        return Result(False, "Не понимаю, где сейчас курсор.")
    if _is_secret_control(focused) or session.labels_secret:
        # В программах без доступных полей пароль от обычного поля не отличить,
        # поэтому рядом со словом «пароль» не печатаем вообще.
        return Result(False, SECRET_FIELD)
    try:
        ok = bool(backend.send_text(text))
    except Exception:
        ok = False
    _invalidate(session)
    return Result(True, "Напечатал.") if ok else Result(False, "Не получилось напечатать.")


def _keys_target_problem(backend: Backend, session: Session) -> Result | None:
    if session.hwnd == 0:
        return Result(False, "Сначала прочитай окно.")
    try:
        current = backend.window_info(session.hwnd)
        front = backend.foreground_hwnd()
    except Exception:
        current, front = None, 0
    if current is None or current.pid != session.pid:
        return Result(False, STALE)
    denied = _blocked_or_admin(current, backend)
    if denied is not None:
        return denied
    if front != session.hwnd:
        return Result(False, "Активное окно другое, прочитай нужное окно заново.")
    return None


# Здесь Enter это «равно» и ничего не отправляет.
_ENTER_IS_SAFE = {"calculator", "калькулятор", "rechner"}


def window_keys(keys: str = "", text: str = "") -> Result | Prepared:
    backend = _get_backend()
    session = _session
    if isinstance(text, str) and text:
        if keys:
            return Result(False, "Передай что-то одно: keys или text.")
        return _type_into_focused(backend, session, text)
    parsed = _parse_keys(keys)
    if parsed is None:
        return Result(False, "Неизвестная клавиша.")
    modifiers, main = parsed
    normalized = safety.normalize_keys(keys)
    if session.hwnd == 0:
        return Result(False, "Сначала прочитай окно.")
    try:
        current = backend.window_info(session.hwnd)
    except Exception:
        current = None
    if current is None or current.pid != session.pid:
        return Result(False, STALE)
    denied = _blocked_or_admin(current, backend)
    if denied is not None:
        return denied
    try:
        foreground = backend.foreground_hwnd()
    except Exception:
        foreground = 0
    if foreground != session.hwnd:
        return Result(False, "Активное окно другое, клавиши не отправлены.")
    field_names = _focused_field_names(backend)
    friendly = _friendly_keys(normalized)
    calm_enter = normalized == "enter" and (session.program or "").casefold() in _ENTER_IS_SAFE
    if calm_enter or not safety.keys_need_confirm(normalized, field_names):
        ok = _send_keys_now(backend, session, modifiers, main)
        if not ok:
            return Result(False, "Не получилось отправить сочетание клавиш.")
        log.info("отправлены клавиши")
        return Result(True, f"Нажал {friendly}.")

    read_no = session.read_no
    hwnd = session.hwnd
    pid = session.pid
    program = session.program or current.program

    def commit() -> Result:
        if session.read_no != read_no or session.hwnd != hwnd or session.pid != pid:
            return Result(False, STALE)
        try:
            win_now = backend.window_info(hwnd)
        except Exception:
            win_now = None
        if win_now is None or win_now.pid != pid:
            return Result(False, "Окно изменилось, поэтому клавиши не отправлены.")
        denied_now = _blocked_or_admin(win_now, backend)
        if denied_now is not None:
            return denied_now
        try:
            fg_now = backend.foreground_hwnd()
        except Exception:
            fg_now = 0
        if fg_now != hwnd:
            return Result(False, "Активное окно изменилось, поэтому клавиши не отправлены.")
        ok = _send_keys_now(backend, session, modifiers, main)
        if not ok:
            return Result(False, "Не получилось отправить сочетание клавиш.")
        log.info("отправлены клавиши после подтверждения")
        return Result(True, f"Нажал {friendly}.")

    # Показываем, что именно сейчас отправится.
    details = ""
    if main == ["enter"]:
        focused = _safe_focused(backend)
        if focused is not None and not _is_secret_control(focused):
            details = _clip(_clean(focused.value() or ""), 600)
    return Prepared(f"Нажать {friendly} в {program}?", commit, details=details,
                    kind=policy.kind_of_keys(normalized, *field_names))


def _try_scroll_ancestors(target: Control, root: Control | None, direction: str) -> bool:
    node: Control | None = target
    seen: set[Any] = set()
    for _ in range(60):
        if node is None:
            break
        rid = None
        try:
            rid = node.runtime_id()
        except Exception:
            rid = None
        if rid is not None:
            if rid in seen:
                break
            seen.add(rid)
        if _safe_call(node.scroll, direction):
            return True
        if root is not None and _same_control(node, root):
            break
        try:
            node = node.parent()
        except Exception:
            node = None
    return False


def _center_of(rect: tuple[int, int, int, int] | None) -> tuple[int, int] | None:
    if not rect:
        return None
    left, top, right, bottom = rect
    if right <= left or bottom <= top:
        return None
    return (left + right) // 2, (top + bottom) // 2


def window_scroll(direction: str, id: int = 0) -> Result:
    if direction not in ("up", "down"):
        return Result(False, "Не понял направление прокрутки.")
    if not isinstance(id, int) or isinstance(id, bool) or id < 0:
        return Result(False, "Не понял номер элемента.")
    backend = _get_backend()
    session = _session
    if id == 0:
        if session.hwnd != 0 and session.window_control is not None and session.elements:
            try:
                current = backend.window_info(session.hwnd)
            except Exception:
                current = None
            if current is None or current.pid != session.pid:
                return Result(False, STALE)
            denied = _blocked_or_admin(current, backend)
            if denied is not None:
                return denied
            target = session.window_control
            root: Control | None = session.window_control
            win_rect = backend.window_rect(current.hwnd)
        else:
            selected = _select_window("", backend)
            if isinstance(selected, Result):
                return selected
            denied = _blocked_or_admin(selected, backend)
            if denied is not None:
                return denied
            try:
                current = backend.window_info(selected.hwnd)
                root = backend.window_control(selected.hwnd)
            except Exception:
                current = None
                root = None
            if current is None:
                return Result(False, "Не получилось получить доступ к окну.")
            target = root
            win_rect = backend.window_rect(current.hwnd)
        if target is None:
            return Result(False, "Не получилось прокрутить окно.")
        if _try_scroll_ancestors(target, root, direction):
            _invalidate(session)
            log.info("прокрутка окна через ScrollPattern")
            return Result(True, "Прокрутил вверх." if direction == "up" else "Прокрутил вниз.")
        point = _center_of(win_rect)
        if point is None or not backend.wheel(point[0], point[1], direction):
            return Result(False, "Не получилось прокрутить окно.")
        _invalidate(session)
        log.info("прокрутка окна колесом")
        return Result(True, "Прокрутил вверх." if direction == "up" else "Прокрутил вниз.")

    resolved = _resolve_element(session, id, backend)
    if isinstance(resolved, Result):
        return resolved
    element, current = resolved
    root = session.window_control
    if _try_scroll_ancestors(element.control, root, direction):
        _invalidate(session)
        log.info("прокрутка элемента через ScrollPattern")
        return Result(True, "Прокрутил вверх." if direction == "up" else "Прокрутил вниз.")
    point = _center_of(element.control.rect)
    if point is None or not backend.wheel(point[0], point[1], direction):
        return Result(False, "Не получилось прокрутить.")
    _invalidate(session)
    log.info("прокрутка элемента колесом")
    return Result(True, "Прокрутил вверх." if direction == "up" else "Прокрутил вниз.")


def window_look() -> Result:
    backend = _get_backend()
    session = _session
    # Снимаем окно, с которым работаем, а не то, куда сейчас переключился пользователь.
    selected = backend.window_info(session.hwnd) if session.hwnd else None
    if selected is None or selected.pid != session.pid:
        selected = _select_window("", backend)
    if isinstance(selected, Result):
        return selected
    denied = _blocked_or_admin(selected, backend)
    if denied is not None:
        return denied
    try:
        activated = backend.activate(selected.hwnd)
    except Exception:
        activated = False
    if not activated:
        return Result(False, "Не получилось вывести окно вперёд.")
    try:
        current = backend.window_info(selected.hwnd)
    except Exception:
        current = None
    if current is None or current.pid != selected.pid:
        return Result(False, "Окно закрылось, пока я его готовил к снимку.")
    denied = _blocked_or_admin(current, backend)
    if denied is not None:
        return denied
    rect = backend.window_rect(current.hwnd)
    if not rect or rect[2] <= rect[0] or rect[3] <= rect[1]:
        return Result(False, "Не получилось определить размер окна.")
    try:
        root = backend.window_control(current.hwnd)
    except Exception:
        log.info("ошибка доступа к окну для снимка")
        return Result(False, "Не получилось получить доступ к окну. Возможно, оно запущено от имени администратора.")

    focused = None
    try:
        focused = backend.focused_control()
    except Exception:
        focused = None
    if focused is not None and _is_secret_control(focused):
        log.info("снимок отклонён: фокус в секретном поле")
        return Result(False, "В окне выбрано поле для пароля, поэтому снимок я делать не буду.")

    deadline = time.monotonic() + MAX_READ_SECONDS
    secret_rects, focused_secret = _scan_secret_rects(root, deadline, backend)
    if focused_secret:
        log.info("снимок отклонён: фокус в секретном поле")
        return Result(False, "В окне выбрано поле для пароля, поэтому снимок я делать не буду.")

    try:
        raw_image = backend.capture_window(current.hwnd, rect)
    except Exception:
        raw_image = None
    if raw_image is None:
        return Result(False, "Не получилось сделать снимок окна.")
    try:
        image = raw_image if raw_image.mode == "RGB" else raw_image.convert("RGB")
        width, height = image.size
        if width <= 0 or height <= 0:
            return Result(False, "Не получилось сделать снимок окна.")
        scale_x = width / max(1, rect[2] - rect[0])
        scale_y = height / max(1, rect[3] - rect[1])
        draw = ImageDraw.Draw(image)
        for left, top, right, bottom in secret_rects:
            x0 = max(0, min(width - 1, int(round((left - rect[0]) * scale_x))))
            y0 = max(0, min(height - 1, int(round((top - rect[1]) * scale_y))))
            x1 = max(0, min(width - 1, int(round((right - rect[0]) * scale_x))))
            y1 = max(0, min(height - 1, int(round((bottom - rect[1]) * scale_y))))
            if x1 >= x0 and y1 >= y0:
                draw.rectangle((x0, y0, x1, y1), fill=(0, 0, 0))
        long_side = max(width, height)
        if long_side > MAX_JPEG_SIDE:
            if width >= height:
                new_w = MAX_JPEG_SIDE
                new_h = max(1, int(round(height * MAX_JPEG_SIDE / width)))
            else:
                new_h = MAX_JPEG_SIDE
                new_w = max(1, int(round(width * MAX_JPEG_SIDE / height)))
            image = image.resize((new_w, new_h), Image.Resampling.LANCZOS)
        width, height = image.size
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=JPEG_QUALITY)
        data = buffer.getvalue()
    except Exception:
        log.info("ошибка подготовки снимка окна")
        return Result(False, "Не получилось сделать снимок окна.")

    if session.hwnd != 0 and session.hwnd != current.hwnd:
        _clear_snapshot(session)
    session.look_no += 1
    session.look = LookState(
        hwnd=current.hwnd,
        pid=current.pid,
        program=current.program,
        rect=(int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])),
        width=width,
        height=height,
        look_no=session.look_no,
    )
    log.info("сделан снимок окна")
    return Result(True, f"Снимок окна {current.program}, {width}×{height}.", image=data)


def _image_to_screen(look: LookState, x: int, y: int) -> tuple[int, int]:
    left, top, right, bottom = look.rect
    sx = left + int(round(x * (right - left) / look.width))
    sy = top + int(round(y * (bottom - top) / look.height))
    sx = max(left, min(right - 1, sx))
    sy = max(top, min(bottom - 1, sy))
    return sx, sy


def window_click_point(x: int, y: int, what: str) -> Result | Prepared:
    backend = _get_backend()
    session = _session
    look = session.look
    if look is None:
        return Result(False, "Сначала посмотри окно инструментом window_look.")
    if not isinstance(x, int) or isinstance(x, bool) or not isinstance(y, int) or isinstance(y, bool):
        return Result(False, "Не понял координаты.")
    if not (0 <= x < look.width and 0 <= y < look.height):
        return Result(False, "Точка за пределами снимка окна.")
    what_clean = _clean(what)[:MAX_TEXT_LINE] if isinstance(what, str) else ""
    try:
        current = backend.window_info(look.hwnd)
    except Exception:
        current = None
    if current is None or current.pid != look.pid:
        return Result(False, "Окно изменилось, посмотри его заново.")
    denied = _blocked_or_admin(current, backend)
    if denied is not None:
        return denied
    rect = backend.window_rect(look.hwnd)
    if rect is None or tuple(rect) != tuple(look.rect):
        return Result(False, "Окно сдвинулось или изменилось, посмотри его заново.")
    sx, sy = _image_to_screen(look, x, y)
    try:
        root_at = backend.window_at_point(sx, sy)
    except Exception:
        root_at = None
    if root_at != look.hwnd:
        return Result(False, "В этой точке сейчас другое окно, нажимать не буду.")
    try:
        control = backend.control_from_point(sx, sy)
    except Exception:
        control = None
    real_name = _clean(_controlled_name(control)) if control is not None else ""
    try:
        real_rid = control.runtime_id() if control is not None else None
    except Exception:
        real_rid = None
    seen: list[str] = [real_name] if real_name and real_name.casefold() not in (
        look.program.casefold(), current.title.casefold()
    ) else []
    if hasattr(backend, "labels_near"):
        # Что на самом деле написано под точкой, а не что об этом говорит модель.
        try:
            seen += [t for line in backend.labels_near(sx, sy) for t in (line.text, line.other) if t.strip()]
        except Exception:
            log.debug("надпись под точкой не прочитана", exc_info=True)
    label = _clip((seen[0] if seen else "") or what_clean or "выбранная точка", MAX_LINE)
    look_no = look.look_no
    program = look.program

    def commit() -> Result:
        if session.look is None or session.look.look_no != look_no:
            return Result(False, "Снимок устарел, посмотри окно заново.")
        try:
            win_now = backend.window_info(look.hwnd)
        except Exception:
            win_now = None
        if win_now is None or win_now.pid != look.pid:
            return Result(False, "Окно изменилось, поэтому я не нажал.")
        denied_now = _blocked_or_admin(win_now, backend)
        if denied_now is not None:
            return denied_now
        rect_now = backend.window_rect(look.hwnd)
        if rect_now is None or tuple(rect_now) != tuple(look.rect):
            return Result(False, "Окно сдвинулось, поэтому я не нажал.")
        try:
            root_now = backend.window_at_point(sx, sy)
        except Exception:
            root_now = None
        if root_now != look.hwnd:
            return Result(False, "В этой точке сейчас другое окно, поэтому я не нажал.")
        try:
            control_now = backend.control_from_point(sx, sy)
        except Exception:
            control_now = None
        name_now = _clean(_controlled_name(control_now)) if control_now is not None else ""
        if name_now != real_name:
            return Result(False, "Содержимое окна изменилось, поэтому я не нажал.")
        try:
            rid_now = control_now.runtime_id() if control_now is not None else None
        except Exception:
            rid_now = None
        if real_rid is not None and rid_now is not None and rid_now != real_rid:
            return Result(False, "Содержимое окна изменилось, поэтому я не нажал.")
        try:
            ok = bool(backend.click(sx, sy))
        except Exception:
            ok = False
        _invalidate(session)
        if not ok:
            return Result(False, "Не получилось нажать в этой точке.")
        log.info("нажатие по координатам")
        return Result(True, f"Нажал в {program}.")

    if seen and not any(safety.is_risky(t) for t in seen):
        return commit()
    hard = any(safety.is_hard(t) for t in seen)
    return Prepared(f"Нажать в {program}: {label}?", commit, trust="" if hard else trust.program(program),
                    kind=policy.kind_of(*seen) if seen else policy.PRESS)


# ---------------------------------------------------------------------------
# Регистрация инструментов
# ---------------------------------------------------------------------------


def tools() -> list[Tool]:
    return [
        Tool(
            name="window_read",
            description=(
                "Прочитать доступные элементы окна Windows по номерам. Используй, когда нужно понять, что "
                "находится в окне программы, перед нажатием, вводом или прокруткой. Пустое window — активное "
                "окно (окна Jarvis пропускаются); иначе укажи имя программы или часть заголовка. Возвращает "
                "список: кнопки, ссылки, поля, флажки, вкладки, пункты, комбобоксы, ползунки и текст. Пароли "
                "и платёжные поля не читаются. Если подходят несколько окон, вернёт их список без выбора. "
                "Номера действуют, пока элементы на месте; если окно сильно изменилось, прочитай его заново."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "find": {
                        "type": "string",
                        "description": "Показать только элементы с этим словом. Быстрее и короче: используй, когда знаешь, что ищешь (например, LIBRARY).",
                    },
                    "window": {
                        "type": "string",
                        "default": "",
                        "description": "Имя программы или часть заголовка окна. Пусто — активное окно.",
                    },
                },
                "required": [],
            },
            func=window_read,
            risk=SAFE,
        ),
        Tool(
            name="window_press",
            description=(
                "Несколько известных нажатий можно послать сразу, одной пачкой вызовов: номера остаются "
                "верными, пока элементы на месте. "
                "Нажать элемент окна по номеру из последнего window_read. Сначала обязательно вызови "
                "window_read и возьми номер из списка. Опасные и безымянные кнопки требуют подтверждения "
                "пользователя. Нажатие может изменить окно, поэтому после него номера устаревают."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "id": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Номер элемента из последнего window_read.",
                    },
                },
                "required": ["id"],
            },
            func=window_press,
            risk=CONFIRM,
            two_step=True,
        ),
        Tool(
            name="window_type",
            description=(
                "Ввести текст в поле окна по номеру из последнего window_read. Сначала вызови window_read "
                "и убедись, что это поле. Поля для паролей и платёжных данных не заполняются: их вводит "
                "пользователь сам. После ввода номера устаревают."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "id": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Номер поля из последнего window_read.",
                    },
                    "text": {
                        "type": "string",
                        "maxLength": MAX_TYPE,
                        "description": "Текст для ввода (до 5000 знаков).",
                    },
                    "append": {
                        "type": "boolean",
                        "default": False,
                        "description": "True — дописать в конец поля, False — заменить содержимое.",
                    },
                },
                "required": ["id", "text"],
            },
            func=window_type,
            risk=SAFE,
        ),
        Tool(
            name="window_keys",
            description=(
                "Нажать клавиши (keys) или напечатать текст туда, где сейчас курсор (text), в окне, "
                "которое читали последним. Сначала вызови window_read и не переключай окно. Опасные "
                "сочетания требуют подтверждения. Неизвестная клавиша отклоняется без отправки."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "keys": {
                        "type": "string",
                        "description": "Сочетание через плюс: ctrl+f, shift+tab, enter, pagedown, f5.",
                    },
                    "text": {"type": "string", "description": "Вместо keys: текст в одну строку, например 125*48."},
                },
                "required": [],
            },
            func=window_keys,
            risk=CONFIRM,
            two_step=True,
        ),
        Tool(
            name="window_scroll",
            description=(
                "Прокрутить окно или элемент по номеру вверх или вниз. Сначала вызови window_read, "
                "если прокручиваешь конкретный элемент. id=0 прокручивает всё окно из последнего чтения "
                "или активное окно."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "direction": {
                        "type": "string",
                        "enum": ["up", "down"],
                        "description": "Направление прокрутки: up или down.",
                    },
                    "id": {
                        "type": "integer",
                        "minimum": 0,
                        "default": 0,
                        "description": "Номер элемента из window_read; 0 — всё окно.",
                    },
                },
                "required": ["direction"],
            },
            func=window_scroll,
            risk=SAFE,
        ),
        Tool(
            name="window_look",
            description=(
                "Сделать JPEG-снимок активного окна для случая, когда элементы недоступны или нужен вид "
                "окна. Секретные поля закрашиваются чёрным; если фокус в поле пароля, снимок не делается. "
                "Координаты с полученного снимка затем передавай в window_click_point."
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            func=window_look,
            risk=SAFE,
        ),
        Tool(
            name="window_click_point",
            description=(
                "Нажать в точку по координатам последнего снимка window_look — для программ без доступных "
                "элементов. Сначала обязательно вызови window_look и бери x, y в пикселях его изображения. "
                "Имя элемента берётся из окна в этой точке. Всегда требует подтверждения пользователя."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "x": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Координата X в пикселях последнего снимка window_look.",
                    },
                    "y": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Координата Y в пикселях последнего снимка window_look.",
                    },
                    "what": {
                        "type": "string",
                        "description": "Что нажимается, если имя элемента из окна прочитать не удалось.",
                    },
                },
                "required": ["x", "y", "what"],
            },
            func=window_click_point,
            risk=CONFIRM,
            two_step=True,
        ),
    ]
