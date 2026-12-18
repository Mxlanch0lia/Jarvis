"""Окно-плашка статуса и иконка в трее (PySide6)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QIcon,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

log = logging.getLogger(__name__)

STATE_COLORS: dict[str, str] = {
    "loading": "#9aa0a6",
    "listening": "#4caf50",
    "thinking": "#ffc107",
    "done": "#4caf50",
    "shown": "#4caf50",  # ответ без голоса
    "error": "#f44336",
    "idle": "#9aa0a6",
    "answering": "#4a9eff",
    "confirm": "#ff9800",
}
AUTO_HIDE_MS = 3000
AUTO_HIDE_PER_CHAR_MS = 50
AUTO_HIDE_MAX_MS = 15000
MAX_WIDTH = 720
MIN_WIDTH = 220
BASE_HEIGHT = 46
MAX_LINES = 8
HIDE_OFFSET = 72


def hide_delay_ms(text: str) -> int:
    """Время показа плашки done/error: 3 с + 0.05 с на символ, не больше 15 с."""
    return min(AUTO_HIDE_MAX_MS, AUTO_HIDE_MS + AUTO_HIDE_PER_CHAR_MS * len(str(text or "")))


def make_tray_icon() -> QIcon:
    """Рисует иконку в трее через QPainter."""
    size = 64
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(24, 26, 32))
        painter.drawEllipse(QRectF(4, 4, size - 8, size - 8))
        painter.setBrush(QColor("#4caf50"))
        painter.drawEllipse(QRectF(size / 2 - 13, size / 2 - 13, 26, 26))
        painter.setBrush(QColor(24, 26, 32))
        painter.drawEllipse(QRectF(size / 2 - 6, size / 2 - 6, 12, 12))
    finally:
        painter.end()
    return QIcon(pixmap)


class StatusWindow(QWidget):
    """Маленькая плашка внизу экрана: не берёт фокус и прозрачна для мыши."""

    state_requested = Signal(str, str)

    def __init__(self) -> None:
        super().__init__()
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
        self.setFixedHeight(BASE_HEIGHT)
        self.setMinimumWidth(MIN_WIDTH)
        self._state = "idle"
        self._text = ""
        self._lines: list[str] = []
        self._line_height = 0.0
        self._font = QFont("Segoe UI", 11)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._hide_after_timeout)
        self.state_requested.connect(self.set_state)

    def _screen_max_width(self) -> int:
        screen = QApplication.primaryScreen()
        if screen is None:
            return MAX_WIDTH
        return max(MIN_WIDTH, min(MAX_WIDTH, screen.availableGeometry().width() - 40))

    def _wrap_text(self, text: str, max_text_width: int) -> tuple[list[str], bool]:
        """Переносит текст по словам не больше чем на MAX_LINES строк."""
        metrics = QFontMetrics(self._font)
        lines: list[str] = []
        truncated = False
        paragraphs = text.splitlines() or [""]
        for para in paragraphs:
            if truncated:
                break
            if not para.strip():
                if len(lines) < MAX_LINES:
                    lines.append("")
                else:
                    truncated = True
                continue
            current = ""
            for word in para.split():
                candidate = f"{current} {word}" if current else word
                if metrics.horizontalAdvance(candidate) <= max_text_width:
                    current = candidate
                    continue
                if current:
                    if len(lines) < MAX_LINES:
                        lines.append(current)
                    else:
                        truncated = True
                        break
                    current = ""
                # Слишком длинное слово режем по символам.
                if metrics.horizontalAdvance(word) > max_text_width:
                    piece = ""
                    for ch in word:
                        if not piece or metrics.horizontalAdvance(piece + ch) <= max_text_width:
                            piece += ch
                        else:
                            if len(lines) < MAX_LINES:
                                lines.append(piece)
                            else:
                                truncated = True
                                break
                            piece = ch
                    if truncated:
                        break
                    current = piece
                else:
                    current = word
            if truncated:
                break
            if current:
                if len(lines) < MAX_LINES:
                    lines.append(current)
                else:
                    truncated = True
        if truncated:
            lines = lines[:MAX_LINES]
            if not lines:
                lines = ["…"]
            else:
                last = lines[-1].rstrip()
                while last and metrics.horizontalAdvance(last + "…") > max_text_width:
                    last = last[:-1]
                lines[-1] = (last.rstrip() + "…") if last.strip() else "…"
        if not lines:
            lines = [""]
        return lines, truncated

    def _resize_for_text(self) -> None:
        max_width = self._screen_max_width()
        max_text_width = max(1, max_width - 58)
        lines, _ = self._wrap_text(self._text, max_text_width)
        metrics = QFontMetrics(self._font)
        widest = max((metrics.horizontalAdvance(line) for line in lines), default=0)
        width = max(MIN_WIDTH, min(widest + 58, max_width))
        line_height = float(metrics.lineSpacing())
        if len(lines) <= 1:
            height = BASE_HEIGHT
        else:
            height = BASE_HEIGHT + int(round(line_height * (len(lines) - 1)))
        self._lines = lines
        self._line_height = line_height
        self.setFixedSize(width, height)

    def _reposition(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        x = available.x() + (available.width() - self.width()) // 2
        y = available.y() + available.height() - self.height() - HIDE_OFFSET
        self.move(x, y)

    @Slot(str, str)
    def set_state(self, state: str, text: str) -> None:
        """Обновляет плашку; вызывается только через сигнал state_requested."""
        self._hide_timer.stop()
        self._state = state if state in STATE_COLORS else "idle"
        self._text = str(text or "")
        if self._state == "idle":
            self.hide()
            return
        self._resize_for_text()
        self._reposition()
        self.show()
        self.update()
        if self._state in ("done", "shown", "error"):
            self._hide_timer.start(hide_delay_ms(self._text))

    def _hide_after_timeout(self) -> None:
        self._state = "idle"
        self.hide()

    def paintEvent(self, event: object) -> None:
        del event
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(24, 26, 32, 224))
            painter.drawRoundedRect(rect, 16.0, 16.0)

            color = QColor(STATE_COLORS.get(self._state, "#9aa0a6"))
            painter.setBrush(color)
            dot = 10.0
            cy = self.height() / 2.0
            painter.drawEllipse(QRectF(18.0, cy - dot / 2.0, dot, dot))

            painter.setPen(QColor(240, 242, 245))
            painter.setFont(self._font)
            metrics = QFontMetrics(self._font)
            text_width = max(0, self.width() - 58)
            alignment = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            lines = self._lines or [self._text]
            if len(lines) == 1:
                elided = metrics.elidedText(lines[0], Qt.TextElideMode.ElideRight, text_width)
                text_rect = QRectF(40.0, 0.0, float(text_width), float(self.height()))
                painter.drawText(text_rect, alignment, elided)
            else:
                line_height = self._line_height or float(metrics.lineSpacing())
                total_height = line_height * len(lines)
                start_y = (self.height() - total_height) / 2.0
                for index, line in enumerate(lines):
                    elided = metrics.elidedText(line, Qt.TextElideMode.ElideRight, text_width)
                    text_rect = QRectF(
                        40.0,
                        start_y + index * line_height,
                        float(text_width),
                        line_height,
                    )
                    painter.drawText(text_rect, alignment, elided)
        finally:
            painter.end()


class TrayIcon(QSystemTrayIcon):
    """Иконка в трее с меню: настройки, новый разговор, озвучка, журнал, выход."""

    speak_changed = Signal(bool)
    quit_requested = Signal()
    settings_requested = Signal()
    new_chat_requested = Signal()
    subtitles_changed = Signal(bool)
    rename_requested = Signal()
    journal_changed = Signal(bool)
    wake_changed = Signal(bool)
    autostart_changed = Signal(bool)
    learn_changed = Signal(bool)
    memory_requested = Signal()

    def __init__(
        self,
        speak: bool = True,
        log_path: Path | None = None,
        on_open_log: Callable[[], None] | None = None,
        parent: QObject | None = None,
        *,
        subtitles: bool = True,
        name: str = "Джарвис",
        journal: bool = True,
        wake: bool = False,
        autostart: bool = False,
        learn: bool = True,
    ) -> None:
        super().__init__(make_tray_icon(), parent)
        self._log_path = Path(log_path) if log_path is not None else None
        self._on_open_log = on_open_log
        menu = QMenu()

        self.settings_action = QAction("Настройки моделей…", menu)
        self.settings_action.triggered.connect(self._on_settings)
        menu.addAction(self.settings_action)

        self.new_chat_action = QAction("Новый разговор", menu)
        self.new_chat_action.triggered.connect(self._on_new_chat)
        menu.addAction(self.new_chat_action)

        menu.addSeparator()

        self.speak_action = QAction("Говорить вслух", menu)
        self.speak_action.setCheckable(True)
        self.speak_action.setChecked(bool(speak))
        self.speak_action.toggled.connect(self._on_speak_toggled)
        menu.addAction(self.speak_action)

        self.subtitles_action = QAction("Субтитры", menu)
        self.subtitles_action.setCheckable(True)
        self.subtitles_action.setChecked(bool(subtitles))
        self.subtitles_action.toggled.connect(self.subtitles_changed.emit)
        menu.addAction(self.subtitles_action)

        self.wake_action = QAction("Отзываться на имя", menu)
        self.wake_action.setCheckable(True)
        self.wake_action.setChecked(bool(wake))
        self.wake_action.toggled.connect(self.wake_changed.emit)
        menu.addAction(self.wake_action)

        self.learn_action = QAction("Запоминать из разговоров", menu)
        self.learn_action.setCheckable(True)
        self.learn_action.setChecked(bool(learn))
        self.learn_action.toggled.connect(self.learn_changed.emit)
        menu.addAction(self.learn_action)

        self.memory_action = QAction("Открыть память", menu)
        self.memory_action.triggered.connect(lambda _checked=False: self.memory_requested.emit())
        menu.addAction(self.memory_action)

        self.autostart_action = QAction("Запускать с Windows", menu)
        self.autostart_action.setCheckable(True)
        self.autostart_action.setChecked(bool(autostart))
        self.autostart_action.toggled.connect(self.autostart_changed.emit)
        menu.addAction(self.autostart_action)

        self.rename_action = QAction("", menu)
        self.rename_action.triggered.connect(lambda _checked=False: self.rename_requested.emit())
        menu.addAction(self.rename_action)
        self.set_name(name)

        menu.addSeparator()

        self.journal_action = QAction("Записывать диалог", menu)
        self.journal_action.setCheckable(True)
        self.journal_action.setChecked(bool(journal))
        self.journal_action.toggled.connect(self.journal_changed.emit)
        menu.addAction(self.journal_action)

        self.open_log_action = QAction("Открыть журнал", menu)
        self.open_log_action.triggered.connect(self._open_log)
        menu.addAction(self.open_log_action)

        menu.addSeparator()
        self.quit_action = QAction("Выход", menu)
        self.quit_action.triggered.connect(self._on_quit)
        menu.addAction(self.quit_action)
        self.setContextMenu(menu)
        self._menu = menu

    def set_name(self, name: str) -> None:
        """Показывает имя помощника в подсказке и в меню."""
        self.setToolTip(name)
        self.rename_action.setText(f"Имя: {name}…")

    def _on_settings(self, _checked: bool = False) -> None:
        self.settings_requested.emit()

    def _on_new_chat(self, _checked: bool = False) -> None:
        self.new_chat_requested.emit()

    def _on_speak_toggled(self, checked: bool) -> None:
        self.speak_changed.emit(bool(checked))

    def _open_log(self, _checked: bool = False) -> None:
        if self._on_open_log is not None:
            self._on_open_log()
            return
        if self._log_path is None:
            return
        if not self._log_path.exists():
            log.warning("Журнал ещё не создан: %s", self._log_path)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._log_path)))

    def _on_quit(self, _checked: bool = False) -> None:
        self.quit_requested.emit()
