"""Открытие программ, сайтов и поиск в интернете."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import webbrowser
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import quote_plus

from jarvis.core import Result

log = logging.getLogger(__name__)

_PS_COMMAND = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
    "Get-StartApps | ConvertTo-Json -Compress"
)
INDEX_TIMEOUT = 10.0


@dataclass(frozen=True)
class App:
    """Программа из меню «Пуск»: отображаемое имя и идентификатор для запуска."""

    name: str
    app_id: str


# Фоновый индекс программ: загружается один раз.
_lock = threading.Lock()
_ready = threading.Event()
_thread: threading.Thread | None = None
_apps: list[App] | None = None


def _load_apps() -> list[App]:
    """Читает список программ через PowerShell (Get-StartApps)."""
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", _PS_COMMAND],
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=30,
        check=False,
    )
    returncode = getattr(completed, "returncode", 0)
    if returncode != 0:
        stderr = getattr(completed, "stderr", b"")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Get-StartApps завершился с кодом {returncode}: {str(stderr).strip()}"
        )
    stdout = getattr(completed, "stdout", b"")
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8-sig", errors="replace")
    raw = str(stdout or "").strip()
    if not raw:
        return []
    data: Any = json.loads(raw)
    # Для одной программы ConvertTo-Json возвращает объект, а не список.
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("неожиданный формат списка программ")
    result: list[App] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("Name")
        app_id = item.get("AppID")
        if (
            isinstance(name, str)
            and isinstance(app_id, str)
            and name.strip()
            and app_id.strip()
        ):
            result.append(App(name.strip(), app_id.strip()))
    return result


def _build_index() -> None:
    """Фоновый поток: загружает индекс и сообщает о готовности."""
    global _apps
    loaded: list[App] = []
    try:
        try:
            loaded = _load_apps()
            log.info("загружено программ: %s", len(loaded))
        except Exception:
            log.exception("не удалось загрузить список программ")
            loaded = []
        with _lock:
            _apps = loaded
    finally:
        _ready.set()


def start_index() -> None:
    """Запускает фоновую загрузку индекса программ (ровно один раз)."""
    global _thread
    with _lock:
        if _thread is not None:
            return
        _thread = threading.Thread(target=_build_index, name="jarvis-apps-index", daemon=True)
        _thread.start()


def reset_index() -> None:
    """Сбрасывает индекс программ (для тестов)."""
    global _thread, _apps
    with _lock:
        _thread = None
        _apps = None
        _ready.clear()


def get_apps(timeout: float = INDEX_TIMEOUT) -> list[App] | None:
    """Возвращает индекс программ, ожидая его готовности не дольше timeout секунд."""
    start_index()
    if not _ready.wait(timeout):
        log.warning("индекс программ ещё не готов")
        return None
    with _lock:
        return list(_apps or [])


_JUNK_MARKERS = ("uninstall", "удалить", "deinstallieren", "readme", "help", "website")

# Псевдонимы: как говорит пользователь -> варианты имени в меню «Пуск».
# Системные программы названы по-разному в русской, английской и немецкой Windows.
_BUILTIN_ALIASES: dict[str, tuple[str, ...]] = {
    "дискорд": ("Discord",),
    "discord": ("Discord",),
    "стим": ("Steam",),
    "steam": ("Steam",),
    "хром": ("Google Chrome", "Chrome"),
    "chrome": ("Google Chrome", "Chrome"),
    "гугл хром": ("Google Chrome", "Chrome"),
    "google chrome": ("Google Chrome", "Chrome"),
    "телеграм": ("Telegram", "Telegram Desktop"),
    "telegram": ("Telegram", "Telegram Desktop"),
    "спотифай": ("Spotify",),
    "spotify": ("Spotify",),
    "блокнот": ("Notepad", "Блокнот", "Editor"),
    "notepad": ("Notepad", "Блокнот", "Editor"),
    "калькулятор": ("Calculator", "Калькулятор", "Rechner"),
    "calculator": ("Calculator", "Калькулятор", "Rechner"),
    "проводник": ("File Explorer", "Проводник", "Datei-Explorer", "Explorer"),
    "file explorer": ("File Explorer", "Проводник", "Datei-Explorer", "Explorer"),
    "explorer": ("File Explorer", "Проводник", "Datei-Explorer", "Explorer"),
    "настройки": ("Settings", "Параметры", "Настройки", "Einstellungen"),
    "параметры": ("Settings", "Параметры", "Настройки", "Einstellungen"),
    "settings": ("Settings", "Параметры", "Настройки", "Einstellungen"),
    "обс": ("OBS Studio", "OBS"),
    "obs": ("OBS Studio", "OBS"),
    "obs studio": ("OBS Studio", "OBS"),
    "вс код": ("Visual Studio Code", "VS Code"),
    "vs код": ("Visual Studio Code", "VS Code"),
    "vs code": ("Visual Studio Code", "VS Code"),
    "vscode": ("Visual Studio Code", "VS Code"),
    "visual studio code": ("Visual Studio Code", "VS Code"),
    "майнкрафт": ("Minecraft", "Minecraft Launcher"),
    "minecraft": ("Minecraft", "Minecraft Launcher"),
    "терминал": ("Windows Terminal", "Terminal"),
    "terminal": ("Windows Terminal", "Terminal"),
    "командная строка": ("Command Prompt", "cmd"),
    "cmd": ("Command Prompt", "cmd"),
    "word": ("Word", "Microsoft Word"),
    "ворд": ("Word", "Microsoft Word"),
    "excel": ("Excel", "Microsoft Excel"),
    "эксель": ("Excel", "Microsoft Excel"),
    "paint": ("Paint", "Microsoft Paint"),
    "паинт": ("Paint", "Microsoft Paint"),
    "firefox": ("Firefox", "Mozilla Firefox"),
    "фаерфокс": ("Firefox", "Mozilla Firefox"),
    "edge": ("Microsoft Edge", "Edge"),
    "эдж": ("Microsoft Edge", "Edge"),
    "камера": ("Camera", "Камера", "Kamera"),
    "camera": ("Camera", "Камера", "Kamera"),
    "фото": ("Photos", "Фотографии", "Fotos"),
    "photos": ("Photos", "Фотографии", "Fotos"),
    "почта": ("Mail", "Почта"),
    "mail": ("Mail", "Почта"),
    "магазин": ("Microsoft Store", "Store"),
    "store": ("Microsoft Store", "Store"),
    "карты": ("Maps", "Карты", "Karten"),
    "maps": ("Maps", "Карты", "Karten"),
    "погода": ("Weather", "Погода", "Wetter"),
    "weather": ("Weather", "Погода", "Wetter"),
    "zoom": ("Zoom", "Zoom Workplace"),
    "зум": ("Zoom", "Zoom Workplace"),
    "whatsapp": ("WhatsApp",),
    "ватсап": ("WhatsApp",),
}

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "ä": "a", "ö": "o", "ü": "u", "ß": "ss",
}
_WORD_RE = re.compile(r"[0-9a-zа-я]+")


def _norm(text: str) -> str:
    cleaned = text.strip().strip(".,!?;:\"'«»()").casefold().replace("ё", "е")
    return " ".join(cleaned.split())


def _translit(text: str) -> str:
    return "".join(_TRANSLIT.get(ch, ch) for ch in text)


def _tokens(text: str) -> list[str]:
    return _WORD_RE.findall(text)


def _is_junk(app: App) -> bool:
    # Целыми словами: «Steam Client WebHelper» это не справка.
    return bool(set(_JUNK_MARKERS) & set(_tokens(_norm(app.name))))


def _score(
    query: str,
    app_name: str,
    *,
    allow_prefix: bool = True,
    allow_fuzzy: bool = True,
) -> tuple[int, float] | None:
    """Оценка совпадения запроса с именем: (уровень, качество) или None."""
    q = _norm(query)
    n = _norm(app_name)
    if not q or not n:
        return None
    if q == n:
        return (3, 1.0)
    if allow_prefix and n.startswith(q):
        return (2, len(q) / len(n))
    q_words = _tokens(q)
    n_words = _tokens(n)
    if q_words and all(word in n_words for word in q_words):
        return (1, len(q) / len(n))
    if not allow_fuzzy:
        return None
    ratio = max(
        SequenceMatcher(None, q, n).ratio(),
        SequenceMatcher(None, _translit(q), _translit(n)).ratio(),
    )
    if ratio >= 0.8:
        return (0, ratio)
    return None


def _best_match(
    targets: tuple[str, ...] | list[str],
    apps: list[App],
    *,
    allow_prefix: bool = True,
    allow_fuzzy: bool = True,
) -> App | None:
    best_key: tuple[int, float, int] | None = None
    best_app: App | None = None
    for target in targets:
        if not isinstance(target, str):
            continue
        for app in apps:
            score = _score(
                target,
                app.name,
                allow_prefix=allow_prefix,
                allow_fuzzy=allow_fuzzy,
            )
            if score is None:
                continue
            # При равном счёте выбираем самое короткое имя.
            key = (score[0], round(score[1], 6), -len(app.name))
            if best_key is None or key > best_key:
                best_key = key
                best_app = app
    return best_app


def find_app(
    name: str,
    apps: list[App],
    aliases: dict[str, str] | None = None,
    skip_junk: bool = True,
) -> App | None:
    """Ищет программу по названию: псевдонимы, точное имя, начало, слова, нечётко."""
    if not isinstance(name, str):
        return None
    query = _norm(name)
    if not query:
        return None
    clean = [app for app in apps if not (skip_junk and _is_junk(app))]
    if not clean:
        return None

    # Пользовательские псевдонимы имеют приоритет над встроенными.
    if aliases:
        for key, value in aliases.items():
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            if _norm(key) == query:
                # Псевдоним задаёт имя программы целиком, без нечётких догадок.
                found = _best_match(
                    [value], clean, allow_prefix=False, allow_fuzzy=False
                )
                if found is not None:
                    return found

    variants = _BUILTIN_ALIASES.get(query)
    if variants:
        found = _best_match(
            variants, clean, allow_prefix=False, allow_fuzzy=False
        )
        if found is not None:
            return found

    return _best_match([name], clean)


def _show_running(name: str, aliases: dict[str, str] | None) -> bool:
    """Выводит вперёд уже открытое окно программы, если оно есть."""
    from jarvis.actions import windows

    try:
        _, found = windows.find_windows(name, aliases)
        return bool(found) and windows.focus_window(found[0])
    except Exception:
        log.exception("не удалось показать открытое окно")
        return False


def open_app(name: str, aliases: dict[str, str] | None = None, new_window: bool = False) -> Result:
    """Открывает программу по имени из индекса меню «Пуск»."""
    if not isinstance(name, str) or not name.strip():
        return Result(False, "Не понял название программы.")
    requested = name.strip()
    index = get_apps()
    if index is None:
        return Result(False, "Список программ ещё загружается.")
    app = find_app(requested, index, aliases)
    if app is None:
        log.debug("программа не найдена: %r", requested)
        return Result(False, f"Не нашёл программу {requested}.")
    if not new_window and _show_running(app.name, aliases):
        log.info("показано открытое окно: %s", app.name)
        return Result(True, f"Показываю {app.name}.")
    # В командную строку попадает только идентификатор из индекса, не речь.
    log.info("запуск программы: %s (%s)", app.name, app.app_id)
    try:
        os.startfile("shell:AppsFolder\\" + app.app_id)
    except Exception:
        log.exception("не удалось запустить программу %s", app.name)
        return Result(False, f"Не получилось открыть {app.name}.")
    return Result(True, f"Открываю {app.name}.")


_SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "ютуб": "https://www.youtube.com",
    "ютюб": "https://www.youtube.com",
    "google": "https://www.google.com",
    "гугл": "https://www.google.com",
    "github": "https://github.com",
    "гитхаб": "https://github.com",
    "gmail": "https://mail.google.com",
    "twitch": "https://www.twitch.tv",
    "твич": "https://www.twitch.tv",
    "vk": "https://vk.com",
    "вк": "https://vk.com",
    "reddit": "https://www.reddit.com",
    "wikipedia": "https://ru.wikipedia.org",
    "википедия": "https://ru.wikipedia.org",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "netflix": "https://www.netflix.com",
}

# Строгий домен: метки из [a-z0-9-], TLD только из букв; без схемы, порта и пути.
_DOMAIN_RE = re.compile(
    r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)


def open_site(site: str) -> Result:
    """Открывает известный сайт по имени или строгий домен в браузере."""
    if not isinstance(site, str) or not site.strip():
        return Result(False, "Не понял адрес сайта.")
    key = site.strip().casefold().replace("ё", "е")
    url = _SITES.get(key)
    if url is None:
        if not _DOMAIN_RE.fullmatch(key):
            return Result(False, "Не понял адрес сайта.")
        url = "https://" + key
    try:
        opened = webbrowser.open(url)
    except Exception:
        log.exception("не удалось открыть сайт %s", url)
        return Result(False, "Не получилось открыть сайт.")
    if opened is False:
        log.warning("браузер не открыл сайт %s", url)
        return Result(False, "Не получилось открыть сайт.")
    log.debug("открыт сайт: %s", url)
    return Result(True, f"Открываю {key}.")


_SITE_SEARCH: dict[str, tuple[str, str]] = {
    "youtube": ("YouTube", "https://www.youtube.com/results?search_query="),
    "github": ("GitHub", "https://github.com/search?type=repositories&q="),
    "wikipedia": ("Википедии", "https://ru.wikipedia.org/w/index.php?search="),
    "twitch": ("Twitch", "https://www.twitch.tv/search?term="),
    "reddit": ("Reddit", "https://www.reddit.com/search/?q="),
    "steam": ("Steam", "https://store.steampowered.com/search/?term="),
    "maps": ("Google Картах", "https://www.google.com/maps/search/?api=1&query="),
}


def site_search(site: str, query: str) -> Result:
    """Открывает страницу поиска на известном сайте."""
    found = _SITE_SEARCH.get(site) if isinstance(site, str) else None
    if found is None:
        return Result(False, "На этом сайте искать не умею.")
    if not isinstance(query, str) or not query.strip():
        return Result(False, "Пустой поисковый запрос.")
    title, url = found
    try:
        opened = webbrowser.open(url + quote_plus(query.strip()))
    except Exception:
        log.exception("не удалось открыть поиск на сайте")
        return Result(False, "Не получилось выполнить поиск.")
    if opened is False:
        return Result(False, "Не получилось выполнить поиск.")
    log.info("поиск на сайте %s", site)
    return Result(True, f"Ищу на {title}.")


def web_search(query: str) -> Result:
    """Открывает поиск Google по запросу."""
    if not isinstance(query, str) or not query.strip():
        return Result(False, "Пустой поисковый запрос.")
    text = query.strip()
    url = "https://www.google.com/search?q=" + quote_plus(text)
    try:
        opened = webbrowser.open(url)
    except Exception:
        log.exception("не удалось открыть поиск")
        return Result(False, "Не получилось выполнить поиск.")
    if opened is False:
        log.warning("браузер не открыл поиск")
        return Result(False, "Не получилось выполнить поиск.")
    log.info("поиск в интернете")
    return Result(True, "Ищу в интернете.")
