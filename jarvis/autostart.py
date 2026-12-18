"""Запуск вместе с Windows: строка в HKCU\\...\\Run, права администратора не нужны."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from jarvis.config import PROJECT_ROOT

KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "Jarvis"


def _registry() -> Any:
    import winreg

    return winreg


def command() -> str:
    # pythonw: без чёрного окна консоли.
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pythonw}" "{PROJECT_ROOT / "jarvis_start.pyw"}"'


def is_enabled(reg: Any = None) -> bool:
    reg = reg or _registry()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, KEY) as key:
            value, _kind = reg.QueryValueEx(key, NAME)
    except OSError:
        return False
    return value == command()


def set_enabled(enabled: bool, reg: Any = None) -> None:
    reg = reg or _registry()
    with reg.OpenKey(reg.HKEY_CURRENT_USER, KEY, 0, reg.KEY_SET_VALUE) as key:
        if enabled:
            reg.SetValueEx(key, NAME, 0, reg.REG_SZ, command())
        else:
            try:
                reg.DeleteValue(key, NAME)
            except FileNotFoundError:
                pass
