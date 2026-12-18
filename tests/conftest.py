"""Общее: тесты не читают и не меняют настоящие настройки пользователя."""

from pathlib import Path

import pytest

from jarvis import prefs


@pytest.fixture(autouse=True)
def own_prefs(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    folder: Path = tmp_path_factory.mktemp("prefs")
    monkeypatch.setattr(prefs, "PREFS_PATH", folder / "prefs.json")
    monkeypatch.setattr(prefs, "_active", prefs.Prefs())
    from jarvis import policy
    from jarvis.actions import files

    policy.forget()
    from jarvis import memory

    monkeypatch.setattr(memory, "PATH", folder / "memory.json")
    from jarvis.actions import reminders

    monkeypatch.setattr(reminders, "PATH", folder / "reminders.json")
    monkeypatch.setattr(files, "PROJECT_ROOT", folder)  # копии изменённых файлов
    from jarvis.llm import keys

    # Ни один тест не должен ходить в настоящую модель за деньги пользователя.
    monkeypatch.setattr(keys.keyring, "get_password", lambda *_: None)
    from jarvis.actions import screen

    monkeypatch.setattr(screen, "SETTLE_SECONDS", 0.0)  # не ждать перерисовки окон


@pytest.fixture(autouse=True)
def ask_everything(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Старые тесты проверяют, что вопрос и отказ работают; какие вопросы нужны, решает test_policy."""
    if request.module.__name__.rsplit(".", 1)[-1] != "test_policy":
        from jarvis import policy

        monkeypatch.setattr(policy, "must_ask", lambda kind: True)
