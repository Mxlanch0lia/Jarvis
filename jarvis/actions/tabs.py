"""Вкладки обычного браузера пользователя и видео на YouTube."""

from __future__ import annotations

import json
import logging
import re
import time
import webbrowser
from typing import Any, Callable

import httpx

from jarvis import policy
from jarvis.core import CONFIRM, SAFE, Prepared, Result, Tool

log = logging.getLogger(__name__)
_BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "yandex.exe", "browser.exe"}
_VIDEO = re.compile(r'"videoRenderer":\{"videoId":"([\w-]{11})".*?"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"', re.S)
_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0 Safari/537.36"


def find_videos(query: str, client: httpx.Client | None = None) -> list[tuple[str, str]]:
    """[(id, название)] по запросу, в порядке YouTube; рекламу страница отдаёт в другом виде."""
    own = client is None
    http = client or httpx.Client(timeout=8, follow_redirects=True)
    try:
        answer = http.get(
            "https://www.youtube.com/results", params={"search_query": query, "hl": "ru"},
            headers={"User-Agent": _AGENT, "Accept-Language": "ru"},
            cookies={"SOCS": "CAI"},  # «только необходимые cookie», иначе вместо поиска окно согласия
        )
        answer.raise_for_status()
        found: dict[str, str] = {}
        for match in _VIDEO.finditer(answer.text):
            found.setdefault(match[1], json.loads(f'"{match[2]}"'))
        return list(found.items())[:10]
    finally:
        if own:
            http.close()


def play_youtube(query: str, number: int = 1, search: Callable[[str], list[tuple[str, str]]] = find_videos) -> Result:
    if not isinstance(query, str) or not query.strip():
        return Result(False, "Не понял, какое видео включить.")
    if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= 10:
        return Result(False, "Номер видео от 1 до 10.")
    try:
        videos = search(query.strip())
    except (httpx.HTTPError, ValueError):
        log.warning("поиск видео не удался")
        return Result(False, "YouTube не ответил.")
    if len(videos) < number:
        return Result(False, "Не нашёл такого видео на YouTube.")
    video, title = videos[number - 1]
    if not webbrowser.open(f"https://www.youtube.com/watch?v={video}"):
        return Result(False, "Не получилось открыть браузер.")
    log.info("включено видео")
    return Result(True, f"Включаю: {title}.")


def _tabs() -> list[tuple[str, int, Any]]:
    """(название вкладки, окно, элемент) во всех окнах обычных браузеров, верхнее окно первым."""
    import uiautomation as auto

    from jarvis.actions import windows
    from jarvis.actions._com import ensure_com

    ensure_com()
    own = windows.own_browser_pids()
    found = []
    for hwnd in windows._enum_windows():
        if not windows._is_visible(hwnd) or windows._is_cloaked(hwnd):
            continue
        pid = windows._window_pid(hwnd)
        if pid in own or windows._process_exe_path(pid).rsplit("\\", 1)[-1].lower() not in _BROWSERS:
            continue
        stack = [(auto.ControlFromHandle(hwnd), 0)]
        while stack:
            control, depth = stack.pop()
            if control is None:
                continue
            for child in reversed(control.GetChildren()):
                kind = child.ControlTypeName
                if kind == "TabItemControl":
                    found.append((child.Name or "", hwnd, child))
                elif kind != "DocumentControl" and depth < 12:  # внутрь страницы не идём
                    stack.append((child, depth + 1))
    return found


def _clean(title: str) -> str:
    return re.sub(r"\s+[-–—]\s+(?:Memory usage|Использование памяти|Part of group|Audio playing|Воспроизведение).*$", "", title).strip()


def find_tab(query: str, names: list[str]) -> list[int]:
    from jarvis.actions.files import _sound

    q = query.casefold().strip()
    exact = [i for i, n in enumerate(names) if q in n.casefold()]
    heard = _sound(query)
    return exact or [i for i, n in enumerate(names) if len(heard) > 3 and heard in _sound(n)]


def page_address(query: str = "") -> Result:
    """Адрес открытой страницы прямо из адресной строки, без буфера обмена."""
    import uiautomation as auto

    try:
        tabs = _tabs()
        wanted = find_tab(query, [_clean(t[0]) for t in tabs]) if query.strip() else []
        shown = [i for i, t in enumerate(tabs) if t[2].GetSelectionItemPattern().IsSelected]
        index = wanted[0] if wanted else shown[0] if shown else None
        if index is None:
            return Result(False, "В браузере пользователя нет открытых страниц.")
        name, hwnd, control = tabs[index]
        if index not in shown:
            control.GetSelectionItemPattern().Select(waitTime=0.3)
        bar = auto.ControlFromHandle(hwnd).EditControl(searchDepth=14)
        address = bar.GetValuePattern().Value if bar.Exists(2) else ""
    except Exception:
        log.warning("адрес страницы не прочитан", exc_info=True)
        return Result(False, "Не получилось прочитать адрес страницы.")
    if not address:
        return Result(False, "Адресная строка пуста.")
    if "://" not in address:
        address = "https://" + address
    return Result(True, f"{_clean(name)[:100]}\n{address}")


def user_tab(query: str = "", action: str = "list", read: Callable[[], list[tuple[str, int, Any]]] | None = None) -> Result | Prepared:
    from jarvis.actions import windows

    if action == "address":
        return page_address(query)
    if action not in ("list", "focus", "close"):
        return Result(False, "Не понял, что сделать с вкладкой.")
    try:
        tabs = (read or _tabs)()
    except Exception:
        log.warning("вкладки не прочитаны", exc_info=True)
        return Result(False, "Не получилось прочитать вкладки.")
    names = [_clean(t[0]) for t in tabs]
    if action == "list":
        return Result(True, "Вкладки: " + "; ".join(n[:70] for n in names[:40]) + "." if names else "Открытых вкладок нет.")
    if not query.strip():
        return Result(False, "Не понял, какую вкладку.")
    matches = find_tab(query, names)
    if not matches:
        return Result(False, f"Вкладки «{query}» нет. Открыты: " + "; ".join(n[:50] for n in names[:15]) + ".")
    index = matches[0]
    _name, hwnd, control = tabs[index]
    if action == "focus":
        windows.focus_window(hwnd)
        if not control.GetSelectionItemPattern().Select(waitTime=0.1):
            return Result(False, "Не получилось переключить вкладку.")
        return Result(True, f"Показываю вкладку {names[index][:70]}.")

    def commit() -> Result:
        if _clean(control.Name or "") != names[index]:
            return Result(False, "Вкладка уже изменилась, закрывать не стал.")
        # Рядом с крестиком бывает значок звука, поэтому берём кнопку по классу, а без него последнюю.
        buttons = [c for c in control.GetChildren() if c.ControlTypeName == "ButtonControl"]
        close = [c for c in buttons if "close" in (getattr(c, "ClassName", "") or "").casefold()] or buttons[-1:]
        if not close or not close[0].GetInvokePattern().Invoke(waitTime=0.1):
            return Result(False, "Не получилось нажать крестик вкладки.")
        return Result(True, f"Закрыл вкладку {names[index][:70]}.")

    return Prepared(f"Закрыть вкладку «{names[index][:70]}»?", commit, kind=policy.PRESS)


def _video_links(document: Any, need: int, seconds: float = 4.0) -> list[tuple[str, Any]]:
    """Ссылки на разные видео в порядке страницы: [(id, элемент)]. Узнаём по адресу, а не по подписи."""
    found: dict[str, Any] = {}
    deadline = time.monotonic() + seconds
    stack = [document]
    while stack and len(found) < need and time.monotonic() < deadline:
        control = stack.pop()
        if control.ControlTypeName == "HyperlinkControl":
            try:
                url = control.GetLegacyIAccessiblePattern().Value or ""
            except Exception:
                url = ""
            match = re.search(r"(?:youtube\.com)?/watch\?(?:[^#\s]*&)?v=([\w-]{11})", url)
            if match:
                found.setdefault(match[1], control)
                continue
        stack.extend(reversed(control.GetChildren()))
    return list(found.items())


def _open_youtube_page() -> Any:
    """Окно браузера пользователя со страницей YouTube: открытая вкладка, иначе первая вкладка YouTube."""
    import uiautomation as auto

    from jarvis.actions import windows

    tabs = [t for t in _tabs() if "youtube" in t[0].casefold()]
    if not tabs:
        return None
    chosen = next((t for t in tabs if t[2].GetSelectionItemPattern().IsSelected), tabs[0])
    _name, hwnd, control = chosen
    windows.focus_window(hwnd)
    if not control.GetSelectionItemPattern().IsSelected:
        control.GetSelectionItemPattern().Select(waitTime=0.1)
        time.sleep(1.0)
    # В окне Chrome несколько вложенных документов, поэтому обходим окно целиком.
    return auto.ControlFromHandle(hwnd)


def video_on_page(
    number: int = 1, page: Callable[[], Any] = _open_youtube_page, links: Callable[[Any, int], list[tuple[str, Any]]] = _video_links
) -> Result:
    if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= 20:
        return Result(False, "Номер видео от 1 до 20.")
    try:
        document = page()
        if document is None:
            return Result(False, "В браузере пользователя нет вкладки YouTube. Открой её или включи видео через play_youtube.")
        found = links(document, number)
        if len(found) < number:
            return Result(False, f"На странице видно видео: {len(found)}. Может быть, она ещё грузится.")
        control = found[number - 1][1]
        title = (control.Name or "").strip()
        if not control.GetInvokePattern().Invoke(waitTime=0.1):
            return Result(False, "Не получилось открыть видео.")
    except Exception:
        log.warning("видео на странице не открыто", exc_info=True)
        return Result(False, "Не получилось прочитать страницу YouTube.")
    log.info("открыто видео со страницы")
    return Result(True, f"Открываю: {title[:90]}." if title else "Открываю видео.")


def tools() -> list[Tool]:
    return [
        Tool(
            "play_youtube",
            "Найти видео на YouTube и сразу включить его в обычном браузере пользователя. "
            "Одного этого вызова достаточно для «включи видео про…», «поставь на Ютубе…».",
            {"type": "object", "properties": {
                "query": {"type": "string", "description": "Что найти."},
                "number": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Какое по счёту, обычно 1."},
            }, "required": ["query"]},
            play_youtube, SAFE,
        ),
        Tool(
            "youtube_video_on_page",
            "Открыть N-е видео с уже открытой страницы YouTube в браузере пользователя («открой там первое видео»). "
            "Сам находит и показывает вкладку YouTube, отдельно разворачивать браузер не нужно.",
            {"type": "object", "properties": {
                "number": {"type": "integer", "minimum": 1, "maximum": 20, "description": "Какое по счёту сверху."},
            }, "required": []},
            video_on_page, SAFE,
        ),
        Tool(
            "user_tab",
            "Вкладки обычного браузера пользователя: list перечислить, focus показать вкладку по словам из названия "
            "(«разверни YouTube», «открой вкладку с почтой»), close закрыть, address узнать адрес открытой страницы (чтобы отправить ссылку или видео, которое он смотрит).",
            {"type": "object", "properties": {
                "query": {"type": "string", "description": "Слово из названия вкладки, например YouTube."},
                "action": {"type": "string", "enum": ["list", "focus", "close", "address"]},
            }, "required": ["action"]},
            user_tab, CONFIRM, two_step=True,
        ),
    ]
