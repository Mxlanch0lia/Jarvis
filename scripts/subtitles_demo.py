"""Демонстрация субтитров: две фразы на экране или кадры в --shots DIR."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from jarvis.subtitles import (  # noqa: E402
    FADE_OUT_DURATION,
    HOLD_DURATION,
    SubtitleWindow,
)

log = logging.getLogger("subtitles_demo")

PHRASES: tuple[tuple[str, float], ...] = (
    ("Привет! Я Джарвис, твой голосовой помощник.", 2.4),
    (
        "Слова появляются по одному, а длинные фразы делятся на страницы, "
        "чтобы всегда помещаться на экране.",
        4.5,
    ),
)
SHOT_TIMES: tuple[float, ...] = (0.2, 0.6, 1.2, 2.0)
BACKGROUNDS: tuple[tuple[str, QColor], ...] = (
    ("dark", QColor("#101418")),
    ("light", QColor("#f4f4f6")),
)


def ensure_app(argv: list[str] | None = None) -> QApplication:
    """Возвращает существующее приложение или создаёт новое."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(argv or sys.argv[:1])
    return app


def save_shots(directory: Path) -> list[Path]:
    """Сохраняет кадры первой фразы на тёмном и светлом фоне без показа окна."""
    ensure_app()
    directory.mkdir(parents=True, exist_ok=True)
    clock = [0.0]
    window = SubtitleWindow(clock=lambda: clock[0])
    # Окно не появляется на экране, но QWidget.grab() рисует его как обычно.
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    text, seconds = PHRASES[0]
    window.phrase_requested.emit(text, seconds)

    saved: list[Path] = []
    for moment in SHOT_TIMES:
        clock[0] = moment
        window._tick()
        pixmap = window.grab()
        for name, background in BACKGROUNDS:
            frame = QImage(pixmap.size(), QImage.Format.Format_ARGB32_Premultiplied)
            frame.setDevicePixelRatio(pixmap.devicePixelRatio())
            frame.fill(background)
            painter = QPainter(frame)
            try:
                painter.drawPixmap(0, 0, pixmap)
            finally:
                painter.end()
            path = directory / f"{name}_{moment:.1f}.png"
            if not frame.save(str(path)):
                raise RuntimeError(f"Не удалось сохранить кадр {path}")
            saved.append(path)
            log.info("Кадр сохранён: %s", path)
    window.hide()
    return saved


def run_live() -> int:
    """Показывает две фразы на экране и завершает работу."""
    app = ensure_app()
    window = SubtitleWindow()
    first_text, first_seconds = PHRASES[0]
    second_text, second_seconds = PHRASES[1]
    second_start = first_seconds + 0.5
    finish = second_start + second_seconds + HOLD_DURATION + FADE_OUT_DURATION + 0.2

    QTimer.singleShot(
        0,
        lambda: window.phrase_requested.emit(first_text, first_seconds),
    )
    QTimer.singleShot(
        int(second_start * 1000),
        lambda: window.phrase_requested.emit(second_text, second_seconds),
    )
    QTimer.singleShot(int(finish * 1000), app.quit)
    app.exec()
    window.hide()
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    parser = argparse.ArgumentParser(description="Демонстрация субтитров Jarvis")
    parser.add_argument(
        "--shots",
        metavar="DIR",
        type=Path,
        help="сохранить кадры в DIR и не показывать окно",
    )
    args = parser.parse_args(argv)
    if args.shots is not None:
        ensure_app()
        save_shots(args.shots)
        return 0
    return run_live()


if __name__ == "__main__":
    raise SystemExit(main())
