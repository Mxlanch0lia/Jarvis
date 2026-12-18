"""Подтверждения голосом, прерывание и связь с мозгом."""

from __future__ import annotations

import threading
import time
from typing import Any

import numpy as np
import pytest

import jarvis.app as app_mod
from jarvis.config import Config
from jarvis.core import CONFIRM, Call, Registry, Result, Tool
from jarvis.dialog import meta_command, yes_or_no
from jarvis.llm.base import Cancelled, LLMError


@pytest.mark.parametrize("text", ["Да.", "А, да, нажимай.", "Я говорю да", "да, закрой", "Да, продолжай.", "Продолжить.", "Да-да.", "Ну да", "Перемещай их", "Да, отправляй", "Ага", "Джарвис, да, пожалуйста.", "Конечно!", "Давай."])
def test_yes(text: str) -> None:
    assert yes_or_no(text) is True


@pytest.mark.parametrize("text", ["Нет.", "Не надо.", "Да нет, не надо", "Отмена", "Стоп.", "Да, но не все", "нет, не закрывай"])
def test_no(text: str) -> None:
    assert yes_or_no(text) is False


@pytest.mark.parametrize("text", ["", "Который час?", "Да ладно", "дай подумать", "Да, подожди", "Да, только первый", "ну", "Закрой Steam"])
def test_unclear(text: str) -> None:
    assert yes_or_no(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Сколько я потратил?", ("spent", "")),
        ("Сколько мы потратили в этом месяце?", ("spent", "")),
        ("Новый разговор.", ("reset", "")),
        ("Переключись на DeepSeek.", ("switch", "deepseek")),
        ("Сколько я потратил времени на Minecraft?", None),
        ("Расскажи про новый разговор", None),
    ],
)
def test_meta(text: str, expected: Any) -> None:
    assert meta_command(text) == expected


class Rec:
    def __init__(self, voice: "Voice") -> None:
        self.voice = voice

    def start(self) -> None: ...

    def stop(self) -> np.ndarray:
        return np.full(8000, self.voice.index, dtype=np.float32)


class Voice:
    """Распознаёт фразы по порядку: номер фразы спрятан в звуке."""

    def __init__(self) -> None:
        self.phrases: list[str] = []
        self.index = 0

    def text(self, samples: np.ndarray) -> str:
        return self.phrases[int(samples[0])]


class Mouth:
    def __init__(self) -> None:
        self.said: list[str] = []

    def say(self, text: str) -> None:
        self.said.append(text)

    def stop(self) -> bool:
        return False

    def shutdown(self) -> None: ...


class Budget:
    def month_summary(self) -> str:
        return "Потрачено 3 цента."


class Brain:
    def __init__(self, script: Any) -> None:
        self.script = script
        self.budget = Budget()
        self.notes: list[tuple[str, str]] = []

    def ask(self, text: str, on_text: Any, on_sentence: Any, on_status: Any, cancel: threading.Event) -> str:
        return self.script(text, on_text, on_sentence, cancel)

    def note(self, text: str, reply: str) -> None:
        self.notes.append((text, reply))

    def switch(self, name: str) -> str | None:
        return None


class Rig:
    def __init__(self, script: Any) -> None:
        self.voice = Voice()
        self.mouth = Mouth()
        self.states: list[tuple[str, str]] = []
        self.closed: list[str] = []
        self.brain = Brain(script)
        self.a = app_mod.Assistant(
            Config(), lambda s, t: self.states.append((s, t)),
            recorder=Rec(self.voice), recognizer=self.voice, speaker=self.mouth,  # type: ignore[arg-type]
            registry=Registry(), brain=self.brain,
        )
        self.reg = Registry(confirm=self.a.confirm)
        self.a._registry = self.reg
        self.reg.add(Tool("close_app", "", {"type": "object", "properties": {"name": {}}, "required": ["name"]},
                          self._close, CONFIRM, lambda name: f"Закрыть {name}?"))

    def _close(self, name: str) -> Result:
        self.closed.append(name)
        return Result(True, f"Закрываю {name}.")

    def speak(self, phrase: str) -> None:
        self.voice.phrases.append(phrase)
        self.voice.index = len(self.voice.phrases) - 1
        self.a.on_press()
        self.a.on_release()

    def wait(self, state: str, count: int = 1) -> None:
        end = time.monotonic() + 3
        while sum(s == state for s, _ in self.states) < count:
            assert time.monotonic() < end, self.states
            time.sleep(0.005)


@pytest.fixture
def rig() -> Any:
    rigs: list[Rig] = []

    def make(script: Any) -> Rig:
        rigs.append(Rig(script))
        return rigs[-1]

    yield make
    for r in rigs:
        r.a.shutdown()


def closing(r: list[Rig]) -> Any:
    def script(text: str, on_text: Any, on_sentence: Any, cancel: threading.Event) -> str:
        return r[0].reg.run(Call("close_app", {"name": "Discord"})).speech

    return script


@pytest.mark.parametrize(("answer", "closed"), [("Да.", ["Discord"]), ("Нет.", [])])
def test_confirmation(rig: Any, answer: str, closed: list[str]) -> None:
    box: list[Rig] = []
    box.append(rig(closing(box)))
    box[0].speak("сделай красиво с дискордом")
    box[0].wait("confirm")
    assert box[0].closed == []
    assert "Закрыть Discord?" in box[0].mouth.said
    box[0].speak(answer)
    box[0].wait("done")
    assert box[0].closed == closed


def test_unclear_twice_means_no(rig: Any) -> None:
    box: list[Rig] = []
    box.append(rig(closing(box)))
    box[0].speak("сделай красиво с дискордом")
    box[0].wait("confirm")
    box[0].speak("который час")
    box[0].wait("confirm", 2)
    box[0].speak("погромче")
    box[0].wait("done")
    assert box[0].closed == []


def test_silence_means_no(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_mod, "CONFIRM_TIMEOUT", 0.2)
    box: list[Rig] = []
    box.append(rig(closing(box)))
    box[0].speak("сделай красиво с дискордом")
    box[0].wait("done")
    assert box[0].closed == []


def test_press_interrupts_answer(rig: Any) -> None:
    started = threading.Event()

    def script(text: str, on_text: Any, on_sentence: Any, cancel: threading.Event) -> str:
        if text == "второй вопрос":
            return "Второй ответ."
        started.set()
        assert cancel.wait(3)
        on_text("поздний текст")
        on_sentence("Поздняя фраза.")
        raise Cancelled

    r = rig(script)
    r.speak("расскажи сказку")
    assert started.wait(3)
    r.speak("второй вопрос")
    r.wait("done")
    assert r.states[-1] == ("done", "Второй ответ.")
    assert "Поздняя фраза." not in r.mouth.said
    assert all(t != "поздний текст" for _, t in r.states)


def test_interrupt_without_words_is_silent(rig: Any) -> None:
    started = threading.Event()

    def script(text: str, on_text: Any, on_sentence: Any, cancel: threading.Event) -> str:
        started.set()
        cancel.wait(3)
        raise Cancelled

    r = rig(script)
    r.speak("расскажи сказку")
    assert started.wait(3)
    r.speak("")
    r.wait("idle")
    assert all(s != "error" for s, _ in r.states)


def test_model_error_is_shown_and_spoken(rig: Any) -> None:
    def script(*_: Any) -> str:
        raise LLMError("Нет связи с моделью.", kind="network")

    r = rig(script)
    r.speak("расскажи сказку")
    r.wait("error")
    assert r.mouth.said == ["Нет связи с моделью."]


def test_spent_does_not_call_model(rig: Any) -> None:
    def script(*_: Any) -> str:
        raise AssertionError("модель вызывать не нужно")

    r = rig(script)
    r.speak("Сколько я потратил?")
    r.wait("done")
    assert r.states[-1] == ("done", "Потрачено 3 цента.")


def test_streamed_answer_is_not_spoken_twice(rig: Any) -> None:
    def script(text: str, on_text: Any, on_sentence: Any, cancel: threading.Event) -> str:
        on_text("Привет.")
        on_sentence("Привет.")
        return "Привет."

    r = rig(script)
    r.speak("поздоровайся")
    r.wait("done")
    assert r.mouth.said == ["Привет."]


def test_phrase_with_unknown_program_goes_to_model(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Раньше «открой там первое видео» искало программу с таким именем и до модели не доходило."""
    from jarvis.actions import apps, windows

    monkeypatch.setattr(apps, "get_apps", lambda timeout=0: [apps.App("Google Chrome", "chrome")])
    monkeypatch.setattr(windows, "find_windows", lambda name, aliases=None: ("", []))
    asked: list[str] = []
    r = rig(lambda text, *_: asked.append(text) or "Готово.")
    opened: list[str] = []
    r.reg.add(Tool("open_app", "", {"properties": {"name": {}}}, lambda name: opened.append(name) or Result(True, "Открываю.")))
    phrase = "Открой Google Chrome и там открой в любой вкладке YouTube первое видео."
    r.speak(phrase)
    r.wait("done")
    assert asked == [phrase] and opened == []  # ничего не сделано наполовину
    r.speak("Открой Google Chrome.")
    r.wait("shown")
    assert opened == ["Google Chrome"] and len(asked) == 1
