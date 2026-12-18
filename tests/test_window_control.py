"""«Открой Chrome» показывает уже открытое окно, а не плодит новые."""

from __future__ import annotations

from typing import Any

import pytest

from jarvis.actions import apps, windows
from jarvis.actions.windows import WindowInfo
from jarvis.core import Call, Prepared, Result
from jarvis.parser import parse


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"shown": [], "front": [], "closed": [], "started": [], "title": "Почта", "min": {7}}
    chrome, steam = r"C:\c\chrome.exe", r"C:\s\steam.exe"
    monkeypatch.setattr(windows, "_visible_window_infos", lambda: [
        WindowInfo(5, 1, chrome, "x", "Google Chrome"), WindowInfo(6, 1, chrome, "x", "Google Chrome"),
        WindowInfo(7, 2, steam, "x", "Steam")])
    monkeypatch.setattr(windows, "_show", lambda h, c: state["shown"].append((h, c)))
    monkeypatch.setattr(windows, "_is_minimized", lambda h: h in state["min"])
    monkeypatch.setattr(windows, "_bring_to_front", lambda h: state["front"].append(h) or True)
    monkeypatch.setattr(windows, "_window_title", lambda h: state["title"])
    monkeypatch.setattr(windows, "_post_close", lambda h: state["closed"].append(h) or True)
    monkeypatch.setattr(apps, "get_apps", lambda timeout=0: [apps.App("Google Chrome", "chrome"), apps.App("Steam", "steam"), apps.App("Discord", "discord")])
    monkeypatch.setattr(apps.os, "startfile", lambda t: state["started"].append(t))
    return state


def test_open_shows_existing_window(desk: dict[str, Any]) -> None:
    assert apps.open_app("хром") == Result(True, "Показываю Google Chrome.")
    assert desk["front"] == [5] and desk["started"] == []


def test_minimized_is_restored(desk: dict[str, Any]) -> None:
    apps.open_app("Steam")
    assert desk["shown"] == [(7, 9)] and desk["front"] == [7]


def test_not_running_is_started(desk: dict[str, Any]) -> None:
    assert apps.open_app("Discord").ok
    assert desk["started"] == ["shell:AppsFolder\\discord"]


def test_new_window_on_request(desk: dict[str, Any]) -> None:
    apps.open_app("хром", new_window=True)
    assert desk["front"] == [] and len(desk["started"]) == 1


def test_close_one_asks_and_keeps_others(desk: dict[str, Any]) -> None:
    prepared = windows.window_control("хром", "close_one")
    assert isinstance(prepared, Prepared) and desk["closed"] == []
    assert "Останется открытых окон: 1" in prepared.question
    prepared.commit()
    assert desk["closed"] == [5]


def test_close_one_refuses_changed_window(desk: dict[str, Any]) -> None:
    prepared = windows.window_control("хром", "close_one")
    assert isinstance(prepared, Prepared)
    desk["title"] = "Другая вкладка"
    assert not prepared.commit().ok and desk["closed"] == []


def test_minimize_all_windows_of_program(desk: dict[str, Any]) -> None:
    windows.window_control("хром", "minimize")
    assert desk["shown"] == [(5, 6), (6, 6)]


@pytest.mark.parametrize(
    ("text", "call"),
    [
        ("Разверни хром.", Call("window_control", {"name": "хром", "action": "focus"})),
        ("Сверни Discord", Call("window_control", {"name": "Discord", "action": "minimize"})),
        ("Сверни все окна", Call("windows_desktop", {"action": "minimize"})),
        ("Разверни окна", Call("windows_desktop", {"action": "restore"})),
        ("Сверни всё", Call("windows_desktop", {"action": "minimize"})),
    ],
)
def test_phrases(text: str, call: Call) -> None:
    assert parse(text) == [call]


def test_steam_helper_process_is_steam(desk: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Окно Steam принадлежит «Steam Client WebHelper»: слово help внутри не делает его справкой."""
    monkeypatch.setattr(windows, "_visible_window_infos", lambda: [
        WindowInfo(9, 3, r"C:\s\steamwebhelper.exe", "x", "Steam Client WebHelper")])
    desk["title"] = "Steam"
    assert windows.find_windows("стим") == ("Steam", [9])


def test_missing_program_lists_open_ones(desk: dict[str, Any]) -> None:
    result = windows.window_control("фотошоп", "focus")
    assert isinstance(result, Result) and "Открыты: Google Chrome, Steam" in result.speech
