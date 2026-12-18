"""Тесты конфигурации, звука, STT/TTS и логики Assistant (без микрофона и звука)."""

from __future__ import annotations

import logging
import sys
import threading
import time
import types
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pytest

import jarvis
import jarvis.app as app
import jarvis.audio as audio
import jarvis.config as config_mod
import jarvis.stt as stt
import jarvis.tts as tts
from jarvis.config import Config, ConfigError, load_config
from jarvis.core import Call, Registry, Result, Tool


# ---------------------------------------------------------------------------
# Вспомогательные объекты
# ---------------------------------------------------------------------------


def set_fake_module(monkeypatch: pytest.MonkeyPatch, name: str, **attrs: Any) -> types.ModuleType:
    """Подменяет модуль (в том числе ещё не написанный параллельным воркером)."""
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)
    if "." in name:
        parent_name, child = name.rsplit(".", 1)
        parent = sys.modules.get(parent_name)
        if parent is not None:
            monkeypatch.setattr(parent, child, module, raising=False)
    return module


def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class FakeRecorder:
    def __init__(self, microphone: str = "") -> None:
        self.microphone = microphone
        self.started = 0
        self.stopped = 0
        self.start_error: Exception | None = None
        self.samples = np.zeros(1600, dtype=np.float32)
        self.is_recording = False

    def start(self) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.started += 1
        self.is_recording = True

    def stop(self) -> np.ndarray:
        self.stopped += 1
        self.is_recording = False
        return self.samples


class FakeSpeaker:
    def __init__(self, voice: str = "eugene") -> None:
        self.voice = voice
        self.said: list[str] = []
        self.stop_calls = 0
        self.shutdown_calls = 0

    def say(self, text: str) -> None:
        self.said.append(text)

    def stop(self) -> None:
        self.stop_calls += 1

    def shutdown(self) -> None:
        self.shutdown_calls += 1


class FakeRecognizer:
    def __init__(self, model: str = "", quantization: str = "") -> None:
        self.model = model
        self.quantization = quantization
        self.seen: list[np.ndarray] = []
        self.result = "тест"
        self.error: Exception | None = None

    def text(self, samples: np.ndarray) -> str:
        self.seen.append(np.asarray(samples))
        if self.error is not None:
            raise self.error
        return self.result


def make_registry(
    specs: list[tuple[str, list[str], Callable[..., Result]]],
) -> tuple[Registry, list[tuple[str, dict[str, Any]]]]:
    registry = Registry()
    calls: list[tuple[str, dict[str, Any]]] = []
    for name, arg_names, func in specs:

        def wrapper(
            _name: str = name,
            _func: Callable[..., Result] = func,
            **kwargs: Any,
        ) -> Result:
            calls.append((_name, dict(kwargs)))
            return _func(**kwargs)

        registry.add(
            Tool(
                name=name,
                description="тест",
                parameters={
                    "type": "object",
                    "properties": {arg: {"type": "string"} for arg in arg_names},
                    "required": arg_names,
                },
                func=wrapper,
            )
        )
    return registry, calls


@pytest.fixture
def assistants():
    created: list[app.Assistant] = []

    def factory(*args: Any, **kwargs: Any) -> app.Assistant:
        assistant = app.Assistant(*args, **kwargs)
        created.append(assistant)
        return assistant

    yield factory
    for assistant in created:
        try:
            assistant.shutdown()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# config.py
# ---------------------------------------------------------------------------


def test_config_defaults_when_file_missing(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "config.toml")
    assert cfg == Config()
    assert cfg.hotkey == "ctrl+j"
    assert cfg.microphone == ""
    assert cfg.voice == "eugene"
    assert cfg.speak is True
    assert cfg.stt_model == "gigaam-v4-e2e-rnnt"
    assert cfg.stt_quantization == "int8"
    assert cfg.screenshots_dir == ""
    assert cfg.aliases == {}


def test_config_reads_all_fields(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    shots = tmp_path / "shots"
    path.write_text(
        "\n".join(
            [
                'hotkey = "ctrl+shift+space"',
                'microphone = "USB"',
                'voice = "xenia"',
                "speak = false",
                'stt_model = "gigaam-v3-e2e-rnnt"',
                'stt_quantization = "fp16"',
                f'screenshots_dir = "{shots.as_posix()}"',
                "",
                "[aliases]",
                '"блокнот" = "Notepad"',
            ]
        ),
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.hotkey == "ctrl+shift+space"
    assert cfg.microphone == "USB"
    assert cfg.voice == "xenia"
    assert cfg.speak is False
    assert cfg.stt_model == "gigaam-v3-e2e-rnnt"
    assert cfg.stt_quantization == "fp16"
    assert cfg.screenshots_path() == shots
    assert cfg.aliases == {"блокнот": "Notepad"}


def test_config_default_screenshots_path() -> None:
    assert Config().screenshots_path() == Path.home() / "Pictures" / "Jarvis"


def test_config_broken_toml_raises_config_error(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("hotkey = [", encoding="utf-8")
    with pytest.raises(ConfigError, match="разобрать"):
        load_config(path)


@pytest.mark.parametrize(
    "content",
    [
        'voice = "robot"',
        "speak = \"yes\"",
        "hotkey = 123",
        'hotkey = ""',
        "microphone = true",
        '[aliases]\n"a" = 1',
        "aliases = [1, 2]",
    ],
)
def test_config_invalid_values_raise_config_error(tmp_path: Path, content: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


# ---------------------------------------------------------------------------
# audio.py
# ---------------------------------------------------------------------------


class FakeStream:
    instances: list["FakeStream"] = []
    fail_rates: set[int] = set()

    def __init__(
        self,
        device: Any = None,
        channels: int = 1,
        samplerate: int = 16000,
        dtype: str = "float32",
        callback: Callable[..., None] | None = None,
        **kwargs: Any,
    ) -> None:
        self.kwargs = {
            "device": device,
            "channels": channels,
            "samplerate": samplerate,
            "dtype": dtype,
            **kwargs,
        }
        self.callback = callback
        self.started = False
        self.stopped = False
        self.closed = False
        FakeStream.instances.append(self)

    def start(self) -> None:
        if self.kwargs["samplerate"] in FakeStream.fail_rates:
            raise RuntimeError("частота не поддерживается")
        self.started = True

    def feed(self, data: np.ndarray, status: Any = None) -> None:
        assert self.callback is not None
        self.callback(data, len(data), None, status)

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_sd(monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    FakeStream.instances = []
    FakeStream.fail_rates = set()
    devices = [
        {"name": "Speakers", "max_input_channels": 0, "default_samplerate": 48000.0},
        {"name": "USB Microphone", "max_input_channels": 1, "default_samplerate": 48000.0},
    ]

    def query_devices(device: Any = None, kind: Any = None) -> Any:
        if device is None and kind is None:
            return devices
        return devices[int(device)]

    monkeypatch.setattr(audio.sd, "InputStream", FakeStream)
    monkeypatch.setattr(audio.sd, "query_devices", query_devices)
    monkeypatch.setattr(audio.sd, "default", types.SimpleNamespace(device=(0, 1)))
    return types.SimpleNamespace(devices=devices)


def test_resample_mono_shape_and_edges() -> None:
    ramp = np.linspace(0.0, 1.0, 4800, dtype=np.float32)
    out = audio.resample_mono(ramp, 48000, 16000)
    assert out.shape == (1600,)
    assert out.dtype == np.float32
    assert out[0] == pytest.approx(0.0, abs=1e-6)
    assert out[-1] == pytest.approx(1.0, abs=1e-6)
    assert np.all(np.diff(out) >= 0)
    assert audio.resample_mono(np.ones(10, dtype=np.float32), 16000, 16000).shape == (10,)
    assert audio.resample_mono(np.zeros(0, dtype=np.float32), 48000, 16000).shape == (0,)


def test_recorder_selects_device_by_name_and_records_mono(fake_sd: Any) -> None:
    rec = audio.Recorder("usb")
    rec.start()
    assert len(FakeStream.instances) == 1
    stream = FakeStream.instances[0]
    assert stream.kwargs["device"] == 1
    assert stream.kwargs["channels"] == 1
    assert stream.kwargs["samplerate"] == 16000
    assert stream.kwargs["dtype"] == "float32"
    assert stream.started
    assert rec.is_recording

    stream.feed(np.full((100, 1), 0.5, dtype=np.float32))
    stream.feed(np.full((50, 1), 0.25, dtype=np.float32))
    out = rec.stop()
    assert out.dtype == np.float32
    assert out.ndim == 1
    assert out.shape == (150,)
    assert out[0] == pytest.approx(0.5)
    assert out[-1] == pytest.approx(0.25)
    assert stream.stopped and stream.closed
    assert not rec.is_recording


def test_recorder_uses_system_device_when_name_empty(fake_sd: Any) -> None:
    rec = audio.Recorder("")
    rec.start()
    stream = FakeStream.instances[0]
    assert stream.kwargs["device"] is None
    assert stream.kwargs["samplerate"] == 16000
    rec.stop()


def test_recorder_falls_back_to_device_rate_and_resamples(fake_sd: Any) -> None:
    FakeStream.fail_rates = {16000}
    rec = audio.Recorder("")
    rec.start()
    assert [s.kwargs["samplerate"] for s in FakeStream.instances] == [16000, 48000]
    assert FakeStream.instances[0].closed
    stream = FakeStream.instances[1]
    assert stream.started
    ramp = np.linspace(0.0, 1.0, 4800, dtype=np.float32)
    stream.feed(ramp)
    out = rec.stop()
    assert out.shape == (1600,)
    assert out.dtype == np.float32
    assert out[0] == pytest.approx(0.0, abs=1e-6)
    assert out[-1] == pytest.approx(1.0, abs=1e-6)


def test_recorder_averages_stereo_and_limits_30_seconds(fake_sd: Any) -> None:
    rec = audio.Recorder("", max_seconds=30.0)
    rec.start()
    stream = FakeStream.instances[0]
    stereo = np.stack(
        [np.ones((10,), dtype=np.float32) * 0.2, np.ones((10,), dtype=np.float32) * 0.8],
        axis=1,
    )
    stream.feed(stereo)
    stream.feed(np.ones(16000 * 30, dtype=np.float32))
    stream.feed(np.full(16000, 5.0, dtype=np.float32))  # сверх лимита отбрасывается
    out = rec.stop()
    assert out.shape == (16000 * 30,)
    assert out[0] == pytest.approx(0.5)
    assert out.max() == pytest.approx(1.0)


def test_recorder_missing_microphone_raises(fake_sd: Any) -> None:
    rec = audio.Recorder("несуществующий")
    with pytest.raises(audio.MicrophoneError, match="не найден"):
        rec.start()
    assert FakeStream.instances == []


def test_recorder_open_failure_raises(fake_sd: Any) -> None:
    FakeStream.fail_rates = {16000, 48000}
    rec = audio.Recorder("")
    with pytest.raises(audio.MicrophoneError, match="Не удалось открыть микрофон"):
        rec.start()
    assert not rec.is_recording


# ---------------------------------------------------------------------------
# stt.py
# ---------------------------------------------------------------------------


class FakeAsrModel:
    def __init__(self, text: str = "  Привет.  ") -> None:
        self.calls: list[tuple[np.ndarray, int]] = []
        self.text = text

    def recognize(self, samples: np.ndarray, sample_rate: int = 16000) -> str:
        self.calls.append((np.asarray(samples), sample_rate))
        return self.text


def test_recognizer_loads_warmups_and_recognizes(monkeypatch: pytest.MonkeyPatch) -> None:
    model = FakeAsrModel()
    loaded: list[tuple[str, str | None]] = []

    def fake_load(name: str, quantization: str | None = None) -> FakeAsrModel:
        loaded.append((name, quantization))
        return model

    monkeypatch.setattr(stt.onnx_asr, "load_model", fake_load)
    recognizer = stt.Recognizer("gigaam-v4-e2e-rnnt", "int8")
    assert loaded == [("gigaam-v4-e2e-rnnt", "int8")]
    assert len(model.calls) == 1
    warm_samples, warm_rate = model.calls[0]
    assert warm_rate == 16000
    assert warm_samples.shape == (16000,)
    assert not np.any(warm_samples)

    assert recognizer.text(np.ones(1500, dtype=np.float32)) == ""  # короче 0.12 с: щелчок, не слово
    assert recognizer.text(np.full(16000, 0.001, dtype=np.float32)) == ""  # тихо
    assert len(model.calls) == 1

    loud = np.full(16000, 0.1, dtype=np.float32)
    assert recognizer.text(loud) == "Привет."
    assert len(model.calls) == 2
    seen, rate = model.calls[1]
    assert rate == 16000
    assert np.array_equal(seen[6400:-6400], loud)  # по краям тишина, иначе не слышно «да»
    assert not seen[:6400].any() and not seen[-6400:].any()


# ---------------------------------------------------------------------------
# tts.py
# ---------------------------------------------------------------------------


class FakeTensor:
    def __init__(self, array: np.ndarray) -> None:
        self._array = array

    def detach(self) -> "FakeTensor":
        return self

    def cpu(self) -> "FakeTensor":
        return self

    def numpy(self) -> np.ndarray:
        return self._array


class FakeTTSModel:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.events: list[str] = []
        self.fail_on: str | None = None
        self.gate: threading.Event | None = None

    def apply_tts(
        self,
        text: str = "",
        speaker: str = "",
        sample_rate: int = 48000,
        **kwargs: Any,
    ) -> FakeTensor:
        self.calls.append({"text": text, "speaker": speaker, "sample_rate": sample_rate, **kwargs})
        self.events.append(f"tts:{text}")
        if self.gate is not None and text != tts.WARMUP_TEXT:
            self.gate.wait(2.0)
        if self.fail_on is not None and self.fail_on in text:
            raise RuntimeError("сбой синтеза")
        return FakeTensor(np.full(4800, 0.1, dtype=np.float32))


class AutoAudio:
    """Фейковый sounddevice: воспроизведение сразу завершается."""

    def __init__(self) -> None:
        self.played: list[tuple[np.ndarray, int]] = []
        self.stops = 0
        self.waits = 0

    def play(self, audio: np.ndarray, samplerate: int = 48000) -> None:
        self.played.append((np.asarray(audio).copy(), samplerate))

    def wait(self) -> None:
        self.waits += 1

    def stop(self) -> None:
        self.stops += 1


class ManualAudio:
    """Фейковый sounddevice: wait блокируется, пока не вызовут stop()."""

    def __init__(self) -> None:
        self.played: list[tuple[np.ndarray, int]] = []
        self.stops = 0
        self.play_started = threading.Event()
        self.waiting = threading.Event()
        self._release = threading.Event()

    def play(self, audio: np.ndarray, samplerate: int = 48000) -> None:
        self.played.append((np.asarray(audio).copy(), samplerate))
        self.play_started.set()

    def wait(self) -> None:
        self.waiting.set()
        self._release.wait(3.0)
        self._release.clear()

    def stop(self) -> None:
        self.stops += 1
        self._release.set()


def make_speaker_deps(
    monkeypatch: pytest.MonkeyPatch,
    *,
    model: FakeTTSModel | None = None,
    device: Any | None = None,
    for_tts: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    fake_model = model or FakeTTSModel()
    fake_device = device or AutoAudio()
    threads: list[int] = []
    silero_calls: list[tuple[str, str]] = []
    fake_torch = types.ModuleType("torch")
    fake_torch.set_num_threads = threads.append  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    fake_silero = types.ModuleType("silero")

    def fake_silero_tts(language: str, speaker: str) -> tuple[FakeTTSModel, None]:
        silero_calls.append((language, speaker))
        return fake_model, None

    fake_silero.silero_tts = fake_silero_tts  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "silero", fake_silero)
    prep_calls: list[str] = []

    def default_for_tts(text: str) -> str:
        prep_calls.append(text)
        fake_model.events.append(f"for_tts:{text}")
        return f"речь {text}"

    set_fake_module(monkeypatch, "jarvis.speech_text", for_tts=for_tts or default_for_tts)
    monkeypatch.setattr(tts.sd, "play", fake_device.play)
    monkeypatch.setattr(tts.sd, "wait", fake_device.wait)
    monkeypatch.setattr(tts.sd, "stop", fake_device.stop)
    return {
        "model": fake_model,
        "device": fake_device,
        "threads": threads,
        "silero_calls": silero_calls,
        "prep_calls": prep_calls,
    }


def test_speaker_warmup_and_nonblocking_say(monkeypatch: pytest.MonkeyPatch) -> None:
    model = FakeTTSModel()
    model.gate = threading.Event()
    deps = make_speaker_deps(monkeypatch, model=model)
    speaker = tts.Speaker("xenia")
    try:
        assert deps["threads"] == [4]
        assert deps["silero_calls"] == [("ru", "v5_5_ru")]
        assert model.calls[0]["text"] == tts.WARMUP_TEXT
        assert model.calls[0]["speaker"] == "xenia"
        assert model.calls[0]["sample_rate"] == 48000
        assert not deps["device"].played

        start = time.monotonic()
        speaker.say("Открой Discord.")
        elapsed = time.monotonic() - start
        assert elapsed < 0.5  # say() не ждёт синтеза

        model.gate.set()
        assert wait_until(lambda: len(deps["device"].played) == 1)
        assert deps["prep_calls"] == ["Открой Discord."]
        assert model.events == [
            f"tts:{tts.WARMUP_TEXT}",
            "for_tts:Открой Discord.",
            "tts:речь Открой Discord.",
        ]
        played_audio, rate = deps["device"].played[0]
        assert rate == 48000
        assert played_audio.dtype == np.float32
        assert played_audio.shape == (4800,)
    finally:
        speaker.shutdown()
    assert not speaker._thread.is_alive()


def test_speaker_stop_interrupts_and_clears_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    device = ManualAudio()
    deps = make_speaker_deps(monkeypatch, device=device)
    model: FakeTTSModel = deps["model"]
    speaker = tts.Speaker("eugene")
    try:
        speaker.say("Первый")
        assert device.play_started.wait(2.0)
        assert wait_until(lambda: device.waiting.is_set())
        speaker.say("Второй")
        speaker.say("Третий")
        speaker.stop()
        assert device.stops >= 1
        time.sleep(0.2)
        spoken = [c["text"] for c in model.calls if c["text"] != tts.WARMUP_TEXT]
        assert spoken == ["речь Первый"]
        assert len(device.played) == 1
    finally:
        speaker.shutdown()


def test_speaker_synthesis_error_logged_and_thread_survives(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    model = FakeTTSModel()
    model.fail_on = "плохо"
    deps = make_speaker_deps(monkeypatch, model=model)
    speaker = tts.Speaker("eugene")
    try:
        with caplog.at_level(logging.ERROR, logger="jarvis.tts"):
            speaker.say("плохо")
            speaker.say("хорошо")
            assert wait_until(lambda: len(deps["device"].played) == 1)
        assert "Ошибка синтеза речи" in caplog.text
        assert speaker._thread.is_alive()
        assert deps["device"].played[0][0].shape == (4800,)
    finally:
        speaker.shutdown()


def test_speaker_ignores_empty_text_and_closed_speaker(monkeypatch: pytest.MonkeyPatch) -> None:
    deps = make_speaker_deps(monkeypatch)
    speaker = tts.Speaker("eugene")
    speaker.say("   ")
    time.sleep(0.1)
    assert len(deps["model"].calls) == 1  # только прогрев
    speaker.shutdown()
    speaker.say("После закрытия")
    time.sleep(0.1)
    assert len(deps["model"].calls) == 1
    assert deps["device"].played == []


def test_speaker_synthesize_returns_audio_without_playing(monkeypatch: pytest.MonkeyPatch) -> None:
    deps = make_speaker_deps(monkeypatch)
    speaker = tts.Speaker("eugene")
    try:
        data = speaker.synthesize("Проверка связи", sample_rate=48000)
        assert data.shape == (4800,)
        assert data.dtype == np.float32
        assert deps["device"].played == []
        assert deps["prep_calls"] == ["Проверка связи"]
    finally:
        speaker.shutdown()


# ---------------------------------------------------------------------------
# Assistant и app.py
# ---------------------------------------------------------------------------


def test_handle_executes_calls_and_joins_speech(
    monkeypatch: pytest.MonkeyPatch, assistants: Any
) -> None:
    calls_text: list[str] = []

    def fake_parse(text: str) -> list[Call]:
        calls_text.append(text)
        return [Call("open_app", {"name": "Discord"}), Call("volume_change", {"delta": 10})]

    set_fake_module(monkeypatch, "jarvis.parser", parse=fake_parse)
    registry, tool_calls = make_registry(
        [
            ("open_app", ["name"], lambda name: Result(True, "Открываю Discord.")),
            ("volume_change", ["delta"], lambda delta: Result(True, "Громкость 50%.")),
        ]
    )
    states: list[tuple[str, str]] = []
    speaker = FakeSpeaker()
    assistant = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=FakeRecorder(),
        recognizer=FakeRecognizer(),
        speaker=speaker,
        registry=registry,
    )
    reply = assistant.handle("Открой Discord и сделай громче")
    assert reply == "Открываю Discord. Громкость 50%."
    assert calls_text == ["Открой Discord и сделай громче"]
    assert tool_calls == [("open_app", {"name": "Discord"}), ("volume_change", {"delta": 10})]
    assert states[-1] == ("shown", reply)
    assert speaker.said == []  # результат и так видно и слышно


def test_handle_parse_none_says_understood_nothing(
    monkeypatch: pytest.MonkeyPatch, assistants: Any
) -> None:
    set_fake_module(monkeypatch, "jarvis.parser", parse=lambda text: None)
    registry, tool_calls = make_registry(
        [("open_app", ["name"], lambda name: Result(True, "Не должно выполниться."))]
    )
    states: list[tuple[str, str]] = []
    speaker = FakeSpeaker()
    assistant = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=FakeRecorder(),
        recognizer=FakeRecognizer(),
        speaker=speaker,
        registry=registry,
    )
    assert assistant.handle("что-то непонятное") == "Не понял команду."
    assert tool_calls == []
    assert states == [("done", "Не понял команду.")]
    assert speaker.said == ["Не понял команду."]


def test_handle_empty_text_is_error_without_speech(
    monkeypatch: pytest.MonkeyPatch, assistants: Any
) -> None:
    def fail_parse(text: str) -> Any:
        raise AssertionError("parse не должен вызываться для пустого текста")

    set_fake_module(monkeypatch, "jarvis.parser", parse=fail_parse)
    states: list[tuple[str, str]] = []
    speaker = FakeSpeaker()
    assistant = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=FakeRecorder(),
        recognizer=FakeRecognizer(),
        speaker=speaker,
        registry=Registry(),
    )
    assert assistant.handle("   ") == ""
    assert states == [("error", "Не расслышал.")]
    assert speaker.said == []


def test_handle_stops_on_first_error(monkeypatch: pytest.MonkeyPatch, assistants: Any) -> None:
    set_fake_module(
        monkeypatch,
        "jarvis.parser",
        parse=lambda text: [
            Call("a", {}),
            Call("b", {}),
            Call("c", {}),
        ],
    )
    registry, tool_calls = make_registry(
        [
            ("a", [], lambda: Result(True, "Первый.")),
            ("b", [], lambda: Result(False, "Не вышло.")),
            ("c", [], lambda: Result(True, "Третий.")),
        ]
    )
    states: list[tuple[str, str]] = []
    speaker = FakeSpeaker()
    assistant = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=FakeRecorder(),
        recognizer=FakeRecognizer(),
        speaker=speaker,
        registry=registry,
    )
    assert assistant.handle("три команды") == "Первый. Не вышло."
    assert [name for name, _ in tool_calls] == ["a", "b"]
    assert states == [("done", "Первый. Не вышло.")]
    assert speaker.said == ["Первый. Не вышло."]


def test_handle_empty_speech_hides_window(monkeypatch: pytest.MonkeyPatch, assistants: Any) -> None:
    set_fake_module(monkeypatch, "jarvis.parser", parse=lambda text: [Call("media", {})])
    registry, _ = make_registry([("media", [], lambda: Result(True, ""))])
    states: list[tuple[str, str]] = []
    speaker = FakeSpeaker()
    assistant = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=FakeRecorder(),
        recognizer=FakeRecognizer(),
        speaker=speaker,
        registry=registry,
    )
    assert assistant.handle("пауза") == ""
    assert states == [("idle", "")]
    assert speaker.said == []


def test_handle_parse_exception_shows_error(
    monkeypatch: pytest.MonkeyPatch, assistants: Any
) -> None:
    def broken_parse(text: str) -> Any:
        raise RuntimeError("сломанный парсер")

    set_fake_module(monkeypatch, "jarvis.parser", parse=broken_parse)
    states: list[tuple[str, str]] = []
    speaker = FakeSpeaker()
    assistant = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=FakeRecorder(),
        recognizer=FakeRecognizer(),
        speaker=speaker,
        registry=Registry(),
    )
    assert assistant.handle("привет") == ""
    assert states == [("error", "Не смог разобрать команду.")]
    assert speaker.said == []


def test_speak_toggle(monkeypatch: pytest.MonkeyPatch, assistants: Any) -> None:
    set_fake_module(monkeypatch, "jarvis.parser", parse=lambda text: None)
    cfg = Config(speak=False)
    speaker = FakeSpeaker()
    assistant = assistants(
        cfg,
        lambda state, text: None,
        recorder=FakeRecorder(),
        recognizer=FakeRecognizer(),
        speaker=speaker,
        registry=Registry(),
    )
    assistant.handle("неважно")
    assert speaker.said == []
    assistant.set_speak(True)
    assistant.handle("неважно")
    assert speaker.said == ["Не понял команду."]
    speaker.said.clear()
    assistant.set_speak(False)
    assert speaker.stop_calls >= 1
    assistant.handle("неважно")
    assert speaker.said == []


def test_hotkey_press_release_processes_recording(
    monkeypatch: pytest.MonkeyPatch, assistants: Any
) -> None:
    samples = np.full(1600, 0.3, dtype=np.float32)
    set_fake_module(monkeypatch, "jarvis.parser", parse=lambda text: [Call("ping", {})])
    registry, _ = make_registry([("ping", [], lambda: Result(True, "Понг."))])
    states: list[tuple[str, str]] = []
    speaker = FakeSpeaker()
    recorder = FakeRecorder()
    recorder.samples = samples
    recognizer = FakeRecognizer()
    recognizer.result = "пинг"
    assistant = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=recorder,
        recognizer=recognizer,
        speaker=speaker,
        registry=registry,
    )
    assistant.on_press()
    assert speaker.stop_calls == 1  # речь прервана сразу при нажатии
    assert recorder.started == 1
    assert states[-1] == ("listening", "Слушаю...")
    assert not recognizer.seen

    assistant.on_release()
    assert recorder.stopped == 1
    assert wait_until(lambda: ("done", "Понг.") in states)
    assert len(recognizer.seen) == 1
    assert np.array_equal(recognizer.seen[0], samples)
    assert states == [
        ("listening", "Слушаю..."),
        ("thinking", "Думаю..."),
        ("done", "Понг."),
    ]
    assert speaker.said == ["Понг."]


def test_press_before_models_loaded_says_loading(assistants: Any) -> None:
    states: list[tuple[str, str]] = []
    recorder = FakeRecorder()
    speaker = FakeSpeaker()
    assistant = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=recorder,
        recognizer=None,
        speaker=None,
        registry=Registry(),
        ready=False,
    )
    assistant.on_press()
    assert states == [("error", "Ещё загружаюсь")]
    assert recorder.started == 0

    assistant.set_load_error("Не удалось загрузить модели: нет интернета")
    assistant.on_press()
    assert states[-1] == ("error", "Не удалось загрузить модели: нет интернета")
    assert recorder.started == 0
    assistant.on_release()  # без записи ничего не происходит
    assert recorder.stopped == 0
    assert speaker.stop_calls == 0


def test_microphone_error_on_press_is_shown(assistants: Any) -> None:
    states: list[tuple[str, str]] = []
    recorder = FakeRecorder()
    recorder.start_error = audio.MicrophoneError("Микрофон «USB» не найден.")
    speaker = FakeSpeaker()
    assistant = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=recorder,
        recognizer=FakeRecognizer(),
        speaker=speaker,
        registry=Registry(),
    )
    assistant.on_press()
    assert states == [("error", "Микрофон «USB» не найден.")]
    assistant.on_release()
    assert recorder.stopped == 0
    assert speaker.stop_calls == 1


def test_empty_recognition_gives_error_without_speech(
    monkeypatch: pytest.MonkeyPatch, assistants: Any
) -> None:
    def fail_parse(text: str) -> Any:
        raise AssertionError("parse не должен вызываться")

    set_fake_module(monkeypatch, "jarvis.parser", parse=fail_parse)
    states: list[tuple[str, str]] = []
    speaker = FakeSpeaker()
    recognizer = FakeRecognizer()
    recognizer.result = ""
    assistant = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=FakeRecorder(),
        recognizer=recognizer,
        speaker=speaker,
        registry=Registry(),
    )
    assistant.on_press()
    assistant.on_release()
    assert wait_until(lambda: ("error", "Не расслышал.") in states)
    assert speaker.said == []
    assert states[-1] == ("error", "Не расслышал.")


def test_recognized_text_logged_only_at_debug(
    monkeypatch: pytest.MonkeyPatch,
    assistants: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "секретная личная фраза"
    set_fake_module(monkeypatch, "jarvis.parser", parse=lambda text: None)
    recognizer = FakeRecognizer()
    recognizer.result = secret
    states: list[tuple[str, str]] = []
    assistant = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=FakeRecorder(),
        recognizer=recognizer,
        speaker=FakeSpeaker(),
        registry=Registry(),
    )
    with caplog.at_level(logging.INFO, logger="jarvis.app"):
        assistant.on_press()
        assistant.on_release()
        assert wait_until(lambda: ("done", "Не понял команду.") in states)
    assert secret not in caplog.text

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="jarvis.app"):
        assistant.on_press()
        assistant.on_release()
        assert wait_until(lambda: states.count(("done", "Не понял команду.")) == 2)
    assert secret in caplog.text


def test_load_models_sets_ready_and_cleans_up_on_error(
    monkeypatch: pytest.MonkeyPatch, assistants: Any
) -> None:
    created: dict[str, Any] = {}
    speaker = FakeSpeaker()
    recognizer = FakeRecognizer()

    def fake_speaker_cls(voice: str) -> FakeSpeaker:
        created["voice"] = voice
        created["speaker"] = speaker
        return speaker

    def fake_recognizer_cls(model: str, quantization: str) -> FakeRecognizer:
        created["model"] = model
        created["quantization"] = quantization
        created["recognizer"] = recognizer
        return recognizer

    monkeypatch.setattr(app, "Speaker", fake_speaker_cls)
    monkeypatch.setattr(app, "Recognizer", fake_recognizer_cls)
    recorder = FakeRecorder()
    states: list[tuple[str, str]] = []
    cfg = Config(voice="baya", stt_model="gigaam-v4-e2e-rnnt", stt_quantization="int8")
    assistant = assistants(
        cfg,
        lambda state, text: states.append((state, text)),
        recorder=recorder,
        registry=Registry(),
        ready=False,
    )
    assistant.load_models()
    assert created["voice"] == "baya"
    assert (created["model"], created["quantization"]) == ("gigaam-v4-e2e-rnnt", "int8")
    assert assistant._ready is True
    assistant.on_press()
    assert recorder.started == 1
    assert speaker.stop_calls == 1
    assistant.on_release()

    # Ошибка загрузки: созданная озвучка закрывается, готовность не включается.
    failed_speaker = FakeSpeaker()

    def broken_recognizer(model: str, quantization: str) -> Any:
        raise RuntimeError("модель не загрузилась")

    monkeypatch.setattr(app, "Speaker", lambda voice: failed_speaker)
    monkeypatch.setattr(app, "Recognizer", broken_recognizer)
    broken = assistants(
        Config(),
        lambda state, text: states.append((state, text)),
        recorder=FakeRecorder(),
        registry=Registry(),
        ready=False,
    )
    with pytest.raises(RuntimeError, match="модель не загрузилась"):
        broken.load_models()
    assert failed_speaker.shutdown_calls == 1
    assert broken._ready is False


def test_register_all_wiring_and_say(
    monkeypatch: pytest.MonkeyPatch, assistants: Any, tmp_path: Path
) -> None:
    recorded: dict[str, Any] = {}

    def fake_register_all(
        registry: Registry,
        say: Callable[[str], None],
        screenshots_dir: Path,
        aliases: dict[str, str] | None,
        **_: Any,
    ) -> None:
        recorded.update(registry=registry, say=say, screenshots_dir=screenshots_dir, aliases=aliases)
        registry.add(
            Tool(
                name="ping",
                description="тест",
                parameters={"type": "object", "properties": {}},
                func=lambda: Result(True, "Понг."),
            )
        )

    set_fake_module(monkeypatch, "jarvis.actions", register_all=fake_register_all)
    set_fake_module(monkeypatch, "jarvis.parser", parse=lambda text: [Call("ping", {})])
    speaker = FakeSpeaker()
    shots = tmp_path / "shots"
    cfg = Config(
        screenshots_dir=str(shots),
        aliases={"блокнот": "Notepad"},
    )
    states: list[tuple[str, str]] = []
    assistant = assistants(
        cfg,
        lambda state, text: states.append((state, text)),
        recorder=FakeRecorder(),
        recognizer=FakeRecognizer(),
        speaker=speaker,
    )
    assert isinstance(recorded["registry"], Registry)
    assert recorded["screenshots_dir"] == shots
    assert recorded["aliases"] == {"блокнот": "Notepad"}
    recorded["say"]("Привет")
    assert speaker.said == ["Привет"]
    assert assistant.handle("пинг") == "Понг."
    assert states == [("done", "Привет"), ("done", "Понг.")]


def test_shutdown_stops_recording_and_worker() -> None:
    speaker = FakeSpeaker()
    recorder = FakeRecorder()
    assistant = app.Assistant(
        Config(),
        lambda state, text: None,
        recorder=recorder,
        recognizer=FakeRecognizer(),
        speaker=speaker,
        registry=Registry(),
    )
    assistant.on_press()
    assistant.shutdown()
    assert recorder.stopped == 1
    assert speaker.shutdown_calls == 1
    assert not assistant._worker.is_alive()
    # Повторное завершение безопасно.
    assistant.shutdown()
    assert speaker.shutdown_calls == 1


# ---------------------------------------------------------------------------
# run_text, run_check, configure_logging
# ---------------------------------------------------------------------------


def test_run_text_executes_without_models(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_register_all(
        registry: Registry,
        say: Callable[[str], None],
        screenshots_dir: Path,
        aliases: dict[str, str] | None,
        **_: Any,
    ) -> None:
        registry.add(
            Tool(
                name="open_app",
                description="тест",
                parameters={
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                },
                func=lambda name: Result(True, f"Открываю {name}."),
            )
        )

    set_fake_module(monkeypatch, "jarvis.actions", register_all=fake_register_all)
    set_fake_module(
        monkeypatch,
        "jarvis.parser",
        parse=lambda text: [Call("open_app", {"name": "Notepad"})],
    )
    monkeypatch.setattr(app, "load_config", lambda: Config())
    monkeypatch.setattr(app, "Recorder", FakeRecorder)
    monkeypatch.setattr(
        app, "Speaker", lambda *a, **k: (_ for _ in ()).throw(AssertionError("TTS не нужен"))
    )
    monkeypatch.setattr(
        app, "Recognizer", lambda *a, **k: (_ for _ in ()).throw(AssertionError("STT не нужен"))
    )
    monkeypatch.setattr(app.Assistant, "_sure", lambda self, calls: True)  # список программ подменён
    assert app.run_text("открой блокнот") == 0
    assert capsys.readouterr().out == "Открываю Notepad.\n"


def test_run_text_config_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def bad_config() -> Config:
        raise ConfigError("плохой файл")

    monkeypatch.setattr(app, "load_config", bad_config)
    assert app.run_text("привет") == 1
    assert "Ошибка в config.toml" in capsys.readouterr().out


def test_run_check_success_resamples_and_prints(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class CheckSpeaker:
        def __init__(self, voice: str) -> None:
            self.voice = voice
            self.shutdown_called = 0

        def synthesize(self, text: str, sample_rate: int = 48000) -> np.ndarray:
            assert text == "Проверка связи"
            assert sample_rate == 48000
            return np.full(48000, 0.1, dtype=np.float32)

        def shutdown(self) -> None:
            self.shutdown_called += 1

    class CheckRecognizer:
        def __init__(self, model: str, quantization: str) -> None:
            self.model = model
            self.quantization = quantization
            self.seen: list[np.ndarray] = []

        def text(self, samples: np.ndarray) -> str:
            self.seen.append(np.asarray(samples))
            return "Проверка связи"

    speakers: list[CheckSpeaker] = []
    recognizers: list[CheckRecognizer] = []

    def speaker_factory(voice: str) -> CheckSpeaker:
        speaker = CheckSpeaker(voice)
        speakers.append(speaker)
        return speaker

    def recognizer_factory(model: str, quantization: str) -> CheckRecognizer:
        recognizer = CheckRecognizer(model, quantization)
        recognizers.append(recognizer)
        return recognizer

    monkeypatch.setattr(app, "load_config", lambda: Config())
    monkeypatch.setattr(app, "Speaker", speaker_factory)
    monkeypatch.setattr(app, "Recognizer", recognizer_factory)
    assert app.run_check() == 0
    out = capsys.readouterr().out
    assert "Распознано: Проверка связи" in out
    assert "Время:" in out
    assert speakers[0].voice == "eugene"
    assert speakers[0].shutdown_called == 1
    assert (recognizers[0].model, recognizers[0].quantization) == (
        "gigaam-v4-e2e-rnnt",
        "int8",
    )
    assert len(recognizers[0].seen) == 1
    assert recognizers[0].seen[0].shape == (16000,)
    assert recognizers[0].seen[0].dtype == np.float32


def test_run_check_empty_text_and_exception_return_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class EmptySpeaker:
        def __init__(self, voice: str) -> None:
            pass

        def synthesize(self, text: str, sample_rate: int = 48000) -> np.ndarray:
            return np.ones(4800, dtype=np.float32) * 0.1

        def shutdown(self) -> None:
            pass

    class EmptyRecognizer:
        def __init__(self, model: str, quantization: str) -> None:
            pass

        def text(self, samples: np.ndarray) -> str:
            return ""

    monkeypatch.setattr(app, "load_config", lambda: Config())
    monkeypatch.setattr(app, "Speaker", EmptySpeaker)
    monkeypatch.setattr(app, "Recognizer", EmptyRecognizer)
    assert app.run_check() == 1
    assert "Распознано:" in capsys.readouterr().out

    def broken_speaker(voice: str) -> Any:
        raise RuntimeError("нет модели")

    monkeypatch.setattr(app, "Speaker", broken_speaker)
    assert app.run_check() == 1
    assert "Ошибка проверки" in capsys.readouterr().out


def test_configure_logging_rotates_and_filters_debug(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_dir = tmp_path / "logs"
    log_file = log_dir / "jarvis.log"
    monkeypatch.setattr(app, "LOG_DIR", log_dir)
    monkeypatch.setattr(app, "LOG_FILE", log_file)
    root = logging.getLogger()
    old_level = root.level
    try:
        app.configure_logging()
        app.configure_logging()
        handlers = [h for h in root.handlers if getattr(h, "_jarvis_handler", False)]
        assert len(handlers) == 1
        handler = handlers[0]
        assert isinstance(handler, RotatingFileHandler)
        assert handler.maxBytes == 1024 * 1024
        assert handler.backupCount == 3
        test_logger = logging.getLogger("jarvis.test")
        test_logger.info("информационное сообщение")
        test_logger.debug("отладочное сообщение")
        handler.flush()
        content = log_file.read_text(encoding="utf-8")
        assert "информационное сообщение" in content
        assert "отладочное сообщение" not in content
    finally:
        for handler in list(root.handlers):
            if getattr(handler, "_jarvis_handler", False):
                root.removeHandler(handler)
                handler.close()
        root.setLevel(old_level)
