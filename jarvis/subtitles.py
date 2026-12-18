"""Субтитры поверх всех окон: слова появляются по одному, длинные фразы делятся на страницы."""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, replace
from typing import Callable, Sequence

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
    QScreen,
)
from PySide6.QtWidgets import QWidget

log = logging.getLogger(__name__)

FONT_FAMILY = "Segoe UI Semibold"
FONT_SIZE = 22
MAX_LINES = 3
MAX_TEXT_WIDTH = 1100
WIDTH_FRACTION = 0.6
TEXT_BOTTOM_OFFSET = 150
WORD_DURATION = 0.26
GLOW_DURATION = 0.35
FINISH_RATIO = 0.9
HOLD_DURATION = 1.2
FADE_OUT_DURATION = 0.4
OUTGOING_DURATION = 0.18
CLEAR_DURATION = 0.18
OUTGOING_RISE = 8.0
MIN_SECONDS = 1.2
READ_CHARS_PER_SECOND = 15.0
RISE_PX = 10.0
GLOW_COLOR = "#4a9eff"
TIMER_INTERVAL_MS = 16

COMMA_PAUSE_SECONDS = 0.25
PERIOD_PAUSE_SECONDS = 0.5

PAD_X = 22.0
PAD_Y = 10.0
SHADOW_MARGIN = 16.0
BACKDROP_ALPHA = 105
BACKDROP_FADE_IN = 0.2
BACKDROP_RADIUS = 14.0

_CLOSING = "\"'»”’)]}"
_PERIOD_PUNCT = ".!?…"
_COMMA_PUNCT = ",;:—"


def out_cubic(x: float) -> float:
    """Кривая OutCubic на отрезке [0, 1]."""
    p = max(0.0, min(1.0, float(x)))
    return 1.0 - (1.0 - p) ** 3


def letter_count(text: str) -> int:
    """Число букв и цифр в тексте (минимум 1), для деления времени страниц."""
    count = sum(1 for ch in str(text or "") if ch.isalnum())
    return max(1, count)


def reading_time(text: str) -> float:
    """Время чтения фразы: 15 знаков в секунду, минимум 1.2 с."""
    normalized = " ".join(str(text or "").split())
    if not normalized:
        return MIN_SECONDS
    return max(MIN_SECONDS, len(normalized) / READ_CHARS_PER_SECOND)


def resolve_seconds(text: str, seconds: float) -> float:
    """Длительность показа: положительное seconds или оценка по скорости чтения."""
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return reading_time(text)
    if math.isfinite(value) and value > 0.0:
        return value
    return reading_time(text)


def _split_long_word(word: str, max_width: float, measure: Callable[[str], float]) -> list[str]:
    """Режет слишком длинное слово на куски по символам, чтобы влезли в строку."""
    pieces: list[str] = []
    current = ""
    for ch in word:
        candidate = current + ch
        if not current or measure(candidate) <= max_width:
            current = candidate
        else:
            pieces.append(current)
            current = ch
    if current:
        pieces.append(current)
    return pieces or [word]


def split_pages(
    text: str,
    max_width: float,
    measure: Callable[[str], float],
    max_lines: int = MAX_LINES,
) -> list[list[str]]:
    """Переносит текст по словам и делит на страницы не длиннее max_lines строк.

    measure(строка) возвращает ширину в пикселях. Страница — список строк.
    """
    words = str(text or "").split()
    if not words:
        return []
    width_limit = max(1.0, float(max_width))
    lines_limit = max(1, int(max_lines))

    lines: list[list[str]] = []
    current: list[str] = []

    def flush() -> None:
        if current:
            lines.append(current.copy())
            current.clear()

    for word in words:
        if measure(word) > width_limit:
            flush()
            for piece in _split_long_word(word, width_limit, measure):
                lines.append([piece])
            continue
        candidate = " ".join(current + [word])
        if not current or measure(candidate) <= width_limit:
            current.append(word)
        else:
            flush()
            current.append(word)
    flush()
    if not lines:
        return []
    return [
        [" ".join(line) for line in lines[i : i + lines_limit]]
        for i in range(0, len(lines), lines_limit)
    ]


def _word_weight(word: str) -> float:
    """Вес слова в знаках: число букв/цифр, минимум 1."""
    count = sum(1 for ch in word if ch.isalnum())
    return float(max(1, count))


def _pause_after(word: str) -> float:
    """Пауза после слова, если оно кончается запятой или точкой (в секундах)."""
    stripped = word.rstrip(_CLOSING)
    if not stripped:
        return 0.0
    if stripped.endswith(tuple(_PERIOD_PUNCT)) or stripped.endswith("..."):
        return PERIOD_PAUSE_SECONDS
    if stripped.endswith(tuple(_COMMA_PUNCT)):
        return COMMA_PAUSE_SECONDS
    return 0.0


def word_times(words: Sequence[str], seconds: float) -> list[float]:
    """Моменты появления слов относительно начала страницы.

    Моменты пропорциональны длине слов, с паузой после запятых и точек;
    последнее слово заканчивает анимацию к 90% времени.
    """
    items = [str(w) for w in words if str(w)]
    if not items:
        return []
    try:
        total_seconds = float(seconds)
    except (TypeError, ValueError):
        total_seconds = 0.0
    if not math.isfinite(total_seconds) or total_seconds <= 0.0:
        total_seconds = reading_time(" ".join(items))

    weights = [_word_weight(word) for word in items]
    pauses = [_pause_after(word) * READ_CHARS_PER_SECOND for word in items[:-1]]
    total_weight = sum(weights) + sum(pauses)
    if total_weight <= 0.0:
        return [0.0 for _ in items]

    # Последнее слово должно успеть и появиться, и погасить свечение к 90%.
    finish_animation = max(WORD_DURATION, GLOW_DURATION)
    span = max(0.0, FINISH_RATIO * total_seconds - finish_animation)
    times: list[float] = []
    cursor = 0.0
    for index, weight in enumerate(weights):
        times.append(span * cursor / total_weight)
        cursor += weight
        if index < len(pauses):
            cursor += pauses[index]
    return times


@dataclass(frozen=True)
class WordState:
    """Состояние слова в момент t: прозрачность, сдвиг вниз (px), доля свечения."""

    opacity: float
    dy: float
    glow: float


def word_state(
    t: float,
    start: float,
    duration: float = WORD_DURATION,
    glow_duration: float = GLOW_DURATION,
    rise: float = RISE_PX,
) -> WordState:
    """Прозрачность, сдвиг и свечение слова в момент t от начала страницы."""
    local = float(t) - float(start)
    if local <= 0.0:
        return WordState(0.0, float(rise), 1.0)
    if duration > 0.0:
        progress = out_cubic(local / duration)
    else:
        progress = 1.0
    if glow_duration > 0.0:
        glow_progress = out_cubic(local / glow_duration)
    else:
        glow_progress = 1.0
    glow = max(0.0, min(1.0, 1.0 - glow_progress))
    return WordState(progress, float(rise) * (1.0 - progress), glow)


@dataclass(frozen=True)
class WordBox:
    """Слово на странице: заранее посчитанная позиция и момент появления."""

    text: str
    x: float
    y: float
    width: float
    start: float


@dataclass(frozen=True)
class Page:
    """Страница субтитров: слова, число строк и интервал времени."""

    words: tuple[WordBox, ...]
    line_count: int
    duration: float
    start: float


@dataclass
class Phrase:
    """Разобранная фраза с раскладкой по страницам."""

    text: str
    requested_seconds: float
    start_time: float
    total: float
    pages: list[Page]
    width: float
    line_height: float
    ascent: float
    max_width: int


@dataclass
class Outgoing:
    """Уходящая фраза: гаснет и чуть поднимается поверх новой."""

    phrase: Phrase
    start: float
    duration: float
    start_alpha: float
    frozen_time: float


def _glow_color(glow: float) -> QColor:
    """Цвет текста: свечение #4a9eff плавно переходит в белый."""
    g = max(0.0, min(1.0, float(glow)))
    r = int(round(255 + (74 - 255) * g))
    green = int(round(255 + (158 - 255) * g))
    b = int(round(255 + (255 - 255) * g))
    return QColor(r, green, b)


class SubtitleWindow(QWidget):
    """Окно субтитров внизу экрана поверх всех окон."""

    phrase_requested = Signal(str, float)
    clear_requested = Signal()

    def __init__(
        self,
        clock: Callable[[], float] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._clock: Callable[[], float] = clock or time.perf_counter
        self._enabled = True
        self._current: Phrase | None = None
        self._outgoing: list[Outgoing] = []
        self._layout_key: tuple[object, ...] | None = None
        self._line_height = 0.0
        self._screen_watchers: list[QScreen] = []
        self._app_connected = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._font = QFont(FONT_FAMILY, FONT_SIZE)
        self._font.setWeight(QFont.Weight.DemiBold)
        self.setFont(self._font)

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(TIMER_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

        self.phrase_requested.connect(self._on_phrase)
        self.clear_requested.connect(self._on_clear)
        self._watch_screens()

    # --- Управление показом -------------------------------------------------

    @Slot(bool)
    def set_enabled(self, enabled: bool) -> None:
        """Включает или выключает субтитры; выключенные сразу прячутся."""
        value = bool(enabled)
        self._enabled = value
        if not value:
            self._hide_now()
            log.debug("Субтитры выключены.")
        else:
            log.debug("Субтитры включены.")

    @Slot(str, float)
    def _on_phrase(self, text: str, seconds: float) -> None:
        if not self._enabled:
            return
        normalized = " ".join(str(text or "").split())
        if not normalized:
            self._start_clear()
            return
        self._watch_screens()
        now = float(self._clock())
        phrase = self._build_phrase(normalized, float(seconds), now, self._max_text_width())
        if phrase is None:
            self._start_clear()
            return
        self._retire_current(now)
        self._current = phrase
        self._apply_geometry()
        self.show()
        self._ensure_timer()
        self.update()
        log.debug(
            "Фраза показана: страниц %d, слов %d.",
            len(phrase.pages),
            sum(len(page.words) for page in phrase.pages),
        )

    @Slot()
    def _on_clear(self) -> None:
        if not self._enabled:
            self._hide_now()
            return
        self._start_clear()

    def _retire_current(self, now: float) -> None:
        """Убирает текущую фразу в плавное гашение за 180 мс."""
        if self._current is None:
            return
        alpha = self._current_alpha(now)
        if alpha > 0.001:
            self._outgoing.append(
                Outgoing(
                    phrase=self._current,
                    start=now,
                    duration=OUTGOING_DURATION,
                    start_alpha=alpha,
                    frozen_time=now,
                )
            )
        self._current = None

    def _start_clear(self) -> None:
        """Плавно убирает текущую фразу по сигналу clear_requested."""
        now = float(self._clock())
        if self._current is not None:
            alpha = self._current_alpha(now)
            if alpha > 0.001:
                self._outgoing.append(
                    Outgoing(
                        phrase=self._current,
                        start=now,
                        duration=CLEAR_DURATION,
                        start_alpha=alpha,
                        frozen_time=now,
                    )
                )
            self._current = None
        if not self._outgoing:
            self._hide_now()
            return
        self._ensure_timer()
        self.update()

    def _current_alpha(self, now: float) -> float:
        """Общая прозрачность текущей фразы с учётом её гашения после паузы."""
        phrase = self._current
        if phrase is None:
            return 0.0
        elapsed = now - phrase.start_time
        fade_start = phrase.total + HOLD_DURATION
        if elapsed < fade_start:
            return 1.0
        progress = max(0.0, min(1.0, (elapsed - fade_start) / FADE_OUT_DURATION))
        return 1.0 - progress

    def _ensure_timer(self) -> None:
        """Запускает единый таймер 16 мс, если он ещё не работает."""
        if not self._timer.isActive():
            self._timer.start(TIMER_INTERVAL_MS)

    def _hide_now(self) -> None:
        """Немедленно прячет окно и останавливает таймер."""
        self._current = None
        self._outgoing.clear()
        self._timer.stop()
        self.hide()
        self.update()

    def _tick(self) -> None:
        """Шаг анимации по часам: обновляет состояние и гасит окно в покое."""
        if not self._enabled:
            self._hide_now()
            return
        now = float(self._clock())
        self._outgoing = [
            item for item in self._outgoing if now - item.start < item.duration
        ]
        if self._current is not None:
            elapsed = now - self._current.start_time
            if elapsed >= self._current.total + HOLD_DURATION + FADE_OUT_DURATION:
                self._current = None
        if self._current is None and not self._outgoing:
            self._hide_now()
            return
        self.update()

    # --- Экран и раскладка --------------------------------------------------

    def _target_screen(self) -> QScreen | None:
        """Экран под курсором, иначе основной."""
        app = QGuiApplication.instance()
        if app is None:
            return None
        screen = QGuiApplication.screenAt(QCursor.pos())
        if screen is None:
            screen = app.primaryScreen()
        return screen

    def _max_text_width(self) -> int:
        """Ширина текста: до 60% экрана и не больше 1100 px."""
        screen = self._target_screen()
        if screen is None:
            return MAX_TEXT_WIDTH
        available = screen.availableGeometry()
        return max(1, int(min(MAX_TEXT_WIDTH, available.width() * WIDTH_FRACTION)))

    def _watch_screens(self) -> None:
        """Подписывается на смену экранов и их геометрии."""
        app = QGuiApplication.instance()
        if app is None:
            return
        if not self._app_connected:
            app.screenAdded.connect(self._on_screen_added)
            app.screenRemoved.connect(self._on_screen_removed)
            app.primaryScreenChanged.connect(self._on_screen_changed)
            self._app_connected = True
        for screen in QGuiApplication.screens():
            self._watch_screen(screen)

    def _watch_screen(self, screen: QScreen) -> None:
        if any(item is screen for item in self._screen_watchers):
            return
        try:
            screen.availableGeometryChanged.connect(self._on_screen_changed)
            screen.geometryChanged.connect(self._on_screen_changed)
            screen.logicalDotsPerInchChanged.connect(self._on_screen_changed)
        except RuntimeError:
            return
        self._screen_watchers.append(screen)

    def _on_screen_added(self, screen: QScreen) -> None:
        self._watch_screen(screen)

    def _on_screen_removed(self, screen: QScreen) -> None:
        self._screen_watchers = [item for item in self._screen_watchers if item is not screen]
        self._on_screen_changed()

    def _on_screen_changed(self, *_args: object) -> None:
        if self._current is None and not self._outgoing:
            return
        try:
            self._apply_geometry(force_rebuild=True)
        except RuntimeError:
            return
        self.update()

    def _build_phrase(
        self,
        text: str,
        seconds: float,
        start_time: float,
        max_width: int,
    ) -> Phrase | None:
        """Раскладывает фразу по страницам и заранее считает позиции слов."""
        metrics = QFontMetricsF(self._font)
        raw_pages = split_pages(
            text,
            float(max_width),
            metrics.horizontalAdvance,
            MAX_LINES,
        )
        if not raw_pages:
            return None
        normalized = " ".join(str(text).split())
        total = resolve_seconds(normalized, seconds)
        line_height = float(metrics.ascent() + metrics.descent())
        if line_height <= 0.0:
            line_height = max(1.0, float(metrics.height()))
        ascent = float(metrics.ascent())

        weights = [letter_count(" ".join(lines)) for lines in raw_pages]
        weight_sum = float(sum(weights)) or 1.0
        page_durations = [total * weight / weight_sum for weight in weights]

        drafts: list[tuple[int, list[tuple[list[tuple[str, float, float]], float]]]] = []
        block_width = 1.0
        for lines in raw_pages:
            line_items: list[tuple[list[tuple[str, float, float]], float]] = []
            for line in lines:
                items: list[tuple[str, float, float]] = []
                prefix = ""
                for word in line.split():
                    prefix_with_space = prefix + (" " if prefix else "")
                    x_in_line = float(metrics.horizontalAdvance(prefix_with_space))
                    word_width = float(metrics.horizontalAdvance(word))
                    items.append((word, x_in_line, word_width))
                    prefix = prefix_with_space + word
                line_width = float(metrics.horizontalAdvance(line))
                block_width = max(block_width, line_width)
                line_items.append((items, line_width))
            drafts.append((len(lines), line_items))

        pages: list[Page] = []
        page_start = 0.0
        for (line_count, line_items), duration in zip(drafts, page_durations):
            tokens = [word for items, _ in line_items for word, _, _ in items]
            starts = word_times(tokens, duration)
            boxes: list[WordBox] = []
            token_index = 0
            for line_index, (items, line_width) in enumerate(line_items):
                x_offset = max(0.0, (block_width - line_width) / 2.0)
                slot = MAX_LINES - line_count + line_index
                y = float(slot) * line_height
                for word, x_in_line, word_width in items:
                    boxes.append(
                        WordBox(
                            text=word,
                            x=x_offset + x_in_line,
                            y=y,
                            width=word_width,
                            start=starts[token_index],
                        )
                    )
                    token_index += 1
            pages.append(
                Page(
                    words=tuple(boxes),
                    line_count=line_count,
                    duration=duration,
                    start=page_start,
                )
            )
            page_start += duration

        return Phrase(
            text=normalized,
            requested_seconds=seconds,
            start_time=start_time,
            total=total,
            pages=pages,
            width=block_width,
            line_height=line_height,
            ascent=ascent,
            max_width=int(max_width),
        )

    def _apply_geometry(self, force_rebuild: bool = False) -> None:
        """Пересчитывает раскладку при смене экрана/масштаба и ставит окно по центру."""
        screen = self._target_screen()
        if screen is None:
            return
        available: QRect = screen.availableGeometry()
        try:
            dpi = round(float(screen.logicalDotsPerInch()), 2)
            ratio = round(float(screen.devicePixelRatio()), 2)
        except (AttributeError, RuntimeError):
            dpi, ratio = 96.0, 1.0
        key = (
            screen.name(),
            available.x(),
            available.y(),
            available.width(),
            available.height(),
            dpi,
            ratio,
        )
        rebuild = force_rebuild or key != self._layout_key
        self._layout_key = key
        max_width = max(1, int(min(MAX_TEXT_WIDTH, available.width() * WIDTH_FRACTION)))

        if rebuild:
            if self._current is not None:
                rebuilt = self._build_phrase(
                    self._current.text,
                    self._current.requested_seconds,
                    self._current.start_time,
                    max_width,
                )
                if rebuilt is not None:
                    self._current = rebuilt
            for index, item in enumerate(self._outgoing):
                rebuilt = self._build_phrase(
                    item.phrase.text,
                    item.phrase.requested_seconds,
                    item.phrase.start_time,
                    max_width,
                )
                if rebuilt is not None:
                    self._outgoing[index] = replace(item, phrase=rebuilt)

        phrases = ([self._current] if self._current is not None else []) + [
            item.phrase for item in self._outgoing
        ]
        if not phrases:
            return
        line_height = max(phrase.line_height for phrase in phrases)
        self._line_height = line_height
        widest = max(phrase.width for phrase in phrases)
        width = int(math.ceil(widest + 2.0 * (PAD_X + SHADOW_MARGIN)))
        height = int(math.ceil(2.0 * SHADOW_MARGIN + 2.0 * PAD_Y + MAX_LINES * line_height))
        self.setFixedSize(width, height)

        text_bottom = available.y() + available.height() - TEXT_BOTTOM_OFFSET
        block_bottom_in_window = SHADOW_MARGIN + PAD_Y + MAX_LINES * line_height
        y = int(round(text_bottom - block_bottom_in_window))
        x = available.x() + int(round((available.width() - width) / 2.0))
        self.move(x, y)

    def _text_left(self, phrase: Phrase) -> float:
        """Левый край текстового блока фразы внутри окна."""
        return (self.width() - phrase.width) / 2.0

    # --- Отрисовка ----------------------------------------------------------

    def paintEvent(self, event: object) -> None:
        del event
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            if not self._enabled:
                return
            now = float(self._clock())

            for item in self._outgoing:
                progress = (
                    (now - item.start) / item.duration if item.duration > 0.0 else 1.0
                )
                if progress >= 1.0:
                    continue
                progress = max(0.0, progress)
                alpha = item.start_alpha * (1.0 - progress)
                if alpha <= 0.0:
                    continue
                rise = -OUTGOING_RISE * out_cubic(progress)
                frozen = item.frozen_time - item.phrase.start_time
                self._draw_phrase(painter, item.phrase, frozen, alpha, rise)

            phrase = self._current
            if phrase is not None:
                elapsed = now - phrase.start_time
                fade_start = phrase.total + HOLD_DURATION
                if elapsed < fade_start:
                    alpha = 1.0
                else:
                    progress = max(
                        0.0,
                        min(1.0, (elapsed - fade_start) / FADE_OUT_DURATION),
                    )
                    alpha = 1.0 - progress
                if alpha > 0.0:
                    self._draw_phrase(painter, phrase, max(0.0, elapsed), alpha, 0.0)
        finally:
            painter.end()

    def _page_at(self, phrase: Phrase, phrase_time: float) -> tuple[Page, float]:
        """Выбирает страницу и время внутри неё для момента phrase_time."""
        if phrase_time < phrase.total:
            for page in phrase.pages:
                if phrase_time < page.start + page.duration:
                    return page, phrase_time - page.start
        page = phrase.pages[-1]
        return page, phrase_time - page.start

    def _draw_phrase(
        self,
        painter: QPainter,
        phrase: Phrase,
        phrase_time: float,
        global_alpha: float,
        extra_dy: float,
    ) -> None:
        """Рисует подложку и слова фразы в заданный момент времени."""
        if global_alpha <= 0.0 or not phrase.pages:
            return
        page, page_time = self._page_at(phrase, phrase_time)
        text_left = self._text_left(phrase)
        block_top = SHADOW_MARGIN + PAD_Y
        lines_top = (
            block_top
            + (MAX_LINES - page.line_count) * phrase.line_height
            + extra_dy
        )

        clamped_alpha = max(0.0, min(1.0, float(global_alpha)))
        appear = out_cubic(phrase_time / BACKDROP_FADE_IN)
        backdrop_alpha = int(round(BACKDROP_ALPHA * clamped_alpha * appear))
        if backdrop_alpha > 0:
            rect = QRectF(
                text_left - PAD_X,
                lines_top - PAD_Y,
                phrase.width + 2.0 * PAD_X,
                page.line_count * phrase.line_height + 2.0 * PAD_Y,
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, backdrop_alpha))
            painter.drawRoundedRect(rect, BACKDROP_RADIUS, BACKDROP_RADIUS)

        painter.setFont(self._font)
        for box in page.words:
            state = word_state(page_time, box.start)
            alpha = state.opacity * global_alpha
            if alpha <= 0.01:
                continue
            x = text_left + box.x
            baseline = block_top + box.y + phrase.ascent + state.dy + extra_dy
            self._draw_word(painter, box.text, x, baseline, state.glow, alpha)

    def _draw_word(
        self,
        painter: QPainter,
        text: str,
        x: float,
        baseline: float,
        glow: float,
        alpha: float,
    ) -> None:
        """Слово с мягкой тёмной тенью, обводкой и свечением."""
        path = QPainterPath()
        path.addText(QPointF(x, baseline), self._font, text)
        a = max(0, min(255, int(round(255.0 * alpha))))

        def stroke(color: QColor, strength: float, width: float) -> None:
            color.setAlpha(int(a * strength))
            pen = QPen(color, width)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.strokePath(path, pen)

        # Мягкая тень: несколько широких полупрозрачных обводок под буквами.
        painter.save()
        painter.translate(0.0, 1.5)
        for width, strength in ((9.0, 0.10), (6.0, 0.16), (3.5, 0.30)):
            stroke(QColor(0, 0, 0), strength, width)
        painter.restore()
        if glow > 0.01:
            for width, strength in ((14.0, 0.12), (9.0, 0.20), (5.0, 0.35)):
                stroke(QColor(GLOW_COLOR), strength * glow, width)
        # Сами буквы рисуем последними и без обводки, иначе она съедает их толщину.
        fill = _glow_color(glow * 0.6)
        fill.setAlpha(a)
        painter.fillPath(path, fill)
