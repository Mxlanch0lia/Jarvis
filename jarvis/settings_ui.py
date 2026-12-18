"""Диалог настроек моделей: профили, ключи, роли и лимит расходов."""

from __future__ import annotations

import copy
import logging
import math
import threading
import uuid
from dataclasses import dataclass
from typing import Callable, Protocol
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from jarvis.llm.base import LLMError, LLMSettings, ModelProfile

log = logging.getLogger(__name__)

KIND_ANTHROPIC = "anthropic"
KIND_OPENAI = "openai"
KIND_LABELS = (
    ("Claude", KIND_ANTHROPIC),
    ("Совместимый с OpenAI", KIND_OPENAI),
)
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class KeyStore(Protocol):
    """Хранилище ключей, которое передаёт диалогу основная программа."""

    def get_key(self, profile: ModelProfile) -> str | None: ...

    def set_key(self, profile: ModelProfile, value: str) -> None: ...

    def has_key(self, profile: ModelProfile) -> bool: ...


@dataclass
class _ProfileForm:
    """Несохранённые значения полей одного профиля."""

    title: str
    kind: str
    model: str
    base_url: str
    subscription: bool
    price_input: str
    price_output: str


def _format_price(value: float | None) -> str:
    if value is None:
        return ""
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _parse_price(text: str) -> tuple[bool, float | None]:
    raw = str(text or "").strip().replace(",", ".")
    if not raw:
        return True, None
    try:
        value = float(raw)
    except ValueError:
        return False, None
    if not math.isfinite(value) or value < 0:
        return False, None
    return True, value


def _valid_base_url(url: str) -> bool:
    """Адрес https:// или http:// только для localhost/127.0.0.1/::1."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if not host:
        return False
    if scheme == "https":
        return True
    if scheme == "http":
        return host in _LOCAL_HOSTS
    return False


def _finish_profile(profile: ModelProfile, base: ModelProfile) -> None:
    """Поля, которых нет в окне, но которые зависят от введённых."""
    host = (urlsplit(profile.base_url).hostname or "").lower() if profile.base_url else ""
    # Локальным серверам (Ollama, LM Studio) ключ не нужен.
    profile.needs_key = host not in _LOCAL_HOSTS
    if profile.price_input != base.price_input:
        # Прежние цены кэша к новой цене не относятся.
        profile.price_cache_read = None
        profile.price_cache_write = None


class SettingsDialog(QDialog):
    """Настройка моделей, ключей, ролей и месячного лимита."""

    test_finished = Signal(str)

    def __init__(
        self,
        settings: LLMSettings,
        keys: KeyStore,
        budget_text: str,
        test_profile: Callable[[ModelProfile, str | None], str],
        parent: QWidget | None = None,
        autostart: tuple[bool, Callable[[bool], None]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Настройки моделей — Jarvis")
        self._keys = keys
        self._autostart = autostart
        self._test_profile_func = test_profile
        self._settings_source = copy.deepcopy(settings)
        self._profiles: list[ModelProfile] = copy.deepcopy(settings.profiles)
        self._forms: dict[str, _ProfileForm] = {}
        self._originals: dict[str, tuple[str, str, str]] = {}
        for profile in self._profiles:
            self._forms[profile.id] = _ProfileForm(
                title=profile.title,
                kind=profile.kind,
                model=profile.model,
                base_url=profile.base_url,
                subscription=bool(profile.subscription),
                price_input=_format_price(profile.price_input),
                price_output=_format_price(profile.price_output),
            )
            self._originals[profile.id] = (profile.model, profile.kind, profile.base_url)
        self._new_keys: dict[str, str] = {}
        self._deleted_keys: set[str] = set()
        self._fast_id = settings.fast_id
        self._strong_id = settings.strong_id
        self._current_id: str | None = None
        self._loading = False
        self._syncing = False
        self._testing = False
        self._result: LLMSettings | None = None
        self._test_thread: threading.Thread | None = None

        self._build_ui(budget_text)
        self.test_finished.connect(self._on_test_finished)

        self._rebuild_list(select_id=self._profiles[0].id if self._profiles else None)
        self._refresh_role_combos()

    # ------------------------------------------------------------------
    # Построение интерфейса
    # ------------------------------------------------------------------

    def _build_ui(self, budget_text: str) -> None:
        main_layout = QVBoxLayout(self)
        top_layout = QHBoxLayout()

        left_layout = QVBoxLayout()
        self.models_list = QListWidget(self)
        self.models_list.setMinimumWidth(190)
        self.models_list.currentRowChanged.connect(self._on_row_changed)
        left_layout.addWidget(self.models_list)
        list_buttons = QHBoxLayout()
        self.add_button = QPushButton("Добавить", self)
        self.delete_button = QPushButton("Удалить", self)
        self.add_button.clicked.connect(self._on_add)
        self.delete_button.clicked.connect(self._on_delete)
        list_buttons.addWidget(self.add_button)
        list_buttons.addWidget(self.delete_button)
        left_layout.addLayout(list_buttons)
        top_layout.addLayout(left_layout, 0)

        right_layout = QFormLayout()
        self.title_edit = QLineEdit(self)
        self.title_edit.textChanged.connect(self._on_title_changed)
        right_layout.addRow("Название", self.title_edit)

        self.kind_combo = QComboBox(self)
        for label, value in KIND_LABELS:
            self.kind_combo.addItem(label, value)
        self.kind_combo.currentIndexChanged.connect(self._update_price_hint)
        right_layout.addRow("Тип", self.kind_combo)

        self.model_edit = QLineEdit(self)
        self.model_edit.textChanged.connect(self._update_price_hint)
        right_layout.addRow("Модель", self.model_edit)

        self.base_url_edit = QLineEdit(self)
        self.base_url_edit.setPlaceholderText("https://… или http://localhost:…")
        self.base_url_edit.textChanged.connect(self._update_price_hint)
        right_layout.addRow("Адрес", self.base_url_edit)

        key_row = QWidget(self)
        key_layout = QHBoxLayout(key_row)
        key_layout.setContentsMargins(0, 0, 0, 0)
        self.key_edit = QLineEdit(key_row)
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("Вставьте ключ")
        self.delete_key_button = QPushButton("Удалить ключ", key_row)
        self.delete_key_button.clicked.connect(self._on_delete_key)
        key_layout.addWidget(self.key_edit, 1)
        key_layout.addWidget(self.delete_key_button)
        right_layout.addRow("Ключ", key_row)

        self.subscription_check = QCheckBox("Оплачено подпиской", self)
        right_layout.addRow(self.subscription_check)

        self.price_input_edit = QLineEdit(self)
        self.price_input_edit.setPlaceholderText("пусто = неизвестна")
        right_layout.addRow("Цена за миллион входных токенов, $", self.price_input_edit)

        self.price_output_edit = QLineEdit(self)
        self.price_output_edit.setPlaceholderText("пусто = неизвестна")
        right_layout.addRow("Цена за миллион выходных токенов, $", self.price_output_edit)

        self.price_hint = QLabel("Проверьте цены", self)
        self.price_hint.setStyleSheet("color: #ff9800;")
        self.price_hint.setVisible(False)
        right_layout.addRow("", self.price_hint)

        top_layout.addLayout(right_layout, 1)
        main_layout.addLayout(top_layout, 1)

        bottom_layout = QFormLayout()
        self.fast_combo = QComboBox(self)
        self.fast_combo.currentIndexChanged.connect(self._on_fast_changed)
        bottom_layout.addRow("Для разговора", self.fast_combo)

        self.strong_combo = QComboBox(self)
        self.strong_combo.currentIndexChanged.connect(self._on_strong_changed)
        bottom_layout.addRow("Для сложного", self.strong_combo)

        self.limit_spin = QDoubleSpinBox(self)
        self.limit_spin.setDecimals(2)
        self.limit_spin.setRange(0.0, 1_000_000.0)
        self.limit_spin.setSingleStep(1.0)
        self.limit_spin.setToolTip("0 = без лимита")
        self.limit_spin.setValue(max(0.0, float(self._settings_source.monthly_limit_usd)))
        bottom_layout.addRow("Лимит в месяц, $", self.limit_spin)

        self.budget_label = QLabel(str(budget_text or ""), self)
        self.budget_label.setWordWrap(True)
        bottom_layout.addRow(self.budget_label)

        # Применяется сразу, без «Сохранить»: к моделям отношения не имеет.
        self.autostart_check = QCheckBox("Запускать вместе с Windows", self)
        if self._autostart is not None:
            enabled, apply = self._autostart
            self.autostart_check.setChecked(bool(enabled))
            self.autostart_check.toggled.connect(apply)
        else:
            self.autostart_check.setEnabled(False)
        bottom_layout.addRow(self.autostart_check)
        main_layout.addLayout(bottom_layout)

        buttons_layout = QHBoxLayout()
        self.test_button = QPushButton("Проверить", self)
        self.test_button.clicked.connect(self._on_test)
        self.save_button = QPushButton("Сохранить", self)
        self.save_button.clicked.connect(self._on_save)
        self.cancel_button = QPushButton("Отмена", self)
        self.cancel_button.clicked.connect(self.reject)
        buttons_layout.addWidget(self.test_button)
        buttons_layout.addStretch(1)
        buttons_layout.addWidget(self.save_button)
        buttons_layout.addWidget(self.cancel_button)
        main_layout.addLayout(buttons_layout)

        self.test_result_label = QLabel("", self)
        self.test_result_label.setWordWrap(True)
        main_layout.addWidget(self.test_result_label)

    # ------------------------------------------------------------------
    # Работа со списком и полями
    # ------------------------------------------------------------------

    def _base_profile(self, profile_id: str) -> ModelProfile | None:
        return next((p for p in self._profiles if p.id == profile_id), None)

    def _set_editor_enabled(self, enabled: bool) -> None:
        for widget in (
            self.title_edit,
            self.kind_combo,
            self.model_edit,
            self.base_url_edit,
            self.key_edit,
            self.delete_key_button,
            self.subscription_check,
            self.price_input_edit,
            self.price_output_edit,
            self.delete_button,
            self.test_button,
        ):
            widget.setEnabled(enabled)

    def _store_current(self) -> None:
        """Сохраняет поля текущего профиля в рабочую копию формы."""
        pid = self._current_id
        if pid is None or pid not in self._forms:
            return
        kind = str(self.kind_combo.currentData() or KIND_ANTHROPIC)
        self._forms[pid] = _ProfileForm(
            title=self.title_edit.text(),
            kind=kind,
            model=self.model_edit.text(),
            base_url=self.base_url_edit.text(),
            subscription=self.subscription_check.isChecked(),
            price_input=self.price_input_edit.text(),
            price_output=self.price_output_edit.text(),
        )
        key_text = self.key_edit.text().strip()
        if key_text:
            self._new_keys[pid] = key_text
            self._deleted_keys.discard(pid)

    def _profile_for_keys(self, profile_id: str) -> ModelProfile | None:
        """Профиль с текущим видом полей (для обращения к хранилищу ключей)."""
        base = self._base_profile(profile_id)
        form = self._forms.get(profile_id)
        if base is None or form is None:
            return None
        profile = copy.deepcopy(base)
        profile.title = form.title.strip() or base.title
        profile.kind = form.kind
        profile.model = form.model.strip()
        profile.base_url = form.base_url.strip()
        return profile

    def _has_effective_key(self, profile_id: str) -> bool:
        if profile_id in self._deleted_keys:
            return False
        if profile_id in self._new_keys:
            return bool(self._new_keys[profile_id])
        profile = self._profile_for_keys(profile_id)
        if profile is None:
            return False
        try:
            return bool(self._keys.has_key(profile))
        except Exception as exc:
            log.warning("не удалось проверить наличие ключа: %s", type(exc).__name__)
            return False

    def _update_key_placeholder(self) -> None:
        pid = self._current_id
        if pid is None:
            self.key_edit.setPlaceholderText("Вставьте ключ")
            return
        has_key = self._has_effective_key(pid)
        self.key_edit.setPlaceholderText("Ключ сохранён" if has_key else "Вставьте ключ")

    def _load_profile_widgets(self, profile_id: str) -> None:
        form = self._forms.get(profile_id)
        if form is None:
            self._clear_fields()
            return
        self._loading = True
        try:
            self.title_edit.setText(form.title)
            index = self.kind_combo.findData(form.kind)
            self.kind_combo.setCurrentIndex(index if index >= 0 else 0)
            self.model_edit.setText(form.model)
            self.base_url_edit.setText(form.base_url)
            self.subscription_check.setChecked(form.subscription)
            self.price_input_edit.setText(form.price_input)
            self.price_output_edit.setText(form.price_output)
            self.key_edit.clear()
        finally:
            self._loading = False
        self._set_editor_enabled(True)
        self._update_key_placeholder()
        self._update_price_hint()

    def _clear_fields(self) -> None:
        self._loading = True
        try:
            self.title_edit.clear()
            self.kind_combo.setCurrentIndex(0)
            self.model_edit.clear()
            self.base_url_edit.clear()
            self.subscription_check.setChecked(False)
            self.price_input_edit.clear()
            self.price_output_edit.clear()
            self.key_edit.clear()
            self.key_edit.setPlaceholderText("Вставьте ключ")
        finally:
            self._loading = False
        self.price_hint.setVisible(False)
        self._set_editor_enabled(False)

    def _rebuild_list(self, select_id: str | None = None) -> None:
        desired = select_id if select_id is not None else self._current_id
        self._syncing = True
        try:
            self.models_list.clear()
            for profile in self._profiles:
                form = self._forms[profile.id]
                item = QListWidgetItem(form.title.strip() or "Без названия")
                item.setData(Qt.ItemDataRole.UserRole, profile.id)
                self.models_list.addItem(item)
            row = -1
            if desired is not None:
                for index in range(self.models_list.count()):
                    item = self.models_list.item(index)
                    if item.data(Qt.ItemDataRole.UserRole) == desired:
                        row = index
                        break
            if row < 0 and self.models_list.count() > 0:
                row = 0
            if row >= 0:
                self.models_list.setCurrentRow(row)
        finally:
            self._syncing = False
        if row >= 0:
            item = self.models_list.item(row)
            new_id = str(item.data(Qt.ItemDataRole.UserRole))
            if new_id != self._current_id:
                self._current_id = new_id
                self._load_profile_widgets(new_id)
        else:
            self._current_id = None
            self._clear_fields()

    def _refresh_role_combos(self) -> None:
        self._loading = True
        try:
            for combo, desired in (
                (self.fast_combo, self._fast_id),
                (self.strong_combo, self._strong_id),
            ):
                combo.clear()
                ids: list[str] = []
                for profile in self._profiles:
                    form = self._forms[profile.id]
                    combo.addItem(form.title.strip() or "Без названия", profile.id)
                    ids.append(profile.id)
                if desired and desired in ids:
                    combo.setCurrentIndex(ids.index(desired))
                elif not ids:
                    combo.addItem("— нет моделей —", "")
                    combo.setCurrentIndex(0)
                else:
                    combo.insertItem(0, "— не выбрана —", "")
                    combo.setCurrentIndex(0)
        finally:
            self._loading = False

    def _on_row_changed(self, row: int) -> None:
        if self._loading or self._syncing:
            return
        item = self.models_list.item(row)
        profile_id = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if profile_id is None or profile_id == self._current_id:
            return
        self._store_current()
        self._current_id = str(profile_id)
        self._load_profile_widgets(self._current_id)

    def _on_title_changed(self, text: str) -> None:
        if self._loading or self._syncing or self._current_id is None:
            return
        title = text.strip() or "Без названия"
        item = self.models_list.currentItem()
        if item is not None:
            item.setText(title)
        for combo in (self.fast_combo, self.strong_combo):
            index = combo.findData(self._current_id)
            if index >= 0:
                combo.setItemText(index, title)

    def _update_price_hint(self, *_args: object) -> None:
        if self._loading:
            return
        pid = self._current_id
        if pid is None:
            self.price_hint.setVisible(False)
            return
        original = self._originals.get(pid)
        kind = str(self.kind_combo.currentData() or "")
        changed = False
        if original is not None:
            original_model, original_kind, original_url = original
            changed = (
                self.model_edit.text().strip() != original_model.strip()
                or kind != original_kind
                or self.base_url_edit.text().strip() != original_url.strip()
            )
        base = self._base_profile(pid)
        has_prices = bool(
            self.price_input_edit.text().strip() or self.price_output_edit.text().strip()
        )
        if base is not None and (
            base.price_input is not None or base.price_output is not None
        ):
            has_prices = True
        self.price_hint.setVisible(bool(changed and has_prices))

    def _on_fast_changed(self, _index: int) -> None:
        if self._loading:
            return
        self._fast_id = str(self.fast_combo.currentData() or "")

    def _on_strong_changed(self, _index: int) -> None:
        if self._loading:
            return
        self._strong_id = str(self.strong_combo.currentData() or "")

    # ------------------------------------------------------------------
    # Кнопки списка и ключа
    # ------------------------------------------------------------------

    def _on_add(self) -> None:
        self._store_current()
        existing = {profile.id for profile in self._profiles}
        profile_id = uuid.uuid4().hex[:8]
        while profile_id in existing:
            profile_id = uuid.uuid4().hex[:8]
        profile = ModelProfile(
            id=profile_id,
            title="Новая модель",
            kind=KIND_ANTHROPIC,
            model="",
            base_url="",
            needs_key=True,
        )
        self._profiles.append(profile)
        self._forms[profile_id] = _ProfileForm(
            title="Новая модель",
            kind=KIND_ANTHROPIC,
            model="",
            base_url="",
            subscription=False,
            price_input="",
            price_output="",
        )
        self._originals[profile_id] = ("", KIND_ANTHROPIC, "")
        self._rebuild_list(select_id=profile_id)
        self._refresh_role_combos()
        self.title_edit.setFocus()
        self.title_edit.selectAll()

    def _on_delete(self) -> None:
        pid = self._current_id
        if pid is None:
            return
        if pid in (self._fast_id, self._strong_id):
            self._warn(
                "Нельзя удалить модель, выбранную для разговора или для сложных задач. "
                "Сначала выберите для этой роли другую модель."
            )
            return
        self._profiles = [profile for profile in self._profiles if profile.id != pid]
        self._forms.pop(pid, None)
        self._originals.pop(pid, None)
        self._new_keys.pop(pid, None)
        self._deleted_keys.discard(pid)
        self._current_id = None
        self._rebuild_list(select_id=None)
        self._refresh_role_combos()

    def _on_delete_key(self) -> None:
        pid = self._current_id
        if pid is None:
            return
        typed = bool(self.key_edit.text().strip())
        if not typed and not self._has_effective_key(pid):
            self._warn("Ключ для этой модели не сохранён.")
            return
        if not self._ask(
            "Удалить ключ",
            "Удалить сохранённый ключ? Он может быть общим для нескольких моделей.",
        ):
            return
        self._new_keys.pop(pid, None)
        self._deleted_keys.add(pid)
        self.key_edit.clear()
        self._update_key_placeholder()

    # ------------------------------------------------------------------
    # Проверка и сохранение
    # ------------------------------------------------------------------

    def _warn(self, message: str) -> None:
        QMessageBox.warning(self, "Jarvis", message)

    def _ask(self, title: str, message: str) -> bool:
        answer = QMessageBox.question(
            self,
            title,
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _build_profile_unchecked(self, profile_id: str) -> ModelProfile | None:
        base = self._base_profile(profile_id)
        form = self._forms.get(profile_id)
        if base is None or form is None:
            return None
        profile = copy.deepcopy(base)
        profile.title = form.title.strip()
        profile.kind = form.kind
        profile.model = form.model.strip()
        profile.base_url = form.base_url.strip()
        profile.subscription = form.subscription
        ok_in, price_in = _parse_price(form.price_input)
        ok_out, price_out = _parse_price(form.price_output)
        profile.price_input = price_in if ok_in else None
        profile.price_output = price_out if ok_out else None
        _finish_profile(profile, base)
        return profile

    def _key_for_test(self, profile_id: str, profile: ModelProfile) -> str | None:
        typed = self.key_edit.text().strip()
        if typed:
            return typed
        if profile_id in self._deleted_keys:
            return None
        pending = self._new_keys.get(profile_id)
        if pending:
            return pending
        try:
            if self._keys.has_key(profile):
                value = self._keys.get_key(profile)
                return str(value) if value else None
        except Exception as exc:
            log.warning("не удалось получить ключ: %s", type(exc).__name__)
        return None

    def _on_test(self) -> None:
        if self._testing:
            return
        pid = self._current_id
        if pid is None:
            self._warn("Сначала выберите модель.")
            return
        self._store_current()
        profile = self._build_profile_unchecked(pid)
        if profile is None:
            return
        key = self._key_for_test(pid, profile)
        tester = self._test_profile_func
        self._testing = True
        self.test_button.setEnabled(False)
        self.test_result_label.setText("Проверяю…")

        def worker() -> None:
            try:
                message = tester(profile, key)
            except LLMError as exc:
                message = str(exc)
            except Exception as exc:
                log.warning("ошибка проверки модели: %s", type(exc).__name__)
                message = "Не удалось проверить модель."
            text = str(message or "Проверка завершена.")
            try:
                self.test_finished.emit(text)
            except RuntimeError:
                # Окно уже закрыто и удалено, пока шла проверка.
                pass

        thread = threading.Thread(target=worker, name="jarvis-settings-test", daemon=True)
        self._test_thread = thread
        thread.start()

    @Slot(str)
    def _on_test_finished(self, message: str) -> None:
        self._testing = False
        try:
            self.test_result_label.setText(message)
            self.test_button.setEnabled(self._current_id is not None)
        except RuntimeError:
            pass

    def _collect_built_profiles(self) -> tuple[str | None, dict[str, ModelProfile]]:
        if not self._profiles:
            return "Добавьте хотя бы одну модель.", {}
        if not self._fast_id or not self._strong_id:
            return "Выберите модель для разговора и для сложных задач.", {}
        known_ids = {profile.id for profile in self._profiles}
        if self._fast_id not in known_ids or self._strong_id not in known_ids:
            return "Выберите модель для разговора и для сложных задач.", {}
        built: dict[str, ModelProfile] = {}
        for base in self._profiles:
            form = self._forms[base.id]
            title = form.title.strip()
            if not title:
                return "У модели не заполнено название.", {}
            model = form.model.strip()
            if not model:
                return f"Укажите модель для «{title}».", {}
            kind = form.kind if form.kind in (KIND_ANTHROPIC, KIND_OPENAI) else KIND_ANTHROPIC
            base_url = form.base_url.strip()
            if kind == KIND_OPENAI and not base_url:
                return f"Укажите адрес для модели «{title}».", {}
            if base_url and not _valid_base_url(base_url):
                return (
                    f"Адрес модели «{title}» должен начинаться с https:// "
                    "(http:// — только для localhost, 127.0.0.1 или ::1)."
                ), {}
            ok_in, price_in = _parse_price(form.price_input)
            if not ok_in:
                return (
                    f"Цена входных токенов для «{title}» должна быть неотрицательным числом."
                ), {}
            ok_out, price_out = _parse_price(form.price_output)
            if not ok_out:
                return (
                    f"Цена выходных токенов для «{title}» должна быть неотрицательным числом."
                ), {}
            profile = copy.deepcopy(base)
            profile.title = title
            profile.kind = kind
            profile.model = model
            profile.base_url = base_url
            profile.subscription = form.subscription
            profile.price_input = price_in
            profile.price_output = price_out
            _finish_profile(profile, base)
            built[base.id] = profile
        return None, built

    def _on_save(self) -> None:
        self._store_current()
        error, built = self._collect_built_profiles()
        if error is not None:
            self._warn(error)
            return
        new_settings = LLMSettings(
            profiles=[built[profile.id] for profile in self._profiles],
            fast_id=self._fast_id,
            strong_id=self._strong_id,
            monthly_limit_usd=float(self.limit_spin.value()),
        )
        pending_profiles = [
            pid for pid in sorted(set(self._new_keys) | self._deleted_keys) if pid in built
        ]
        try:
            for pid in pending_profiles:
                profile = built[pid]
                if pid in self._new_keys and self._new_keys[pid]:
                    self._keys.set_key(profile, self._new_keys[pid])
                elif pid in self._deleted_keys:
                    self._keys.set_key(profile, "")
        except Exception as exc:
            log.warning("не удалось сохранить ключ: %s", type(exc).__name__)
            if isinstance(exc, LLMError):
                self._warn(str(exc))
            else:
                self._warn("Не удалось сохранить ключ.")
            return
        self._result = new_settings
        self.accept()

    def result_settings(self) -> LLMSettings:
        """Возвращает итоговые настройки; после accept — сохранённые значения."""
        source = self._result if self._result is not None else self._settings_source
        return copy.deepcopy(source)
