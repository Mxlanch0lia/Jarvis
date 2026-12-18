"""Окно и трей создаются по-настоящему (без показа на экране)."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from jarvis.ui import STATE_COLORS, StatusWindow, TrayIcon, hide_delay_ms  # noqa: E402


@pytest.fixture(scope="module")
def app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_tray_menu(app: QApplication) -> None:
    tray = TrayIcon(speak=True)
    assert tray.contextMenu() is not None
    spoken: list[bool] = []
    quits: list[int] = []
    tray.speak_changed.connect(spoken.append)
    tray.quit_requested.connect(lambda: quits.append(1))
    tray.speak_action.trigger()
    tray.quit_action.trigger()
    assert spoken == [False]
    assert quits == [1]


def test_tray_new_items_and_signals(app: QApplication) -> None:
    tray = TrayIcon(speak=True)
    actions = [action for action in tray.contextMenu().actions() if not action.isSeparator()]
    assert actions[0] is tray.settings_action
    assert tray.settings_action.text() == "Настройки моделей…"
    assert tray.new_chat_action.text() == "Новый разговор"
    assert tray.settings_action in actions
    assert tray.new_chat_action in actions
    assert tray.settings_action.isSeparator() is False
    settings: list[int] = []
    new_chats: list[int] = []
    tray.settings_requested.connect(lambda: settings.append(1))
    tray.new_chat_requested.connect(lambda: new_chats.append(1))
    tray.settings_action.trigger()
    tray.new_chat_action.trigger()
    assert settings == [1]
    assert new_chats == [1]


def test_window_states(app: QApplication) -> None:
    window = StatusWindow()
    window.state_requested.emit("listening", "Слушаю...")
    assert window.isVisible()
    assert not window.grab().isNull()
    window.state_requested.emit("idle", "")
    assert not window.isVisible()


@pytest.mark.parametrize(("state", "color"), [("answering", "#4a9eff"), ("confirm", "#ff9800")])
def test_window_persistent_states(
    app: QApplication, state: str, color: str
) -> None:
    assert STATE_COLORS[state] == color
    window = StatusWindow()
    window.state_requested.emit(state, "Думаю над ответом")
    assert window.isVisible()
    assert not window._hide_timer.isActive()
    assert not window.grab().isNull()
    window.state_requested.emit("idle", "")


@pytest.mark.parametrize("state", ["done", "error"])
def test_window_hide_delay(app: QApplication, state: str) -> None:
    window = StatusWindow()
    window.state_requested.emit(state, "Ошибка")
    assert window._hide_timer.isActive()
    assert window._hide_timer.interval() == 3000 + 50 * len("Ошибка")
    window.state_requested.emit(state, "x" * 1000)
    assert window._hide_timer.interval() == 15000
    window.state_requested.emit("idle", "")


def test_hide_delay_formula() -> None:
    assert hide_delay_ms("") == 3000
    assert hide_delay_ms("abc") == 3150
    assert hide_delay_ms("a" * 239) == 14950
    assert hide_delay_ms("a" * 240) == 15000
    assert hide_delay_ms("a" * 10000) == 15000


def test_window_multiline_grows_up(app: QApplication) -> None:
    window = StatusWindow()
    window.state_requested.emit("answering", "Коротко")
    assert window.height() == 46
    short_bottom = window.y() + window.height()
    short_width = window.width()

    long_text = "Это длинный ответ, который не помещается в одну строку и переносится по словам."
    window.state_requested.emit("answering", long_text)
    assert window.height() > 46
    assert window.width() <= 720
    assert window.width() >= 220
    assert window.y() + window.height() == short_bottom
    assert 1 < len(window._lines) <= 8
    assert not window._lines[-1].endswith("…")
    assert window.width() != short_width
    window.state_requested.emit("idle", "")


def test_window_short_text_same_as_before(app: QApplication) -> None:
    window = StatusWindow()
    window.state_requested.emit("done", "Готово.")
    assert window.height() == 46
    assert window.width() >= 220
    assert window._lines == ["Готово."]
    window.state_requested.emit("idle", "")


def test_window_at_most_eight_lines_and_ellipsis(app: QApplication) -> None:
    window = StatusWindow()
    very_long = " ".join(f"слово{i}" for i in range(400))
    window.state_requested.emit("answering", very_long)
    assert len(window._lines) <= 8
    assert len(window._lines) == 8
    assert window._lines[-1].endswith("…")
    assert window.height() > 46
    window.state_requested.emit("idle", "")


def test_window_wraps_explicit_newlines(app: QApplication) -> None:
    window = StatusWindow()
    window.state_requested.emit("confirm", "Первая строка\nВторая строка\nТретья строка")
    assert window._lines == ["Первая строка", "Вторая строка", "Третья строка"]
    assert window.height() > 46
    window.state_requested.emit("idle", "")
