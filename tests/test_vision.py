"""Зрение: размер снимка, экономия, скрытие секретного."""

from __future__ import annotations

import io
from typing import Any

import pytest
from PIL import Image

from jarvis.actions.vision import DETAIL, Eyes


class Screen:
    def __init__(self) -> None:
        self.color = (200, 200, 200)
        self.now = 0.0
        self.secret: list[Any] = []
        self.eyes = Eyes(lambda box: Image.new("RGB", (box[2] - box[0], box[3] - box[1]), self.color),
                         lambda t: ("экран", (0, 0, 1920, 1080)) if t == "screen" else None,
                         lambda: self.secret, lambda: self.now)


def opened(data: bytes | None) -> Image.Image:
    assert data
    return Image.open(io.BytesIO(data))


def test_overview_is_small() -> None:
    image = opened(Screen().eyes.look().image)
    assert image.size == (896, 504) and image.width * image.height / 750 < 650


def test_part_is_sharper() -> None:
    image = opened(Screen().eyes.look(part="top_left").image)
    assert image.width == DETAIL  # 1056 точек экрана в 1024: почти без потерь


def test_same_screen_is_free() -> None:
    s = Screen()
    assert s.eyes.look().image
    again = s.eyes.look()
    assert again.ok and again.image is None
    assert s.eyes.look(force=True).image
    s.color = (90, 90, 90)
    assert s.eyes.look().image
    s.now = 1000
    assert s.eyes.look().image  # старый снимок модель могла забыть


def test_secret_windows_are_black() -> None:
    s = Screen()
    s.secret = [(0, 0, 960, 1080)]
    image = opened(s.eyes.look().image)
    assert max(image.getpixel((100, 250))) < 20 and min(image.getpixel((800, 250))) > 180


@pytest.mark.parametrize("kwargs", [{"target": "фотошоп"}, {"part": "везде"}])
def test_bad_request(kwargs: dict[str, str]) -> None:
    result = Screen().eyes.look(**kwargs)
    assert not result.ok and result.image is None
