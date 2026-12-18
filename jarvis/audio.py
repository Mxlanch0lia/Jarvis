"""Запись звука с микрофона (sounddevice) в моно float32 16 кГц."""

from __future__ import annotations

import logging
import threading
from typing import Any

import numpy as np
import sounddevice as sd

log = logging.getLogger(__name__)

TARGET_RATE = 16000
MAX_SECONDS = 30.0


class MicrophoneError(Exception):
    """Не удалось выбрать или открыть микрофон."""


def resample_mono(samples: np.ndarray, src_rate: int, dst_rate: int = TARGET_RATE) -> np.ndarray:
    """Линейный пересчёт моно-сигнала через np.interp (без onnx)."""
    data = np.asarray(samples, dtype=np.float32).reshape(-1)
    if src_rate <= 0 or dst_rate <= 0:
        raise ValueError("Частота дискретизации должна быть положительной.")
    if data.size == 0 or src_rate == dst_rate:
        return data.astype(np.float32, copy=False)
    n_out = max(1, int(round(data.size * dst_rate / src_rate)))
    x_old = np.arange(data.size, dtype=np.float64)
    x_new = np.linspace(0.0, data.size - 1, n_out, dtype=np.float64)
    return np.interp(x_new, x_old, data).astype(np.float32)


class Recorder:
    """Записывает микрофон только пока удерживают горячую клавишу."""

    def __init__(self, microphone: str = "", max_seconds: float = MAX_SECONDS) -> None:
        self._microphone = (microphone or "").strip()
        self._max_seconds = float(max_seconds)
        self._stream: Any = None
        self._rate = TARGET_RATE
        self._chunks: list[np.ndarray] = []
        self._frames = 0
        self._max_frames = 0
        self._active = False
        self._lock = threading.Lock()

    @property
    def is_recording(self) -> bool:
        """Открыт ли сейчас поток микрофона."""
        return self._stream is not None

    def _find_device(self) -> int | None:
        """Ищет устройство ввода по части имени; пустое имя: системный."""
        if not self._microphone:
            return None
        try:
            devices = sd.query_devices()
        except Exception as exc:
            raise MicrophoneError("Не удалось получить список микрофонов.") from exc
        if isinstance(devices, dict):
            devices = [devices]
        needle = self._microphone.casefold()
        for index, info in enumerate(devices):
            name = str(info.get("name", ""))
            try:
                inputs = int(info.get("max_input_channels", 0))
            except (TypeError, ValueError):
                inputs = 0
            if inputs > 0 and needle in name.casefold():
                return index
        raise MicrophoneError(f"Микрофон «{self._microphone}» не найден.")

    def _default_rate(self, device: int | None) -> int:
        """Частота по умолчанию выбранного устройства (для запасного варианта)."""
        try:
            if device is None:
                selected = sd.default.device
                device = selected[0] if isinstance(selected, (list, tuple)) else selected
            info = sd.query_devices(device, "input")
            rate = int(round(float(info.get("default_samplerate", TARGET_RATE))))
            if rate > 0:
                return rate
        except Exception:
            log.debug("Не удалось узнать частоту микрофона по умолчанию", exc_info=True)
        return 48000

    def _callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        """Копит моно-чанки; после 30 секунд лишнее отбрасывает."""
        if status:
            log.debug("sounddevice status: %s", status)
        with self._lock:
            if not self._active or self._frames >= self._max_frames:
                return
            data = np.asarray(indata, dtype=np.float32)
            if data.ndim > 1:
                data = data.mean(axis=1)
            data = data.reshape(-1)
            if data.size == 0:
                return
            remaining = self._max_frames - self._frames
            if data.size > remaining:
                data = data[:remaining]
            self._chunks.append(data.copy())
            self._frames += data.size

    def start(self) -> None:
        """Открывает поток микрофона (сначала 16 кГц, иначе частота устройства)."""
        if self._stream is not None:
            return
        device = self._find_device()
        rates = [TARGET_RATE]
        fallback = self._default_rate(device)
        if fallback != TARGET_RATE:
            rates.append(fallback)

        last_error: Exception | None = None
        for rate in rates:
            stream: Any = None
            try:
                stream = sd.InputStream(
                    device=device,
                    channels=1,
                    samplerate=rate,
                    dtype="float32",
                    callback=self._callback,
                )
                with self._lock:
                    self._chunks = []
                    self._frames = 0
                    self._active = True
                    self._max_frames = max(1, int(self._max_seconds * rate))
                stream.start()
            except Exception as exc:
                last_error = exc
                with self._lock:
                    self._active = False
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        log.debug("Ошибка закрытия потока микрофона", exc_info=True)
                log.warning("Микрофон: частота %s Гц не подошла: %s", rate, exc)
                continue
            self._stream = stream
            self._rate = rate
            log.info("Микрофон открыт на частоте %s Гц", rate)
            return
        raise MicrophoneError(
            "Не удалось открыть микрофон. Проверьте, что он подключён и не занят другой программой."
        ) from last_error

    def stop(self) -> np.ndarray:
        """Закрывает поток и возвращает моно float32 16 кГц (не длиннее 30 с)."""
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                log.debug("Ошибка остановки потока микрофона", exc_info=True)
            try:
                stream.close()
            except Exception:
                log.debug("Ошибка закрытия потока микрофона", exc_info=True)
        with self._lock:
            self._active = False
            chunks = self._chunks
            self._chunks = []
            self._frames = 0
            rate = self._rate
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        mono = np.concatenate(chunks).astype(np.float32, copy=False)
        if rate != TARGET_RATE:
            mono = resample_mono(mono, rate, TARGET_RATE)
        max_samples = int(self._max_seconds * TARGET_RATE)
        if mono.size > max_samples:
            mono = mono[:max_samples]
        return np.ascontiguousarray(mono, dtype=np.float32)
