"""Глобальная горячая клавиша без хуков клавиатуры (RegisterHotKey)."""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from ctypes import wintypes
from typing import Any, Callable

log = logging.getLogger(__name__)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_QUIT = 0x0012
WM_HOTKEY = 0x0312
PM_NOREMOVE = 0x0000
HOTKEY_ID = 1

_MODIFIERS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
}


class HotkeyError(Exception):
    """Не удалось зарегистрировать горячую клавишу."""


def parse_hotkey(hotkey: str) -> tuple[int, int]:
    """Разбирает 'ctrl+alt+j' в (модификаторы, виртуальный код клавиши)."""
    if not isinstance(hotkey, str) or not hotkey.strip():
        raise ValueError("Пустая горячая клавиша.")
    parts = [part.strip().lower() for part in hotkey.split("+")]
    if any(not part for part in parts):
        raise ValueError(f"Некорректная горячая клавиша: {hotkey!r}")
    modifiers = 0
    keys: list[str] = []
    for part in parts:
        if part in _MODIFIERS:
            modifiers |= _MODIFIERS[part]
        else:
            keys.append(part)
    if len(keys) != 1:
        raise ValueError(f"Нужна ровно одна основная клавиша: {hotkey!r}")
    key = keys[0]
    if len(key) == 1 and ("a" <= key <= "z" or "0" <= key <= "9"):
        vk = ord(key.upper())
        if modifiers == 0:
            raise ValueError("Одиночная буква или цифра без модификатора недопустима.")
    elif key == "space":
        vk = 0x20
        if modifiers == 0:
            raise ValueError("Одиночный space без модификатора недопустим.")
    elif len(key) >= 2 and key[0] == "f" and key[1:].isdigit():
        number = int(key[1:])
        if not 1 <= number <= 24:
            raise ValueError(f"Функциональная клавиша вне диапазона F1..F24: {key!r}")
        vk = 0x70 + number - 1
    else:
        raise ValueError(f"Неизвестная клавиша: {key!r}")
    return modifiers, vk


def _load_user32() -> Any:
    """Загружает user32 с правильными типами аргументов."""
    lib = ctypes.WinDLL("user32", use_last_error=True)
    lib.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    lib.RegisterHotKey.restype = wintypes.BOOL
    lib.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    lib.UnregisterHotKey.restype = wintypes.BOOL
    lib.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    lib.GetMessageW.restype = wintypes.BOOL
    lib.PostThreadMessageW.argtypes = [
        wintypes.DWORD,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    lib.PostThreadMessageW.restype = wintypes.BOOL
    lib.GetAsyncKeyState.argtypes = [ctypes.c_int]
    lib.GetAsyncKeyState.restype = ctypes.c_short
    lib.PeekMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    ]
    lib.PeekMessageW.restype = wintypes.BOOL
    return lib


user32: Any = _load_user32()


class HoldHotkey:
    """Ловит удержание горячей клавиши через RegisterHotKey и два колбэка."""

    def __init__(
        self,
        hotkey: str,
        on_press: Callable[[], None],
        on_release: Callable[[], None],
    ) -> None:
        self.hotkey = hotkey
        self._modifiers, self._vk = parse_hotkey(hotkey)
        self._on_press = on_press
        self._on_release = on_release
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stopping = threading.Event()
        self._thread_id: int | None = None
        self._error: Exception | None = None
        self._state_lock = threading.Lock()

    def start(self) -> None:
        """Запускает поток и ждёт регистрации; занятая клавиша: HotkeyError."""
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._ready.clear()
            self._stopping.clear()
            self._thread_id = None
            self._error = None
            thread = threading.Thread(target=self._run, name="jarvis-hotkey", daemon=True)
            self._thread = thread
            thread.start()
        if not self._ready.wait(timeout=5.0):
            self._stopping.set()
            raise HotkeyError("Не удалось запустить обработчик горячей клавиши.")
        if self._error is not None:
            error = self._error
            thread.join(timeout=1.0)
            raise error

    def _run(self) -> None:
        msg = wintypes.MSG()
        try:
            thread_id = int(threading.get_native_id())
            with self._state_lock:
                self._thread_id = thread_id
            # Создаём очередь сообщений потока, чтобы работал PostThreadMessage.
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)
            if not user32.RegisterHotKey(None, HOTKEY_ID, self._modifiers | MOD_NOREPEAT, self._vk):
                error_code = ctypes.get_last_error()
                self._error = HotkeyError(
                    f"Не удалось назначить горячую клавишу {self.hotkey}: возможно, "
                    f"она уже занята другой программой (код {error_code})."
                )
                return
            try:
                self._ready.set()
                while True:
                    result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if result <= 0:
                        if result == -1:
                            log.error("Ошибка цикла сообщений: %s", ctypes.get_last_error())
                        break
                    if msg.message == WM_HOTKEY and int(msg.wParam) == HOTKEY_ID:
                        self._handle_hotkey()
            finally:
                user32.UnregisterHotKey(None, HOTKEY_ID)
        except Exception:
            log.exception("Ошибка в потоке горячей клавиши")
            if not self._ready.is_set():
                self._error = HotkeyError("Не удалось запустить обработчик горячей клавиши.")
        finally:
            self._ready.set()

    def _handle_hotkey(self) -> None:
        try:
            self._on_press()
        except Exception:
            log.exception("Ошибка в on_press")
        try:
            while (int(user32.GetAsyncKeyState(self._vk)) & 0x8000) != 0:
                if self._stopping.is_set():
                    return
                time.sleep(0.015)
        except Exception:
            log.exception("Ошибка опроса клавиши")
            return
        if self._stopping.is_set():
            return
        try:
            self._on_release()
        except Exception:
            log.exception("Ошибка в on_release")

    def stop(self) -> None:
        """Завершает поток через PostThreadMessage(WM_QUIT)."""
        self._stopping.set()
        with self._state_lock:
            thread = self._thread
            thread_id = self._thread_id
        if thread is None:
            return
        if thread_id is not None and thread.is_alive():
            if not user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0):
                log.debug(
                    "PostThreadMessage(WM_QUIT) не доставлен: %s", ctypes.get_last_error()
                )
        if thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)
            if thread.is_alive():
                log.warning("Поток горячей клавиши не завершился вовремя")
        with self._state_lock:
            if self._thread is thread and not thread.is_alive():
                self._thread = None
