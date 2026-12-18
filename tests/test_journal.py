"""Журнал диалога: есть что разбирать, но без содержимого личного."""

from pathlib import Path

import pytest

from jarvis import journal
from jarvis.core import Call, Registry, Result, Tool
from jarvis.llm.settings import default_settings, load_settings, save_settings


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(journal, "PATH", tmp_path / "logs" / "dialog.log")
    monkeypatch.setattr(journal._log, "handlers", [])
    journal.set_enabled(True)
    yield journal.PATH
    for handler in journal._log.handlers:
        handler.close()
    journal.set_enabled(False)


def test_steps_are_written_but_not_private_content(log: Path) -> None:
    reg = Registry()
    for name in ("read_file", "clipboard_set", "open_app"):
        reg.add(Tool(name, "", {"properties": {"x": {}}}, lambda x: Result(True, "СОДЕРЖИМОЕ " + x)))
    reg.run(Call("read_file", {"x": "путь"}))
    reg.run(Call("clipboard_set", {"x": "пароль123"}))
    reg.run(Call("open_app", {"x": "Steam"}))
    text = log.read_text("utf-8")
    assert "read_file" in text and "путь" in text and "Steam" in text
    assert text.count("СОДЕРЖИМОЕ") == 1 and "пароль123" not in text


def test_switched_off_writes_nothing(log: Path) -> None:
    journal.set_enabled(False)
    journal.write("вы", "секрет")
    assert not log.exists() or "секрет" not in log.read_text("utf-8")


def test_new_model_appears_once(tmp_path: Path) -> None:
    import json

    path = tmp_path / "settings.json"
    save_settings(default_settings(), path)
    data = json.loads(path.read_text("utf-8"))
    data["profiles"] = [p for p in data["profiles"] if p["id"] != "ember-go"]
    old = {k: v for k, v in data.items() if k != "known_defaults"}
    path.write_text(json.dumps(old), "utf-8")
    assert load_settings(path).get("ember-go")  # файл прежней версии
    path.write_text(json.dumps(data), "utf-8")
    assert load_settings(path).get("ember-go") is None  # пользователь удалил сам
