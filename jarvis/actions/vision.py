"""Зрение: снимок экрана или окна для модели, с экономией токенов.

Картинка стоит примерно ширина×высота/750 токенов, поэтому:
- обычный снимок уменьшен до 896 точек (около 600 токенов вместо 2700 у Full HD);
- мелкое смотрят крупно по частям, а не всё сразу в полном размере;
- если на экране ничего не изменилось, картинка не отправляется вовсе.
"""

from __future__ import annotations

import ctypes
import io
import logging
import threading
import time
from ctypes import wintypes
from typing import Any, Callable

from PIL import Image, ImageChops, ImageDraw, ImageGrab, ImageStat

from jarvis import safety
from jarvis.core import SAFE, Result, Tool

log = logging.getLogger(__name__)

OVERVIEW = 896
DETAIL = 1024
JPEG_QUALITY = 70
SAME_FOR_SECONDS = 90
SAME_DIFFERENCE = 1.0  # средняя разница яркости уменьшенной копии, 0..255

# Части экрана: (слева, сверху, справа, снизу) в долях, с запасом, чтобы не резать надписи.
PARTS = {
    "all": (0.0, 0.0, 1.0, 1.0),
    "top_left": (0.0, 0.0, 0.55, 0.55),
    "top_right": (0.45, 0.0, 1.0, 0.55),
    "bottom_left": (0.0, 0.45, 0.55, 1.0),
    "bottom_right": (0.45, 0.45, 1.0, 1.0),
    "center": (0.22, 0.22, 0.78, 0.78),
}

Box = tuple[int, int, int, int]


def shrink(image: Image.Image, limit: int) -> Image.Image:
    scale = limit / max(image.size)
    if scale >= 1:
        return image
    return image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS)


def tokens(image: Image.Image) -> int:
    return round(image.width * image.height / 750)


def crop_part(image: Image.Image, part: str) -> Image.Image:
    left, top, right, bottom = PARTS[part]
    w, h = image.size
    return image.crop((round(left * w), round(top * h), round(right * w), round(bottom * h)))


def hide(image: Image.Image, origin: tuple[int, int], boxes: list[Box]) -> None:
    """Закрашивает окна, содержимое которых модели видеть нельзя."""
    draw = ImageDraw.Draw(image)
    for left, top, right, bottom in boxes:
        area = (left - origin[0], top - origin[1], right - origin[0], bottom - origin[1])
        if area[2] > area[0] and area[3] > area[1]:
            draw.rectangle(area, fill="black")


class Eyes:
    """Помнит последний снимок, чтобы не платить за одинаковые."""

    def __init__(
        self,
        grab: Callable[[Box], Image.Image] | None = None,
        locate: Callable[[str], tuple[str, Box] | None] | None = None,
        secret_boxes: Callable[[], list[Box]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._grab = grab or (lambda box: ImageGrab.grab(bbox=box, all_screens=True))
        self._locate = locate or locate_target
        self._secret_boxes = secret_boxes or secret_window_boxes
        self._clock = clock
        self._lock = threading.Lock()
        self._last: tuple[tuple[str, str], Image.Image, float] | None = None

    def look(self, target: str = "screen", part: str = "all", force: bool = False) -> Result:
        if part not in PARTS:
            return Result(False, "Не понял, какую часть смотреть.")
        with self._lock:
            found = self._locate(target or "screen")
            if found is None:
                return Result(False, f"Не вижу окна «{target}».")
            title, box = found
            try:
                image = self._grab(box).convert("RGB")
            except OSError:
                log.warning("снимок экрана не получился")
                return Result(False, "Не получилось посмотреть на экран: он заблокирован или недоступен.")
            hide(image, (box[0], box[1]), self._secret_boxes())
            image = shrink(crop_part(image, part), OVERVIEW if part == "all" else DETAIL)
            thumb = image.resize((64, 36)).convert("L")
            now, key = self._clock(), (title, part)
            if not force and self._last and self._last[0] == key and now - self._last[2] < SAME_FOR_SECONDS:
                if ImageStat.Stat(ImageChops.difference(self._last[1], thumb)).mean[0] < SAME_DIFFERENCE:
                    return Result(True, "С прошлого снимка ничего не изменилось. Если снимка у тебя нет, вызови с force.")
            self._last = (key, thumb, now)
        data = io.BytesIO()
        image.save(data, "JPEG", quality=JPEG_QUALITY, optimize=True)
        log.info("снимок %sx%s, около %s токенов", image.width, image.height, tokens(image))
        return Result(True, f"Снимок: {title}" + ("." if part == "all" else f", часть {part}."), image=data.getvalue())


def _rect(hwnd: int) -> Box | None:
    rect = wintypes.RECT()
    if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return None
    box = (rect.left, rect.top, rect.right, rect.bottom)
    return box if box[2] > box[0] and box[3] > box[1] else None


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


def _active_monitor() -> Box:
    """Монитор, на котором сейчас активное окно."""
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    monitor = user32.MonitorFromWindow(wintypes.HWND(user32.GetForegroundWindow()), 1)
    info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
    user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info))
    r = info.rcMonitor
    return r.left, r.top, r.right, r.bottom


def locate_target(target: str) -> tuple[str, Box] | None:
    """«screen» или имя программы → (название, прямоугольник на экране)."""
    from jarvis.actions import windows

    if target == "screen":
        return "экран", _active_monitor()
    title, found = windows.find_windows(target)
    if not found:
        return None
    if windows._user32.GetForegroundWindow() != found[0]:
        # Снимок берётся с экрана, поэтому окно должно быть сверху.
        windows.focus_window(found[0])
        time.sleep(0.4)
    box = _rect(found[0])
    return (f"окно {title}", box) if box else None


def secret_window_boxes() -> list[Box]:
    """Терминалы и менеджеры паролей: в них бывают ключи."""
    from jarvis.actions import windows

    boxes = []
    for hwnd in windows._enum_windows():
        if not windows._is_visible(hwnd) or windows._is_cloaked(hwnd) or windows._is_minimized(hwnd):
            continue
        if safety.is_blocked_program(windows._process_exe_path(windows._window_pid(hwnd))):
            box = _rect(hwnd)
            if box:
                boxes.append(box)
    return boxes


def tools(eyes: Eyes | None = None) -> list[Tool]:
    vision = eyes or Eyes()
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "target": {"type": "string", "description": "screen (весь экран, по умолчанию) или название программы."},
            "part": {
                "type": "string", "enum": list(PARTS),
                "description": "all: общий вид. Остальные показывают часть крупно, если мелкий текст не прочитать.",
            },
            "force": {"type": "boolean", "description": "Прислать снимок, даже если ничего не изменилось."},
        },
        "required": [],
    }
    return [
        Tool(
            "screen_look",
            "Увидеть экран. Нужен, когда спрашивают, что на экране, когда другой инструмент ответил неожиданно "
            "(«не открыта», «не нашёл») или когда надо убедиться в результате. Не вызывай, если ответ инструмента "
            "и так ясен.",
            parameters, vision.look, SAFE,
        )
    ]
