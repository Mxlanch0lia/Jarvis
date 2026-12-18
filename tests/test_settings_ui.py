"""Диалог настроек моделей: настоящий виджет в offscreen-режиме."""

from __future__ import annotations

import logging
import os
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import urlsplit

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QLineEdit,
    QMessageBox,
)

from jarvis import settings_ui  # noqa: E402
from jarvis.llm.base import LLMError, LLMSettings, ModelProfile  # noqa: E402
from jarvis.settings_ui import SettingsDialog  # noqa: E402


@pytest.fixture(scope="module")
def app() -> QApplication:
    return QApplication.instance() or QApplication([])


class FakeKeys:
    """Хранилище ключей с общими слотами по тем же правилам, что в проекте."""

    def __init__(self) -> None:
        self.storage: dict[str, str] = {}
        self.set_calls: list[tuple[str, str]] = []
        self.get_calls: list[str] = []

    def _slot(self, profile: ModelProfile) -> str:
        if profile.kind == "anthropic" and not profile.base_url:
            return "anthropic"
        host = urlsplit(profile.base_url).hostname or profile.base_url or "none"
        return host

    def get_key(self, profile: ModelProfile) -> str | None:
        self.get_calls.append(profile.id)
        return self.storage.get(self._slot(profile))

    def set_key(self, profile: ModelProfile, value: str) -> None:
        slot = self._slot(profile)
        cleaned = value.strip()
        self.set_calls.append((profile.id, cleaned))
        if not cleaned:
            self.storage.pop(slot, None)
        else:
            self.storage[slot] = cleaned

    def has_key(self, profile: ModelProfile) -> bool:
        return self._slot(profile) in self.storage


class FakeMessageBox:
    """Подменяет модальные окна, чтобы тесты не зависали."""

    StandardButton = QMessageBox.StandardButton

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.questions: list[tuple[str, str]] = []
        self.answer = True

    def warning(self, parent: Any, title: str, text: str) -> None:
        self.warnings.append(text)

    def question(self, parent: Any, title: str, text: str, buttons: Any) -> Any:
        del parent, buttons
        self.questions.append((title, text))
        return (
            QMessageBox.StandardButton.Yes
            if self.answer
            else QMessageBox.StandardButton.No
        )


@pytest.fixture
def message_box(monkeypatch: pytest.MonkeyPatch) -> FakeMessageBox:
    fake = FakeMessageBox()
    monkeypatch.setattr(settings_ui, "QMessageBox", fake)
    return fake


def make_profile(
    pid: str,
    title: str,
    kind: str,
    model: str,
    **kwargs: Any,
) -> ModelProfile:
    return ModelProfile(id=pid, title=title, kind=kind, model=model, **kwargs)


def make_settings(**overrides: Any) -> LLMSettings:
    profiles = [
        make_profile(
            "haiku",
            "Claude Haiku",
            "anthropic",
            "claude-haiku-5-5",
            price_input=0.10,
            price_output=0.50,
        ),
        make_profile(
            "ollama",
            "Локальная",
            "openai",
            "qwen3",
            base_url="http://127.0.0.1:11434/v1",
            needs_key=False,
            subscription=True,
        ),
        make_profile(
            "sonnet",
            "Claude Sonnet",
            "anthropic",
            "claude-sonnet-5-5",
            price_input=2.0,
            price_output=10.0,
        ),
    ]
    values: dict[str, Any] = {
        "profiles": profiles,
        "fast_id": "haiku",
        "strong_id": "sonnet",
        "monthly_limit_usd": 5.0,
    }
    values.update(overrides)
    return LLMSettings(**values)


def make_dialog(
    app: QApplication,
    *,
    settings: LLMSettings | None = None,
    keys: FakeKeys | None = None,
    budget_text: str = "В этом месяце потрачено 5 центов, 2 запроса.",
    test_profile: Callable[[ModelProfile, str | None], str] | None = None,
) -> tuple[SettingsDialog, LLMSettings, FakeKeys]:
    del app
    original = settings if settings is not None else make_settings()
    key_store = keys if keys is not None else FakeKeys()
    tester = test_profile or (lambda profile, key: "Работает: 0,8 с, вызывает инструменты.")
    dialog = SettingsDialog(original, key_store, budget_text, tester)
    return dialog, original, key_store


def wait_until(app: QApplication, predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return predicate()


# ---------------------------------------------------------------------------
# Внешний вид и ключи
# ---------------------------------------------------------------------------

def test_dialog_fields_and_key_placeholder(app: QApplication, message_box: FakeMessageBox) -> None:
    keys = FakeKeys()
    keys.storage["anthropic"] = "saved-secret-key"
    dialog, _, _ = make_dialog(app, keys=keys)
    assert dialog.models_list.count() == 3
    assert dialog.models_list.currentRow() == 0
    assert dialog.title_edit.text() == "Claude Haiku"
    assert dialog.kind_combo.currentData() == "anthropic"
    assert dialog.model_edit.text() == "claude-haiku-5-5"
    assert dialog.base_url_edit.text() == ""
    assert dialog.price_input_edit.text() == "0.1"
    assert dialog.price_output_edit.text() == "0.5"
    assert dialog.subscription_check.isChecked() is False
    assert dialog.fast_combo.currentData() == "haiku"
    assert dialog.strong_combo.currentData() == "sonnet"
    assert dialog.limit_spin.value() == pytest.approx(5.0)
    assert "5 центов" in dialog.budget_label.text()
    assert dialog.test_button.text() == "Проверить"
    assert dialog.save_button.text() == "Сохранить"
    assert dialog.cancel_button.text() == "Отмена"
    assert dialog.add_button.text() == "Добавить"
    assert dialog.delete_button.text() == "Удалить"
    assert dialog.delete_key_button.text() == "Удалить ключ"
    assert dialog.kind_combo.itemText(0) == "Claude"
    assert dialog.kind_combo.itemText(1) == "Совместимый с OpenAI"

    # Сохранённый ключ никогда не подставляется в поле.
    assert dialog.key_edit.echoMode() == QLineEdit.EchoMode.Password
    assert dialog.key_edit.text() == ""
    assert dialog.key_edit.placeholderText() == "Ключ сохранён"
    assert "saved-secret-key" not in dialog.key_edit.text()

    # У Совместимого с OpenAI ключа нет.
    dialog.models_list.setCurrentRow(1)
    assert dialog.title_edit.text() == "Локальная"
    assert dialog.kind_combo.currentData() == "openai"
    assert dialog.base_url_edit.text() == "http://127.0.0.1:11434/v1"
    assert dialog.subscription_check.isChecked() is True
    assert dialog.key_edit.text() == ""
    assert dialog.key_edit.placeholderText() == "Вставьте ключ"

    # Ключ anthropic общий для haiku и sonnet.
    dialog.models_list.setCurrentRow(2)
    assert dialog.title_edit.text() == "Claude Sonnet"
    assert dialog.key_edit.text() == ""
    assert dialog.key_edit.placeholderText() == "Ключ сохранён"


def test_cancel_does_not_change_settings_or_keys(
    app: QApplication, message_box: FakeMessageBox
) -> None:
    keys = FakeKeys()
    keys.storage["anthropic"] = "old"
    dialog, original, _ = make_dialog(app, keys=keys)
    dialog.title_edit.setText("Изменённое название")
    dialog.model_edit.setText("changed-model")
    dialog.key_edit.setText("new-key")
    dialog.models_list.setCurrentRow(1)
    dialog.cancel_button.click()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert original.profiles[0].title == "Claude Haiku"
    assert original.profiles[0].model == "claude-haiku-5-5"
    assert original.fast_id == "haiku"
    assert keys.set_calls == []
    assert keys.storage["anthropic"] == "old"


def test_save_empty_key_field_keeps_existing_key(
    app: QApplication, message_box: FakeMessageBox
) -> None:
    keys = FakeKeys()
    keys.storage["anthropic"] = "saved-key"
    dialog, _, _ = make_dialog(app, keys=keys)
    dialog.save_button.click()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert message_box.warnings == []
    assert keys.set_calls == []
    assert keys.storage["anthropic"] == "saved-key"
    result = dialog.result_settings()
    assert result.profiles[0].title == "Claude Haiku"


def test_save_with_entered_key_updates_keys_and_settings(
    app: QApplication, message_box: FakeMessageBox
) -> None:
    keys = FakeKeys()
    dialog, original, _ = make_dialog(app, keys=keys)
    dialog.title_edit.setText("Мой Хайку")
    dialog.model_edit.setText("claude-haiku-new")
    dialog.price_input_edit.setText("0,25")
    dialog.price_output_edit.setText("1")
    dialog.key_edit.setText(" sk-unsaved ")
    dialog.save_button.click()

    assert message_box.warnings == []
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert keys.set_calls == [("haiku", "sk-unsaved")]
    assert keys.storage["anthropic"] == "sk-unsaved"
    result = dialog.result_settings()
    profile = result.get("haiku")
    assert profile is not None
    assert profile.title == "Мой Хайку"
    assert profile.model == "claude-haiku-new"
    assert profile.price_input == pytest.approx(0.25)
    assert profile.price_output == pytest.approx(1.0)
    # Исходные настройки не изменились.
    assert original.profiles[0].title == "Claude Haiku"
    assert original.profiles[0].model == "claude-haiku-5-5"
    assert original.profiles[0].price_input == pytest.approx(0.10)
    # Результат — копия.
    result.profiles[0].title = "Другое"
    assert dialog.result_settings().profiles[0].title == "Мой Хайку"


def test_delete_key_requires_confirmation(
    app: QApplication, message_box: FakeMessageBox
) -> None:
    keys = FakeKeys()
    keys.storage["anthropic"] = "saved-key"
    dialog, _, _ = make_dialog(app, keys=keys)

    message_box.answer = False
    dialog.delete_key_button.click()
    assert len(message_box.questions) == 1
    assert dialog.key_edit.placeholderText() == "Ключ сохранён"
    dialog.save_button.click()
    assert keys.set_calls == []
    assert keys.storage["anthropic"] == "saved-key"

    dialog2, _, _ = make_dialog(app, keys=keys)
    message_box.answer = True
    dialog2.delete_key_button.click()
    assert len(message_box.questions) == 2
    assert dialog2.key_edit.placeholderText() == "Вставьте ключ"
    dialog2.save_button.click()
    assert keys.set_calls == [("haiku", "")]
    assert "anthropic" not in keys.storage


def test_delete_missing_key_explains(app: QApplication, message_box: FakeMessageBox) -> None:
    dialog, _, _ = make_dialog(app)
    dialog.models_list.setCurrentRow(1)
    dialog.delete_key_button.click()
    assert message_box.questions == []
    assert len(message_box.warnings) == 1
    assert "не сохранён" in message_box.warnings[0]


# ---------------------------------------------------------------------------
# Добавление и удаление моделей
# ---------------------------------------------------------------------------

def test_add_profile_gets_short_uuid_and_saves(
    app: QApplication, message_box: FakeMessageBox
) -> None:
    dialog, _, _ = make_dialog(app)
    dialog.add_button.click()
    assert dialog.models_list.count() == 4
    assert dialog.models_list.currentRow() == 3
    item = dialog.models_list.currentItem()
    assert item is not None
    new_id = item.data(settings_ui.Qt.ItemDataRole.UserRole)
    assert isinstance(new_id, str)
    assert len(new_id) == 8
    assert new_id not in {"haiku", "ollama", "sonnet"}
    assert dialog.title_edit.text() == "Новая модель"

    dialog.title_edit.setText("OpenAI-совместимая")
    dialog.kind_combo.setCurrentIndex(dialog.kind_combo.findData("openai"))
    dialog.model_edit.setText("gpt-test")
    dialog.base_url_edit.setText("https://api.example.com/v1")
    dialog.key_edit.setText("sk-test")
    dialog.price_input_edit.setText("1.5")
    dialog.price_output_edit.setText("")
    dialog.save_button.click()

    assert message_box.warnings == []
    assert dialog.result() == QDialog.DialogCode.Accepted
    result = dialog.result_settings()
    assert len(result.profiles) == 4
    profile = result.get(new_id)
    assert profile is not None
    assert profile.title == "OpenAI-совместимая"
    assert profile.kind == "openai"
    assert profile.model == "gpt-test"
    assert profile.base_url == "https://api.example.com/v1"
    assert profile.price_input == pytest.approx(1.5)
    assert profile.price_output is None


@pytest.mark.parametrize("row", [0, 2])
def test_delete_model_used_by_role_is_forbidden(
    app: QApplication, message_box: FakeMessageBox, row: int
) -> None:
    dialog, _, _ = make_dialog(app)
    dialog.models_list.setCurrentRow(row)
    dialog.delete_button.click()
    assert dialog.models_list.count() == 3
    assert len(message_box.warnings) == 1
    assert "Нельзя удалить" in message_box.warnings[0]


def test_delete_unused_profile(app: QApplication, message_box: FakeMessageBox) -> None:
    dialog, _, _ = make_dialog(app)
    dialog.models_list.setCurrentRow(1)
    dialog.delete_button.click()
    assert message_box.warnings == []
    assert dialog.models_list.count() == 2
    assert dialog.models_list.currentRow() >= 0
    assert dialog.fast_combo.currentData() == "haiku"
    assert dialog.strong_combo.currentData() == "sonnet"
    dialog.save_button.click()
    assert dialog.result() == QDialog.DialogCode.Accepted
    result = dialog.result_settings()
    assert [profile.id for profile in result.profiles] == ["haiku", "sonnet"]


# ---------------------------------------------------------------------------
# Проверка перед сохранением
# ---------------------------------------------------------------------------

def _set_kind(combo: Any, value: str) -> None:
    combo.setCurrentIndex(combo.findData(value))


INVALID_CASES: list[tuple[str, Callable[[SettingsDialog], None]]] = [
    ("empty_title", lambda d: d.title_edit.setText("   ")),
    ("empty_model", lambda d: d.model_edit.setText("")),
    (
        "openai_empty_url",
        lambda d: (d.models_list.setCurrentRow(1), d.base_url_edit.setText("")),
    ),
    (
        "http_remote",
        lambda d: (d.models_list.setCurrentRow(0), d.base_url_edit.setText("http://example.com/v1")),
    ),
    (
        "ftp_scheme",
        lambda d: (d.models_list.setCurrentRow(0), d.base_url_edit.setText("ftp://example.com/v1")),
    ),
    (
        "invalid_price",
        lambda d: d.price_input_edit.setText("abc"),
    ),
    (
        "negative_price",
        lambda d: d.price_output_edit.setText("-1"),
    ),
    (
        "nan_price",
        lambda d: d.price_output_edit.setText("nan"),
    ),
    (
        "no_fast_role",
        lambda d: d.fast_combo.setCurrentIndex(-1),
    ),
    (
        "no_strong_role",
        lambda d: d.strong_combo.setCurrentIndex(-1),
    ),
]


@pytest.mark.parametrize(("case_id", "mutate"), INVALID_CASES, ids=[c[0] for c in INVALID_CASES])
def test_validation_blocks_save(
    app: QApplication,
    message_box: FakeMessageBox,
    case_id: str,
    mutate: Callable[[SettingsDialog], None],
) -> None:
    del case_id
    keys = FakeKeys()
    dialog, _, _ = make_dialog(app, keys=keys)
    dialog.key_edit.setText("sk-never-saved")
    mutate(dialog)
    dialog.save_button.click()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert len(message_box.warnings) == 1
    assert message_box.warnings[0]
    assert keys.set_calls == []


@pytest.mark.parametrize(
    "url",
    [
        "https://api.anthropic.com",
        "http://localhost:11434/v1",
        "http://127.0.0.1:8080/v1",
        "http://[::1]:1234/v1",
    ],
)
def test_valid_base_urls_accepted(
    app: QApplication, message_box: FakeMessageBox, url: str
) -> None:
    dialog, _, _ = make_dialog(app)
    dialog.base_url_edit.setText(url)
    dialog.save_button.click()
    assert message_box.warnings == []
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.result_settings().profiles[0].base_url == url


def test_openai_local_without_prices_and_limit_zero(
    app: QApplication, message_box: FakeMessageBox
) -> None:
    dialog, _, _ = make_dialog(app)
    dialog.models_list.setCurrentRow(1)
    dialog.limit_spin.setValue(0.0)
    dialog.save_button.click()
    assert message_box.warnings == []
    assert dialog.result() == QDialog.DialogCode.Accepted
    result = dialog.result_settings()
    assert result.monthly_limit_usd == pytest.approx(0.0)
    profile = result.get("ollama")
    assert profile is not None
    assert profile.base_url == "http://127.0.0.1:11434/v1"
    assert profile.price_input is None
    assert profile.price_output is None
    assert profile.subscription is True


def test_missing_roles_in_initial_settings_blocks_save(
    app: QApplication, message_box: FakeMessageBox
) -> None:
    dialog, _, _ = make_dialog(app, settings=make_settings(fast_id="", strong_id=""))
    dialog.save_button.click()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert len(message_box.warnings) == 1
    assert "Выберите модель" in message_box.warnings[0]


# ---------------------------------------------------------------------------
# Подсказка о ценах
# ---------------------------------------------------------------------------

def test_price_hint_on_model_kind_or_url_change(
    app: QApplication, message_box: FakeMessageBox
) -> None:
    del message_box
    dialog, _, _ = make_dialog(app)
    dialog.show()
    app.processEvents()
    assert not dialog.price_hint.isVisible()
    assert dialog.price_hint.text() == "Проверьте цены"

    dialog.model_edit.setText("other-model")
    app.processEvents()
    assert dialog.price_hint.isVisible()

    dialog.model_edit.setText("claude-haiku-5-5")
    app.processEvents()
    assert not dialog.price_hint.isVisible()

    _set_kind(dialog.kind_combo, "openai")
    app.processEvents()
    assert dialog.price_hint.isVisible()

    _set_kind(dialog.kind_combo, "anthropic")
    app.processEvents()
    assert not dialog.price_hint.isVisible()

    dialog.base_url_edit.setText("https://proxy.example.com")
    app.processEvents()
    assert dialog.price_hint.isVisible()

    dialog.base_url_edit.setText("")
    dialog.models_list.setCurrentRow(1)
    app.processEvents()
    assert not dialog.price_hint.isVisible()
    dialog.close()


def test_price_hint_not_shown_for_profile_without_prices(
    app: QApplication, message_box: FakeMessageBox
) -> None:
    del message_box
    settings = LLMSettings(
        profiles=[
            make_profile("free", "Без цен", "anthropic", "model-a"),
            make_profile("b", "Вторая", "anthropic", "model-b"),
        ],
        fast_id="free",
        strong_id="b",
    )
    dialog, _, _ = make_dialog(app, settings=settings)
    dialog.show()
    app.processEvents()
    dialog.model_edit.setText("model-c")
    app.processEvents()
    assert not dialog.price_hint.isVisible()
    dialog.close()


# ---------------------------------------------------------------------------
# Кнопка «Проверить»
# ---------------------------------------------------------------------------

def test_check_runs_in_background_with_unsaved_key_and_fields(
    app: QApplication, message_box: FakeMessageBox
) -> None:
    keys = FakeKeys()
    keys.storage["anthropic"] = "saved-key"
    started = threading.Event()
    release = threading.Event()
    calls: list[tuple[ModelProfile, str | None, bool]] = []

    def fake_test(profile: ModelProfile, key: str | None) -> str:
        calls.append((profile, key, threading.current_thread() is threading.main_thread()))
        started.set()
        release.wait(3)
        return "Работает: 0,8 с, вызывает инструменты."

    dialog, _, _ = make_dialog(app, keys=keys, test_profile=fake_test)
    dialog.model_edit.setText("unsaved-model")
    dialog.base_url_edit.setText("https://unsaved.example.com")
    dialog.key_edit.setText("sk-unsaved-check")

    dialog.test_button.click()
    assert started.wait(2)
    # Окно не ждёт фоновый поток: тест ещё не завершён, а диалог отзывчив.
    assert release.is_set() is False
    assert not calls[0][2]
    thread = dialog._test_thread
    assert thread is not None and thread.daemon is True
    assert dialog.test_result_label.text() == "Проверяю…"
    assert dialog.test_button.isEnabled() is False
    assert keys.set_calls == []

    profile, key, _ = calls[0]
    assert profile.model == "unsaved-model"
    assert profile.kind == "anthropic"
    assert profile.base_url == "https://unsaved.example.com"
    assert key == "sk-unsaved-check"

    release.set()
    assert wait_until(
        app,
        lambda: dialog.test_result_label.text() == "Работает: 0,8 с, вызывает инструменты.",
    )
    assert dialog.test_button.isEnabled() is True
    assert keys.set_calls == []
    del message_box


def test_check_with_empty_field_uses_saved_key(
    app: QApplication, message_box: FakeMessageBox
) -> None:
    del message_box
    keys = FakeKeys()
    keys.storage["anthropic"] = "saved-key"
    calls: list[str | None] = []

    def fake_test(profile: ModelProfile, key: str | None) -> str:
        del profile
        calls.append(key)
        return "Отвечает, но инструменты не вызывает."

    dialog, _, _ = make_dialog(app, keys=keys, test_profile=fake_test)
    dialog.test_button.click()
    assert wait_until(
        app, lambda: dialog.test_result_label.text() == "Отвечает, но инструменты не вызывает."
    )
    assert calls == ["saved-key"]


def test_check_reports_llm_error_and_hides_unexpected_exception(
    app: QApplication, message_box: FakeMessageBox, caplog: pytest.LogCaptureFixture
) -> None:
    calls = {"count": 0}

    def fake_test(profile: ModelProfile, key: str | None) -> str:
        del profile, key
        calls["count"] += 1
        if calls["count"] == 1:
            raise LLMError("Ключ не подошёл. Проверьте его в настройках.", kind="auth")
        raise RuntimeError("secret-key-should-not-leak")

    caplog.set_level(logging.DEBUG)
    dialog, _, _ = make_dialog(app, test_profile=fake_test)
    dialog.key_edit.setText("secret-key-should-not-leak")
    dialog.test_button.click()
    assert wait_until(
        app, lambda: dialog.test_result_label.text() == "Ключ не подошёл. Проверьте его в настройках."
    )

    dialog.test_button.click()
    assert wait_until(app, lambda: dialog.test_result_label.text() == "Не удалось проверить модель.")
    assert "secret-key-should-not-leak" not in dialog.test_result_label.text()
    assert "secret-key-should-not-leak" not in caplog.text


def test_close_during_check_does_not_crash(app: QApplication, message_box: FakeMessageBox) -> None:
    del message_box
    started = threading.Event()
    release = threading.Event()

    def slow_test(profile: ModelProfile, key: str | None) -> str:
        del profile, key
        started.set()
        release.wait(3)
        return "Готово"

    dialog, _, _ = make_dialog(app, test_profile=slow_test)
    dialog.show()
    dialog.test_button.click()
    assert started.wait(2)
    thread = dialog._test_thread
    assert thread is not None
    dialog.close()
    dialog.deleteLater()
    app.processEvents()
    release.set()
    thread.join(timeout=2)
    assert not thread.is_alive()
    app.processEvents()
