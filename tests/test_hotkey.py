"""Тесты разбора и регистрации горячей клавиши без реальных хуков и RegisterHotKey."""

from __future__ import annotations

import ctypes
import queue
import threading
import time
from ctypes import wintypes
from typing import Any

import pytest

import jarvis.hotkey as hotkey


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ctrl+alt+j", (hotkey.MOD_CONTROL | hotkey.MOD_ALT, ord("J"))),
        ("Ctrl+Alt+J", (hotkey.MOD_CONTROL | hotkey.MOD_ALT, ord("J"))),
        ("shift+win+space", (hotkey.MOD_SHIFT | hotkey.MOD_WIN, 0x20)),
        ("win+7", (hotkey.MOD_WIN, ord("7"))),
        ("ctrl+0", (hotkey.MOD_CONTROL, ord("0"))),
        ("ctrl+shift+z", (hotkey.MOD_CONTROL | hotkey.MOD_SHIFT, ord("Z"))),
        ("alt+f1", (hotkey.MOD_ALT, 0x70)),
        ("ctrl+f24", (hotkey.MOD_CONTROL, 0x87)),
        ("f12", (0, 0x7B)),
        ("  ctrl + alt + a  ", (hotkey.MOD_CONTROL | hotkey.MOD_ALT, ord("A"))),
        ("control+alt+space", (hotkey.MOD_CONTROL | hotkey.MOD_ALT, 0x20)),
    ],
)
def test_parse_hotkey_valid(text: str, expected: tuple[int, int]) -> None:
    assert hotkey.parse_hotkey(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "+",
        "ctrl+",
        "+j",
        "ctrl++j",
        "j",
        "5",
        "space",
        "ctrl",
        "ctrl+alt",
        "ctrl+alt+shift",
        "ctrl+alt+j+k",
        "ctrl+alt+unknown",
        "ctrl+alt+f0",
        "ctrl+alt+f25",
        "ctrl+alt+ab",
        "ctrl+alt+й",
        None,
        123,
    ],
)
def test_parse_hotkey_invalid(text: Any) -> None:
    with pytest.raises(ValueError):
        hotkey.parse_hotkey(text)


class FakeUser32:
    """Эмулятор user32: очередь сообщений потока и опрос клавиши."""

    def __init__(self) -> None:
        self.register_ok = True
        self.registered: list[tuple[Any, int, int, int]] = []
        self.unregistered: list[tuple[Any, int]] = []
        self.posted: list[tuple[int, int, int, int]] = []
        self.polled_keys: list[int] = []
        self.key_down = True
        self._queue: queue.Queue[tuple[int, int]] = queue.Queue()
        self._lock = threading.Lock()

    def PeekMessageW(self, lpMsg: Any, hWnd: Any, min_msg: int, max_msg: int, remove: int) -> int:
        return 0

    def RegisterHotKey(self, hWnd: Any, hotkey_id: int, mods: int, vk: int) -> int:
        with self._lock:
            self.registered.append((hWnd, hotkey_id, mods, vk))
        return 1 if self.register_ok else 0

    def UnregisterHotKey(self, hWnd: Any, hotkey_id: int) -> int:
        with self._lock:
            self.unregistered.append((hWnd, hotkey_id))
        return 1

    def GetMessageW(self, lpMsg: Any, hWnd: Any, min_msg: int, max_msg: int) -> int:
        try:
            message, wparam = self._queue.get(timeout=2.0)
        except queue.Empty:
            return 0
        msg = ctypes.cast(lpMsg, ctypes.POINTER(wintypes.MSG)).contents
        msg.message = message
        msg.wParam = wparam
        return 0 if message == hotkey.WM_QUIT else 1

    def PostThreadMessageW(self, thread_id: int, msg: int, wparam: int, lparam: int) -> int:
        with self._lock:
            self.posted.append((thread_id, msg, wparam, lparam))
        self._queue.put((msg, wparam))
        return 1

    def GetAsyncKeyState(self, vk: int) -> int:
        with self._lock:
            self.polled_keys.append(vk)
        return 0x8000 if self.key_down else 0

    def post(self, message: int, wparam: int = 0) -> None:
        self._queue.put((message, wparam))


def test_hold_hotkey_press_release_and_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeUser32()
    monkeypatch.setattr(hotkey, "user32", fake)
    events: list[str] = []
    pressed = threading.Event()
    released = threading.Event()

    def on_press() -> None:
        events.append("press")
        pressed.set()

    def on_release() -> None:
        events.append("release")
        released.set()

    holder = hotkey.HoldHotkey("ctrl+alt+j", on_press, on_release)
    holder.start()
    try:
        assert fake.registered == [
            (
                None,
                hotkey.HOTKEY_ID,
                hotkey.MOD_CONTROL | hotkey.MOD_ALT | hotkey.MOD_NOREPEAT,
                ord("J"),
            )
        ]
        fake.post(hotkey.WM_HOTKEY, hotkey.HOTKEY_ID)
        assert pressed.wait(2.0)
        # Пока клавиша удерживается, on_release не вызывается.
        time.sleep(0.06)
        assert events == ["press"]
        assert release_polls_are_running(fake)

        fake.key_down = False
        assert released.wait(2.0)
        assert events == ["press", "release"]
        assert set(fake.polled_keys) == {ord("J")}
    finally:
        holder.stop()

    assert fake.unregistered == [(None, hotkey.HOTKEY_ID)]
    assert len(fake.posted) == 1
    thread_id, message, wparam, lparam = fake.posted[0]
    assert thread_id > 0
    assert message == hotkey.WM_QUIT
    assert (wparam, lparam) == (0, 0)
    assert holder._thread is None


def release_polls_are_running(fake: FakeUser32) -> bool:
    with fake._lock:
        return len(fake.polled_keys) >= 2


def test_hold_hotkey_ignores_other_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeUser32()
    fake.key_down = False
    monkeypatch.setattr(hotkey, "user32", fake)
    events: list[str] = []
    holder = hotkey.HoldHotkey("alt+f1", lambda: events.append("press"), lambda: events.append("release"))
    holder.start()
    try:
        fake.post(0x0100, 0)  # WM_KEYDOWN не наша горячая клавиша
        fake.post(hotkey.WM_HOTKEY, hotkey.HOTKEY_ID + 1)
        fake.post(hotkey.WM_HOTKEY, hotkey.HOTKEY_ID)
        deadline = time.monotonic() + 2.0
        while not events and time.monotonic() < deadline:
            time.sleep(0.01)
        assert events == ["press", "release"]
    finally:
        holder.stop()


def test_hold_hotkey_busy_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeUser32()
    fake.register_ok = False
    monkeypatch.setattr(hotkey, "user32", fake)
    holder = hotkey.HoldHotkey("ctrl+alt+j", lambda: None, lambda: None)
    with pytest.raises(hotkey.HotkeyError, match="горячую клавишу"):
        holder.start()
    assert len(fake.registered) == 1
    assert fake.unregistered == []
    holder.stop()


def test_hold_hotkey_invalid_hotkey() -> None:
    with pytest.raises(ValueError):
        hotkey.HoldHotkey("j", lambda: None, lambda: None)


def test_hold_hotkey_stop_without_start_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeUser32()
    monkeypatch.setattr(hotkey, "user32", fake)
    holder = hotkey.HoldHotkey("ctrl+alt+j", lambda: None, lambda: None)
    holder.stop()
    assert fake.posted == []


def test_hold_hotkey_callback_errors_do_not_kill_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeUser32()
    fake.key_down = False
    monkeypatch.setattr(hotkey, "user32", fake)
    events: list[str] = []

    def on_press() -> None:
        events.append("press")
        raise RuntimeError("сбой колбэка")

    def on_release() -> None:
        events.append("release")

    holder = hotkey.HoldHotkey("ctrl+alt+j", on_press, on_release)
    holder.start()
    try:
        fake.post(hotkey.WM_HOTKEY, hotkey.HOTKEY_ID)
        fake.post(hotkey.WM_HOTKEY, hotkey.HOTKEY_ID)
        deadline = time.monotonic() + 2.0
        while len(events) < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert events == ["press", "release", "press", "release"]
    finally:
        holder.stop()
