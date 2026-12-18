"""Действия с окнами (задание F): WinAPI и запуск программ подменяются."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from jarvis.actions import apps, register_all, windows
from jarvis.core import CONFIRM, SAFE, Call, Registry, Result


@dataclass
class FakeWindow:
    hwnd: int
    pid: int
    title: str
    cls: str
    exe: str
    name: str
    visible: bool = True
    cloaked: bool = False


def _install_windows(
    monkeypatch: pytest.MonkeyPatch,
    items: list[FakeWindow],
    *,
    current_pid: int = 4242,
    post_result: bool = True,
) -> tuple[list[int], list[tuple[int, int]]]:
    by_hwnd = {item.hwnd: item for item in items}
    by_pid = {item.pid: item.exe for item in items}
    name_by_exe = {item.exe.casefold(): item.name for item in items if item.exe}
    monkeypatch.setattr(windows, "os", SimpleNamespace(getpid=lambda: current_pid))
    monkeypatch.setattr(windows, "_enum_windows", lambda: [item.hwnd for item in items])
    monkeypatch.setattr(windows, "_is_visible", lambda hwnd: by_hwnd[hwnd].visible)
    monkeypatch.setattr(windows, "_is_cloaked", lambda hwnd: by_hwnd[hwnd].cloaked)
    monkeypatch.setattr(windows, "_window_title", lambda hwnd: by_hwnd[hwnd].title)
    monkeypatch.setattr(windows, "_window_class", lambda hwnd: by_hwnd[hwnd].cls)
    monkeypatch.setattr(windows, "_window_pid", lambda hwnd: by_hwnd[hwnd].pid)
    monkeypatch.setattr(windows, "_process_exe_path", lambda pid: by_pid.get(pid, ""))
    monkeypatch.setattr(
        windows,
        "_app_display_name",
        lambda exe: name_by_exe.get(exe.casefold(), Path(exe).stem if exe else ""),
    )
    posted_hwnds: list[int] = []

    def fake_post(hwnd: int) -> bool:
        posted_hwnds.append(hwnd)
        return post_result

    monkeypatch.setattr(windows, "_post_close", fake_post)
    return posted_hwnds, posted_hwnds


def _discord_and_chrome() -> list[FakeWindow]:
    return [
        FakeWindow(1, 100, "Личный чат Discord", "Chrome_WidgetWin_1", r"C:\Apps\Discord\Discord.exe", "Discord"),
        FakeWindow(2, 100, "Discord — ещё окно", "Chrome_WidgetWin_1", r"C:\Apps\Discord\Discord.exe", "Discord"),
        FakeWindow(3, 101, "Вкладка с чем-то личным", "Chrome_WidgetWin_1", r"C:\Apps\Chrome\chrome.exe", "Google Chrome"),
    ]


# ---------------------------------------------------------------------------
# list_windows
# ---------------------------------------------------------------------------

def test_list_windows_filters_and_deduplicates(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    items = _discord_and_chrome() + [
        FakeWindow(4, 102, "Скрытое окно", "X", r"C:\Apps\Hidden\hidden.exe", "Hidden", visible=False),
        FakeWindow(5, 103, "Свёрнутое DWM", "X", r"C:\Apps\Cloaked\cloaked.exe", "Cloaked", cloaked=True),
        FakeWindow(6, 104, "   ", "X", r"C:\Apps\Blank\blank.exe", "Blank"),
        FakeWindow(7, 105, "Program Manager", "Progman", r"C:\Windows\explorer.exe", "Explorer"),
        # Окно 8 принадлежит текущему процессу Jarvis.
        FakeWindow(8, 4242, "Jarvis", "QtWidget", r"C:\Windows\pythonw.exe", "Python"),
        FakeWindow(9, 107, "Jarvis helper", "QtWidget", r"C:\Apps\Jarvis\jarvis.exe", "Jarvis"),
        FakeWindow(10, 108, "Steam", "SDL_app", r"C:\Apps\Steam\steam.exe", "Steam"),
    ]
    _, posted = _install_windows(monkeypatch, items)
    caplog.set_level(logging.DEBUG)
    result = windows.list_windows()
    assert result == Result(True, "Открыты: Discord, Google Chrome, Steam.")
    assert posted == []
    for secret in ("Личный чат", "Вкладка с чем-то личным", "Скрытое", "Свёрнутое", "Program Manager"):
        assert secret not in result.speech
        assert secret not in caplog.text


def test_list_windows_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_windows(monkeypatch, [])
    result = windows.list_windows()
    assert result == Result(True, "Открытых окон нет.")


def test_list_windows_limits_to_15(monkeypatch: pytest.MonkeyPatch) -> None:
    items = [
        FakeWindow(i, 200 + i, f"title {i}", "X", rf"C:\Apps\App{i}\app{i}.exe", f"Program {i}")
        for i in range(1, 21)
    ]
    _install_windows(monkeypatch, items)
    result = windows.list_windows()
    assert result.ok is True
    assert result.speech.startswith("Открыты: Program 1, ")
    assert result.speech.endswith("Program 15.")
    for i in range(16, 21):
        assert f"Program {i}" not in result.speech


# ---------------------------------------------------------------------------
# close_app
# ---------------------------------------------------------------------------

def test_close_app_closes_all_windows_of_program(monkeypatch: pytest.MonkeyPatch) -> None:
    posted_hwnds, _ = _install_windows(monkeypatch, _discord_and_chrome())
    result = windows.close_app("дискорд")
    assert result == Result(True, "Закрываю Discord.")
    assert posted_hwnds == [1, 2]


def test_close_app_not_running(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = []
    _install_windows(monkeypatch, _discord_and_chrome())
    monkeypatch.setattr(windows, "_post_close", lambda hwnd: posted.append(hwnd) or True)
    result = windows.close_app("Steam")
    assert result == Result(False, "Программа Steam не запущена.")
    assert posted == []


@pytest.mark.parametrize("name", ["", "   ", None, 123, []])
def test_close_app_invalid_name(
    monkeypatch: pytest.MonkeyPatch, name: Any
) -> None:
    posted: list[int] = []
    _install_windows(monkeypatch, _discord_and_chrome())
    monkeypatch.setattr(windows, "_post_close", lambda hwnd: posted.append(hwnd) or True)
    result = windows.close_app(name)
    assert result.ok is False
    assert result.speech
    assert posted == []


def test_close_app_custom_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    posted_hwnds, _ = _install_windows(monkeypatch, _discord_and_chrome())
    result = windows.close_app("браузер", {"браузер": "Google Chrome"})
    assert result == Result(True, "Закрываю Google Chrome.")
    assert posted_hwnds == [3]


def test_close_app_does_not_touch_desktop_and_taskbar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    items = [
        FakeWindow(10, 300, "Program Manager", "Progman", r"C:\Windows\explorer.exe", "Explorer"),
        FakeWindow(11, 300, "", "WorkerW", r"C:\Windows\explorer.exe", "Explorer"),
        FakeWindow(12, 300, "", "Shell_TrayWnd", r"C:\Windows\explorer.exe", "Explorer"),
        FakeWindow(13, 300, "Downloads", "CabinetWClass", r"C:\Windows\explorer.exe", "Explorer"),
    ]
    posted_hwnds, _ = _install_windows(monkeypatch, items)
    result = windows.close_app("explorer")
    assert result == Result(True, "Закрываю Explorer.")
    assert posted_hwnds == [13]


def test_close_app_post_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_windows(monkeypatch, _discord_and_chrome(), post_result=False)
    result = windows.close_app("Discord")
    assert result == Result(False, "Не получилось закрыть Discord.")


def test_close_app_does_not_kill_process(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_windows(monkeypatch, _discord_and_chrome())
    # В модуле нет вызовов завершения процесса; закрытие идёт только через PostMessageW.
    assert not hasattr(windows, "TerminateProcess")
    assert windows.WM_CLOSE == 0x0010


# ---------------------------------------------------------------------------
# open_folder
# ---------------------------------------------------------------------------

def _install_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[list[str], list[str]]:
    known_calls: list[str] = []
    started: list[str] = []

    def fake_known(name: str) -> Path:
        known_calls.append(name)
        if name == "jarvis_screenshots":
            return tmp_path / "Pictures"
        return tmp_path / name

    def fake_start(target: Any) -> None:
        started.append(str(target))

    monkeypatch.setattr(windows, "_known_folder_path", fake_known)
    monkeypatch.setattr(
        windows,
        "os",
        SimpleNamespace(getpid=lambda: 4242, startfile=fake_start),
    )
    return known_calls, started


@pytest.mark.parametrize(
    ("name", "title"),
    [
        ("downloads", "Загрузки"),
        ("desktop", "Рабочий стол"),
        ("documents", "Документы"),
        ("pictures", "Изображения"),
        ("music", "Музыка"),
        ("videos", "Видео"),
    ],
)
def test_open_folder_known_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, title: str
) -> None:
    known_calls, started = _install_folder(monkeypatch, tmp_path)
    result = windows.open_folder(name)
    assert result == Result(True, f"Открываю {title}.")
    assert known_calls == [name]
    assert started == [str(tmp_path / name)]


def test_open_folder_jarvis_screenshots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    known_calls, started = _install_folder(monkeypatch, tmp_path)
    result = windows.open_folder("jarvis_screenshots")
    assert result.ok is True
    assert known_calls == ["jarvis_screenshots"]
    expected = tmp_path / "Pictures" / "Jarvis"
    assert expected.is_dir()
    assert started == [str(expected)]


@pytest.mark.parametrize(
    "name",
    [
        r"C:\Windows",
        "C:/Users",
        "../downloads",
        "downloads/../../secret",
        "downloads ",
        "unknown",
        "",
        None,
        123,
        ["downloads"],
    ],
)
def test_open_folder_rejects_arbitrary_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: Any
) -> None:
    known_calls, started = _install_folder(monkeypatch, tmp_path)
    result = windows.open_folder(name)
    assert result.ok is False
    assert result.speech
    assert known_calls == []
    assert started == []


def test_open_folder_known_folder_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    known_calls, started = _install_folder(monkeypatch, tmp_path)

    def failing(name: str) -> Path:
        known_calls.append(name)
        raise OSError("нет папки")

    monkeypatch.setattr(windows, "_known_folder_path", failing)
    result = windows.open_folder("downloads")
    assert result.ok is False
    assert result.speech
    assert known_calls == ["downloads"]
    assert started == []


def test_open_folder_startfile_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, started = _install_folder(monkeypatch, tmp_path)

    def failing_start(target: Any) -> None:
        started.append(str(target))
        raise OSError("не открылось")

    monkeypatch.setattr(
        windows,
        "os",
        SimpleNamespace(getpid=lambda: 4242, startfile=failing_start),
    )
    result = windows.open_folder("downloads")
    assert result.ok is False
    assert result.speech
    assert len(started) == 1


# ---------------------------------------------------------------------------
# Регистрация инструментов
# ---------------------------------------------------------------------------

def test_registration_of_new_windows_tools(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(apps, "start_index", lambda: None)
    called: list[tuple[str, Any]] = []
    monkeypatch.setattr(windows, "list_windows", lambda: Result(True, "Открыты: Discord."))
    monkeypatch.setattr(
        windows,
        "open_folder",
        lambda name: called.append(("open_folder", name)) or Result(True, "Открываю Загрузки."),
    )

    def fake_close(name: str, aliases: dict[str, str] | None = None) -> Result:
        called.append(("close_app", (name, aliases)))
        return Result(True, f"Закрываю {name}.")

    monkeypatch.setattr(windows, "close_app", fake_close)
    monkeypatch.setattr(windows, "find_windows", lambda name, aliases=None: (name, [1]))
    monkeypatch.setattr(windows, "_window_title", lambda hwnd: "")
    confirmed: list[tuple[str, dict[str, Any]]] = []

    def confirm(tool: Any, args: dict[str, Any], *_: str) -> bool:
        confirmed.append((tool.name, dict(args)))
        return True

    registry = Registry(confirm=confirm)
    aliases = {"браузер": "Chrome"}
    register_all(registry, lambda text: None, tmp_path, aliases)

    list_tool = registry.get("list_windows")
    folder_tool = registry.get("open_folder")
    close_tool = registry.get("close_app")
    assert list_tool is not None and list_tool.risk == SAFE
    assert folder_tool is not None and folder_tool.risk == SAFE
    assert close_tool is not None and close_tool.risk == CONFIRM
    assert folder_tool.parameters["properties"]["name"]["enum"] == [
        "downloads",
        "desktop",
        "documents",
        "pictures",
        "music",
        "videos",
        "jarvis_screenshots",
    ]

    assert registry.run(Call("list_windows")) == Result(True, "Открыты: Discord.")
    assert registry.run(Call("open_folder", {"name": "downloads"})).ok is True
    result = registry.run(Call("close_app", {"name": "дискорд"}))
    assert result == Result(True, "Закрываю дискорд.")
    assert confirmed == [("close_app", {"name": "дискорд"})]
    assert called == [
        ("open_folder", "downloads"),
        ("close_app", ("дискорд", aliases)),
    ]

    no_confirm_registry = Registry()
    register_all(no_confirm_registry, lambda text: None, tmp_path)
    assert no_confirm_registry.run(Call("close_app", {"name": "Discord"})) == Result(
        False, "Отменил."
    )
