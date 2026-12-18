"""Отзыв на имя: нарезка речи, разбор обращения и слушатель с подменённым микрофоном.

Тесты не открывают настоящий микрофон: поток подменяется, часы — свои,
звук синтетический (шум и всплески), текст фраз никуда не сохраняется.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable

import numpy as np
import pytest

from jarvis import journal, names
from jarvis.audio import MicrophoneError
from jarvis.wake import (
    ANSWER_SECONDS,
    MAX_PHRASES,
    SpeechCutter,
    WakeListener,
    split_wake,
)

TARGET = 16000


def _noise(seconds: float, rms: float = 0.002, seed: int = 0) -> np.ndarray:
    """Синтетический шум: у нулевого среднего RMS ≈ sigma."""
    rng = np.random.default_rng(seed)
    return rng.normal(0.0, rms, int(seconds * TARGET)).astype(np.float32)


def wait_for(check: Callable[[], bool], timeout: float = 3.0) -> None:
    """Ждёт условия в реальном времени (поток распознавания крутится сам)."""
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "условие не наступило вовремя"
        time.sleep(0.02)


@pytest.fixture(autouse=True)
def default_name() -> None:
    names.set_name(names.DEFAULT_NAME)
    yield
    names.set_name(names.DEFAULT_NAME)


@pytest.fixture
def journal_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Записи журнала диалога в tmp_path — чтобы проверить, чего в нём нет."""
    lines: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(record.getMessage())

    handler = Capture()
    monkeypatch.setattr(journal, "PATH", tmp_path / "dialog.log")
    monkeypatch.setattr(journal._log, "handlers", [])
    journal.set_enabled(True)  # пока список пуст: поднимает уровень до INFO
    journal._log.addHandler(handler)
    yield lines
    journal.set_enabled(False)
    journal._log.removeHandler(handler)
    for extra in list(journal._log.handlers):
        extra.close()
    journal._log.handlers = []


# --- SpeechCutter ---


def test_cutter_ignores_noise() -> None:
    cutter = SpeechCutter()
    for _ in range(8):
        assert cutter.feed(_noise(0.3)) == []
    assert not cutter.speaking


def test_cutter_cuts_phrase_with_preroll() -> None:
    cutter = SpeechCutter()
    assert cutter.feed(_noise(1.0)) == []  # шумовой фон
    assert cutter.feed(_noise(0.5, 0.06)) == []  # речь началась
    assert cutter.speaking
    phrases = cutter.feed(_noise(0.8))  # 0.7 с тишины — конец фразы
    assert len(phrases) == 1
    assert not cutter.speaking
    duration = phrases[0].size / TARGET
    # запас 0.3 с до начала + сама речь 0.5 с (с погрешностью кадров)
    assert 0.75 <= duration <= 0.95


def test_cutter_drops_short_burst() -> None:
    cutter = SpeechCutter()
    cutter.feed(_noise(0.5))
    assert cutter.feed(_noise(0.1, 0.06)) == []  # всплеск короче 0.25 с
    assert cutter.feed(_noise(0.8)) == []
    assert not cutter.speaking


def test_cutter_force_finishes_long_phrase() -> None:
    cutter = SpeechCutter()
    cutter.feed(_noise(0.5))  # фон, чтобы порог адаптировался
    phrases: list[np.ndarray] = []
    for seed in (2, 3, 4):  # 15 с речи подряд — обрезаем принудительно
        phrases += cutter.feed(_noise(5.0, 0.06, seed=seed))
    assert len(phrases) == 1
    assert phrases[0].size >= int(15.0 * TARGET) - 480
    assert not cutter.speaking
    assert cutter.feed(_noise(0.8)) == []


def test_cutter_reset_forgets_partial_phrase() -> None:
    cutter = SpeechCutter()
    cutter.feed(_noise(0.5))
    cutter.feed(_noise(0.4, 0.06))
    assert cutter.speaking
    cutter.reset()
    assert not cutter.speaking
    assert cutter.feed(_noise(0.8)) == []


def test_cutter_chunking_does_not_change_phrases() -> None:
    signal = np.concatenate(
        [_noise(0.6), _noise(0.5, 0.06, seed=5), _noise(0.9, seed=6)]
    )

    def run(step: int) -> list[np.ndarray]:
        cutter = SpeechCutter()
        out: list[np.ndarray] = []
        for i in range(0, signal.size, step):
            out += cutter.feed(signal[i:i + step])
        return out

    reference = run(signal.size)  # одним куском
    assert len(reference) == 1
    for step in (100, 777, 480 * 7):  # мелкие и не по границам кадров
        got = run(step)
        assert len(got) == len(reference)
        for mine, whole in zip(got, reference):
            assert np.array_equal(mine, whole)


def test_cutter_adaptive_threshold_ignores_loud_background() -> None:
    cutter = SpeechCutter()
    # Громкий фон (0.01 выше 0.006) сам поднимает порог — фраз из него нет.
    for _ in range(6):
        assert cutter.feed(_noise(0.4, 0.01, seed=7)) == []
    assert cutter.feed(_noise(0.5, 0.08, seed=8)) == []  # речь на этом фоне
    phrases = cutter.feed(_noise(0.9, 0.01, seed=9))  # конец — фон опять тише
    assert len(phrases) == 1


# --- split_wake ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Джарвис, погромче.", "погромче"),
        ("Джарвис, Погромче!", "Погромче"),  # исходный регистр сохраняется
        ("Джарвис", ""),
        ("Джарвис.", ""),
        ("эй, джарвис, включи музыку", "эй включи музыку"),
        ("слушай, джарвис, таймер на 5 минут", "слушай таймер на 5 минут"),
        ("Jarvis, погромче", "погромче"),
        ("погромче, Джарвис", "погромче"),  # имя в конце короткой фразы
        ("Погромче, пожалуйста, Джарвис", "Погромче пожалуйста"),
        ("расскажи про джарвис", "расскажи про"),  # 3 слова, имя в конце
        ("Расскажи про Джарвиса", None),  # имени нет — «Джарвиса» не подходит
        ("открой джарвис письмо", None),  # имя в середине — не обращение
        ("раз два три четыре пять шесть джарвис", None),  # длиннее 6 слов
        ("привет как дела", None),
        ("да", None),
        ("", None),
        ("   ", None),
    ],
)
def test_split_wake(text: str, expected: str | None) -> None:
    assert split_wake(text) == expected


# --- подмены для WakeListener ---


class FakeStream:
    """Подменный поток микрофона: настоящие устройства не открываются."""

    def __init__(self, rate: int = TARGET) -> None:
        self.samplerate = rate
        self.active = True
        self.closed = False

    def stop(self) -> None:
        self.active = False

    def close(self) -> None:
        self.closed = True
        self.active = False


class FakeClock:
    """Часы, которые двигает только тест."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeMic:
    """Открывает FakeStream и запоминает callback звука."""

    def __init__(self, rate: int = TARGET) -> None:
        self.rate = rate
        self.calls = 0
        self.streams: list[FakeStream] = []
        self.callback: object = None
        self.fail: Exception | None = None

    def __call__(self, callback: object) -> FakeStream:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        self.callback = callback
        stream = FakeStream(self.rate)
        self.streams.append(stream)
        return stream

    def push(self, audio: np.ndarray) -> None:
        """Отдать кусок звука, как это делает sounddevice."""
        assert self.callback is not None
        self.callback(audio, audio.size, None, None)  # type: ignore[operator]


class Events:
    """Что слышит помощник: команды, имена, таймауты, ответы."""

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.names = 0
        self.timeouts = 0
        self.answers: list[str] = []

    def command(self, text: str) -> None:
        self.commands.append(text)

    def name(self) -> None:
        self.names += 1

    def timeout(self) -> None:
        self.timeouts += 1

    def answer(self, text: str) -> None:
        self.answers.append(text)


def say(mic: FakeMic, speech: float = 0.4) -> None:
    """Одна законченная фраза: фон (чтобы порог адаптировался), речь, тишина."""
    mic.push(_noise(0.4))
    mic.push(_noise(speech, 0.06))
    mic.push(_noise(0.8))


def build(
    texts: list[str], rate: int = TARGET
) -> tuple[WakeListener, Events, FakeMic, FakeClock, list[str]]:
    """Слушатель с подменённым микрофоном; seen — какие тексты дошли до распознавания."""
    events = Events()
    mic = FakeMic(rate)
    clock = FakeClock()
    seen: list[str] = []

    def recognize(_phrase: np.ndarray) -> str:
        text = texts.pop(0) if texts else ""
        seen.append(text)
        return text

    listener = WakeListener(
        recognize, events.command, events.name, events.timeout, open_stream=mic, clock=clock
    )
    return listener, events, mic, clock, seen


# --- WakeListener ---


def test_start_and_stop() -> None:
    listener, _events, mic, _clock, _seen = build([])
    listener.start()
    assert listener.running
    assert mic.calls == 1
    thread = listener._thread
    assert thread is not None and thread.is_alive()
    listener.stop()
    assert not listener.running
    assert mic.streams[0].closed
    assert thread is not None and not thread.is_alive()
    mic.push(_noise(0.5, 0.06))  # после стопа звук никуда не идёт
    assert listener._phrases.qsize() == 0
    listener.stop()  # повторный стоп — тихо


def test_start_raises_microphone_error() -> None:
    mic = FakeMic()
    mic.fail = MicrophoneError("нет микрофона")
    listener = WakeListener(
        lambda _p: "", lambda _t: None, lambda: None, lambda: None, open_stream=mic, clock=FakeClock()
    )
    with pytest.raises(MicrophoneError):
        listener.start()
    assert not listener.running


def test_command_flow_and_nameless_forgotten() -> None:
    listener, events, mic, _clock, seen = build(
        ["Джарвис, погромче", "Расскажи про Джарвиса", "Джарвис"]
    )
    listener.start()
    try:
        for _ in range(3):
            say(mic)
        wait_for(lambda: events.names == 1)
        assert seen == ["Джарвис, погромче", "Расскажи про Джарвиса", "Джарвис"]
        assert events.commands == ["погромче"]  # фраза без имени забыта
        assert events.timeouts == 0  # окно открыто, срок не вышел
    finally:
        listener.stop()


def test_name_only_window_times_out_once() -> None:
    listener, events, mic, clock, _seen = build(["Джарвис"])
    listener.start()
    try:
        say(mic)
        wait_for(lambda: events.names == 1)
        clock.advance(ANSWER_SECONDS + 0.1)
        wait_for(lambda: events.timeouts == 1)
        clock.advance(30.0)
        time.sleep(0.3)
        assert events.timeouts == 1  # ровно один раз
        assert events.commands == []
    finally:
        listener.stop()


def test_answer_without_name_within_window() -> None:
    listener, events, mic, _clock, _seen = build(["Джарвис", "погромче"])
    listener.start()
    try:
        say(mic)
        wait_for(lambda: events.names == 1)
        say(mic)
        wait_for(lambda: events.commands == ["погромче"])
        assert events.timeouts == 0  # часы стоят — ответ вовремя
    finally:
        listener.stop()


def test_late_answer_times_out_and_is_forgotten() -> None:
    listener, events, mic, clock, seen = build(["Джарвис", "погромче"])
    listener.start()
    try:
        say(mic)
        wait_for(lambda: events.names == 1)
        clock.advance(ANSWER_SECONDS + 0.5)  # опоздали
        say(mic)
        wait_for(lambda: events.timeouts == 1)
        wait_for(lambda: len(seen) == 2)
        assert events.commands == []  # без имени после срока — забыта
    finally:
        listener.stop()


def test_expect_answer_requires_name() -> None:
    listener, events, mic, _clock, seen = build(
        ["да, джарвис", "давай", "джарвис", "Джарвис, стоп"]
    )
    listener.start()
    try:
        listener.expect_answer(events.answer)
        for _ in range(3):
            say(mic)
        wait_for(lambda: len(seen) == 3)
        assert events.answers == ["да", ""]  # имя в любом месте, без имени — мимо
        assert events.commands == []  # чужое «да» не попало в команды
        assert events.names == 0
        listener.expect_answer(None)
        say(mic)
        wait_for(lambda: len(seen) == 4)
        assert events.commands == ["стоп"]  # без вопроса — обычный порядок
    finally:
        listener.stop()


def test_nameless_phrases_not_saved_not_logged(journal_lines: list[str]) -> None:
    texts = ["купить слона", "личный разговор", "номер карты"]
    listener, events, mic, _clock, seen = build(list(texts))
    listener.start()
    try:
        for _ in range(3):
            say(mic)
        wait_for(lambda: len(seen) == 3)
        assert events.commands == [] and events.names == 0 and events.timeouts == 0
        # Журнал работает (события есть), но текстов фраз в нём нет.
        assert any("слушаю" in line for line in journal_lines)
        for text in texts:
            assert all(text not in line for line in journal_lines)
        # Текст не сохранён и в состоянии слушателя.
        blob = repr(listener.__dict__)
        for word in ("слон", "личный", "номер"):
            assert word not in blob
    finally:
        listener.stop()


def test_phrase_queue_stays_bounded() -> None:
    mic = FakeMic()
    clock = FakeClock()
    release = threading.Event()
    recognized: list[np.ndarray] = []

    def recognize(phrase: np.ndarray) -> str:
        recognized.append(phrase)
        release.wait(5.0)  # первая фраза «зависает» в распознавании
        return ""

    listener = WakeListener(
        recognize, lambda _t: None, lambda: None, lambda: None, open_stream=mic, clock=clock
    )
    listener.start()
    try:
        say(mic)
        wait_for(lambda: len(recognized) == 1)  # поток занят
        for _ in range(9):
            say(mic)
        assert listener._phrases.qsize() <= MAX_PHRASES  # старые выброшены
        release.set()
        wait_for(lambda: len(recognized) == 5)  # 1 в работе + 4 в очереди
        time.sleep(0.3)
        assert len(recognized) == 5  # лишние не доехали
        assert listener._phrases.qsize() == 0
    finally:
        release.set()
        listener.stop()


def test_callback_exception_does_not_kill_thread() -> None:
    calls: list[str] = []

    def bad_command(text: str) -> None:
        calls.append(text)
        raise RuntimeError("сбой обработчика")

    listener, _events, mic, _clock, _seen = build(["Джарвис, погромче", "Джарвис, стоп"])
    listener._on_command = bad_command  # type: ignore[assignment]
    listener.start()
    try:
        say(mic)
        wait_for(lambda: len(calls) == 1)
        say(mic)
        wait_for(lambda: len(calls) == 2)
        thread = listener._thread
        assert thread is not None and thread.is_alive()
        assert calls == ["погромче", "стоп"]
    finally:
        listener.stop()


def test_pause_closes_stream_and_resume_reopens(journal_lines: list[str]) -> None:
    listener, events, mic, _clock, seen = build(["Джарвис, включай"])
    listener.start()
    try:
        mic.push(_noise(0.4))
        mic.push(_noise(0.4, 0.06))  # речь без конца — копится в резаке
        wait_for(lambda: listener._cutter.speaking)
        listener.pause()
        assert mic.streams[0].closed
        assert listener.running  # пауза — не стоп
        assert not listener._cutter.speaking  # накопленное очищено
        mic.push(_noise(0.5, 0.06))  # в паузе звук не копится
        assert listener._phrases.qsize() == 0
        assert not listener._cutter.speaking
        listener.resume()
        assert mic.calls == 2
        assert mic.streams[1].active
        say(mic)
        wait_for(lambda: len(seen) == 1)
        assert events.commands == ["включай"]
        assert any("пауза" in line for line in journal_lines)
        assert any("слушаю" in line for line in journal_lines)
    finally:
        listener.stop()


def test_device_lost_reopens_after_five_seconds(journal_lines: list[str]) -> None:
    listener, _events, mic, clock, _seen = build([])
    listener.start()
    try:
        mic.streams[-1].active = False  # устройство выдернули
        wait_for(lambda: any("микрофон пропал" in line for line in journal_lines))
        assert mic.streams[0].closed  # остаток закрыт
        time.sleep(0.25)
        assert mic.calls == 1  # раньше 5 с не переоткрываем
        clock.advance(5.1)
        wait_for(lambda: mic.calls == 2)
        assert mic.streams[-1].active
    finally:
        listener.stop()


def test_stop_finishes_within_two_seconds() -> None:
    listener, _events, mic, _clock, _seen = build([])
    listener.start()
    thread = listener._thread
    started = time.monotonic()
    listener.stop()
    assert time.monotonic() - started < 2.0
    assert not listener.running
    assert thread is not None and not thread.is_alive()


def test_concurrent_pause_resume_stop() -> None:
    listener, _events, mic, _clock, _seen = build([])
    listener.start()
    errors: list[BaseException] = []
    finish = threading.Event()

    def hammer() -> None:
        try:
            while not finish.is_set():
                listener.pause()
                listener.resume()
        except BaseException as exc:  # noqa: BLE001 — любая ошибка провалит тест
            errors.append(exc)

    threads = [threading.Thread(target=hammer) for _ in range(4)]
    for thread in threads:
        thread.start()
    try:
        time.sleep(0.15)
        listener.stop()
    finally:
        finish.set()
        for thread in threads:
            thread.join(3.0)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert not listener.running
    # Каждый открытый поток микрофона закрыт, включая открытый после стопа.
    assert mic.streams and all(stream.closed for stream in mic.streams)
    thread = listener._thread
    assert thread is None or not thread.is_alive()


def test_native_rate_resampled_without_clicks() -> None:
    mic = FakeMic(rate=48000)
    clock = FakeClock()
    phrases: list[np.ndarray] = []

    def recognize(phrase: np.ndarray) -> str:
        phrases.append(phrase)
        return ""

    listener = WakeListener(
        recognize, lambda _t: None, lambda: None, lambda: None, open_stream=mic, clock=clock
    )
    listener.start()
    try:
        mic.push(np.zeros(int(0.4 * 48000), dtype=np.float32))  # тишина — шумовой фон
        t = np.arange(int(0.6 * 48000)) / 48000
        sine = (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        for i in range(0, sine.size, 778):  # куски не по границам кадров
            mic.push(sine[i:i + 778])
        mic.push(np.zeros(int(0.8 * 48000), dtype=np.float32))
        wait_for(lambda: len(phrases) == 1)
        phrase = phrases[0]
        # 48 кГц пересчитаны: запас 0.3 с + 0.6 с сигнала, а не втрое дольше.
        assert 0.8 <= phrase.size / TARGET <= 1.0
        # Стыки кусков без щелчков: между соседними отсчётами нет скачков.
        assert float(np.max(np.abs(np.diff(phrase)))) < 0.05
        assert len(phrases) == 1  # вторая фраза из тишины не появилась
    finally:
        listener.stop()
