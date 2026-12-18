"""Тесты действий Windows (задание B): всё внешнее подменяется monkeypatch."""

from __future__ import annotations

import json
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote_plus

import pytest

from jarvis.actions import apps, clock, desktop, media, register_all, volume
from jarvis.core import CONFIRM, SAFE, Call, Registry, Result

# ---------------------------------------------------------------------------
# Registry и схемы инструментов
# ---------------------------------------------------------------------------

EXPECTED_TOOLS: dict[str, tuple[dict[str, str], list[str]]] = {
    "open_app": ({"name": "string", "new_window": "boolean"}, ["name"]),
    "open_site": ({"site": "string"}, ["site"]),
    "browser_search": ({"query": "string"}, ["query"]),
    "site_search": ({"site": "string", "query": "string"}, ["site", "query"]),
    "window_control": ({"name": "string", "action": "string"}, ["name", "action"]),
    "weather": ({"city": "string", "day": "string"}, []),
    "telegram_message": ({"contact": "string", "text": "string"}, ["contact", "text"]),
    "volume_set": ({"percent": "integer"}, ["percent"]),
    "volume_change": ({"delta": "integer"}, ["delta"]),
    "mute": ({"on": "boolean"}, ["on"]),
    "media": ({"action": "string"}, ["action"]),
    "windows_desktop": ({"action": "string"}, ["action"]),
    "screenshot": ({}, []),
    "timer_set": ({"seconds": "integer"}, ["seconds"]),
    "timer_cancel": ({}, []),
    "time_now": ({}, []),
    "date_today": ({}, []),
    "list_windows": ({}, []),
    "open_folder": ({"name": "string"}, ["name"]),
    "close_app": ({"name": "string"}, ["name"]),
    "screen_look": ({"target": "string", "part": "string", "force": "boolean"}, []),
}


@pytest.fixture(autouse=True)
def no_real_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Поиск уже открытых окон не должен трогать настоящий рабочий стол."""
    monkeypatch.setattr(apps, "_show_running", lambda name, aliases: False)



def test_register_all_registers_exact_tools(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    starts: list[int] = []
    monkeypatch.setattr(apps, "start_index", lambda: starts.append(1))
    say = lambda text: None  # noqa: E731
    registry = Registry()
    register_all(registry, say, tmp_path)
    assert starts == [1]
    # Дальше идут универсальные инструменты: их состав проверяют тесты их модулей.
    assert registry.names()[: len(EXPECTED_TOOLS)] == list(EXPECTED_TOOLS)
    assert {"window_read", "browser_open", "run_powershell", "delete_file"} <= set(registry.names())
    for name, (props, required) in EXPECTED_TOOLS.items():
        tool = registry.get(name)
        assert tool is not None
        assert tool.name == name
        assert tool.risk == (CONFIRM if name in ("close_app", "telegram_message", "window_control") else SAFE)
        if name == "close_app":
            assert tool.two_step
        assert tool.description
        assert tool.parameters["type"] == "object"
        assert tool.parameters["properties"].keys() == props.keys()
        assert tool.parameters["required"] == required
        for arg, arg_type in props.items():
            assert tool.parameters["properties"][arg]["type"] == arg_type
        assert callable(tool.func)


def test_register_all_schema_details(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(apps, "start_index", lambda: None)
    registry = Registry()
    register_all(registry, lambda text: None, tmp_path)
    props = lambda name: registry.get(name).parameters["properties"]  # type: ignore[union-attr]  # noqa: E731
    assert props("volume_set")["percent"]["minimum"] == 0
    assert props("volume_set")["percent"]["maximum"] == 100
    assert props("volume_change")["delta"]["minimum"] == -100
    assert props("volume_change")["delta"]["maximum"] == 100
    assert props("timer_set")["seconds"]["minimum"] == 1
    assert props("timer_set")["seconds"]["maximum"] == 86400
    assert props("media")["action"]["enum"] == ["play", "pause", "toggle", "next", "previous"]
    assert props("windows_desktop")["action"]["enum"] == ["minimize", "restore"]


def test_registry_run_dispatches_all_tools(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    recorded: list[tuple[Any, ...]] = []
    aliases = {"браузер": "Firefox"}
    shots = tmp_path / "shots"
    say = lambda text: None  # noqa: E731

    monkeypatch.setattr(apps, "start_index", lambda: None)

    def fake_open_app(name: str, aliases: dict[str, str] | None = None, new_window: bool = False) -> Result:
        recorded.append(("open_app", name, aliases))
        return Result(True, "Открываю тест.")

    def fake_open_site(site: str) -> Result:
        recorded.append(("open_site", site))
        return Result(True, "Открываю сайт.")

    def fake_web_search(query: str) -> Result:
        recorded.append(("web_search", query))
        return Result(True, "Ищу.")

    def fake_volume_set(percent: int) -> Result:
        recorded.append(("volume_set", percent))
        return Result(True, "Громкость.")

    def fake_volume_change(delta: int) -> Result:
        recorded.append(("volume_change", delta))
        return Result(True, "Громкость.")

    def fake_mute(on: bool) -> Result:
        recorded.append(("mute", on))
        return Result(True, "Звук.")

    def fake_media(action: str) -> Result:
        recorded.append(("media", action))
        return Result(True, "")

    def fake_windows_desktop(action: str) -> Result:
        recorded.append(("windows_desktop", action))
        return Result(True, "Готово.")

    def fake_screenshot(directory: Path) -> Result:
        recorded.append(("screenshot", directory))
        return Result(True, "Скриншот сохранён.")

    class FakeTimerManager:
        def __init__(self, say_func: Any) -> None:
            recorded.append(("TimerManager", say_func is say))

        def set_timer(self, seconds: int) -> Result:
            recorded.append(("timer_set", seconds))
            return Result(True, "Таймер поставлен.")

        def cancel_all(self) -> Result:
            recorded.append(("timer_cancel",))
            return Result(True, "Таймер отменён.")

    def fake_time_now() -> Result:
        recorded.append(("time_now",))
        return Result(True, "Сейчас 14 часов 5 минут.")

    def fake_date_today() -> Result:
        recorded.append(("date_today",))
        return Result(True, "Сегодня четверг, 17 декабря.")

    monkeypatch.setattr(apps, "open_app", fake_open_app)
    monkeypatch.setattr(apps, "open_site", fake_open_site)
    monkeypatch.setattr(apps, "web_search", fake_web_search)
    monkeypatch.setattr(volume, "volume_set", fake_volume_set)
    monkeypatch.setattr(volume, "volume_change", fake_volume_change)
    monkeypatch.setattr(volume, "mute", fake_mute)
    monkeypatch.setattr(media, "media", fake_media)
    monkeypatch.setattr(desktop, "windows_desktop", fake_windows_desktop)
    monkeypatch.setattr(desktop, "screenshot", fake_screenshot)
    monkeypatch.setattr(clock, "TimerManager", FakeTimerManager)
    monkeypatch.setattr(clock, "time_now", fake_time_now)
    monkeypatch.setattr(clock, "date_today", fake_date_today)

    registry = Registry()
    register_all(registry, say, shots, aliases)

    cases = [
        Call("open_app", {"name": "Discord"}),
        Call("open_site", {"site": "youtube"}),
        Call("browser_search", {"query": "рок и ролл"}),
        Call("volume_set", {"percent": 40}),
        Call("volume_change", {"delta": -10}),
        Call("mute", {"on": True}),
        Call("media", {"action": "pause"}),
        Call("windows_desktop", {"action": "minimize"}),
        Call("screenshot"),
        Call("timer_set", {"seconds": 300}),
        Call("timer_cancel"),
        Call("time_now"),
        Call("date_today"),
    ]
    for call in cases:
        result = registry.run(call)
        assert result.ok is True, call

    assert recorded == [
        ("TimerManager", True),
        ("open_app", "Discord", aliases),
        ("open_site", "youtube"),
        ("web_search", "рок и ролл"),
        ("volume_set", 40),
        ("volume_change", -10),
        ("mute", True),
        ("media", "pause"),
        ("windows_desktop", "minimize"),
        ("screenshot", shots),
        ("timer_set", 300),
        ("timer_cancel",),
        ("time_now",),
        ("date_today",),
    ]

    before = len(recorded)
    assert registry.run(Call("open_app", {})) == Result(False, "Не понял параметры команды.")
    assert registry.run(Call("volume_set", {"percent": 50, "extra": 1})) == Result(
        False, "Не понял параметры команды."
    )
    assert registry.run(Call("screenshot", {"a": 1})) == Result(False, "Не понял параметры команды.")
    assert registry.run(Call("unknown_tool")) == Result(False, "Я пока так не умею.")
    assert len(recorded) == before


# ---------------------------------------------------------------------------
# apps.py: индекс программ
# ---------------------------------------------------------------------------

@pytest.fixture
def clean_index():
    apps.reset_index()
    yield
    apps.reset_index()


def test_load_apps_parses_single_object_and_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = json.dumps({"Name": "Калькулятор", "AppID": "calc.id"}, ensure_ascii=False).encode("utf-8")
    captured: dict[str, Any] = {}

    def fake_run(cmd: list[str], **kwargs: Any) -> Any:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout=raw, stderr=b"")

    monkeypatch.setattr(
        apps,
        "subprocess",
        SimpleNamespace(run=fake_run, CREATE_NO_WINDOW=subprocess.CREATE_NO_WINDOW),
    )
    result = apps._load_apps()
    assert result == [apps.App("Калькулятор", "calc.id")]
    assert captured["cmd"] == [
        "powershell",
        "-NoProfile",
        "-Command",
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress",
    ]
    kwargs = captured["kwargs"]
    assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert kwargs["timeout"] == 30
    assert kwargs["capture_output"] is True
    assert kwargs.get("shell") is not True


def test_load_apps_parses_list_and_skips_bad_items(monkeypatch: pytest.MonkeyPatch) -> None:
    data = [
        {"Name": "Discord", "AppID": "discord.id"},
        {"Name": "Steam", "AppID": "steam.id"},
        {"Name": "", "AppID": "empty.name"},
        {"Name": "NoId"},
        "строка",
        {"Name": 123, "AppID": "bad.name"},
    ]
    raw = json.dumps(data).encode("utf-8")
    monkeypatch.setattr(
        apps,
        "subprocess",
        SimpleNamespace(
            run=lambda cmd, **kwargs: SimpleNamespace(returncode=0, stdout=raw, stderr=b""),
            CREATE_NO_WINDOW=subprocess.CREATE_NO_WINDOW,
        ),
    )
    assert apps._load_apps() == [apps.App("Discord", "discord.id"), apps.App("Steam", "steam.id")]


def test_load_apps_empty_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        apps,
        "subprocess",
        SimpleNamespace(
            run=lambda cmd, **kwargs: SimpleNamespace(returncode=0, stdout=b"  \r\n", stderr=b""),
            CREATE_NO_WINDOW=subprocess.CREATE_NO_WINDOW,
        ),
    )
    assert apps._load_apps() == []


def test_load_apps_powershell_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        apps,
        "subprocess",
        SimpleNamespace(
            run=lambda cmd, **kwargs: SimpleNamespace(returncode=1, stdout=b"", stderr=b"boom"),
            CREATE_NO_WINDOW=subprocess.CREATE_NO_WINDOW,
        ),
    )
    with pytest.raises(RuntimeError):
        apps._load_apps()


def test_load_apps_bad_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        apps,
        "subprocess",
        SimpleNamespace(
            run=lambda cmd, **kwargs: SimpleNamespace(returncode=0, stdout=b"not json", stderr=b""),
            CREATE_NO_WINDOW=subprocess.CREATE_NO_WINDOW,
        ),
    )
    with pytest.raises(ValueError):
        apps._load_apps()


def test_start_index_loads_once_in_background(
    monkeypatch: pytest.MonkeyPatch, clean_index: None
) -> None:
    calls: list[int] = []
    started = threading.Event()
    release = threading.Event()

    def fake_load() -> list[apps.App]:
        calls.append(1)
        started.set()
        release.wait(2)
        return [apps.App("Discord", "discord.id")]

    monkeypatch.setattr(apps, "_load_apps", fake_load)
    apps.start_index()
    apps.start_index()
    assert started.wait(2)
    release.set()
    result = apps.get_apps(timeout=5)
    assert result == [apps.App("Discord", "discord.id")]
    assert len(calls) == 1
    assert apps._thread is not None and apps._thread.daemon is True


def test_get_apps_timeout_returns_none(
    monkeypatch: pytest.MonkeyPatch, clean_index: None
) -> None:
    started = threading.Event()
    release = threading.Event()

    def fake_load() -> list[apps.App]:
        started.set()
        release.wait(5)
        return []

    monkeypatch.setattr(apps, "_load_apps", fake_load)
    apps.start_index()
    assert started.wait(2)
    assert apps.get_apps(timeout=0.05) is None
    release.set()
    assert apps._thread is not None
    apps._thread.join(timeout=2)


def test_get_apps_handles_load_error(monkeypatch: pytest.MonkeyPatch, clean_index: None) -> None:
    def fake_load() -> list[apps.App]:
        raise RuntimeError("нет PowerShell")

    monkeypatch.setattr(apps, "_load_apps", fake_load)
    assert apps.get_apps(timeout=5) == []
    # Индекс загружается один раз: повторный вызов не запускает загрузку снова.
    assert apps.get_apps(timeout=5) == []


# ---------------------------------------------------------------------------
# apps.py: find_app
# ---------------------------------------------------------------------------

SAMPLE_APPS = [
    apps.App("Discord", "discord.id"),
    apps.App("Discord PTB", "discord-ptb.id"),
    apps.App("Steam", "steam.id"),
    apps.App("Google Chrome", "chrome.id"),
    apps.App("Telegram", "telegram.id"),
    apps.App("Spotify", "spotify.id"),
    apps.App("Notepad", "notepad.id"),
    apps.App("Calculator", "calc.id"),
    apps.App("File Explorer", "explorer.id"),
    apps.App("Settings", "settings.id"),
    apps.App("OBS Studio", "obs.id"),
    apps.App("Visual Studio Code", "vscode.id"),
    apps.App("Minecraft Launcher", "minecraft.id"),
    apps.App("Uninstall Discord", "uninstall-discord.id"),
    apps.App("Удалить Steam", "uninstall-steam.id"),
    apps.App("Deinstallieren Spotify", "deinstallieren-spotify.id"),
    apps.App("Readme Notepad", "readme.id"),
    apps.App("Help Center", "help.id"),
    apps.App("Website Chrome", "website.id"),
]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("discord", "Discord"),
        ("DISCORD", "Discord"),
        ("Discord", "Discord"),
        ("  discord. ", "Discord"),
        ("дискорд", "Discord"),
        ("стим", "Steam"),
        ("steam", "Steam"),
        ("хром", "Google Chrome"),
        ("chrome", "Google Chrome"),
        ("телеграм", "Telegram"),
        ("telegram", "Telegram"),
        ("спотифай", "Spotify"),
        ("spotify", "Spotify"),
        ("блокнот", "Notepad"),
        ("калькулятор", "Calculator"),
        ("проводник", "File Explorer"),
        ("настройки", "Settings"),
        ("обс", "OBS Studio"),
        ("obs", "OBS Studio"),
        ("вс код", "Visual Studio Code"),
        ("vs code", "Visual Studio Code"),
        ("vscode", "Visual Studio Code"),
        ("майнкрафт", "Minecraft Launcher"),
        ("tele", "Telegram"),
        ("note", "Notepad"),
        ("disc", "Discord"),
        ("studio obs", "OBS Studio"),
        ("chrome google", "Google Chrome"),
        ("code visual", "Visual Studio Code"),
        ("discrd", "Discord"),
        ("notepd", "Notepad"),
        ("steaam", "Steam"),
        ("telegrm", "Telegram"),
        ("нотпад", "Notepad"),
    ],
)
def test_find_app_matches(query: str, expected: str) -> None:
    found = apps.find_app(query, SAMPLE_APPS, None)
    assert found is not None
    assert found.name == expected


@pytest.mark.parametrize(
    "query",
    [
        "superunknownapp",
        "help center",
        "uninstall discord",
        "readme notepad",
        "website chrome",
        "",
        "   ",
        "!!!",
        "майнкрафт",
        "обс",
    ],
)
def test_find_app_uncertain_returns_none(query: str) -> None:
    # Для «обс» и «майнкрафт» проверяем список без OBS и Minecraft.
    without = [a for a in SAMPLE_APPS if a.name not in ("OBS Studio", "Minecraft Launcher")]
    assert apps.find_app(query, without, None) is None


def test_find_app_not_str_and_empty_list() -> None:
    assert apps.find_app(None, SAMPLE_APPS, None) is None  # type: ignore[arg-type]
    assert apps.find_app(123, SAMPLE_APPS, None) is None  # type: ignore[arg-type]
    assert apps.find_app("discord", [], None) is None


def test_find_app_equal_score_prefers_shortest_name() -> None:
    candidates = [apps.App("Telegram Desktop", "long"), apps.App("Telegram", "short")]
    found = apps.find_app("teleg", candidates, None)
    assert found is not None
    assert found.name == "Telegram"

    candidates = [apps.App("Foo Baz Qux", "long"), apps.App("Foo Bar", "short")]
    found = apps.find_app("foo", candidates, None)
    assert found is not None
    assert found.name == "Foo Bar"


@pytest.mark.parametrize(
    ("query", "app_name"),
    [
        ("калькулятор", "Калькулятор"),
        ("калькулятор", "Rechner"),
        ("нотепад", "Notepad"),
        ("блокнот", "Блокнот"),
        ("блокнот", "Editor"),
        ("настройки", "Параметры"),
        ("настройки", "Einstellungen"),
        ("проводник", "Проводник"),
        ("проводник", "Datei-Explorer"),
        ("камера", "Kamera"),
        ("фото", "Fotos"),
    ],
)
def test_find_app_localized_system_names(query: str, app_name: str) -> None:
    installed = [apps.App(app_name, "id")]
    found = apps.find_app(query, installed, None)
    assert found is not None
    assert found.name == app_name


def test_find_app_user_alias_has_priority() -> None:
    installed = [apps.App("Google Chrome", "chrome.id"), apps.App("Firefox", "firefox.id")]
    found = apps.find_app("браузер", installed, {"Браузер": "Firefox"})
    assert found is not None
    assert found.name == "Firefox"


def test_find_app_user_alias_fallback_to_normal_search() -> None:
    installed = [apps.App("Discord", "discord.id")]
    found = apps.find_app("discord", installed, {"discord": "Несуществующая программа"})
    assert found is not None
    assert found.name == "Discord"


def test_find_app_ignores_junk_apps() -> None:
    installed = [
        apps.App("Uninstall Discord", "bad1"),
        apps.App("Удалить Discord", "bad2"),
        apps.App("Deinstallieren Discord", "bad3"),
        apps.App("Readme Discord", "bad4"),
        apps.App("Help Discord", "bad5"),
        apps.App("Website Discord", "bad6"),
    ]
    assert apps.find_app("discord", installed, None) is None


# ---------------------------------------------------------------------------
# apps.py: open_app
# ---------------------------------------------------------------------------

def test_open_app_launches_only_indexed_app_id(monkeypatch: pytest.MonkeyPatch) -> None:
    index = [apps.App("Discord", "com.squirrel.Discord.Discord")]
    timeouts: list[float] = []

    def fake_get_apps(timeout: float = 10.0) -> list[apps.App]:
        timeouts.append(timeout)
        return index

    started: list[str] = []
    monkeypatch.setattr(apps, "get_apps", fake_get_apps)
    monkeypatch.setattr(apps.os, "startfile", lambda target: started.append(target))
    result = apps.open_app("дискорд")
    assert result == Result(True, "Открываю Discord.")
    assert started == ["shell:AppsFolder\\com.squirrel.Discord.Discord"]
    assert timeouts == [10.0]


def test_open_app_uses_custom_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    index = [apps.App("Firefox", "firefox.id"), apps.App("Google Chrome", "chrome.id")]
    monkeypatch.setattr(apps, "get_apps", lambda timeout=10.0: index)
    started: list[str] = []
    monkeypatch.setattr(apps.os, "startfile", lambda target: started.append(target))
    result = apps.open_app("браузер", {"браузер": "Firefox"})
    assert result == Result(True, "Открываю Firefox.")
    assert started == ["shell:AppsFolder\\firefox.id"]


def test_open_app_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apps, "get_apps", lambda timeout=10.0: [apps.App("Discord", "discord.id")])
    started: list[str] = []
    monkeypatch.setattr(apps.os, "startfile", lambda target: started.append(target))
    result = apps.open_app("СуперПрограмма")
    assert result == Result(False, "Не нашёл программу СуперПрограмма.")
    assert started == []


def test_open_app_index_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apps, "get_apps", lambda timeout=10.0: None)
    started: list[str] = []
    monkeypatch.setattr(apps.os, "startfile", lambda target: started.append(target))
    result = apps.open_app("Discord")
    assert result.ok is False
    assert result.speech
    assert started == []


@pytest.mark.parametrize("name", ["", "   ", None, 123, []])
def test_open_app_invalid_name(monkeypatch: pytest.MonkeyPatch, name: Any) -> None:
    called: list[int] = []
    monkeypatch.setattr(apps, "get_apps", lambda timeout=10.0: called.append(1) or [])
    monkeypatch.setattr(apps.os, "startfile", lambda target: called.append(2))
    result = apps.open_app(name)
    assert result.ok is False
    assert result.speech
    assert called == []


def test_open_app_startfile_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apps, "get_apps", lambda timeout=10.0: [apps.App("Discord", "discord.id")])

    def failing_startfile(target: str) -> None:
        raise OSError("не запустилось")

    monkeypatch.setattr(apps.os, "startfile", failing_startfile)
    result = apps.open_app("Discord")
    assert result.ok is False
    assert "Discord" in result.speech


def test_open_app_waits_for_background_index(
    monkeypatch: pytest.MonkeyPatch, clean_index: None
) -> None:
    release = threading.Event()
    started = threading.Event()

    def fake_load() -> list[apps.App]:
        started.set()
        release.wait(2)
        return [apps.App("Discord", "discord.id")]

    monkeypatch.setattr(apps, "_load_apps", fake_load)
    launched: list[str] = []
    monkeypatch.setattr(apps.os, "startfile", lambda target: launched.append(target))
    apps.start_index()
    assert started.wait(2)
    timer = threading.Timer(0.05, release.set)
    timer.daemon = True
    timer.start()
    try:
        result = apps.open_app("Discord")
    finally:
        timer.cancel()
        release.set()
    assert result == Result(True, "Открываю Discord.")
    assert launched == ["shell:AppsFolder\\discord.id"]


# ---------------------------------------------------------------------------
# apps.py: open_site и web_search
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("site", "expected_url"),
    [
        ("youtube", "https://www.youtube.com"),
        ("YouTube", "https://www.youtube.com"),
        ("ютуб", "https://www.youtube.com"),
        ("github.com", "https://github.com"),
        ("GitHub.COM", "https://github.com"),
        ("sub.example.co.uk", "https://sub.example.co.uk"),
        ("my-site.ru", "https://my-site.ru"),
        ("a.co", "https://a.co"),
        ("chatgpt", "https://chatgpt.com"),
        ("google", "https://www.google.com"),
    ],
)
def test_open_site_valid(
    monkeypatch: pytest.MonkeyPatch, site: str, expected_url: str
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(apps.webbrowser, "open", lambda url: opened.append(url) or True)
    result = apps.open_site(site)
    assert result.ok is True
    assert opened == [expected_url]
    assert result.speech.startswith("Открываю ")


@pytest.mark.parametrize(
    "site",
    [
        "https://youtube.com",
        "http://example.com",
        "youtube.com/watch",
        "youtube.com:8080",
        "user@youtube.com",
        "youtu be.com",
        "localhost",
        "example",
        ".",
        "example.",
        ".example.com",
        "-example.com",
        "example-.com",
        "example..com",
        "example.c",
        "example.123",
        "example.com?x=1",
        "example.com#a",
        "foo_bar.com",
        "пример.рф",
        "",
        "   ",
        "unknownsite",
    ],
)
def test_open_site_invalid(monkeypatch: pytest.MonkeyPatch, site: str) -> None:
    opened: list[str] = []
    monkeypatch.setattr(apps.webbrowser, "open", lambda url: opened.append(url) or True)
    result = apps.open_site(site)
    assert result.ok is False
    assert result.speech
    assert opened == []


@pytest.mark.parametrize("site", [None, 123, []])
def test_open_site_invalid_type(monkeypatch: pytest.MonkeyPatch, site: Any) -> None:
    opened: list[str] = []
    monkeypatch.setattr(apps.webbrowser, "open", lambda url: opened.append(url) or True)
    result = apps.open_site(site)
    assert result.ok is False
    assert opened == []


def test_open_site_browser_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apps.webbrowser, "open", lambda url: False)
    assert apps.open_site("youtube.com").ok is False

    def failing_open(url: str) -> bool:
        raise RuntimeError("нет браузера")

    monkeypatch.setattr(apps.webbrowser, "open", failing_open)
    assert apps.open_site("youtube.com").ok is False


def test_web_search_opens_google(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(apps.webbrowser, "open", lambda url: opened.append(url) or True)
    result = apps.web_search("рок и ролл")
    assert result == Result(True, "Ищу в интернете.")
    assert opened == ["https://www.google.com/search?q=" + quote_plus("рок и ролл")]
    assert "+" in opened[0]
    assert "%D1%80" in opened[0]


def test_web_search_encodes_ascii(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(apps.webbrowser, "open", lambda url: opened.append(url) or True)
    result = apps.web_search("hello world")
    assert result.ok is True
    assert opened == ["https://www.google.com/search?q=hello+world"]


@pytest.mark.parametrize("query", ["", "   ", None, 123, []])
def test_web_search_invalid(monkeypatch: pytest.MonkeyPatch, query: Any) -> None:
    opened: list[str] = []
    monkeypatch.setattr(apps.webbrowser, "open", lambda url: opened.append(url) or True)
    result = apps.web_search(query)
    assert result.ok is False
    assert result.speech
    assert opened == []


def test_web_search_browser_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apps.webbrowser, "open", lambda url: False)
    assert apps.web_search("test").ok is False


# ---------------------------------------------------------------------------
# volume.py
# ---------------------------------------------------------------------------

class FakeEndpoint:
    def __init__(self, scalar: float = 0.5, muted: bool = False) -> None:
        self.scalar = scalar
        self.muted = muted
        self.calls: list[tuple[Any, ...]] = []
        self.fail: Exception | None = None

    def GetMasterVolumeLevelScalar(self) -> float:
        self.calls.append(("get_scalar",))
        if self.fail is not None:
            raise self.fail
        return self.scalar

    def SetMasterVolumeLevelScalar(self, value: float, context: Any) -> None:
        self.calls.append(("set_scalar", value, context))
        if self.fail is not None:
            raise self.fail
        self.scalar = value

    def GetMute(self) -> int:
        self.calls.append(("get_mute",))
        return int(self.muted)

    def SetMute(self, value: int, context: Any) -> None:
        self.calls.append(("set_mute", value, context))
        if self.fail is not None:
            raise self.fail
        self.muted = bool(value)


class FakeSpeakers:
    def __init__(self, endpoint: FakeEndpoint) -> None:
        self.EndpointVolume = endpoint


def _setup_volume(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: FakeEndpoint | None = None,
    speakers_error: Exception | None = None,
) -> tuple[FakeEndpoint, list[str]]:
    ep = endpoint if endpoint is not None else FakeEndpoint()
    com_calls: list[str] = []

    def get_speakers() -> Any:
        if speakers_error is not None:
            raise speakers_error
        return FakeSpeakers(ep)

    monkeypatch.setattr(
        volume, "AudioUtilities", SimpleNamespace(GetSpeakers=get_speakers)
    )
    monkeypatch.setattr(volume, "ensure_com", lambda: com_calls.append("init"))
    return ep, com_calls


@pytest.mark.parametrize("percent", [0, 40, 100])
def test_volume_set(monkeypatch: pytest.MonkeyPatch, percent: int) -> None:
    ep, com_calls = _setup_volume(monkeypatch)
    result = volume.volume_set(percent)
    assert result == Result(True, f"Громкость {percent}%.")
    assert ep.scalar == pytest.approx(percent / 100.0)
    assert ("set_scalar", percent / 100.0, None) in ep.calls
    assert com_calls == ["init"]


@pytest.mark.parametrize("percent", [-1, 101, True, False, 40.0, "40", None, [40]])
def test_volume_set_invalid(monkeypatch: pytest.MonkeyPatch, percent: Any) -> None:
    ep, com_calls = _setup_volume(monkeypatch)
    result = volume.volume_set(percent)
    assert result.ok is False
    assert result.speech
    assert ep.calls == []
    assert com_calls == []


def test_volume_set_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    ep, com_calls = _setup_volume(monkeypatch)
    ep.fail = OSError("com error")
    result = volume.volume_set(30)
    assert result.ok is False
    assert result.speech
    assert com_calls == ["init"]


def test_volume_set_no_device(monkeypatch: pytest.MonkeyPatch) -> None:
    _, com_calls = _setup_volume(monkeypatch, speakers_error=RuntimeError("нет устройства"))
    result = volume.volume_set(30)
    assert result.ok is False
    assert com_calls == ["init"]


def test_volume_change_up_unmutes(monkeypatch: pytest.MonkeyPatch) -> None:
    ep, com_calls = _setup_volume(monkeypatch, FakeEndpoint(0.4, muted=True))
    result = volume.volume_change(10)
    assert result == Result(True, "Громкость 50%.")
    assert ep.scalar == pytest.approx(0.5)
    assert ep.muted is False
    assert ("set_mute", 0, None) in ep.calls
    assert ("set_scalar", 0.5, None) in ep.calls
    # Сначала снимаем mute, потом меняем громкость.
    assert ep.calls.index(("set_mute", 0, None)) < ep.calls.index(("set_scalar", 0.5, None))
    assert com_calls == ["init"]


def test_volume_change_down_keeps_mute(monkeypatch: pytest.MonkeyPatch) -> None:
    ep, _ = _setup_volume(monkeypatch, FakeEndpoint(0.4, muted=True))
    result = volume.volume_change(-10)
    assert result == Result(True, "Громкость 30%.")
    assert ep.scalar == pytest.approx(0.3)
    assert ep.muted is True
    assert not [c for c in ep.calls if c[0] == "set_mute"]


@pytest.mark.parametrize(
    ("start", "delta", "expected"),
    [
        (0.95, 20, 100),
        (0.05, -20, 0),
        (0.4, 0, 40),
        (0.944, 1, 95),
        (0.4, 100, 100),
        (0.4, -100, 0),
    ],
)
def test_volume_change_clamps(
    monkeypatch: pytest.MonkeyPatch, start: float, delta: int, expected: int
) -> None:
    ep, _ = _setup_volume(monkeypatch, FakeEndpoint(start))
    result = volume.volume_change(delta)
    assert result == Result(True, f"Громкость {expected}%.")
    assert ep.scalar == pytest.approx(expected / 100.0)


@pytest.mark.parametrize("delta", [-101, 101, True, False, 10.0, "10", None])
def test_volume_change_invalid(monkeypatch: pytest.MonkeyPatch, delta: Any) -> None:
    ep, com_calls = _setup_volume(monkeypatch)
    result = volume.volume_change(delta)
    assert result.ok is False
    assert result.speech
    assert ep.calls == []
    assert com_calls == []


def test_volume_change_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    ep, com_calls = _setup_volume(monkeypatch)
    ep.fail = OSError("com error")
    result = volume.volume_change(10)
    assert result.ok is False
    assert com_calls == ["init"]


def test_mute_true_and_false(monkeypatch: pytest.MonkeyPatch) -> None:
    ep, com_calls = _setup_volume(monkeypatch, FakeEndpoint(0.5, muted=False))
    result = volume.mute(True)
    assert result == Result(True, "Звук выключен.")
    assert ep.muted is True
    assert ("set_mute", 1, None) in ep.calls
    assert com_calls == ["init"]

    result = volume.mute(False)
    assert result == Result(True, "Звук включён.")
    assert ep.muted is False
    assert ("set_mute", 0, None) in ep.calls
    assert com_calls == ["init", "init"]


@pytest.mark.parametrize("on", [1, 0, "true", None, 1.0])
def test_mute_invalid(monkeypatch: pytest.MonkeyPatch, on: Any) -> None:
    ep, com_calls = _setup_volume(monkeypatch)
    result = volume.mute(on)
    assert result.ok is False
    assert result.speech
    assert ep.calls == []
    assert com_calls == []


def test_mute_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    ep, com_calls = _setup_volume(monkeypatch)
    ep.fail = OSError("com error")
    result = volume.mute(True)
    assert result.ok is False
    assert com_calls == ["init"]


def test_get_volume_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    ep, com_calls = _setup_volume(monkeypatch, FakeEndpoint(0.94))
    assert volume.get_volume() == 94
    assert not [c for c in ep.calls if c[0] != "get_scalar"]
    assert com_calls == ["init"]


# ---------------------------------------------------------------------------
# media.py
# ---------------------------------------------------------------------------

class FakeSession:
    def __init__(self, result: bool = True, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[str] = []

    async def _run(self, name: str) -> bool:
        self.calls.append(name)
        if self.error is not None:
            raise self.error
        return self.result

    async def try_play_async(self) -> bool:
        return await self._run("play")

    async def try_pause_async(self) -> bool:
        return await self._run("pause")

    async def try_toggle_play_pause_async(self) -> bool:
        return await self._run("toggle")

    async def try_skip_next_async(self) -> bool:
        return await self._run("next")

    async def try_skip_previous_async(self) -> bool:
        return await self._run("previous")


def _setup_media(
    monkeypatch: pytest.MonkeyPatch,
    session: FakeSession | None,
    manager_error: Exception | None = None,
) -> tuple[list[str], list[str]]:
    com_calls: list[str] = []
    requests: list[str] = []

    class FakeManager:
        @classmethod
        async def request_async(cls) -> "FakeManager":
            requests.append("request")
            if manager_error is not None:
                raise manager_error
            return cls()

        def get_current_session(self) -> FakeSession | None:
            return session

    monkeypatch.setattr(
        media, "GlobalSystemMediaTransportControlsSessionManager", FakeManager
    )
    monkeypatch.setattr(media, "ensure_com", lambda: com_calls.append("init"))
    return com_calls, requests


@pytest.mark.parametrize(
    ("action", "expected_call"),
    [
        ("play", "play"),
        ("pause", "pause"),
        ("toggle", "toggle"),
        ("next", "next"),
        ("previous", "previous"),
    ],
)
def test_media_actions_use_explicit_methods(
    monkeypatch: pytest.MonkeyPatch, action: str, expected_call: str
) -> None:
    session = FakeSession(result=True)
    com_calls, requests = _setup_media(monkeypatch, session)
    result = media.media(action)
    assert result == Result(True, "")
    assert result.speech == ""
    assert session.calls == [expected_call]
    assert requests == ["request"]
    assert com_calls == ["init"]


def test_media_pause_does_not_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    session = FakeSession(result=True)
    _setup_media(monkeypatch, session)
    media.media("pause")
    assert session.calls == ["pause"]
    assert "toggle" not in session.calls


def test_media_player_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    session = FakeSession(result=False)
    com_calls, _ = _setup_media(monkeypatch, session)
    result = media.media("play")
    assert result == Result(False, "Плеер не ответил.")
    assert session.calls == ["play"]
    assert com_calls == ["init"]


def test_media_no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    com_calls, requests = _setup_media(monkeypatch, None)
    result = media.media("play")
    assert result == Result(False, "Сейчас ничего не играет.")
    assert requests == ["request"]
    assert com_calls == ["init"]


@pytest.mark.parametrize("action", ["stop", "", "PLAY", None, 1, ["play"]])
def test_media_invalid_action(monkeypatch: pytest.MonkeyPatch, action: Any) -> None:
    session = FakeSession(result=True)
    com_calls, requests = _setup_media(monkeypatch, session)
    result = media.media(action)
    assert result.ok is False
    assert result.speech
    assert session.calls == []
    assert requests == []
    assert com_calls == []


def test_media_manager_error(monkeypatch: pytest.MonkeyPatch) -> None:
    com_calls, requests = _setup_media(
        monkeypatch, None, manager_error=RuntimeError("winrt error")
    )
    result = media.media("play")
    assert result.ok is False
    assert result.speech
    assert requests == ["request"]
    assert com_calls == ["init"]


def test_media_session_method_error(monkeypatch: pytest.MonkeyPatch) -> None:
    session = FakeSession(result=True, error=RuntimeError("player error"))
    com_calls, _ = _setup_media(monkeypatch, session)
    result = media.media("pause")
    assert result.ok is False
    assert session.calls == ["pause"]
    assert com_calls == ["init"]


# ---------------------------------------------------------------------------
# desktop.py
# ---------------------------------------------------------------------------

class FakeShell:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[str] = []

    def MinimizeAll(self) -> None:
        self.calls.append("minimize")
        if self.error is not None:
            raise self.error

    def UndoMinimizeALL(self) -> None:
        self.calls.append("restore")
        if self.error is not None:
            raise self.error


def _setup_desktop_com(
    monkeypatch: pytest.MonkeyPatch,
    shell: FakeShell | None = None,
    create_error: Exception | None = None,
) -> tuple[list[str], list[str], FakeShell]:
    com_calls: list[str] = []
    created: list[str] = []
    actual_shell = shell if shell is not None else FakeShell()

    def fake_create(prog_id: str) -> FakeShell:
        created.append(prog_id)
        if create_error is not None:
            raise create_error
        return actual_shell

    monkeypatch.setattr(desktop, "ensure_com", lambda: com_calls.append("init"))
    monkeypatch.setattr(desktop.comtypes.client, "CreateObject", fake_create)
    return com_calls, created, actual_shell


def test_windows_desktop_minimize(monkeypatch: pytest.MonkeyPatch) -> None:
    com_calls, created, shell = _setup_desktop_com(monkeypatch)
    result = desktop.windows_desktop("minimize")
    assert result == Result(True, "Готово.")
    assert shell.calls == ["minimize"]
    assert created == ["Shell.Application"]
    assert com_calls == ["init"]


def test_windows_desktop_restore(monkeypatch: pytest.MonkeyPatch) -> None:
    com_calls, created, shell = _setup_desktop_com(monkeypatch)
    result = desktop.windows_desktop("restore")
    assert result == Result(True, "Готово.")
    assert shell.calls == ["restore"]
    assert created == ["Shell.Application"]
    assert com_calls == ["init"]


@pytest.mark.parametrize("action", ["close", "", None, 1, ["minimize"]])
def test_windows_desktop_invalid(monkeypatch: pytest.MonkeyPatch, action: Any) -> None:
    com_calls, created, shell = _setup_desktop_com(monkeypatch)
    result = desktop.windows_desktop(action)
    assert result.ok is False
    assert result.speech
    assert shell.calls == []
    assert created == []
    assert com_calls == []


def test_windows_desktop_create_error(monkeypatch: pytest.MonkeyPatch) -> None:
    com_calls, _, _ = _setup_desktop_com(
        monkeypatch, create_error=OSError("shell error")
    )
    result = desktop.windows_desktop("minimize")
    assert result.ok is False
    assert com_calls == ["init"]


def test_windows_desktop_method_error(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = FakeShell(error=RuntimeError("shell error"))
    com_calls, _, _ = _setup_desktop_com(monkeypatch, shell=shell)
    result = desktop.windows_desktop("restore")
    assert result.ok is False
    assert com_calls == ["init"]


class FakeDateTime(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> "FakeDateTime":
        return cls(2026, 12, 17, 14, 30, 5)


class FakeImage:
    def __init__(self) -> None:
        self.saved: list[Path] = []

    def save(self, path: Path) -> None:
        self.saved.append(Path(path))
        Path(path).write_bytes(b"fake-png")


def test_screenshot_saves_all_screens(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "Jarvis"
    image = FakeImage()
    grab_calls: list[bool] = []

    def fake_grab(all_screens: bool = False) -> FakeImage:
        grab_calls.append(all_screens)
        return image

    monkeypatch.setattr(desktop, "ImageGrab", SimpleNamespace(grab=fake_grab))
    monkeypatch.setattr(desktop, "datetime", FakeDateTime)
    result = desktop.screenshot(target)
    assert result == Result(True, "Скриншот сохранён.")
    assert grab_calls == [True]
    expected = target / "Jarvis 2026-12-17 14-30-05.png"
    assert expected.exists()
    assert image.saved == [expected]


def test_screenshot_does_not_overwrite(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "shots"
    target.mkdir()
    first = target / "Jarvis 2026-12-17 14-30-05.png"
    first.write_bytes(b"old")
    image = FakeImage()
    monkeypatch.setattr(
        desktop, "ImageGrab", SimpleNamespace(grab=lambda all_screens=False: image)
    )
    monkeypatch.setattr(desktop, "datetime", FakeDateTime)

    result = desktop.screenshot(target)
    assert result.ok is True
    assert first.read_bytes() == b"old"
    second = target / "Jarvis 2026-12-17 14-30-05 (2).png"
    assert second.exists()
    assert second.read_bytes() == b"fake-png"
    assert image.saved == [second]

    result = desktop.screenshot(target)
    assert result.ok is True
    third = target / "Jarvis 2026-12-17 14-30-05 (3).png"
    assert third.exists()
    assert first.read_bytes() == b"old"
    assert second.read_bytes() == b"fake-png"
    assert image.saved == [second, third]


def test_screenshot_grab_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def failing_grab(all_screens: bool = False) -> Any:
        raise OSError("экран недоступен")

    monkeypatch.setattr(desktop, "ImageGrab", SimpleNamespace(grab=failing_grab))
    monkeypatch.setattr(desktop, "datetime", FakeDateTime)
    result = desktop.screenshot(tmp_path / "shots")
    assert result.ok is False
    assert result.speech


# ---------------------------------------------------------------------------
# clock.py: время и дата
# ---------------------------------------------------------------------------

def _install_datetime(
    monkeypatch: pytest.MonkeyPatch, year: int, month: int, day: int, hour: int, minute: int
) -> None:
    class FakeDT(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> "FakeDT":
            return cls(year, month, day, hour, minute, 0)

    monkeypatch.setattr(clock, "datetime", FakeDT)


@pytest.mark.parametrize(
    ("hour", "minute", "expected"),
    [
        (14, 5, "Сейчас 14 часов 5 минут."),
        (1, 1, "Сейчас 1 час 1 минута."),
        (2, 2, "Сейчас 2 часа 2 минуты."),
        (3, 3, "Сейчас 3 часа 3 минуты."),
        (4, 24, "Сейчас 4 часа 24 минуты."),
        (21, 21, "Сейчас 21 час 21 минута."),
        (22, 22, "Сейчас 22 часа 22 минуты."),
        (11, 11, "Сейчас 11 часов 11 минут."),
        (12, 12, "Сейчас 12 часов 12 минут."),
        (20, 14, "Сейчас 20 часов 14 минут."),
        (23, 59, "Сейчас 23 часа 59 минут."),
        (0, 0, "Сейчас 0 часов 0 минут."),
        (0, 1, "Сейчас 0 часов 1 минута."),
    ],
)
def test_time_now(
    monkeypatch: pytest.MonkeyPatch, hour: int, minute: int, expected: str
) -> None:
    _install_datetime(monkeypatch, 2026, 12, 17, hour, minute)
    assert clock.time_now() == Result(True, expected)


@pytest.mark.parametrize(
    ("year", "month", "day", "expected"),
    [
        (2026, 6, 1, "Сегодня понедельник, первое июня."),
        (2026, 9, 1, "Сегодня вторник, первое сентября."),
        (2026, 4, 1, "Сегодня среда, первое апреля."),
        (2026, 12, 17, "Сегодня четверг, семнадцатое декабря."),
        (2026, 9, 4, "Сегодня пятница, четвёртое сентября."),
        (2026, 2, 14, "Сегодня суббота, четырнадцатое февраля."),
        (2026, 3, 8, "Сегодня воскресенье, восьмое марта."),
        (2026, 1, 1, "Сегодня четверг, первое января."),
        (2026, 5, 9, "Сегодня суббота, девятое мая."),
        (2026, 7, 4, "Сегодня суббота, четвёртое июля."),
        (2026, 8, 20, "Сегодня четверг, двадцатое августа."),
        (2026, 10, 5, "Сегодня понедельник, пятое октября."),
        (2026, 11, 1, "Сегодня воскресенье, первое ноября."),
    ],
)
def test_date_today(
    monkeypatch: pytest.MonkeyPatch, year: int, month: int, day: int, expected: str
) -> None:
    _install_datetime(monkeypatch, year, month, day, 10, 0)
    assert clock.date_today() == Result(True, expected)


@pytest.mark.parametrize(
    ("n", "expected"),
    [
        (1, "час"),
        (2, "часа"),
        (5, "часов"),
        (11, "часов"),
        (14, "часов"),
        (21, "час"),
        (22, "часа"),
        (0, "часов"),
        (111, "часов"),
        (121, "час"),
    ],
)
def test_plural(n: int, expected: str) -> None:
    assert clock.plural(n, "час", "часа", "часов") == expected


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (1, "1 секунду"),
        (2, "2 секунды"),
        (5, "5 секунд"),
        (11, "11 секунд"),
        (21, "21 секунду"),
        (60, "1 минуту"),
        (61, "1 минуту 1 секунду"),
        (90, "1 минуту 30 секунд"),
        (120, "2 минуты"),
        (300, "5 минут"),
        (3599, "59 минут 59 секунд"),
        (3600, "1 час"),
        (3601, "1 час 1 секунду"),
        (3660, "1 час 1 минуту"),
        (3661, "1 час 1 минуту 1 секунду"),
        (7200, "2 часа"),
        (86400, "24 часа"),
    ],
)
def test_duration_words(seconds: int, expected: str) -> None:
    assert clock.duration_words(seconds) == expected


# ---------------------------------------------------------------------------
# clock.py: таймеры
# ---------------------------------------------------------------------------

class FakeTimer:
    def __init__(self, seconds: int, func: Any) -> None:
        self.seconds = seconds
        self.func = func
        self.daemon = False
        self.started = False
        self.cancelled = False

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        self.func()


def _setup_timers(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[clock.TimerManager, list[FakeTimer], list[bool], list[str]]:
    created: list[FakeTimer] = []

    def fake_timer(seconds: int, func: Any) -> FakeTimer:
        timer = FakeTimer(seconds, func)
        created.append(timer)
        return timer

    monkeypatch.setattr(
        clock,
        "threading",
        SimpleNamespace(Timer=fake_timer, Lock=threading.Lock),
    )
    beeps: list[bool] = []
    monkeypatch.setattr(
        clock, "winsound", SimpleNamespace(MessageBeep=lambda: beeps.append(True))
    )
    said: list[str] = []
    manager = clock.TimerManager(said.append)
    return manager, created, beeps, said


def test_timer_set_and_fire(monkeypatch: pytest.MonkeyPatch) -> None:
    manager, created, beeps, said = _setup_timers(monkeypatch)
    result = manager.set_timer(300)
    assert result == Result(True, "Таймер на 5 минут поставлен.")
    assert len(created) == 1
    timer = created[0]
    assert timer.seconds == 300
    assert timer.daemon is True
    assert timer.started is True
    assert beeps == []
    assert said == []

    timer.fire()
    assert beeps == [True]
    assert said == ["Таймер на 5 минут завершён."]
    assert manager.cancel_all() == Result(False, "Таймеров нет.")


def test_timers_multiple_and_cancel_all(monkeypatch: pytest.MonkeyPatch) -> None:
    manager, created, beeps, said = _setup_timers(monkeypatch)
    assert manager.set_timer(300) == Result(True, "Таймер на 5 минут поставлен.")
    assert manager.set_timer(10) == Result(True, "Таймер на 10 секунд поставлен.")
    assert manager.set_timer(61) == Result(True, "Таймер на 1 минуту 1 секунду поставлен.")
    assert len(created) == 3
    assert [t.seconds for t in created] == [300, 10, 61]
    assert all(t.daemon and t.started for t in created)

    result = manager.cancel_all()
    assert result == Result(True, "Таймер отменён.")
    assert all(t.cancelled for t in created)
    assert manager.cancel_all() == Result(False, "Таймеров нет.")
    assert beeps == []
    assert said == []


def test_timer_fires_independently(monkeypatch: pytest.MonkeyPatch) -> None:
    manager, created, beeps, said = _setup_timers(monkeypatch)
    manager.set_timer(5)
    manager.set_timer(10)
    created[1].fire()
    assert beeps == [True]
    assert said == ["Таймер на 10 секунд завершён."]
    created[0].fire()
    assert beeps == [True, True]
    assert said == ["Таймер на 10 секунд завершён.", "Таймер на 5 секунд завершён."]


@pytest.mark.parametrize("seconds", [1, 86400])
def test_timer_boundaries(monkeypatch: pytest.MonkeyPatch, seconds: int) -> None:
    manager, created, _, _ = _setup_timers(monkeypatch)
    result = manager.set_timer(seconds)
    assert result.ok is True
    assert created[0].seconds == seconds


@pytest.mark.parametrize("seconds", [0, -5, 86401, True, False, 5.0, "5", None, [5]])
def test_timer_set_invalid(monkeypatch: pytest.MonkeyPatch, seconds: Any) -> None:
    manager, created, _, said = _setup_timers(monkeypatch)
    result = manager.set_timer(seconds)
    assert result.ok is False
    assert result.speech
    assert created == []
    assert said == []


def test_timer_beep_error_still_speaks(monkeypatch: pytest.MonkeyPatch) -> None:
    manager, created, _, said = _setup_timers(monkeypatch)

    def failing_beep() -> None:
        raise RuntimeError("нет звука")

    monkeypatch.setattr(clock, "winsound", SimpleNamespace(MessageBeep=failing_beep))
    manager.set_timer(5)
    created[0].fire()
    assert said == ["Таймер на 5 секунд завершён."]


def test_timer_say_error_does_not_break_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[FakeTimer] = []

    def fake_timer(seconds: int, func: Any) -> FakeTimer:
        timer = FakeTimer(seconds, func)
        created.append(timer)
        return timer

    monkeypatch.setattr(
        clock,
        "threading",
        SimpleNamespace(Timer=fake_timer, Lock=threading.Lock),
    )
    monkeypatch.setattr(clock, "winsound", SimpleNamespace(MessageBeep=lambda: None))

    def bad_say(text: str) -> None:
        raise RuntimeError("нет голоса")

    manager = clock.TimerManager(bad_say)
    manager.set_timer(5)
    created[0].fire()
    assert manager.cancel_all() == Result(False, "Таймеров нет.")
