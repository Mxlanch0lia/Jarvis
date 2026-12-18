"""Система: буфер обмена, PowerShell, сведения о системе, питание и процессы.

Опасные действия (чтение буфера, команда PowerShell, сон, выключение, перезагрузка)
возвращают Prepared и выполняются только после «да» пользователя.
"""

from __future__ import annotations

import ctypes
import logging
import re
import subprocess
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from jarvis import policy
from jarvis.core import CONFIRM, SAFE, Prepared, Result, Tool

log = logging.getLogger(__name__)

MAX_COMMAND = 1500
MAX_OUTPUT = 8000
MAX_CLIPBOARD = 10000
PS_TIMEOUT = 60.0

# --- буфер обмена (Windows API) ---------------------------------------------

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_powrprof = ctypes.WinDLL("powrprof", use_last_error=True)

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.argtypes = []
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.argtypes = []
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
_user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE
_user32.LockWorkStation.argtypes = []
_user32.LockWorkStation.restype = wintypes.BOOL

_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HANDLE
_kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
_kernel32.GlobalFree.restype = wintypes.HANDLE

_powrprof.SetSuspendState.argtypes = [wintypes.BOOLEAN, wintypes.BOOLEAN, wintypes.BOOLEAN]
_powrprof.SetSuspendState.restype = wintypes.BOOLEAN


def _clipboard_read() -> str:
    """Прочитать текст CF_UNICODETEXT; пустая строка, если текста нет."""
    opened = False
    for _ in range(10):
        if _user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.05)
    if not opened:
        raise OSError("буфер обмена занят")
    try:
        if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        pointer = _kernel32.GlobalLock(handle)
        if not pointer:
            return ""
        try:
            return ctypes.wstring_at(pointer)
        finally:
            _kernel32.GlobalUnlock(handle)
    finally:
        _user32.CloseClipboard()


def _clipboard_write(text: str) -> None:
    """Записать текст в буфер обмена как CF_UNICODETEXT."""
    data = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(data)
    opened = False
    for _ in range(10):
        if _user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.05)
    if not opened:
        raise OSError("буфер обмена занят")
    try:
        if not _user32.EmptyClipboard():
            raise OSError("не удалось очистить буфер обмена")
        handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
        if not handle:
            raise OSError("не хватило памяти")
        pointer = _kernel32.GlobalLock(handle)
        if not pointer:
            _kernel32.GlobalFree(handle)
            raise OSError("не удалось получить доступ к памяти")
        try:
            ctypes.memmove(pointer, data, size)
        finally:
            _kernel32.GlobalUnlock(handle)
        if not _user32.SetClipboardData(CF_UNICODETEXT, handle):
            _kernel32.GlobalFree(handle)
            raise OSError("не удалось записать буфер обмена")
    finally:
        _user32.CloseClipboard()


def clipboard_get() -> Prepared:
    """Чтение буфера всегда требует подтверждения: там бывают пароли."""
    def commit() -> Result:
        try:
            value = _clipboard_read()
        except Exception:
            log.warning("не удалось прочитать буфер обмена")
            return Result(False, "Не получилось прочитать буфер обмена.")
        log.info("буфер обмена прочитан")
        if not value:
            return Result(True, "Буфер обмена пуст или там не текст.")
        if len(value) > MAX_CLIPBOARD:
            value = value[:MAX_CLIPBOARD] + f"\n\nТекст обрезан: показаны первые {MAX_CLIPBOARD} знаков."
        return Result(True, value)

    return Prepared("Прочитать буфер обмена?", commit, details="В буфере обмена могут быть пароли.", kind=policy.SECRET)


def clipboard_set(text: str) -> Result:
    if not isinstance(text, str):
        return Result(False, "Не понял текст для буфера обмена.")
    try:
        _clipboard_write(text)
    except Exception:
        log.warning("не удалось записать буфер обмена")
        return Result(False, "Не получилось записать в буфер обмена.")
    log.info("буфер обмена записан")
    return Result(True, "Очистил буфер обмена." if not text else "Скопировал в буфер обмена.")


# --- PowerShell: проверка команды -------------------------------------------

# Список ниже — лишь страховка от явных попыток обмана. Главная защита — обязательный
# вопрос «Выполнить команду: ...?» и явное «да» пользователя перед запуском.

_ENCODED = re.compile(r"(?:^|[\s;&|(])[-/]e(?:n(?:c[a-z]*)?)?(?=\s|$|[;&|)])")
_IEX = re.compile(r"(?<![\w.-])i(?:ex|nvoke-expression)(?![\w.-])")
_DOWNLOAD = re.compile(
    r"(?<![\w-])(?:invoke-webrequest|iwr|curl|wget|start-bitstransfer|downloadstring|downloadfile|"
    r"net\.webclient|webclient|bitsadmin|certutil)(?![\w-])"
)
_EXECUTE = re.compile(
    r"(?<![\w-])(?:iex|invoke-expression|start-process|saps|mshta|rundll32|regsvr32|wscript|cscript)(?![\w-])"
    r"|\|\s*(?:powershell|pwsh|cmd(?:\.exe)?|bash|sh|wscript|cscript|mshta)(?![\w-])"
    r"|(?:^|[;&|(]\s*)(?:\.\\|[a-z]:\\|\\\\)[^\s;|&]+\.(?:exe|bat|cmd|ps1|vbs|js|msi|hta|scr)(?![\w-])"
    r"|&&\s*[^\s;|&]+"
)
_DEFENSE = re.compile(
    r"(?<![\w-])(?:set-mppreference|add-mppreference)(?![\w-])"
    r"|(?<![\w-])disable[a-z]*(?:antispyware|realtimemonitoring|behaviormonitoring|ioavprotection|"
    r"scriptscanning|removabledrivescanning|blockatfirstsight|monitoring|scanning|protection|firewall|defender)(?![\w-])"
    r"|(?<![\w-])disable-netfirewallrule(?![\w-])"
    r"|set-netfirewallprofile[^;|&\n]*-enabled\s*[:=]?\s*(?:false|0|\$false)(?![\w-])"
    r"|netsh[^;|&\n]*(?:adv)?firewall[^;|&\n]*(?:state\s+off|state\s+0|opmode\s+disable|mode\s+disable)"
    r"|(?:stop-service|set-service|sc(?:\.exe)?)\s+[^;|&\n]*\b(?:windefend|mpssvc|sense|wscsvc|"
    r"securityhealthservice|eventlog)\b"
    r"|(?:disable|uninstall|remove)[\w-]*\s+[^;|&\n]*windows-defender"
    r"|reg\s+(?:add|delete)\s+[^;|&\n]*(?:windows defender|disableantispyware|disablerealtimemonitoring|"
    r"disablebehaviormonitoring)"
    r"|mpcmdrun(?:\.exe)?\s+[^;|&\n]*-removedefinitions"
)
_DISKS = re.compile(
    r"(?<![\w-])(?:format-volume|format\.com|diskpart|bcdedit|vssadmin|clear-disk|initialize-disk|"
    r"remove-partition|new-partition|resize-partition)(?![\w-])"
    r"|(?<![\w-])format\s+[a-z]:"
)
_REMOVE_VERB = re.compile(r"(?<![\w-])(?:remove-item|ri|rm|del|erase|rd|rmdir)(?![\w-])")
_RECURSE_FLAG = re.compile(r"(?:^|\s)(?:-(?:r|re|rec|recu|recur|recurs|recurse|rf)|/s)(?=\s|$|[;&|)])")
_ROOT_TARGET = re.compile(
    r"(?:^|[\s'(=])(?:[a-z]:(?:[\\/](?:\*)?)?)(?=$|[\s'),;&|*])"
    r"|(?:^|[\s'(=])(?:[a-z]:[\\/]users[\\/][^\\/\s')]+[\\/]?(?:\*)?)(?=$|[\s'),;&|*])"
    r"|\$env:(?:userprofile|homepath|homedrive|systemdrive|systemroot|windir)(?:[\\/]\*?)?(?=$|[\s),;&|])"
    r"|%userprofile%|%systemdrive%|%windir%"
    r"|\$home(?:[\\/]\*?)?(?=$|[\s),;&|])"
    r"|(?:^|[\s'(=])~(?:[\\/]\*?)?(?=$|[\s),;&|])"
    r"|(?:^|[\s'(=])[\\/](?=$|[\s*])"
)
_CREDS = re.compile(
    r"(?<![\w-])(?:cmdkey|vaultcmd|get-storedcredential|credentialmanager|get-secret|get-secretinfo)(?![\w-])"
    r"|credential[ -]?manager|windows credentials"
    r"|microsoft[\\/]+credentials"
    r"|\b(?:login data|cookies)\b"
    r"|\.ssh\b"
    r"|\bid_rsa"
)
_LOGS = re.compile(
    r"\bwevtutil(?:\.exe)?\b[^;|&\n]*\b(?:cl|clear-log)\b"
    r"|\bwevtutil(?:\.exe)?\b[^;|&\n]*(?:/e:false|/enabled:false|/e:0)\b"
    r"|\b(?:clear-eventlog|remove-eventlog)\b"
    r"|\bauditpol(?:\.exe)?\b[^;|&\n]*(?:/clear|/remove|/success:disable|/failure:disable|/set[^;|&\n]*disable)"
)
_RUNAS = re.compile(
    r"(?<![\w-])runas(?:\.exe)?(?![\w-])"
    r"|(?<![\w-])-v(?:erb)?\s*:?\s*runas\b"
    r"|(?<![\w-])sudo(?:\.exe)?(?![\w-])"
)
_SHORTEN = re.compile(r"[\"'^]")


def _plain_command(command: str) -> str:
    """Нижний регистр без обратных апострофов, кавычек и склейки «+»."""
    text = command.casefold().replace("`", "")
    text = _SHORTEN.sub("", text)
    text = re.sub(r"\s*\+\s*", "", text)
    return text.replace("\u00a0", " ")


def refuse_reason(command: str) -> str | None:
    """Вернуть причину отказа без вопроса или None, если команду можно предлагать."""
    if not isinstance(command, str) or not command.strip():
        return "Пустая команда."
    plain = _plain_command(command)

    if _ENCODED.search(plain):
        return "Закодированные команды (-EncodedCommand) запрещены."
    if _IEX.search(plain):
        return "Выполнение текста как кода (Invoke-Expression/iex) запрещено."
    if _DOWNLOAD.search(plain) and _EXECUTE.search(plain):
        return "Скачивание и запуск в одной команде запрещены."
    if _DEFENSE.search(plain):
        return "Отключение защиты Windows запрещено."
    if _DISKS.search(plain):
        return "Команды форматирования и работы с дисками и загрузчиком запрещены."
    for segment in re.split(r"[;\n]|&&|\|\|", plain):
        if _REMOVE_VERB.search(segment) and _RECURSE_FLAG.search(segment) and _ROOT_TARGET.search(segment):
            return "Рекурсивное удаление корня диска или домашней папки запрещено."
    if _CREDS.search(plain):
        return "Чтение паролей, Credential Manager, cookies и ключей SSH запрещено."
    if _LOGS.search(plain):
        return "Отключение или очистка журналов запрещены."
    if _RUNAS.search(plain):
        return "Запуск с повышением прав (RunAs) запрещён."
    return None


class _CommandTimeout(Exception):
    def __init__(self, output: str) -> None:
        super().__init__("таймаут")
        self.output = output


def _kill_tree(proc: Any) -> None:
    pid = getattr(proc, "pid", None)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if pid:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                creationflags=flags,
                timeout=10,
                check=False,
            )
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


def _run_powershell_command(command: str, timeout: float = PS_TIMEOUT) -> tuple[int, str]:
    """Запуск PowerShell с UTF-8 выводом; по таймауту завершает дерево процессов."""
    wrapped = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "$OutputEncoding=[Text.Encoding]::UTF8; " + command
    )
    proc = subprocess.Popen(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", wrapped],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        raw, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            raw, _ = proc.communicate(timeout=5)
        except Exception:
            raw = b""
        raise _CommandTimeout(_decode_output(raw))
    return int(proc.returncode or 0), _decode_output(raw)


def _decode_output(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8-sig", errors="replace")
    return str(raw)


def _format_output(code: int, output: str) -> str:
    text = (output or "").replace("\r\n", "\n").rstrip("\n")
    truncated = len(text) > MAX_OUTPUT
    if truncated:
        text = text[:MAX_OUTPUT]
    if not text.strip():
        speech = f"Код возврата: {code}. Вывода нет."
    else:
        speech = f"Код возврата: {code}.\n{text}"
    if truncated:
        speech += f"\n[Вывод обрезан: показаны первые {MAX_OUTPUT} знаков.]"
    return speech


def run_powershell(command: str, purpose: str) -> Prepared | Result:
    if not isinstance(command, str) or not command.strip():
        return Result(False, "Пустая команда.")
    if len(command) > MAX_COMMAND:
        return Result(False, f"Команда слишком длинная: максимум {MAX_COMMAND} знаков.")
    if not isinstance(purpose, str) or not purpose.strip():
        return Result(False, "Не понял, зачем выполнять команду.")
    reason = refuse_reason(command)
    if reason is not None:
        log.info("команда PowerShell отклонена правилом безопасности")
        return Result(False, reason)
    shown = " ".join(purpose.split())
    if len(shown) > 200:
        shown = shown[:197] + "..."
    question = f"Выполнить команду: {shown}? Её текст на экране."

    def commit() -> Result:
        try:
            code, output = _run_powershell_command(command)
        except _CommandTimeout as exc:
            log.warning("команда PowerShell остановлена по времени")
            speech = f"Команда не завершилась за {int(PS_TIMEOUT)} секунд, я её остановил."
            partial = (exc.output or "").replace("\r\n", "\n").rstrip("\n")
            if partial.strip():
                speech += "\n" + partial[:MAX_OUTPUT]
            return Result(False, speech)
        except Exception:
            log.warning("не удалось запустить PowerShell")
            return Result(False, "Не получилось выполнить команду.")
        log.info("команда PowerShell выполнена, код возврата %s", code)
        return Result(code == 0, _format_output(code, output))

    return Prepared(question, commit, details=command, kind=policy.kind_of_command(command))


# --- сведения о системе ------------------------------------------------------

@dataclass(frozen=True)
class DiskInfo:
    mount: str
    free: float
    total: float


@dataclass(frozen=True)
class SystemInfo:
    windows: str
    cpu: str
    cpu_cores: int
    cpu_percent: float
    memory_used: int
    memory_total: int
    disks: tuple[DiskInfo, ...]
    battery_percent: float | None
    battery_plugged: bool | None
    uptime_seconds: float


def _fmt_size(size: float) -> str:
    value = float(size)
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if value < 1024 or unit == "ТБ":
            if unit == "Б":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} ТБ"


def _fmt_duration(seconds: float) -> str:
    total = int(max(0.0, seconds))
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60
    parts: list[str] = []
    if days:
        parts.append(f"{days} д")
    if hours:
        parts.append(f"{hours} ч")
    if minutes or not parts:
        parts.append(f"{minutes} мин")
    return " ".join(parts)


def _cpu_name() -> str:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            text = " ".join(str(value).split())
            if text:
                return text
    except Exception:
        pass
    import platform

    return platform.processor() or "неизвестно"


def _collect_system_info() -> SystemInfo:
    import platform

    import psutil

    try:
        release, version, _, _ = platform.win32_ver()
        windows_text = f"Windows {release} ({version})".strip()
        if not release:
            windows_text = f"Windows {platform.release()}"
    except Exception:
        windows_text = f"{platform.system()} {platform.release()}".strip()
    cores = int(psutil.cpu_count(logical=True) or 0)
    cpu_percent = float(psutil.cpu_percent(interval=0.1))
    memory = psutil.virtual_memory()
    disks: list[DiskInfo] = []
    for part in psutil.disk_partitions(all=False):
        opts = (part.opts or "").lower()
        if not part.fstype or "cdrom" in opts:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (OSError, PermissionError):
            continue
        disks.append(DiskInfo(part.mountpoint, float(usage.free), float(usage.total)))
    battery = psutil.sensors_battery()
    if battery is None:
        battery_percent: float | None = None
        battery_plugged: bool | None = None
    else:
        battery_percent = float(battery.percent)
        battery_plugged = bool(battery.power_plugged)
    try:
        uptime = max(0.0, time.time() - float(psutil.boot_time()))
    except Exception:
        uptime = 0.0
    return SystemInfo(
        windows=windows_text,
        cpu=_cpu_name(),
        cpu_cores=cores,
        cpu_percent=cpu_percent,
        memory_used=int(memory.total - memory.available),
        memory_total=int(memory.total),
        disks=tuple(disks),
        battery_percent=battery_percent,
        battery_plugged=battery_plugged,
        uptime_seconds=uptime,
    )


def format_system_info(info: SystemInfo) -> str:
    lines = [f"Система: {info.windows}."]
    cpu = info.cpu or "неизвестно"
    cores = f", {info.cpu_cores} логических ядер" if info.cpu_cores else ""
    lines.append(f"Процессор: {cpu}{cores}, загрузка {info.cpu_percent:.0f}%.")
    lines.append(
        f"Память: занято {_fmt_size(info.memory_used)} из {_fmt_size(info.memory_total)}."
    )
    if info.disks:
        parts = [
            f"{disk.mount} свободно {_fmt_size(disk.free)} из {_fmt_size(disk.total)}"
            for disk in info.disks[:8]
        ]
        lines.append("Диски: " + "; ".join(parts) + ".")
        if len(info.disks) > 8:
            lines.append("Список дисков обрезан: показаны первые 8.")
    else:
        lines.append("Диски: сведения недоступны.")
    if info.battery_percent is None:
        lines.append("Батарея: не найдена.")
    else:
        state = "подключено к сети" if info.battery_plugged else "работает от батареи"
        lines.append(f"Батарея: {info.battery_percent:.0f}%, {state}.")
    lines.append(f"Время работы: {_fmt_duration(info.uptime_seconds)}.")
    return "\n".join(lines)


def system_info() -> Result:
    try:
        info = _collect_system_info()
    except Exception:
        log.warning("не удалось получить сведения о системе")
        return Result(False, "Не получилось получить сведения о системе.")
    log.info("сведения о системе получены")
    return Result(True, format_system_info(info))


# --- питание -----------------------------------------------------------------

def _lock_workstation() -> bool:
    return bool(_user32.LockWorkStation())


def _sleep_computer() -> bool:
    return bool(_powrprof.SetSuspendState(False, True, False))


def _run_shutdown(args: list[str]) -> int:
    completed = subprocess.run(
        ["shutdown.exe", *args],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=15,
        check=False,
    )
    return int(completed.returncode or 0)


_POWER_ACTIONS = ("lock", "sleep", "shutdown", "restart", "cancel_shutdown")


def power(action: str) -> Prepared | Result:
    if not isinstance(action, str) or action not in _POWER_ACTIONS:
        return Result(False, "Не понял действие с питанием.")
    if action == "lock":
        try:
            ok = _lock_workstation()
        except Exception:
            ok = False
        log.info("блокировка экрана" if ok else "не удалось заблокировать экран")
        if ok:
            return Result(True, "Блокирую экран.")
        return Result(False, "Не получилось заблокировать экран.")
    if action == "cancel_shutdown":
        try:
            code = _run_shutdown(["/a"])
        except Exception:
            code = -1
        if code == 0:
            log.info("отмена завершения работы")
            return Result(True, "Отменил завершение работы.")
        return Result(False, "Не получилось отменить: выключение или перезагрузка не запланированы.")
    if action == "sleep":
        def commit_sleep() -> Result:
            try:
                ok = _sleep_computer()
            except Exception:
                ok = False
            if not ok:
                log.warning("не удалось перевести компьютер в спящий режим")
                return Result(False, "Не получилось перевести компьютер в спящий режим.")
            log.info("перевод в спящий режим")
            return Result(True, "Перевожу в спящий режим.")

        return Prepared("Перевести компьютер в спящий режим?", commit_sleep, kind=policy.SYSTEM)

    if action == "shutdown":
        question = "Выключить компьютер через 30 секунд?"
        args = ["/s", "/t", "30"]
        done = "Выключаю компьютер через 30 секунд. Отменить можно командой отмены выключения."
        fail = "Не получилось запланировать выключение."
        log_text = "запланировано выключение"
    else:
        question = "Перезагрузить компьютер через 30 секунд?"
        args = ["/r", "/t", "30"]
        done = "Перезагружаю компьютер через 30 секунд. Отменить можно командой отмены выключения."
        fail = "Не получилось запланировать перезагрузку."
        log_text = "запланирована перезагрузка"

    def commit_off() -> Result:
        try:
            code = _run_shutdown(args)
        except Exception:
            code = -1
        if code != 0:
            log.warning("не удалось запланировать завершение работы")
            return Result(False, fail)
        log.info(log_text)
        return Result(True, done)

    # Отсрочка 30 секунд, её можно отменить.
    return Prepared(question, commit_off, details="shutdown.exe " + " ".join(args), kind=policy.SYSTEM)


# --- процессы ----------------------------------------------------------------

@dataclass(frozen=True)
class ProcessStat:
    name: str
    memory: int  # байт
    cpu: float  # проценты


def _clean_process_name(name: str) -> str:
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    return base or "неизвестно"


def _collect_processes() -> list[ProcessStat]:
    import psutil

    processes: list[tuple[Any, str]] = []
    for proc in psutil.process_iter(["name", "pid"]):
        try:
            if proc.info.get("pid") == 0:
                continue  # System Idle Process — не нагрузка
            name = _clean_process_name(proc.info.get("name") or proc.name())
        except Exception:
            continue
        processes.append((proc, name))
    for proc, _name in processes:
        try:
            proc.cpu_percent(None)  # первый замер для расчёта загрузки
        except Exception:
            pass
    if processes:
        time.sleep(0.1)
    totals: dict[str, list[float]] = {}
    for proc, name in processes:
        try:
            memory = int(proc.memory_info().rss)
        except Exception:
            memory = 0
        try:
            cpu = float(proc.cpu_percent(None))
        except Exception:
            cpu = 0.0
        bucket = totals.setdefault(name, [0.0, 0.0])
        bucket[0] += memory
        bucket[1] += cpu
    return [ProcessStat(name, int(values[0]), float(values[1])) for name, values in totals.items()]


def format_top_processes(stats: list[ProcessStat], limit: int = 10) -> str:
    if not stats:
        return "Не удалось получить список процессов."
    by_memory = sorted(
        (item for item in stats if item.memory > 0),
        key=lambda item: (-item.memory, item.name.casefold()),
    )[:limit]
    by_cpu = sorted(
        (item for item in stats if item.cpu > 0),
        key=lambda item: (-item.cpu, item.name.casefold()),
    )[:limit]
    lines: list[str] = []
    if by_memory:
        lines.append(f"Топ-{limit} по памяти:")
        for index, item in enumerate(by_memory, 1):
            lines.append(f"{index}. {item.name} — {_fmt_size(item.memory)}")
    if by_cpu:
        lines.append(f"Топ-{limit} по процессору:")
        for index, item in enumerate(by_cpu, 1):
            lines.append(f"{index}. {item.name} — {item.cpu:.1f}%")
    if not lines:
        return "Сейчас нет активных процессов для показа."
    if len(stats) > limit:
        lines.append(f"Всего процессов: {len(stats)}, список обрезан до {limit} самых тяжёлых.")
    return "\n".join(lines)


def top_processes() -> Result:
    try:
        stats = _collect_processes()
    except Exception:
        log.warning("не удалось получить список процессов")
        return Result(False, "Не получилось получить список процессов.")
    log.info("список процессов получен")
    return Result(True, format_top_processes(stats))


# --- регистрация -------------------------------------------------------------

def tools() -> list[Tool]:
    """Инструменты управления буфером обмена, PowerShell, системой и питанием."""
    return [
        Tool(
            name="clipboard_get",
            description=(
                "Прочитать текст из буфера обмена. Всегда спрашивает подтверждение, потому что в буфере "
                "могут быть пароли. Используй только по явной просьбе пользователя показать, что скопировано."
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            func=clipboard_get,
            risk=CONFIRM,
            two_step=True,
        ),
        Tool(
            name="clipboard_set",
            description=(
                "Скопировать текст в буфер обмена; выполняется сразу. Используй, когда пользователь просит "
                "скопировать текст или очистить буфер (пустая строка очищает)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Текст, который нужно скопировать; пусто — очистить."},
                },
                "required": ["text"],
            },
            func=clipboard_set,
            risk=SAFE,
        ),
        Tool(
            name="run_powershell",
            description=(
                "Выполнить команду PowerShell. Всегда спрашивает подтверждение и показывает пользователю полный "
                "текст команды. Используй только когда без PowerShell задачу не решить; сначала проверь "
                "сведения через system_info или файлы через list_folder. Опасные команды (кодированные, "
                "Invoke-Expression, скачивание с запуском, отключение защиты, диски, удаление корня, пароли, "
                "журналы, RunAs) отклоняются без вопроса."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Команда PowerShell целиком, не длиннее 1500 знаков.",
                    },
                    "purpose": {
                        "type": "string",
                        "description": "Короткое объяснение для пользователя, зачем эта команда.",
                    },
                },
                "required": ["command", "purpose"],
            },
            func=run_powershell,
            risk=CONFIRM,
            two_step=True,
        ),
        Tool(
            name="system_info",
            description=(
                "Сообщить сведения о компьютере: версия Windows, процессор, занятая и общая память, свободное "
                "место на дисках, батарея и время работы. Выполняется сразу; используй перед вопросами о "
                "производительности или нехватке места."
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            func=system_info,
            risk=SAFE,
        ),
        Tool(
            name="power",
            description=(
                "Управление питанием: lock — заблокировать экран, cancel_shutdown — отменить запланированное "
                "завершение, оба сразу; sleep, shutdown и restart — только после подтверждения, выключение и "
                "перезагрузка с отсрочкой 30 секунд."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["lock", "sleep", "shutdown", "restart", "cancel_shutdown"],
                        "description": "Действие: lock, sleep, shutdown, restart или cancel_shutdown.",
                    },
                },
                "required": ["action"],
            },
            func=power,
            risk=CONFIRM,
            two_step=True,
        ),
        Tool(
            name="top_processes",
            description=(
                "Показать 10 самых тяжёлых процессов по памяти и отдельно по процессору, только имена без путей. "
                "Используй, когда пользователь спрашивает, что нагружает компьютер; для общего состояния сначала "
                "можно вызвать system_info."
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            func=top_processes,
            risk=SAFE,
        ),
    ]
