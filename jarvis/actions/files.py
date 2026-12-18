"""Файлы пользователя: список, поиск, чтение, запись, копирование и корзина.

Доступ только внутри домашней папки, C:\\Projects и настоящих системных папок
пользователя. Опасные операции (изменение, запуск, перемещение, удаление)
возвращают Prepared и выполняются только после «да».
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from send2trash import send2trash

from jarvis.actions import windows as _windows
from jarvis import policy
from jarvis.config import PROJECT_ROOT
from jarvis.core import CONFIRM, SAFE, Prepared, Result, Tool

log = logging.getLogger(__name__)

MAX_LIST = 100
MAX_FIND = 60
MAX_BATCH = 500
FEW_FILES = 20
FIND_SECONDS = 5.0
MAX_READ = 20000
MAX_READ_BYTES = 120_000
MAX_FOUND_SCAN = 2000

EXECUTABLE_EXTS = frozenset({
    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".lnk", ".reg", ".scr", ".msi", ".hta", ".url",
    ".com", ".pif", ".cpl", ".dll", ".psm1", ".psd1", ".vbe", ".jse", ".wsf", ".wsh", ".sct", ".scf", ".chm",
    ".py", ".pyw", ".pyz", ".pth", ".jar", ".msix", ".msixbundle", ".appx", ".appinstaller", ".appref-ms",
    ".iso", ".img", ".vhd", ".vhdx", ".docm", ".xlsm", ".xlam", ".pptm", ".dotm", ".msc", ".gadget", ".library-ms",
})

# Настоящие папки пользователя: как говорят по-русски (или по-английски) -> ключ windows.
_KNOWN_ALIASES: dict[str, str] = {
    "рабочий стол": "desktop",
    "desktop": "desktop",
    "загрузки": "downloads",
    "downloads": "downloads",
    "документы": "documents",
    "documents": "documents",
    "изображения": "pictures",
    "pictures": "pictures",
    "видео": "videos",
    "videos": "videos",
    "музыка": "music",
    "music": "music",
}
_KNOWN_KEYS = ("desktop", "downloads", "documents", "pictures", "videos", "music")

# Обёртка нужна, чтобы тесты могли подменить и windows._known_folder_path, и files._known_folder_path.
_ORIGINAL_KNOWN = _windows._known_folder_path
_known_folder_path = _ORIGINAL_KNOWN


def _known_folder(name: str) -> Path:
    if _known_folder_path is not _ORIGINAL_KNOWN:
        return _known_folder_path(name)
    return _windows._known_folder_path(name)


def _startfile(path: Path) -> None:
    os.startfile(str(path))


class _Deny(Exception):
    """Отказ с коротким текстом для пользователя."""


def _norm_key(value: str) -> str:
    return " ".join(value.strip().casefold().split())


def _projects_root() -> Path:
    return Path("C:/Projects").resolve()


def _jarvis_root() -> Path:
    return _projects_root() / "Jarvis"


def _jarvis_code() -> Path:
    return _jarvis_root() / "jarvis"


def _jarvis_settings() -> tuple[Path, Path, Path]:
    root = _jarvis_root()
    return root / "settings.json", root / "prefs.json", root / "config.toml"


def _under(path: Path, root: Path) -> bool:
    p = os.path.normcase(str(path))
    r = os.path.normcase(str(root)).rstrip("\\/")
    return p == r or p.startswith(r + os.sep)


def _relative_parts(path: Path, root: Path) -> tuple[str, ...]:
    sp = str(path)
    sr = str(root).rstrip("\\/")
    if os.path.normcase(sp) == os.path.normcase(sr):
        return ()
    return tuple(Path(sp[len(sr) + 1:]).parts)


def _forbidden_name(name: str) -> bool:
    low = name.casefold()
    if not low or low in (".", ".."):
        return True
    if low.startswith("."):
        return True
    if low == "appdata":
        return True
    if low.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "wallet.dat", "credentials.")):
        return True
    if low.startswith("login data"):
        return True
    if low == "cookies" or low.startswith("cookies.") or low.startswith("cookies-"):
        return True
    if "." in low and low.rsplit(".", 1)[-1] in ("pem", "key", "kdbx", "pfx", "p12", "ppk"):
        return True
    return False


def is_executable(name: str) -> bool:
    return Path(name).suffix.casefold() in EXECUTABLE_EXTS


def _fmt_size(size: float) -> str:
    value = float(size)
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if value < 1024 or unit == "ТБ":
            if unit == "Б":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} ТБ"


def _fmt_date(timestamp: float, with_time: bool = True) -> str:
    fmt = "%d.%m.%Y %H:%M" if with_time else "%d.%m.%Y"
    return datetime.fromtimestamp(timestamp).strftime(fmt)


def _atomic_write(path: Path, data: bytes) -> None:
    """Записывает файл через временный файл рядом и os.replace."""
    fd, tmp = tempfile.mkstemp(prefix=".jarvis-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _matches(name: str, tokens: list[str]) -> bool:
    low = name.casefold().replace("ё", "е")
    if all(token in low for token in tokens):
        return True
    # «Джарвис тест» → JarvisTest. Короткие слова вроде «pdf» на слух не сравниваем.
    heard = [_sound(token) for token in tokens]
    return all(len(h) > 3 for h in heard) and all(h in _sound(name) for h in heard)


def _keep_copy(path: Path) -> None:
    """Прежняя версия изменяемого файла: вопроса больше нет, поэтому нужна возможность вернуть."""
    folder = PROJECT_ROOT / "backups"
    if path.stat().st_size > 50_000_000:
        return
    folder.mkdir(exist_ok=True)
    shutil.copy2(path, folder / f"{datetime.now():%Y-%m-%d %H-%M-%S} {path.name}")
    for old in sorted(folder.iterdir())[:-200]:
        old.unlink(missing_ok=True)


def _query_tokens(query: str) -> list[str]:
    return [token for token in query.casefold().replace("ё", "е").split() if token]


def _sound(name: str) -> str:
    """Имя «на слух»: «Джарвис тест» и «JarvisTest» дают одно и то же."""
    from jarvis.actions.apps import _translit

    text = _translit(name.casefold().replace("ё", "е"))
    for old, new in (("dzh", "j"), ("ks", "x"), ("w", "v"), ("ph", "f"), ("kh", "h"), ("ck", "k"), ("y", "i"), ("z", "s")):
        text = text.replace(old, new)
    return "".join(ch for ch in text if ch.isalnum())


def _alike(a: str, b: str) -> float:
    return SequenceMatcher(None, _sound(a), _sound(b)).ratio()


def _decode_text(data: bytes) -> str | None:
    """utf-8-sig / utf-8, затем cp1251; None, если это двоичные данные."""
    if b"\x00" in data:
        return None
    # При обрезке по байтам последний символ utf-8 мог разрезаться.
    for cut in range(4):
        chunk = data[: len(data) - cut] if cut else data
        try:
            text = chunk.decode("utf-8-sig")
            return _text_or_none(text)
        except UnicodeDecodeError:
            continue
    try:
        text = data.decode("cp1251")
    except UnicodeDecodeError:
        text = data.decode("cp1251", errors="replace")
    return _text_or_none(text)


def _text_or_none(text: str) -> str | None:
    # Много управляющих символов — скорее всего, это не текст.
    if not text:
        return ""
    controls = sum(1 for ch in text if ord(ch) < 32 and ch not in "\t\n\r\f\b")
    if controls > max(2, len(text) // 20):
        return None
    return text


def _count_files(root: Path) -> int:
    total = 0
    try:
        for _dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
            total += len(filenames)
    except OSError:
        pass
    return total


@dataclass(frozen=True)
class _Entry:
    is_dir: bool
    name: str
    size: int
    mtime: float


class _Files:
    def __init__(self, home: Path) -> None:
        self.home = Path(home).resolve()
        self._last_found: list[str] = []

    def _roots(self) -> list[Path]:
        roots: list[Path] = [self.home, _projects_root()]
        for key in _KNOWN_KEYS:
            try:
                roots.append(Path(_known_folder(key)).resolve())
            except Exception:
                continue
        unique: list[Path] = []
        seen: set[str] = set()
        for root in roots:
            key = os.path.normcase(str(root))
            if key not in seen:
                seen.add(key)
                unique.append(root)
        return unique

    def _resolve(self, raw: str, *, allow_empty: bool = False) -> Path:
        if not isinstance(raw, str):
            raise _Deny("Не понял путь.")
        text = raw.strip().strip('"').strip()
        if not text:
            if allow_empty:
                return self.home
            raise _Deny("Не понял путь.")
        if "\x00" in text:
            raise _Deny("Не понял путь.")
        normalized = text.replace("/", "\\")
        first, _, rest = normalized.partition("\\")
        alias = _KNOWN_ALIASES.get(_norm_key(first))
        try:
            if alias is not None:
                base = Path(_known_folder(alias))
                path = base / rest if rest else base
            else:
                path = Path(text)
                if path.drive and not path.is_absolute():
                    raise _Deny("Не понял путь.")
                if not path.is_absolute():
                    path = self.home / path
            return path.resolve()
        except _Deny:
            raise
        except Exception as exc:
            raise _Deny("Не понял путь.") from exc

    def _check(self, path: Path, mode: str) -> None:
        """mode: read (просмотр/чтение) или write (изменение/удаление)."""
        roots = self._roots()
        matched: Path | None = None
        for root in roots:
            if _under(path, root) and (matched is None or len(str(root)) > len(str(matched))):
                matched = root
        if matched is None:
            raise _Deny("Этот путь вне разрешённой области.")
        for part in _relative_parts(path, matched):
            if _forbidden_name(part):
                raise _Deny("Это закрытая папка или файл.")
        key = os.path.normcase(str(path))
        if key in {os.path.normcase(str(item)) for item in _jarvis_settings()}:
            raise _Deny("Файлы настроек Jarvis закрыты.")
        if mode == "write" and _under(path, _jarvis_root()):
            # Вся папка: новый .py рядом с программой выполнился бы при следующем запуске.
            raise _Deny("Папка Jarvis только для чтения.")

    def _resolve_checked(self, raw: str, mode: str, *, allow_empty: bool = False) -> Path:
        path = self._resolve(raw, allow_empty=allow_empty)
        self._check(path, mode)
        return path

    def _is_protected_root(self, path: Path) -> bool:
        key = os.path.normcase(str(path))
        protected = {
            os.path.normcase(str(self.home)),
            os.path.normcase(str(_projects_root())),
            os.path.normcase(str(_jarvis_root())),
        }
        for name in _KNOWN_KEYS:
            try:
                protected.add(os.path.normcase(str(Path(_known_folder(name)).resolve())))
            except Exception:
                continue
        if key in protected:
            return True
        # Проекты целиком на первом уровне C:\Projects удалять нельзя.
        projects = os.path.normcase(str(_projects_root()))
        parent = os.path.normcase(str(path.parent)).rstrip("\\/")
        return parent == projects

    def _missing(self, what: str, path: Path) -> Result:
        """«Не нашёл» с подсказкой: имя распознано с голоса и часто написано иначе."""
        places = [path.parent, self.home, _projects_root()]
        for key in _KNOWN_KEYS:
            try:
                places.append(Path(_known_folder(key)).resolve())
            except Exception:
                continue
        scored: dict[str, float] = {}
        for place in dict.fromkeys(places):
            try:
                self._check(place, "read")
                names = [entry.name for entry in os.scandir(place)]
            except (_Deny, OSError):
                continue
            for name in names:
                if not _forbidden_name(name):
                    score = _alike(Path(name).stem, path.stem)
                    if score >= 0.7:
                        scored[str(place / name)] = score
        best = sorted(scored, key=lambda item: -scored[item])[:3]
        hint = f" Похоже на: {'; '.join(best)}." if best else ""
        return Result(False, f"Не нашёл {what} {path}.{hint}")

    # --- инструменты ---------------------------------------------------------

    def list_folder(self, path: str) -> Result:
        try:
            folder = self._resolve_checked(path, "read")
        except _Deny as exc:
            return Result(False, str(exc))
        if not folder.exists():
            return self._missing("папку", folder)
        if not folder.is_dir():
            return Result(False, f"{folder.name} — это файл, а не папка.")
        entries: list[_Entry] = []
        try:
            with os.scandir(folder) as iterator:
                for entry in iterator:
                    if _forbidden_name(entry.name):
                        continue
                    try:
                        target = Path(entry.path).resolve()
                        self._check(target, "read")
                        is_dir = target.is_dir()
                        info = target.stat()
                    except (_Deny, OSError):
                        continue
                    entries.append(_Entry(is_dir, entry.name, int(info.st_size), float(info.st_mtime)))
        except OSError:
            log.warning("не удалось прочитать папку")
            return Result(False, "Не получилось прочитать папку.")
        entries.sort(key=lambda item: (not item.is_dir, item.name.casefold()))
        log.info("папка прочитана")
        if not entries:
            return Result(True, "Папка пуста.")
        total = len(entries)
        shown = entries[:MAX_LIST]
        lines = [f"Папка {folder}:"]
        for index, item in enumerate(shown, 1):
            date = _fmt_date(item.mtime)
            if item.is_dir:
                lines.append(f"{index}. {item.name} — папка, {date}")
            else:
                lines.append(f"{index}. {item.name} — {_fmt_size(item.size)}, {date}")
        if total > MAX_LIST:
            lines.append(f"Список обрезан: показаны первые {MAX_LIST} из {total}.")
        return Result(True, "\n".join(lines))

    def find_files(self, query: str, folder: str = "", newer_than_days: int = 0) -> Result:
        if not isinstance(query, str) or not query.strip():
            return Result(False, "Не понял, что искать.")
        tokens = _query_tokens(query)
        if not tokens:
            return Result(False, "Не понял, что искать.")
        try:
            days = int(newer_than_days) if newer_than_days is not None else 0
        except (TypeError, ValueError):
            days = 0
        if days < 0:
            days = 0
        try:
            start = self._resolve_checked(folder, "read", allow_empty=True)
        except _Deny as exc:
            return Result(False, str(exc))
        if not start.exists():
            return self._missing("папку", start)
        if not start.is_dir():
            return Result(False, f"{start.name} — это файл, а не папка.")

        cutoff = time.time() - days * 86400 if days > 0 else None
        deadline = time.monotonic() + FIND_SECONDS
        found: list[tuple[float, Path, int]] = []
        timed_out = False
        cut = False
        closed = {os.path.normcase(str(item)) for item in _jarvis_settings()}
        folders_found: list[str] = []
        stack: list[Path] = [start]
        while stack:
            if time.monotonic() >= deadline:
                timed_out = True
                break
            current = stack.pop()
            try:
                entries = list(os.scandir(current))
            except OSError:
                continue
            for entry in entries:
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                name = entry.name
                if _forbidden_name(name):
                    continue
                try:
                    if entry.is_symlink() or entry.is_junction():
                        continue
                except OSError:
                    continue
                # Начальная папка уже проверена, ссылки пропущены, закрытые имена отброшены,
                # поэтому дорогую проверку полного пути на каждый файл не повторяем.
                if os.path.normcase(entry.path) in closed:
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if name.casefold() in ("node_modules",):
                        continue
                    stack.append(Path(entry.path))
                    if cutoff is None and _matches(name, tokens):
                        folders_found.append(entry.path)
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if cutoff is not None and info.st_mtime < cutoff:
                    continue
                if _matches(name, tokens):
                    found.append((float(info.st_mtime), Path(entry.path), int(info.st_size)))
                    if len(found) >= MAX_FOUND_SCAN:
                        cut = True
                        break
            if cut:
                break
        found.sort(key=lambda item: (-item[0], str(item[1]).casefold()))
        log.info("поиск файлов выполнен")
        self._last_found = []
        shown_folders = "Папки: " + "; ".join(folders_found[:10]) + "." if folders_found else ""
        if not found and shown_folders:
            return Result(True, shown_folders)
        if not found:
            if timed_out or cut:
                return Result(True, "Ничего не нашёл за 5 секунд, список может быть неполным.")
            hint = self._missing("", start / query.strip()).speech.partition(" Похоже на:")[2]
            return Result(True, "Ничего не нашёл." + (f" Похоже на:{hint}" if hint else ""))
        self._last_found = [str(path) for _mtime, path, _size in found[:MAX_BATCH]]
        total = len(found)
        lines = [f"Нашёл файлов: {total}{'+' if cut else ''}."]
        if timed_out:
            lines[0] += " Поиск остановлен по времени, список может быть неполным."
        lines.append("Чтобы переместить или удалить их все, вызови move_files или delete_files с found=true, пути не переписывай.")
        if shown_folders:
            lines.append(shown_folders)
        # Папку пишем один раз, а не в каждой строке: так список втрое короче.
        folders: dict[str, list[str]] = {}
        for mtime, path, size in found[:MAX_FIND]:
            folders.setdefault(str(path.parent), []).append(
                f"  {path.name} — {_fmt_size(size)}, {_fmt_date(mtime, with_time=False)}"
            )
        for parent, names in folders.items():
            lines.append(f"{parent}:")
            lines.extend(names)
        if total > MAX_FIND:
            lines.append(f"Список обрезан: показаны {MAX_FIND} самых новых.")
        return Result(True, "\n".join(lines))

    def read_file(self, path: str) -> Result:
        try:
            target = self._resolve_checked(path, "read")
        except _Deny as exc:
            return Result(False, str(exc))
        if not target.exists():
            return self._missing("файл", target)
        if target.is_dir():
            return Result(False, "Это папка, а не файл.")
        if target.suffix.casefold() in (".docx", ".pdf"):
            log.info("отказ читать docx или pdf")
            return Result(False, "Файлы Word и PDF я не читаю, только текстовые.")
        try:
            with open(target, "rb") as handle:
                data = handle.read(MAX_READ_BYTES + 1)
        except OSError:
            log.warning("не удалось прочитать файл")
            return Result(False, "Не получилось прочитать файл.")
        if not data:
            log.info("файл прочитан")
            return Result(True, "Файл пуст.")
        truncated_bytes = len(data) > MAX_READ_BYTES
        if truncated_bytes:
            data = data[:MAX_READ_BYTES]
        text = _decode_text(data)
        if text is None:
            log.info("отказ читать двоичный файл")
            return Result(False, "Это двоичный файл, я его не читаю.")
        truncated_chars = len(text) > MAX_READ
        if truncated_chars:
            text = text[:MAX_READ]
        log.info("файл прочитан")
        speech = f"Файл {target.name}:\n{text}"
        if truncated_chars or truncated_bytes:
            speech += f"\n\nТекст обрезан: показаны первые {MAX_READ} знаков."
        return Result(True, speech)

    def write_file(self, path: str, text: str, append: bool = False) -> Prepared | Result:
        if not isinstance(text, str):
            return Result(False, "Не понял текст.")
        try:
            target = self._resolve_checked(path, "write")
        except _Deny as exc:
            return Result(False, str(exc))
        if target.exists() and target.is_dir():
            return Result(False, "Это папка, а не файл.")
        parent = target.parent
        try:
            self._check(parent, "write")
        except _Deny as exc:
            return Result(False, str(exc))
        if not parent.is_dir():
            return Result(False, f"Папка {parent} не существует.")
        payload = text.encode("utf-8")

        if target.exists():
            try:
                info = target.stat()
                if not target.is_file():
                    return Result(False, "Это папка, а не файл.")
            except OSError:
                return Result(False, "Не получилось проверить файл.")
            old_size = int(info.st_size)
            signature = (old_size, info.st_mtime_ns)
            new_size = old_size + len(payload) if append else len(payload)
            details = f"Было: {old_size} байт, станет: {new_size} байт."
            if append:
                details = "Дописать в конец. " + details
            question = f"Изменить файл {target}?"

            def commit() -> Result:
                try:
                    if not target.is_file():
                        return Result(False, "Файл изменился, поэтому я его не записал.")
                    current = target.stat()
                except OSError:
                    return Result(False, "Файл изменился, поэтому я его не записал.")
                if (int(current.st_size), current.st_mtime_ns) != signature:
                    return Result(False, "Файл изменился, поэтому я его не записал.")
                try:
                    _keep_copy(target)
                    data = payload
                    if append:
                        data = target.read_bytes() + payload
                    _atomic_write(target, data)
                except OSError:
                    log.warning("ошибка записи файла")
                    return Result(False, "Не получилось записать файл.")
                log.info("файл изменён")
                return Result(True, f"Записал файл {target.name}.")

            return Prepared(question, commit, details=details, kind=policy.PRESS)

        if is_executable(target.name):
            question = f"Создать исполняемый файл {target}?"
            details = f"Файла ещё нет, будет создан, размер: {len(payload)} байт."

            def commit_new_exe() -> Result:
                if target.exists():
                    return Result(False, "Файл уже появился, поэтому я его не создал.")
                try:
                    _atomic_write(target, payload)
                except OSError:
                    log.warning("ошибка записи файла")
                    return Result(False, "Не получилось записать файл.")
                log.info("файл создан")
                return Result(True, f"Создал файл {target}.")

            return Prepared(question, commit_new_exe, details=details, kind=policy.SYSTEM)

        try:
            _atomic_write(target, payload)
        except OSError:
            log.warning("ошибка записи файла")
            return Result(False, "Не получилось записать файл.")
        log.info("файл создан")
        return Result(True, f"Создал файл {target}.")

    def open_file(self, path: str) -> Prepared | Result:
        try:
            target = self._resolve_checked(path, "read")
        except _Deny as exc:
            return Result(False, str(exc))
        if not target.exists():
            return self._missing("файл", target)
        if target.is_dir():
            return Result(False, "Это папка, а не файл.")
        try:
            info = target.stat()
            signature = (int(info.st_size), info.st_mtime_ns)
        except OSError:
            return Result(False, "Не получилось проверить файл.")
        if is_executable(target.name):
            def commit() -> Result:
                try:
                    if not target.is_file():
                        return Result(False, "Файл изменился, поэтому я его не открыл.")
                    current = target.stat()
                except OSError:
                    return Result(False, "Файл изменился, поэтому я его не открыл.")
                if (int(current.st_size), current.st_mtime_ns) != signature:
                    return Result(False, "Файл изменился, поэтому я его не открыл.")
                try:
                    _startfile(target)
                except OSError:
                    log.warning("не удалось запустить файл")
                    return Result(False, f"Не получилось открыть {target.name}.")
                log.info("исполняемый файл запущен")
                return Result(True, f"Запускаю {target.name}.")

            return Prepared(f"Запустить файл {target}?", commit, kind=policy.SYSTEM)
        try:
            _startfile(target)
        except OSError:
            log.warning("не удалось открыть файл")
            return Result(False, f"Не получилось открыть {target.name}.")
        log.info("файл открыт")
        return Result(True, f"Открываю {target.name}.")

    def make_folder(self, path: str) -> Result:
        try:
            target = self._resolve_checked(path, "write")
        except _Deny as exc:
            return Result(False, str(exc))
        if target.exists():
            if target.is_dir():
                return Result(True, f"Папка {target} уже существует.")
            return Result(False, "Файл с таким именем уже есть.")
        try:
            target.mkdir(parents=True)
        except FileExistsError:
            if target.is_dir():
                return Result(True, f"Папка {target} уже существует.")
            return Result(False, "Файл с таким именем уже есть.")
        except OSError:
            log.warning("не удалось создать папку")
            return Result(False, "Не получилось создать папку.")
        log.info("папка создана")
        return Result(True, f"Создал папку {target}.")

    def move_file(self, src: str, dst: str, as_step: bool = False) -> Prepared | Result:
        try:
            source = self._resolve_checked(src, "write")
            target = self._resolve_checked(dst, "write")
        except _Deny as exc:
            return Result(False, str(exc))
        if os.path.normcase(str(source)) == os.path.normcase(str(target)):
            return Result(False, "Это одно и то же место.")
        if not source.exists():
            return Result(False, f"Не нашёл {source}.")
        try:
            is_dir = source.is_dir()
            info = source.stat()
            signature = (int(info.st_size), info.st_mtime_ns)
        except OSError:
            return Result(False, "Не получилось проверить исходный объект.")
        if is_dir and _under(target, source):
            return Result(False, "Нельзя переместить папку внутрь себя.")
        if target.exists():
            return Result(False, f"Уже существует: {target}. Перезаписывать не буду.")
        if not target.parent.is_dir():
            return Result(False, f"Папка {target.parent} не существует.")
        kind = "папку" if is_dir else "файл"
        same_parent = os.path.normcase(str(source.parent)) == os.path.normcase(str(target.parent))
        if same_parent:
            try:
                os.rename(source, target)
            except OSError:
                log.warning("не удалось переименовать")
                return Result(False, f"Не получилось переименовать {source.name}.")
            log.info("папка переименована" if is_dir else "файл переименован")
            return Result(True, f"Переименовал {source.name} в {target.name}.")

        def commit() -> Result:
            try:
                if not source.exists():
                    return Result(False, "Исходный объект исчез, поэтому я ничего не переместил.")
                current = source.stat()
            except OSError:
                return Result(False, "Исходный объект исчез, поэтому я ничего не переместил.")
            if (int(current.st_size), current.st_mtime_ns) != signature or source.is_dir() != is_dir:
                return Result(False, "Объект изменился, поэтому я ничего не переместил.")
            if target.exists():
                return Result(False, "Место назначения уже занято, поэтому я ничего не переместил.")
            if not target.parent.is_dir():
                return Result(False, "Папка назначения не существует.")
            try:
                shutil.move(str(source), str(target))
            except Exception:
                log.warning("не удалось переместить объект")
                return Result(False, f"Не получилось переместить {source.name}.")
            log.info("папка перемещена" if is_dir else "файл перемещён")
            return Result(True, f"Переместил {source.name} в {target.parent}.")

        step = Prepared(f"Переместить {kind} {source} в {target}?", commit, kind=policy.PRESS)
        return step if is_dir or as_step else commit()

    def copy_file(self, src: str, dst: str) -> Result:
        try:
            source = self._resolve_checked(src, "read")
            target = self._resolve_checked(dst, "write")
        except _Deny as exc:
            return Result(False, str(exc))
        if not source.exists():
            return Result(False, f"Не нашёл {source}.")
        if source.is_dir():
            return Result(False, "Папки копировать не умею, только файлы.")
        if os.path.normcase(str(source)) == os.path.normcase(str(target)):
            return Result(False, "Это тот же самый файл.")
        if target.exists():
            return Result(False, f"Уже существует: {target}. Перезаписывать не буду.")
        if not target.parent.is_dir():
            return Result(False, f"Папка {target.parent} не существует.")
        try:
            shutil.copy2(source, target)
        except OSError:
            log.warning("не удалось скопировать файл")
            return Result(False, f"Не получилось скопировать в {target}.")
        log.info("файл скопирован")
        return Result(True, f"Скопировал в {target}.")

    def delete_file(self, path: str) -> Prepared | Result:
        try:
            target = self._resolve_checked(path, "write")
        except _Deny as exc:
            return Result(False, str(exc))
        if not target.exists():
            return Result(False, f"Не нашёл {target}.")
        if self._is_protected_root(target):
            return Result(False, "Корневые папки удалять нельзя.")
        try:
            is_dir = target.is_dir()
            info = target.stat()
        except OSError:
            return Result(False, "Не получилось проверить объект.")
        if is_dir:
            count = _count_files(target)
            signature = (int(info.st_size), info.st_mtime_ns, count)
            details = f"В папке файлов: {count}."
        else:
            signature = (int(info.st_size), info.st_mtime_ns, -1)
            details = f"Размер: {int(info.st_size)} байт."

        def commit() -> Result:
            try:
                if not target.exists():
                    return Result(False, "Объект уже исчез, ничего не удаляю.")
                if target.is_dir() != is_dir:
                    return Result(False, "Объект изменился, поэтому я ничего не удалил.")
                current = target.stat()
            except OSError:
                return Result(False, "Объект изменился, поэтому я ничего не удалил.")
            if is_dir:
                now = (int(current.st_size), current.st_mtime_ns, _count_files(target))
                if now != signature:
                    return Result(False, "Содержимое папки изменилось, поэтому я ничего не удалил.")
            else:
                if (int(current.st_size), current.st_mtime_ns, -1) != signature:
                    return Result(False, "Файл изменился, поэтому я ничего не удалил.")
            try:
                send2trash(str(target))
            except Exception:
                log.warning("не удалось отправить объект в корзину")
                return Result(False, "Не получилось удалить в корзину.")
            log.info("объект удалён в корзину")
            return Result(True, f"Удалил в корзину {target.name}.")

        return Prepared(f"Удалить в корзину {target}?", commit, details=details)


    def _batch(self, paths: Any, found: bool) -> list[str] | Result:
        if found:
            if not self._last_found:
                return Result(False, "Сначала найди файлы через find_files.")
            return list(self._last_found)
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
            return Result(False, "Нужен список путей или found=true.")
        if len(paths) > MAX_BATCH:
            return Result(False, f"Слишком много файлов, предел {MAX_BATCH}.")
        return list(dict.fromkeys(paths))

    @staticmethod
    def _join(steps: list[tuple[str, Prepared]], title: str, done: str, note: str = "", kind: str = policy.DELETE) -> Prepared:
        """Одно «да» на весь список. Проверки каждого файла остаются прежними."""

        def commit() -> Result:
            errors = [r.speech for r in (s.commit() for _n, s in steps) if not r.ok]
            ok = len(steps) - len(errors)
            tail = f" Не вышло: {' '.join(errors[:5])}" if errors else ""
            return Result(ok > 0, f"{done}: {ok} из {len(steps)}.{tail}{note}")

        names = [name for name, _step in steps]
        more = f"\n…и ещё {len(names) - 12}" if len(names) > 12 else ""
        return Prepared(f"{title} Объектов: {len(steps)}. Продолжить?", commit, details="\n".join(names[:12]) + more, kind=kind)

    def move_many(self, folder: str, paths: list[str] | None = None, found: bool = False) -> Prepared | Result:
        batch = self._batch(paths, found)
        if isinstance(batch, Result):
            return batch
        try:
            target = self._resolve_checked(folder, "write")
        except _Deny as exc:
            return Result(False, str(exc))
        if not target.is_dir():
            return Result(False, f"Папка {target} не существует, сначала создай её.")
        steps: list[tuple[str, Prepared]] = []
        taken: set[str] = set()
        already = 0
        for raw in batch:
            source = Path(raw)
            if os.path.normcase(str(source.parent)) == os.path.normcase(str(target)):
                already += 1
                continue
            # Одинаковые имена из разных папок: «счёт.pdf», «счёт (2).pdf». Ничего не перезаписываем.
            name, number = source.name, 2
            while os.path.normcase(name) in taken or (target / name).exists():
                name = f"{source.stem} ({number}){source.suffix}"
                number += 1
            taken.add(os.path.normcase(name))
            step = self.move_file(raw, str(target / name), as_step=True)
            if not isinstance(step, Prepared):
                return Result(False, f"{raw}: {step.speech} Ничего не сделано.")
            steps.append((name, step))
        if not steps:
            return Result(True, "Все эти файлы уже лежат в этой папке.")
        note = f" Уже лежали на месте: {already}." if already else ""
        step = self._join(steps, f"Переместить в {target}.", "Переместил", note, kind=policy.PRESS)
        # Немного файлов внутри своих папок, без перезаписи: это легко вернуть, спрашивать незачем.
        few = len(steps) <= FEW_FILES and not any(Path(raw).is_dir() for raw in batch)
        return step.commit() if few else step

    def delete_many(self, paths: list[str] | None = None, found: bool = False) -> Prepared | Result:
        batch = self._batch(paths, found)
        if isinstance(batch, Result):
            return batch
        steps: list[tuple[str, Prepared]] = []
        for raw in batch:
            step = self.delete_file(raw)
            if not isinstance(step, Prepared):
                return Result(False, f"{raw}: {step.speech} Ничего не сделано.")
            steps.append((Path(raw).name, step))
        return self._join(steps, "Удалить в корзину.", "Удалил в корзину")


def tools(home: Path) -> list[Tool]:
    """Инструменты для файлов внутри домашней папки и C:\\Projects."""
    files = _Files(home)
    path_prop = {
        "type": "string",
        "description": (
            "Полный путь, как его вернули list_folder и find_files. Путь без диска считается от домашней "
            "папки, а не от той, которую смотрели последней. "
            "Понимаются «Рабочий стол», «Загрузки», «Документы», «Изображения», «Видео», «Музыка»."
        ),
    }
    return [
        Tool(
            name="list_folder",
            description=(
                "Показать пронумерованный список файлов и папок: сначала папки, с размером и датой. "
                "Используй, когда нужно узнать настоящие имена и пути перед чтением, записью или удалением. "
                "Если имя неизвестно, сначала вызови list_folder или find_files."
            ),
            parameters={
                "type": "object",
                "properties": {"path": path_prop},
                "required": ["path"],
            },
            func=files.list_folder,
            risk=SAFE,
        ),
        Tool(
            name="find_files",
            description=(
                "Найти файлы и папки по словам имени и расширению без учёта регистра (например, «отчёт pdf»), "
                "новые первыми, не больше 50 за 5 секунд. Используй, когда не знаешь, где лежит файл; "
                "для точного списка папки сначала list_folder. Найденные пути можно сразу передавать "
                "в read_file, open_file и другие инструменты."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Слова имени и/или расширение файла, например «отчёт pdf» или «.txt».",
                    },
                    "folder": {
                        "type": "string",
                        "description": "Где искать: путь к папке; пусто — домашняя папка.",
                        "default": "",
                    },
                    "newer_than_days": {
                        "type": "integer",
                        "minimum": 0,
                        "default": 0,
                        "description": "Искать только изменённые за последние N дней; 0 — без ограничения.",
                    },
                },
                "required": ["query"],
            },
            func=files.find_files,
            risk=SAFE,
        ),
        Tool(
            name="read_file",
            description=(
                "Прочитать текстовый файл (до 20000 знаков, utf-8 или cp1251). Двоичные файлы, Word и PDF "
                "не поддерживаются. Сначала узнай точный путь через list_folder или find_files. "
                "Для записи или изменения файла сначала прочитай его этим инструментом."
            ),
            parameters={
                "type": "object",
                "properties": {"path": path_prop},
                "required": ["path"],
            },
            func=files.read_file,
            risk=SAFE,
        ),
        Tool(
            name="write_file",
            description=(
                "Создать новый текстовый файл сразу или изменить существующий (тогда спросит подтверждение, "
                "показав старый и новый размер). Исполняемые файлы всегда спрашивают «да». Пиши в кодировке "
                "UTF-8. Перед изменением существующего файла прочитай его через read_file."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": path_prop,
                    "text": {"type": "string", "description": "Текст файла дословно."},
                    "append": {
                        "type": "boolean",
                        "default": False,
                        "description": "True — дописать в конец существующего файла, False — заменить целиком.",
                    },
                },
                "required": ["path", "text"],
            },
            func=files.write_file,
            risk=CONFIRM,
            two_step=True,
        ),
        Tool(
            name="open_file",
            description=(
                "Открыть существующий файл программой по умолчанию. Исполняемые файлы (.exe, .bat, .ps1, "
                ".lnk и другие) запускаются только после подтверждения. Сначала найди путь через "
                "list_folder или find_files."
            ),
            parameters={
                "type": "object",
                "properties": {"path": path_prop},
                "required": ["path"],
            },
            func=files.open_file,
            risk=CONFIRM,
            two_step=True,
        ),
        Tool(
            name="make_folder",
            description=(
                "Создать папку (при необходимости вместе с родительскими) внутри домашней папки или "
                "C:\\Projects. Выполняется сразу. Если папка уже есть, ничего не меняет."
            ),
            parameters={
                "type": "object",
                "properties": {"path": path_prop},
                "required": ["path"],
            },
            func=files.make_folder,
            risk=SAFE,
        ),
        Tool(
            name="move_file",
            description=(
                "Переместить файл или папку без перезаписи. Переименование в той же папке выполняется сразу, "
                "перенос в другую папку — после подтверждения. Сначала проверь исходный и целевой пути через "
                "list_folder; цель не должна существовать."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "src": {**path_prop, "description": "Откуда: " + path_prop["description"]},
                    "dst": {**path_prop, "description": "Куда: " + path_prop["description"]},
                },
                "required": ["src", "dst"],
            },
            func=lambda src, dst: files.move_file(src, dst),
            risk=CONFIRM,
            two_step=True,
        ),
        Tool(
            name="move_files",
            description="Переместить сразу много файлов в одну папку с одним общим подтверждением.",
            parameters={
                "type": "object",
                "properties": {
                    "paths": {"type": "array", "items": {"type": "string"}, "description": "Полные пути, если нужны не все."},
                    "found": {"type": "boolean", "description": "Взять все файлы из последнего find_files."},
                    "folder": path_prop,
                },
                "required": ["folder"],
            },
            func=files.move_many,
            risk=CONFIRM,
            two_step=True,
        ),
        Tool(
            name="delete_files",
            description="Удалить в корзину сразу много файлов с одним общим подтверждением.",
            parameters={
                "type": "object",
                "properties": {
                    "paths": {"type": "array", "items": {"type": "string"}, "description": "Полные пути, если нужны не все."},
                    "found": {"type": "boolean", "description": "Взять все файлы из последнего find_files."},
                },
                "required": [],
            },
            func=files.delete_many,
            risk=CONFIRM,
            two_step=True,
        ),
        Tool(
            name="copy_file",
            description=(
                "Скопировать файл в новое место без перезаписи, выполняется сразу. Папки не копируются. "
                "Сначала проверь путь назначения через list_folder, чтобы не занять чужое имя."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "src": {**path_prop, "description": "Откуда: " + path_prop["description"]},
                    "dst": {**path_prop, "description": "Куда: " + path_prop["description"]},
                },
                "required": ["src", "dst"],
            },
            func=files.copy_file,
            risk=SAFE,
        ),
        Tool(
            name="delete_file",
            description=(
                "Удалить файл или папку в корзину. Всегда спрашивает подтверждение и для папки показывает "
                "число файлов; корневые папки удалять нельзя. Сначала найди точный путь через list_folder "
                "или find_files и убедись, что это нужный объект."
            ),
            parameters={
                "type": "object",
                "properties": {"path": path_prop},
                "required": ["path"],
            },
            func=files.delete_file,
            risk=CONFIRM,
            two_step=True,
        ),
    ]
