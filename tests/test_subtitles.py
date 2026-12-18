"""Поведение субтитров: чистые функции, окно, таймер и отрисовка (offscreen)."""

from __future__ import annotations

import importlib.util
import os
import threading
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from jarvis.subtitles import (  # noqa: E402
    CLEAR_DURATION,
    FADE_OUT_DURATION,
    GLOW_DURATION,
    HOLD_DURATION,
    MAX_LINES,
    MAX_TEXT_WIDTH,
    OUTGOING_DURATION,
    PAD_X,
    PAD_Y,
    RISE_PX,
    SHADOW_MARGIN,
    TEXT_BOTTOM_OFFSET,
    TIMER_INTERVAL_MS,
    WORD_DURATION,
    SubtitleWindow,
    WordState,
    out_cubic,
    reading_time,
    resolve_seconds,
    split_pages,
    word_state,
    word_times,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def app() -> QApplication:
    return QApplication.instance() or QApplication([])


class FakeClock:
    """Подменяемые часы в секундах."""

    def __init__(self, now: float = 10.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> float:
        self.now += delta
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def window(app: QApplication, clock: FakeClock) -> SubtitleWindow:
    widget = SubtitleWindow(clock=clock)
    yield widget
    widget.set_enabled(False)
    widget.hide()


def measure_chars(text: str) -> float:
    """Простая мера ширины: 10 px на символ."""
    return float(len(text) * 10)


def tick(window: SubtitleWindow, clock: FakeClock, delta: float = 0.0) -> None:
    """Сдвигает часы и делает один шаг анимации."""
    clock.advance(delta)
    window._tick()


def alpha_sum(pixmap: object) -> int:
    """Сумма альфы кадра (для проверки плавного гашения)."""
    image = pixmap.toImage()
    total = 0
    for y in range(image.height()):
        for x in range(image.width()):
            total += image.pixelColor(x, y).alpha()
    return total


def composite(pixmap: object, background: QColor) -> QImage:
    """Накладывает кадр окна на однотонный фон."""
    image = QImage(pixmap.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(background)
    painter = QPainter(image)
    try:
        painter.drawPixmap(0, 0, pixmap)
    finally:
        painter.end()
    return image


# --- Чистые функции ---------------------------------------------------------


def test_out_cubic() -> None:
    assert out_cubic(0.0) == 0.0
    assert out_cubic(1.0) == 1.0
    assert out_cubic(0.5) == pytest.approx(0.875)
    assert out_cubic(-1.0) == 0.0
    assert out_cubic(2.0) == 1.0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", 1.2),
        ("привет", 1.2),
        ("а" * 18, 1.2),
        ("а" * 30, 2.0),
        ("а" * 60, 4.0),
        ("  много   пробелов  ", 1.2),
    ],
)
def test_reading_time(text: str, expected: float) -> None:
    assert reading_time(text) == pytest.approx(expected)


def test_resolve_seconds() -> None:
    assert resolve_seconds("любой текст", 0.0) == pytest.approx(reading_time("любой текст"))
    assert resolve_seconds("любой текст", -5.0) == pytest.approx(reading_time("любой текст"))
    assert resolve_seconds("любой текст", float("nan")) == pytest.approx(
        reading_time("любой текст")
    )
    assert resolve_seconds("любой текст", float("inf")) == pytest.approx(
        reading_time("любой текст")
    )
    assert resolve_seconds("любой текст", 0.5) == pytest.approx(0.5)
    assert resolve_seconds("любой текст", 3.0) == pytest.approx(3.0)


@pytest.mark.parametrize(
    ("text", "width", "expected"),
    [
        ("", 100, []),
        ("   \n\t ", 100, []),
        ("один два", 80, [["один два"]]),
        ("один два", 40, [["один", "два"]]),
        ("один два три", 70, [["один", "два три"]]),
    ],
)
def test_split_pages_basic(text: str, width: float, expected: list[list[str]]) -> None:
    pages = split_pages(text, width, measure_chars)
    assert pages == expected
    for page in pages:
        for line in page:
            assert measure_chars(line) <= width


def test_split_pages_max_three_lines() -> None:
    words = [f"сл{i}" for i in range(10)]
    pages = split_pages(" ".join(words), 30, measure_chars)
    assert len(pages) == 4
    assert all(1 <= len(page) <= MAX_LINES for page in pages)
    assert [line for page in pages for line in page] == words


def test_split_pages_respects_custom_line_limit() -> None:
    pages = split_pages("а б в г", 10, measure_chars, max_lines=1)
    assert pages == [["а"], ["б"], ["в"], ["г"]]


def test_split_pages_breaks_long_word() -> None:
    word = "суперкалифрагилистический"
    pages = split_pages(f"до {word} после", 60, measure_chars)
    lines = [line for page in pages for line in page]
    assert all(line for line in lines)
    assert all(measure_chars(line) <= 60 for line in lines)
    assert lines[0] == "до"
    assert lines[-1] == "после"
    assert "".join(lines[1:-1]) == word


def test_split_pages_single_char_wider_than_line() -> None:
    pages = split_pages("аб", 5, measure_chars)
    lines = [line for page in pages for line in page]
    assert lines == ["а", "б"]


def test_word_times_empty_and_single() -> None:
    assert word_times([], 2.0) == []
    assert word_times(["одно"], 2.0) == [0.0]
    assert word_times([""], 2.0) == []


def test_word_times_finish_by_ninety_percent() -> None:
    words = ["Привет,", "это", "проверка", "субтитров."]
    seconds = 4.0
    times = word_times(words, seconds)
    assert len(times) == len(words)
    assert times[0] == pytest.approx(0.0)
    assert all(0.0 <= t for t in times)
    assert all(a < b for a, b in zip(times, times[1:]))
    assert times[-1] + WORD_DURATION <= 0.9 * seconds + 1e-9
    assert times[-1] + GLOW_DURATION <= 0.9 * seconds + 1e-9


def test_word_times_proportional_to_length() -> None:
    short_first = word_times(["а", "аааа"], 4.0)
    long_first = word_times(["аааа", "а"], 4.0)
    # После короткого слова длинное начинается раньше.
    assert short_first[1] < long_first[1]


def test_word_times_pauses_after_punctuation() -> None:
    plain = word_times(["раз", "два"], 4.0)
    comma = word_times(["раз,", "два"], 4.0)
    period = word_times(["раз.", "два"], 4.0)
    quoted = word_times(['раз."', "два"], 4.0)
    assert comma[1] > plain[1]
    assert period[1] > comma[1]
    assert quoted[1] == pytest.approx(period[1])


def test_word_times_nonpositive_seconds_and_short_span() -> None:
    estimated = word_times(["одно", "два"], 0.0)
    assert estimated[0] == 0.0
    assert estimated[1] > 0.0
    assert estimated[-1] + GLOW_DURATION <= 0.9 * reading_time("одно два") + 1e-9
    tiny = word_times(["одно", "два"], 0.05)
    assert all(t == 0.0 for t in tiny)


def test_word_state_before_start() -> None:
    state = word_state(0.0, 1.0)
    assert state == WordState(0.0, RISE_PX, 1.0)


def test_word_state_during_and_after() -> None:
    start = 1.0
    middle = word_state(start + WORD_DURATION / 2.0, start)
    assert middle.opacity == pytest.approx(0.875)
    assert middle.dy == pytest.approx(RISE_PX * 0.125)
    assert 0.0 < middle.glow < 1.0
    finished = word_state(start + WORD_DURATION, start)
    assert finished.opacity == pytest.approx(1.0)
    assert finished.dy == pytest.approx(0.0)
    assert finished.glow > 0.0
    white = word_state(start + GLOW_DURATION, start)
    assert white.glow == pytest.approx(0.0)
    later = word_state(start + 10.0, start)
    assert later == WordState(1.0, 0.0, 0.0)


def test_word_state_glow_decreases_monotonically() -> None:
    start = 0.0
    glows = [word_state(start + t, start).glow for t in (0.01, 0.1, 0.2, 0.3, 0.4)]
    assert all(a > b for a, b in zip(glows, glows[1:]))


def test_word_state_zero_durations_safe() -> None:
    state = word_state(1.0, 0.0, duration=0.0, glow_duration=0.0)
    assert state == WordState(1.0, 0.0, 0.0)


# --- Окно и поведение -------------------------------------------------------


def test_window_is_real_widget_with_flags(window: SubtitleWindow) -> None:
    assert isinstance(window, QWidget)
    flags = window.windowFlags()
    assert flags & Qt.WindowType.FramelessWindowHint
    assert flags & Qt.WindowType.WindowStaysOnTopHint
    assert flags & Qt.WindowType.Tool
    assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
    assert flags & Qt.WindowType.WindowTransparentForInput
    assert window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert window.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert window.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert window._font.family() == "Segoe UI Semibold"
    assert window._font.pointSize() == 22
    assert window._timer.interval() == TIMER_INTERVAL_MS
    assert not window._timer.isActive()
    assert not window.isVisible()


def test_phrase_shows_and_positioned_above_status_bar(
    window: SubtitleWindow,
    clock: FakeClock,
    app: QApplication,
) -> None:
    available = app.primaryScreen().availableGeometry()
    window.phrase_requested.emit("Привет, это тест субтитров!", 2.0)
    assert window.isVisible()
    assert window._timer.isActive()
    assert not window.grab().isNull()
    assert window._current is not None

    max_width = window._max_text_width()
    assert max_width == max(1, int(min(MAX_TEXT_WIDTH, available.width() * 0.6)))
    assert window._current.width <= max_width + 1e-6
    assert window.width() <= max_width + 2 * (PAD_X + SHADOW_MARGIN) + 1
    center_x = window.x() + window.width() / 2.0
    assert center_x == pytest.approx(available.x() + available.width() / 2.0, abs=1.0)
    text_bottom = (
        window.y() + SHADOW_MARGIN + PAD_Y + MAX_LINES * window._line_height
    )
    expected_bottom = available.y() + available.height() - TEXT_BOTTOM_OFFSET
    assert text_bottom == pytest.approx(expected_bottom, abs=1.0)


def test_animation_hold_fade_and_hide(window: SubtitleWindow, clock: FakeClock) -> None:
    window.phrase_requested.emit("Раз два три", 2.0)
    total = window._current.total
    assert total == pytest.approx(2.0)

    tick(window, clock, 1.5)
    assert window.isVisible()
    assert window._timer.isActive()
    assert alpha_sum(window.grab()) > 0

    # Начало удержания после конца фразы.
    tick(window, clock, total - 1.5 + 0.4)
    assert window.isVisible()
    assert window._timer.isActive()
    held_alpha = alpha_sum(window.grab())
    assert held_alpha > 0

    # Середина гашения: окно ещё видно, но стало прозрачнее.
    tick(window, clock, HOLD_DURATION - 0.4 + FADE_OUT_DURATION / 2.0)
    assert window.isVisible()
    assert window._timer.isActive()
    fading_alpha = alpha_sum(window.grab())
    assert 0 < fading_alpha < held_alpha

    tick(window, clock, FADE_OUT_DURATION / 2.0 + 0.05)
    assert not window.isVisible()
    assert not window._timer.isActive()
    assert window._current is None


def test_nonpositive_seconds_uses_reading_speed(
    window: SubtitleWindow, clock: FakeClock
) -> None:
    text = "а" * 30  # 30 знаков / 15 = 2.0 с
    window.phrase_requested.emit(text, 0.0)
    assert window._current is not None
    assert window._current.total == pytest.approx(2.0)
    window.phrase_requested.emit("коротко", -1.0)
    assert window._current is not None
    assert window._current.total == pytest.approx(1.2)


def test_clear_during_appearance(window: SubtitleWindow, clock: FakeClock) -> None:
    window.phrase_requested.emit("Длинная фраза для проверки очистки", 4.0)
    tick(window, clock, 0.4)
    window.clear_requested.emit()
    assert window._current is None
    assert len(window._outgoing) == 1
    assert window.isVisible()
    assert window._timer.isActive()

    tick(window, clock, CLEAR_DURATION / 2.0)
    assert window.isVisible()
    assert len(window._outgoing) == 1

    tick(window, clock, CLEAR_DURATION / 2.0 + 0.01)
    assert not window.isVisible()
    assert not window._timer.isActive()
    assert window._outgoing == []


def test_clear_when_idle_is_safe(window: SubtitleWindow) -> None:
    window.clear_requested.emit()
    assert not window.isVisible()
    assert not window._timer.isActive()


def test_next_phrase_replaces_old_with_fade_180(
    window: SubtitleWindow, clock: FakeClock
) -> None:
    window.phrase_requested.emit("Первая фраза", 2.0)
    tick(window, clock, 0.5)
    assert window.grab().width() > 0

    window.phrase_requested.emit("Вторая фраза", 2.0)
    assert window._current is not None
    assert window._current.text == "Вторая фраза"
    assert len(window._outgoing) == 1
    assert window._outgoing[0].phrase.text == "Первая фраза"
    assert window.isVisible()
    assert window._timer.isActive()

    tick(window, clock, OUTGOING_DURATION / 2.0)
    assert len(window._outgoing) == 1
    assert window.isVisible()
    assert not window.grab().isNull()

    tick(window, clock, OUTGOING_DURATION / 2.0 + 0.02)
    assert window._outgoing == []
    assert window._current is not None
    assert window._current.text == "Вторая фраза"


def test_phrase_during_fadeout_keeps_smooth_transition(
    window: SubtitleWindow, clock: FakeClock
) -> None:
    window.phrase_requested.emit("Первая", 1.5)
    total = window._current.total
    tick(window, clock, total + HOLD_DURATION + FADE_OUT_DURATION * 0.5)
    assert window._current is not None
    alpha = window._current_alpha(clock.now)
    assert alpha == pytest.approx(0.5, abs=0.05)

    window.phrase_requested.emit("Вторая", 1.5)
    assert window._current is not None
    assert window._current.text == "Вторая"
    assert len(window._outgoing) == 1
    assert window._outgoing[0].start_alpha == pytest.approx(alpha, abs=0.05)
    assert window.isVisible()
    assert window._timer.isActive()

    tick(window, clock, OUTGOING_DURATION + 0.01)
    assert window._outgoing == []
    assert window.isVisible()


def test_set_enabled_false_hides_and_ignores(window: SubtitleWindow, clock: FakeClock) -> None:
    window.phrase_requested.emit("Фраза", 2.0)
    assert window.isVisible()
    window.set_enabled(False)
    assert not window.isVisible()
    assert not window._timer.isActive()
    assert window._current is None
    assert window._outgoing == []

    window.phrase_requested.emit("Не должна показаться", 2.0)
    assert not window.isVisible()
    assert not window._timer.isActive()
    assert window._current is None
    assert not window.grab().isNull()

    window.set_enabled(True)
    assert not window.isVisible()
    window.phrase_requested.emit("Снова видно", 2.0)
    assert window.isVisible()
    assert window._timer.isActive()
    assert window._current is not None


def test_empty_text_is_ignored_and_clears_current(
    window: SubtitleWindow, clock: FakeClock
) -> None:
    window.phrase_requested.emit("", 2.0)
    assert not window.isVisible()
    assert not window._timer.isActive()
    window.phrase_requested.emit("   \n\t ", 2.0)
    assert not window.isVisible()
    assert not window._timer.isActive()

    window.phrase_requested.emit("Текущая фраза", 2.0)
    assert window.isVisible()
    window.phrase_requested.emit("   ", 2.0)
    assert window._current is None
    assert len(window._outgoing) == 1
    tick(window, clock, CLEAR_DURATION + 0.01)
    assert not window.isVisible()
    assert not window._timer.isActive()


def test_long_word_and_pagination_in_window(
    window: SubtitleWindow, clock: FakeClock, app: QApplication
) -> None:
    long_word = "оченьдлинноесловобезпробеловкотороеневлезаетводнустроку" * 3
    window.phrase_requested.emit(long_word, 2.0)
    assert window.isVisible()
    assert window._current is not None
    max_width = window._max_text_width()
    for page in window._current.pages:
        assert 1 <= page.line_count <= MAX_LINES
        for word in page.words:
            assert word.width <= max_width + 1e-6 or len(word.text) == 1
    assert window.width() <= max_width + 2 * (PAD_X + SHADOW_MARGIN) + 2
    tick(window, clock, 0.5)
    assert not window.grab().isNull()

    many = " ".join(f"слово{i}" for i in range(60))
    window.phrase_requested.emit(many, 6.0)
    assert window._current is not None
    phrase = window._current
    assert len(phrase.pages) > 1
    assert sum(page.duration for page in phrase.pages) == pytest.approx(phrase.total)
    starts = [page.start for page in phrase.pages]
    assert starts == sorted(starts)
    # Время делится пропорционально числу букв на странице.
    first, second = phrase.pages[0], phrase.pages[1]
    letters_first = sum(1 for ch in " ".join(w.text for w in first.words) if ch.isalnum())
    letters_second = sum(1 for ch in " ".join(w.text for w in second.words) if ch.isalnum())
    assert first.duration / second.duration == pytest.approx(
        letters_first / letters_second, rel=0.05
    )
    # Позиции слов посчитаны заранее и не меняются со временем.
    positions_before = [(w.x, w.y, w.start) for w in first.words]
    tick(window, clock, 1.0)
    positions_after = [(w.x, w.y, w.start) for w in window._current.pages[0].words]
    assert positions_before == positions_after


def test_words_are_readable_on_light_and_dark(
    window: SubtitleWindow, clock: FakeClock
) -> None:
    window.phrase_requested.emit("Проверка читаемости", 2.0)
    tick(window, clock, 1.95)
    pixmap = window.grab()
    assert not pixmap.isNull()

    dark = composite(pixmap, QColor("#000000"))
    light = composite(pixmap, QColor("#ffffff"))
    dark_lumas = []
    light_lumas = []
    for y in range(0, dark.height(), 2):
        for x in range(0, dark.width(), 2):
            c = dark.pixelColor(x, y)
            dark_lumas.append(0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue())
            c2 = light.pixelColor(x, y)
            light_lumas.append(0.299 * c2.red() + 0.587 * c2.green() + 0.114 * c2.blue())
    # На чёрном виден светлый текст, на белом — тёмная обводка/тень/подложка.
    assert max(dark_lumas) > 190
    assert min(light_lumas) < 90


class FakeScreen:
    """Поддельный экран для проверки смены геометрии и масштаба."""

    def __init__(self, rect: QRect, dpi: float = 96.0, ratio: float = 1.0) -> None:
        self._rect = rect
        self._dpi = dpi
        self._ratio = ratio

    def availableGeometry(self) -> QRect:
        return self._rect

    def name(self) -> str:
        return "fake"

    def logicalDotsPerInch(self) -> float:
        return self._dpi

    def devicePixelRatio(self) -> float:
        return self._ratio


def test_screen_change_and_scaling(
    window: SubtitleWindow,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeScreen(QRect(100, 50, 1200, 800))
    monkeypatch.setattr(window, "_target_screen", lambda: fake)
    window.phrase_requested.emit(
        "Проверяем смену экрана и масштабирование координат", 3.0
    )
    assert window._current is not None
    assert window._current.max_width == min(MAX_TEXT_WIDTH, int(1200 * 0.6))
    center_x = window.x() + window.width() / 2.0
    assert center_x == pytest.approx(100 + 1200 / 2.0, abs=1.0)
    expected_bottom = 50 + 800 - TEXT_BOTTOM_OFFSET
    text_bottom = window.y() + SHADOW_MARGIN + PAD_Y + MAX_LINES * window._line_height
    assert text_bottom == pytest.approx(expected_bottom, abs=1.0)
    start_time = window._current.start_time

    # Экран стал шире: ширина текста упирается в 1100 px, окно переезжает.
    fake._rect = QRect(0, 0, 3000, 1600)
    window._on_screen_changed()
    assert window._current is not None
    assert window._current.max_width == MAX_TEXT_WIDTH
    assert window._current.start_time == start_time
    center_x = window.x() + window.width() / 2.0
    assert center_x == pytest.approx(1500.0, abs=1.0)
    expected_bottom = 1600 - TEXT_BOTTOM_OFFSET
    text_bottom = window.y() + SHADOW_MARGIN + PAD_Y + MAX_LINES * window._line_height
    assert text_bottom == pytest.approx(expected_bottom, abs=1.0)
    assert window.width() <= MAX_TEXT_WIDTH + 2 * (PAD_X + SHADOW_MARGIN) + 2

    # Сменился масштаб (DPI): раскладка пересчитывается, время не сбрасывается.
    before = window._current
    fake._dpi = 144.0
    fake._ratio = 1.5
    window._on_screen_changed()
    assert window._current is not None
    assert window._current is not before
    assert window._current.start_time == start_time


def test_signal_from_other_thread(
    window: SubtitleWindow, clock: FakeClock, app: QApplication
) -> None:
    thread = threading.Thread(
        target=lambda: window.phrase_requested.emit("Из другого потока", 2.0)
    )
    thread.start()
    thread.join(timeout=2.0)
    assert not thread.is_alive()

    deadline = time.monotonic() + 2.0
    while not window.isVisible() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert window.isVisible()
    assert window._current is not None
    assert window._current.text == "Из другого потока"

    clearer = threading.Thread(target=window.clear_requested.emit)
    clearer.start()
    clearer.join(timeout=2.0)
    deadline = time.monotonic() + 2.0
    while window._current is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert window._current is None
    assert len(window._outgoing) == 1
    tick(window, clock, CLEAR_DURATION + 0.01)
    assert not window.isVisible()
    assert not window._timer.isActive()


def test_demo_shots(tmp_path: Path) -> None:
    script = ROOT / "scripts" / "subtitles_demo.py"
    spec = importlib.util.spec_from_file_location("subtitles_demo", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    out_dir = tmp_path / "shots"
    saved = module.save_shots(out_dir)
    assert len(saved) == 8
    names = {path.name for path in saved}
    for moment in ("0.2", "0.6", "1.2", "2.0"):
        assert f"dark_{moment}.png" in names
        assert f"light_{moment}.png" in names
    for path in saved:
        assert path.exists() and path.stat().st_size > 0
        image = QImage(str(path))
        assert not image.isNull()
        assert image.width() > 0 and image.height() > 0
    dark = QImage(str(out_dir / "dark_0.2.png"))
    light = QImage(str(out_dir / "light_0.2.png"))
    assert dark.pixelColor(0, 0) != light.pixelColor(0, 0)


def test_settled_text_is_really_white() -> None:
    """Обводка не должна съедать буквы: внутри них чистый белый."""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication

    from jarvis.subtitles import SubtitleWindow

    _app = QApplication.instance() or QApplication([])
    now = [0.0]
    window = SubtitleWindow(clock=lambda: now[0])
    window.phrase_requested.emit("Привет, помощник", 1.5)
    now[0] = 1.6
    image = QImage(window.size(), QImage.Format.Format_ARGB32)
    image.fill(0xFF808080)
    painter = QPainter(image)
    window.render(painter, QPoint(0, 0))
    painter.end()
    white = sum(
        image.pixelColor(x, y).lightness() > 245 for x in range(image.width()) for y in range(image.height())
    )
    assert white > 400
    window.set_enabled(False)
