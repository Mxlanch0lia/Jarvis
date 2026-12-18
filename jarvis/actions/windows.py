"""Окна Windows: список программ, закрытие окон и открытие системных папок."""

from __future__ import annotations

import ctypes
import logging
import os
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from jarvis.actions import apps
from jarvis import policy
from jarvis.core import Prepared, Result

log = logging.getLogger(__name__)

WM_CLOSE = 0x0010
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# Окна рабочего стола и панели задач закрывать нельзя.
_SKIP_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd"}

_FOLDER_IDS: dict[str, str] = {
    "downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "music": "4BD8D571-6D19-48D3-BE97-422220080E43",
    "videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
    "jarvis_screenshots": "33E28130-4E1E-4676-835A-98395C3BC3BB",
}
_FOLDER_TITLES: dict[str, str] = {
    "downloads": "Загрузки",
    "desktop": "Рабочий стол",
    "documents": "Документы",
    "pictures": "Изображения",
    "music": "Музыка",
    "videos": "Видео",
    "jarvis_screenshots": "папку со скриншотами",
}

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_ole32 = ctypes.WinDLL("ole32", use_last_error=True)
_version = ctypes.WinDLL("version", use_last_error=True)

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


_user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_user32.EnumWindows.restype = wintypes.BOOL
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetClassNameW.restype = ctypes.c_int
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.PostMessageW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
_user32.PostMessageW.restype = wintypes.BOOL

_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.BringWindowToTop.argtypes = [wintypes.HWND]
_user32.GetForegroundWindow.restype = ctypes.c_void_p
_user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
_user32.SwitchToThisWindow.restype = None
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD

_dwmapi.DwmGetWindowAttribute.argtypes = [
    wintypes.HWND,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
]
_dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL

_version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
_version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
_version.GetFileVersionInfoW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
]
_version.GetFileVersionInfoW.restype = wintypes.BOOL
_version.VerQueryValueW.argtypes = [
    ctypes.c_void_p,
    wintypes.LPCWSTR,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(ctypes.c_uint),
]
_version.VerQueryValueW.restype = wintypes.BOOL

_shell32.SHGetKnownFolderPath.argtypes = [
    ctypes.POINTER(_GUID),
    wintypes.DWORD,
    wintypes.HANDLE,
    ctypes.POINTER(ctypes.c_wchar_p),
]
_shell32.SHGetKnownFolderPath.restype = ctypes.c_long
_shell32.SHGetPropertyStoreForWindow.restype = ctypes.c_long
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_ole32.CoTaskMemFree.restype = None


@dataclass(frozen=True)
class WindowInfo:
    """Видимое окно верхнего уровня; заголовок окна нигде не хранится."""

    hwnd: int
    pid: int
    exe_path: str
    class_name: str
    name: str


def _enum_windows() -> list[int]:
    """Возвращает дескрипторы всех окон верхнего уровня."""
    handles: list[int] = []

    def _callback(hwnd: int, _lparam: int) -> bool:
        handles.append(int(hwnd))
        return True

    callback = _WNDENUMPROC(_callback)
    _user32.EnumWindows(callback, 0)
    return handles


def _is_visible(hwnd: int) -> bool:
    return bool(_user32.IsWindowVisible(wintypes.HWND(hwnd)))


def _is_cloaked(hwnd: int) -> bool:
    """Окно скрыто DWM (например, на другом виртуальном рабочем столе)."""
    cloaked = ctypes.c_int(0)
    try:
        result = _dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_CLOAKED),
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
    except Exception:
        return False
    return result == 0 and cloaked.value != 0


def _window_title(hwnd: int) -> str:
    """Только для проверки, что заголовок есть; наружу не отдаётся."""
    length = int(_user32.GetWindowTextLengthW(wintypes.HWND(hwnd)))
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(wintypes.HWND(hwnd), buffer, length + 1)
    return buffer.value


def _window_class(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(wintypes.HWND(hwnd), buffer, len(buffer))
    return buffer.value


def _window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return int(pid.value)


def _process_exe_path(pid: int) -> str:
    """Полный путь к exe процесса или пустая строка."""
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return buffer.value
    finally:
        _kernel32.CloseHandle(handle)


def _file_description(exe_path: str) -> str:
    """Описание файла exe из таблицы версий Windows."""
    if not exe_path:
        return ""
    size = _version.GetFileVersionInfoSizeW(exe_path, None)
    if not size:
        return ""
    buffer = ctypes.create_string_buffer(int(size))
    if not _version.GetFileVersionInfoW(exe_path, 0, size, ctypes.cast(buffer, ctypes.c_void_p)):
        return ""
    pointer = ctypes.c_void_p()
    length = ctypes.c_uint()
    if not _version.VerQueryValueW(
        ctypes.cast(buffer, ctypes.c_void_p),
        "\\VarFileInfo\\Translation",
        ctypes.byref(pointer),
        ctypes.byref(length),
    ):
        return ""
    if not pointer.value or length.value < 4:
        return ""
    words = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_ushort))
    lang, codepage = int(words[0]), int(words[1])
    query = f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\FileDescription"
    text_ptr = ctypes.c_void_p()
    text_len = ctypes.c_uint()
    if not _version.VerQueryValueW(
        ctypes.cast(buffer, ctypes.c_void_p),
        query,
        ctypes.byref(text_ptr),
        ctypes.byref(text_len),
    ):
        return ""
    if not text_ptr.value:
        return ""
    return ctypes.wstring_at(text_ptr.value).strip()


def _app_display_name(exe_path: str) -> str:
    """Имя программы: описание exe, иначе имя exe без расширения."""
    if not exe_path:
        return ""
    try:
        description = _file_description(exe_path)
    except Exception:
        description = ""
    if description:
        return description
    return Path(exe_path).stem


def _window_app_id(hwnd: int) -> str:
    """AppUserModelID окна: единственный способ различить программы из Microsoft Store."""
    import comtypes
    from pycaw.api.mmdeviceapi.depend import IPropertyStore
    from pycaw.api.mmdeviceapi.depend.structures import PROPERTYKEY

    from jarvis.actions._com import ensure_com

    ensure_com()
    store = ctypes.POINTER(IPropertyStore)()
    hr = _shell32.SHGetPropertyStoreForWindow(
        wintypes.HWND(hwnd), ctypes.byref(IPropertyStore._iid_), ctypes.byref(store)
    )
    if hr != 0 or not store:
        return ""
    key = PROPERTYKEY()
    key.fmtid = comtypes.GUID("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}")
    key.pid = 5
    value = store.GetValue(ctypes.byref(key)).GetValue()
    return value if isinstance(value, str) else ""


def _store_app(hwnd: int) -> tuple[str, str]:
    """(имя, ключ) программы из Microsoft Store, чьё окно держит ApplicationFrameHost."""
    try:
        app_id = _window_app_id(hwnd)
    except Exception:
        log.debug("не удалось определить программу окна", exc_info=True)
        return "", ""
    if not app_id:
        return "", ""
    for app in apps.get_apps(timeout=3) or []:
        if app.app_id.casefold() == app_id.casefold():
            return app.name, app_id
    # «Microsoft.WindowsCalculator_8wekyb3d8bbwe!App» → «WindowsCalculator»
    return app_id.split("_", 1)[0].rsplit(".", 1)[-1], app_id


def _visible_window_infos() -> list[WindowInfo]:
    """Собирает видимые окна верхнего уровня с заголовком, кроме окон Jarvis."""
    current_pid = os.getpid()
    result: list[WindowInfo] = []
    for hwnd in _enum_windows():
        try:
            if not _is_visible(hwnd):
                continue
            if _is_cloaked(hwnd):
                continue
            # Заголовок проверяем только на непустоту и сразу забываем.
            if not _window_title(hwnd).strip():
                continue
            class_name = _window_class(hwnd)
            if class_name in _SKIP_CLASSES:
                continue
            pid = _window_pid(hwnd)
            if pid == current_pid:
                continue
            exe_path = _process_exe_path(pid)
            stem = Path(exe_path).stem.casefold() if exe_path else ""
            if stem == "jarvis" or "jarvis" in stem:
                continue
            if stem == "applicationframehost":
                # Ключ свой у каждой программы, иначе «закрой калькулятор» закрыл бы их все.
                name, exe_path = _store_app(hwnd)
            else:
                name = _app_display_name(exe_path)
            if not name:
                continue
            if "jarvis" in name.casefold():
                continue
            result.append(WindowInfo(int(hwnd), int(pid), exe_path, class_name, name))
        except Exception:
            log.debug("пропущено окно при перечислении")
    return result


def list_windows() -> Result:
    """Перечисляет открытые программы без повторов, не больше 15."""
    names: list[str] = []
    for info in _visible_window_infos():
        if info.name not in names:
            names.append(info.name)
    log.info("открытых программ: %s", len(names))
    if not names:
        return Result(True, "Открытых окон нет.")
    shown = names[:15]
    return Result(True, "Открыты: " + ", ".join(shown) + ".")


def _post_close(hwnd: int) -> bool:
    """Посылает окну WM_CLOSE; процесс при этом не завершается."""
    try:
        return bool(_user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0))
    except Exception:
        return False


_SW_MAXIMIZE, _SW_MINIMIZE, _SW_RESTORE = 3, 6, 9


def own_browser_pids() -> set[int]:
    """Процессы отдельного браузера Джарвиса: его окна не путать с Chrome пользователя."""
    import psutil

    found = set()
    for process in psutil.process_iter(["pid", "name"]):
        try:
            if (process.info["name"] or "").lower() in ("chrome.exe", "msedge.exe") and any(
                "browser-profile" in part for part in process.cmdline()
            ):
                found.add(process.info["pid"])
        except (psutil.Error, OSError):
            continue
    return found


def find_windows(name: str, aliases: dict[str, str] | None = None) -> tuple[str, list[int]]:
    """(имя программы, её окна от верхнего к нижнему); пусто, если не запущена."""
    infos = _visible_window_infos()
    if any(Path(i.exe_path).name.lower() in ("chrome.exe", "msedge.exe") for i in infos):
        # «Хром» это Chrome пользователя. Свой браузер Джарвиса сюда не попадает.
        own = own_browser_pids()
        infos = [i for i in infos if i.pid not in own]
    keys = [info.exe_path.casefold() or info.name.casefold() for info in infos]
    programs = [apps.App(info.name, key) for info, key in zip(infos, keys)]
    # Проводник называет себя Windows Explorer: помогает имя файла explorer.
    programs += [apps.App(Path(i.exe_path).stem, k) for i, k in zip(infos, keys) if i.exe_path.lower().endswith(".exe")]
    # Имя процесса бывает служебным (окно Steam это steamwebhelper): тогда помогает
    # заголовок, если он совпал с названием установленной программы.
    installed = {a.name.casefold(): a.name for a in apps.get_apps(timeout=3) or []}
    proper = {k: installed[t] for i, k in zip(infos, keys) if (t := _window_title(i.hwnd).strip().casefold()) in installed}
    programs += [apps.App(title, key) for key, title in proper.items()]
    found = apps.find_app(name, programs, aliases, skip_junk=False)
    if found is None:
        return "", []
    matches = [info for info, key in zip(infos, keys) if key == found.app_id]
    return proper.get(found.app_id, matches[0].name), [info.hwnd for info in matches]


def _show(hwnd: int, command: int) -> None:
    _user32.ShowWindow(wintypes.HWND(hwnd), command)


def _is_minimized(hwnd: int) -> bool:
    return bool(_user32.IsIconic(wintypes.HWND(hwnd)))


def _bring_to_front(hwnd: int) -> bool:
    """Выводит окно вперёд. Windows разрешает это не всегда, поэтому есть обходной путь."""
    handle = wintypes.HWND(hwnd)
    if _user32.SetForegroundWindow(handle) and _user32.GetForegroundWindow() == hwnd:
        return True
    ours = _kernel32.GetCurrentThreadId()
    front = _user32.GetWindowThreadProcessId(wintypes.HWND(_user32.GetForegroundWindow()), None)
    attached = bool(front) and front != ours and bool(_user32.AttachThreadInput(ours, front, True))
    try:
        _user32.BringWindowToTop(handle)
        _user32.SetForegroundWindow(handle)
    finally:
        if attached:
            _user32.AttachThreadInput(ours, front, False)
    if _user32.GetForegroundWindow() != hwnd:
        _user32.SwitchToThisWindow(handle, True)
    # Проверяем результат, а не верим вызову.
    deadline = time.monotonic() + 0.6
    while time.monotonic() < deadline:
        if _user32.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.05)
    return False


def focus_window(hwnd: int) -> bool:
    if _is_minimized(hwnd):
        _show(hwnd, _SW_RESTORE)
    return _bring_to_front(hwnd)


def window_control(name: str, action: str, aliases: dict[str, str] | None = None) -> Result | Prepared:
    """Показать, развернуть, свернуть окно программы или закрыть одно верхнее."""
    if not isinstance(name, str) or not name.strip():
        return Result(False, "Не понял название программы.")
    title, windows = find_windows(name.strip(), aliases)
    if not windows:
        if action == "focus":
            # «Разверни YouTube»: это вкладка, а не программа.
            from jarvis.actions.tabs import user_tab

            tab = user_tab(name, "focus")
            if isinstance(tab, Result) and tab.ok:
                return tab
        # Список даёт модели шанс узнать программу под другим именем.
        return Result(False, f"Окна {name.strip()} не вижу. {list_windows().speech}")
    top = windows[0]
    if action == "focus":
        if not focus_window(top):
            return Result(False, f"Windows не дала вывести {title} вперёд.")
        return Result(True, f"Показываю {title}.")
    if action == "maximize":
        focus_window(top)
        _show(top, _SW_MAXIMIZE)
        return Result(True, f"Развернул {title}.")
    if action == "minimize":
        for hwnd in windows:
            _show(hwnd, _SW_MINIMIZE)
        return Result(True, f"Свернул {title}.")
    if action == "close_one":
        heading = _window_title(top).strip()[:80]
        others = len(windows) - 1

        def commit() -> Result:
            if _window_title(top).strip()[:80] != heading:
                return Result(False, "Окно уже изменилось, закрывать не стал.")
            return Result(True, "Закрыл окно.") if _post_close(top) else Result(False, "Не получилось закрыть окно.")

        rest = f" Останется открытых окон: {others}." if others else ""
        return Prepared(f"Закрыть верхнее окно {title}?{rest}", commit, details=heading,
                        kind=policy.CLOSE if policy.is_important(title, heading) else policy.PRESS)
    return Result(False, "Не понял, что сделать с окном.")


def prepare_close(name: str, aliases: dict[str, str] | None = None) -> Result | Prepared:
    """Закрытие программы: о важных и о несохранённом спрашиваем, остальные закрываем сразу."""
    title, hwnds = find_windows(name, aliases) if isinstance(name, str) and name.strip() else ("", [])
    if not hwnds:
        return close_app(name, aliases)
    important = any(policy.is_important(title, _window_title(h)) for h in hwnds)
    return Prepared(f"Закрыть {title}?", lambda: close_app(name, aliases), kind=policy.CLOSE if important else policy.PRESS)


def close_app(name: str, aliases: dict[str, str] | None = None) -> Result:
    """Закрывает все окна выбранной программы через WM_CLOSE."""
    if not isinstance(name, str) or not name.strip():
        return Result(False, "Не понял название программы.")
    requested = name.strip()
    title, hwnds = find_windows(requested, aliases)
    if not hwnds:
        log.info("программа для закрытия не найдена")
        return Result(False, f"Программа {requested} не запущена.")
    posted = sum(1 for hwnd in hwnds if _post_close(hwnd))
    if posted == 0:
        log.warning("не удалось отправить WM_CLOSE")
        return Result(False, f"Не получилось закрыть {title}.")
    log.info("отправлено WM_CLOSE окон: %s", posted)
    return Result(True, f"Закрываю {title}.")


def _known_folder_path(name: str) -> Path:
    """Путь системной папки через SHGetKnownFolderPath."""
    folder_id = _FOLDER_IDS[name]
    guid = _GUID.from_buffer_copy(uuid.UUID(folder_id).bytes_le)
    pointer = ctypes.c_wchar_p()
    hr = _shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(pointer))
    if hr != 0:
        raise OSError(f"SHGetKnownFolderPath: {hr & 0xFFFFFFFF:#x}")
    try:
        value = pointer.value or ""
    finally:
        _ole32.CoTaskMemFree(ctypes.cast(pointer, ctypes.c_void_p))
    if not value:
        raise OSError("SHGetKnownFolderPath вернул пустой путь")
    return Path(value)


def open_folder(name: str) -> Result:
    """Открывает одну из разрешённых системных папок; произвольный путь не принимается."""
    if not isinstance(name, str) or name not in _FOLDER_IDS:
        return Result(False, "Не понял, какую папку открыть.")
    try:
        path = _known_folder_path(name)
        if name == "jarvis_screenshots":
            path = path / "Jarvis"
            path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))
    except Exception as exc:
        log.warning("не удалось открыть папку: %s", type(exc).__name__)
        return Result(False, "Не получилось открыть папку.")
    log.info("открыта системная папка")
    return Result(True, f"Открываю {_FOLDER_TITLES[name]}.")
