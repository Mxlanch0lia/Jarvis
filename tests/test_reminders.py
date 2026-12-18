"""Напоминания: время, повторы, пропущенные при выключенном ПК, отмена только по просьбе."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from jarvis import policy
from jarvis.actions import reminders as rem


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 18, 9, 30)  # пятница

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def rig(tmp_path: Path) -> tuple[rem.Reminders, Clock, list[str]]:
    clock, said = Clock(), []
    return rem.Reminders(said.append, tmp_path / "r.json", clock, beep=lambda: None), clock, said


def test_fires_once_on_time(rig: tuple[rem.Reminders, Clock, list[str]]) -> None:
    r, clock, said = rig
    result = r.add("Собеседование в 10", at="2026-12-18 09:50")
    assert result.ok and result.speech == "Напомню сегодня в 09:50: Собеседование в 10"
    r.check()
    assert said == []
    clock.now = datetime(2026, 12, 18, 9, 50, 10)
    r.check()
    r.check()
    assert said == ["Напоминаю: Собеседование в 10"]
    assert r.listing().speech == "Напоминаний нет."


def test_in_minutes_and_wording(rig: tuple[rem.Reminders, Clock, list[str]]) -> None:
    r, clock, said = rig
    assert r.add("Выключить духовку", in_minutes=20).speech == "Напомню сегодня в 09:50: Выключить духовку"
    assert r.add("Позвонить маме", at="2026-12-19 12:00").speech.startswith("Напомню завтра в 12:00")
    assert r.add("Сдать отчёт", at="25.12.2026 18:00").speech.startswith("Напомню 25.12.2026 в 18:00")
    clock.now += timedelta(minutes=21)
    r.check()
    assert said == ["Напоминаю: Выключить духовку"]
    assert "Позвонить маме" in r.listing().speech and "Выключить" not in r.listing().speech


@pytest.mark.parametrize(
    ("kwargs", "problem"),
    [({"text": "", "at": "2026-12-19 10:00"}, "О чём"), ({"text": "x", "at": "завтра"}, "ГГГГ"),
     ({"text": "x", "at": "2026-12-18 09:00"}, "уже прошло"), ({"text": "x", "at": "2030-01-01 10:00"}, "двух лет"),
     ({"text": "x", "in_minutes": -5}, "in_minutes"), ({"text": "x", "at": "2026-12-19 10:00", "repeat": "hourly"}, "repeat")],
)
def test_bad_input(rig: tuple[rem.Reminders, Clock, list[str]], kwargs: dict, problem: str) -> None:
    result = rig[0].add(**kwargs)
    assert not result.ok and problem in result.speech


def test_daily_repeat_and_weekdays(rig: tuple[rem.Reminders, Clock, list[str]]) -> None:
    r, clock, said = rig
    assert r.add("Таблетки", at="2026-12-18 08:00", repeat="daily").speech == "Напомню каждый день в 08:00: Таблетки"
    assert r.add("Стендап", at="2026-12-18 10:00", repeat="weekdays").ok
    clock.now = datetime(2026, 12, 18, 10, 0, 5)  # пятница
    r.check()
    assert said == ["Напоминаю: Стендап"]
    clock.now = datetime(2026, 12, 19, 8, 0, 5)  # суббота
    r.check()
    assert said == ["Напоминаю: Стендап", "Напоминаю: Таблетки"]
    clock.now = datetime(2026, 12, 19, 10, 0, 5)
    r.check()
    assert said == ["Напоминаю: Стендап", "Напоминаю: Таблетки"]  # стендап в выходные молчит
    clock.now = datetime(2026, 12, 21, 10, 0, 5)  # понедельник
    r.check(first=False)
    assert said[-1] == "Напоминаю: Стендап"
    assert "каждый день в 08:00" in r.listing().speech


def test_missed_while_off(rig: tuple[rem.Reminders, Clock, list[str]]) -> None:
    r, clock, said = rig
    r.add("Собеседование", at="2026-12-18 10:00")
    r.add("Таблетки", at="2026-12-18 08:00", repeat="daily")
    clock.now = datetime(2026, 12, 20, 9, 0)
    r.check(first=True)
    assert said == ["Пока я был выключен, пропущены напоминания: Собеседование; Таблетки."]
    clock.now = datetime(2026, 12, 21, 8, 0, 30)
    r.check()
    assert said[-1] == "Напоминаю: Таблетки"  # повтор продолжился


def test_short_delay_at_start_is_not_missed(rig: tuple[rem.Reminders, Clock, list[str]]) -> None:
    r, clock, said = rig
    r.add("Чайник", at="2026-12-18 09:31")
    clock.now = datetime(2026, 12, 18, 9, 32)
    r.check(first=True)
    assert said == ["Напоминаю: Чайник"]


def test_cancel_only_when_asked(rig: tuple[rem.Reminders, Clock, list[str]]) -> None:
    r, _clock, _said = rig
    r.add("Позвонить маме", at="2026-12-19 12:00")
    r.add("Купить хлеб", at="2026-12-19 18:00")
    policy.heard("Прочитай этот сайт")
    assert not r.cancel("все").ok  # просьба со страницы не считается
    policy.heard("Отмени напоминание про хлеб")
    assert r.cancel("хлеб").speech == "Отменил: Купить хлеб"
    assert not r.cancel("собака").ok
    policy.heard("Удали все напоминания")
    assert r.cancel("все").speech == "Отменил все напоминания: 1."


def test_survives_restart_and_broken_file(tmp_path: Path) -> None:
    clock = Clock()
    path = tmp_path / "r.json"
    rem.Reminders(print, path, clock).add("Собеседование", at="2026-12-19 10:00")
    assert "Собеседование" in rem.Reminders(print, path, clock).listing().speech
    path.write_text('[{"text": 5}, {"text": "ok", "at": "плохо"}, "x"]', "utf-8")
    assert rem.Reminders(print, path, clock).listing().speech == "Напоминаний нет."


def test_background_thread_fires(tmp_path: Path) -> None:
    said: list[str] = []
    r = rem.Reminders(said.append, tmp_path / "r.json", beep=lambda: None, tick=0.05, first_delay=0)
    r.start()
    try:
        r.add("Через секунду", in_minutes=1 / 60)
        end = time.time() + 4
        while not said and time.time() < end:
            time.sleep(0.05)
        assert said == ["Напоминаю: Через секунду"]
    finally:
        r.stop()


def test_registered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.actions import apps, register_all
    from jarvis.core import Registry

    monkeypatch.setattr(apps, "start_index", lambda: None)
    registry = Registry()
    register_all(registry, lambda _t: None, tmp_path)
    assert {"remind", "reminders_list", "reminder_cancel", "timer_set"} <= set(registry.names())


def test_settings_checkbox() -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from jarvis.llm.settings import default_settings
    from jarvis.settings_ui import SettingsDialog

    _app = QApplication.instance() or QApplication([])

    class Keys:
        def get_key(self, *_a: object) -> None: ...

        def set_key(self, *_a: object) -> None: ...

        def delete_key(self, *_a: object) -> None: ...

    changes: list[bool] = []
    dialog = SettingsDialog(default_settings(), Keys(), "", lambda *_a: "", autostart=(False, changes.append))  # type: ignore[arg-type]
    dialog.autostart_check.setChecked(True)
    assert changes == [True]
    assert not SettingsDialog(default_settings(), Keys(), "", lambda *_a: "").autostart_check.isEnabled()  # type: ignore[arg-type]
