"""Вкладки пользователя и видео: без настоящего браузера и сети."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from jarvis.actions import tabs, windows
from jarvis.core import Call, Prepared
from jarvis.parser import parse


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    urls: list[str] = []
    monkeypatch.setattr(tabs.webbrowser, "open", lambda url: urls.append(url) or True)
    return urls


def test_play_opens_first_video(opened: list[str]) -> None:
    result = tabs.play_youtube("котики", search=lambda q: [("aaaaaaaaaaa", "Коты"), ("bbbbbbbbbbb", "Ещё")])
    assert result.ok and "Коты" in result.speech
    assert opened == ["https://www.youtube.com/watch?v=aaaaaaaaaaa"]
    assert not tabs.play_youtube("котики", search=lambda q: []).ok and len(opened) == 1


def test_search_page_is_parsed() -> None:
    page = '"videoRenderer":{"videoId":"mQoCMIh5I2M","x":1,"title":{"runs":[{"text":"Коты \\"лучшие\\" \\u0026 псы"}]}}' * 2
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=page)))
    assert tabs.find_videos("x", client) == [("mQoCMIh5I2M", 'Коты "лучшие" & псы')]


class Tab:
    ControlTypeName = "ButtonControl"

    def __init__(self, name: str) -> None:
        self.Name, self.selected, self.closed = name, False, False

    def GetSelectionItemPattern(self) -> Any:
        return self

    def GetInvokePattern(self) -> Any:
        return self

    def Select(self, waitTime: float) -> bool:
        self.selected = True
        return True

    def Invoke(self, waitTime: float) -> bool:
        self.closed = True
        return True

    def GetChildren(self) -> list[Any]:
        return [self]


def test_tab_is_found_and_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    front: list[int] = []
    monkeypatch.setattr(windows, "focus_window", lambda h: front.append(h) or True)
    mail, video = Tab("Gmail"), Tab("(241) видео про котиков - YouTube - Memory usage - 300 MB")
    read = lambda: [(mail.Name, 1, mail), (video.Name, 2, video)]  # noqa: E731
    for spoken in ("YouTube", "ютуб", "котиков"):
        video.selected = False
        if spoken == "ютуб":
            continue  # псевдонимы сайтов знает модель
        assert tabs.user_tab(spoken, "focus", read).ok and video.selected
    assert not mail.selected and front == [2, 2]
    prepared = tabs.user_tab("youtube", "close", read)
    assert isinstance(prepared, Prepared) and "Memory" not in prepared.question and not video.closed
    assert prepared.commit().ok and video.closed
    missing = tabs.user_tab("банк", "focus", read)
    assert not missing.ok and "Gmail" in missing.speech


@pytest.mark.parametrize(
    ("text", "query"),
    [("Включи на Ютубе котиков", "котиков"), ("Включи видео про котиков.", "котиков"), ("Поставь на YouTube рок и ролл", "рок и ролл"),
     ("Включи какое-нибудь видео про космос", "космос")],
)
def test_play_phrases(text: str, query: str) -> None:
    assert parse(text) == [Call("play_youtube", {"query": query})]


@pytest.mark.parametrize("text", ["Запусти видео там", "Включи видео это"])
def test_video_on_screen_is_for_the_model(text: str) -> None:
    assert parse(text) is None


class Node:
    def __init__(self, kind: str, url: str = "", *children: Any) -> None:
        self.ControlTypeName, self.Value, self.kids, self.Name, self.clicked = kind, url, children, url, False

    def GetChildren(self) -> list[Any]:
        return list(self.kids)

    def GetLegacyIAccessiblePattern(self) -> Any:
        return self

    def GetInvokePattern(self) -> Any:
        return self

    def Invoke(self, waitTime: float) -> bool:
        self.clicked = True
        return True


def test_nth_video_on_page() -> None:
    def link(url: str) -> Node:
        return Node("HyperlinkControl", url)

    thumb, title, second = link("https://www.youtube.com/watch?v=aaaaaaaaaaa"), link("https://www.youtube.com/watch?v=aaaaaaaaaaa"), \
        link("https://www.youtube.com/watch?app=desktop&v=bbbbbbbbbbb")
    page = Node("PaneControl", "", Node("DocumentControl"), Node("DocumentControl", "", link("https://www.youtube.com/"), thumb, title, second))
    assert tabs.video_on_page(2, lambda: page).ok and second.clicked and not thumb.clicked  # одно видео две ссылки
    assert tabs.video_on_page(1, lambda: page).ok and thumb.clicked
    assert not tabs.video_on_page(3, lambda: page).ok
    assert not tabs.video_on_page(1, lambda: None).ok


@pytest.mark.parametrize(
    ("text", "number"), [("Открой первое видео", 1), ("Включи там второе видео.", 2), ("Открой на Ютубе первое видео", 1)]
)
def test_video_by_number(text: str, number: int) -> None:
    assert parse(text) == [Call("youtube_video_on_page", {"number": number})]


def test_close_uses_cross_not_sound_icon() -> None:
    sound, cross, tab = Tab("звук"), Tab("крестик"), Tab("YouTube")
    sound.ClassName, cross.ClassName = "AlertIndicatorButton", "TabCloseButton"
    tab.GetChildren = lambda: [cross, sound]
    step = tabs.user_tab("youtube", "close", lambda: [("YouTube", 1, tab)])
    assert isinstance(step, Prepared) and step.commit().ok and cross.closed and not sound.closed
