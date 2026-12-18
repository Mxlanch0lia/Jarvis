"""Озвучка через Silero TTS в отдельном потоке."""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Callable

import numpy as np
import sounddevice as sd

log = logging.getLogger(__name__)

SAMPLE_RATE = 48000
WARMUP_TEXT = "Проверка."


class Speaker:
    """Синтезирует и проигрывает речь в собственном потоке через очередь."""

    def __init__(self, voice: str = "eugene") -> None:
        # Начало фразы: (исходный текст, длительность звука в секундах). Для субтитров.
        self.on_phrase: Callable[[str, float], None] | None = None
        self.on_clear: Callable[[], None] | None = None
        self.voice = voice
        self._lock = threading.Lock()
        self._generation = 0
        self._closed = False
        self._active = False  # синтезируется или звучит фраза
        self._queue: queue.Queue[tuple[int, str, bool]] = queue.Queue()
        self._shutdown = threading.Event()

        import torch

        torch.set_num_threads(4)

        from silero import silero_tts

        log.info("Загружаю модель Silero TTS (v5_5_ru, голос %s)", voice)
        self._model: Any = silero_tts(language="ru", speaker="v5_5_ru")[0]

        # Прогрев модели, чтобы первый ответ не задерживался.
        try:
            self._model.apply_tts(text=WARMUP_TEXT, speaker=self.voice, sample_rate=SAMPLE_RATE)
        except Exception:
            log.warning("Не удалось прогреть модель TTS", exc_info=True)

        self._thread = threading.Thread(target=self._run, name="jarvis-tts", daemon=True)
        self._thread.start()

    def say(self, text: str, silent: bool = False) -> None:
        """Ставит текст в очередь и сразу возвращает управление.

        silent: без звука, только субтитры со скоростью чтения.
        """
        if not text or not str(text).strip():
            return
        with self._lock:
            if self._closed:
                return
            generation = self._generation
        self._queue.put((generation, str(text), silent))

    def stop(self) -> bool:
        """Сразу прерывает речь и очищает очередь; True, если было что прерывать."""
        with self._lock:
            was_active = self._active or not self._queue.empty()
            self._generation += 1
            self._clear_queue()
            try:
                sd.stop()
            except Exception:
                log.debug("Ошибка остановки звука", exc_info=True)
        if self.on_clear is not None:
            try:
                self.on_clear()
            except Exception:
                log.exception("Ошибка очистки субтитров")
        return was_active

    def shutdown(self) -> None:
        """Останавливает поток озвучки (для выхода из приложения)."""
        with self._lock:
            self._closed = True
            self._generation += 1
            self._clear_queue()
            try:
                sd.stop()
            except Exception:
                log.debug("Ошибка остановки звука", exc_info=True)
        self._shutdown.set()
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=3.0)
            if self._thread.is_alive():
                log.warning("Поток озвучки не завершился вовремя")

    def synthesize(self, text: str, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
        """Синтезирует текст (после for_tts) в моно float32 без воспроизведения."""
        prepared = self._prepare_text(text)
        if not prepared:
            return np.zeros(0, dtype=np.float32)
        return self._synthesize(prepared, sample_rate)

    def _prepare_text(self, text: str) -> str:
        try:
            from jarvis.speech_text import for_tts
        except ImportError:
            log.warning("jarvis.speech_text недоступен, озвучиваю текст как есть")
            return str(text).strip()
        return str(for_tts(text)).strip()

    def _synthesize(self, text: str, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
        tensor = self._model.apply_tts(text=text, speaker=self.voice, sample_rate=sample_rate)
        if hasattr(tensor, "detach"):
            tensor = tensor.detach()
        if hasattr(tensor, "cpu"):
            tensor = tensor.cpu()
        if hasattr(tensor, "numpy"):
            array = tensor.numpy()
        else:
            array = np.asarray(tensor)
        return np.asarray(array, dtype=np.float32).reshape(-1).copy()

    def _clear_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def _is_current(self, generation: int) -> bool:
        with self._lock:
            return not self._closed and generation == self._generation

    def _run(self) -> None:
        while not self._shutdown.is_set():
            try:
                generation, text, silent = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if not self._is_current(generation):
                continue
            self._active = True
            try:
                if silent:
                    self._show_one(text, generation)
                else:
                    self._speak_one(text, generation)
            finally:
                self._active = False

    def _notify(self, text: str, seconds: float) -> None:
        if self.on_phrase is None or not text:
            return
        try:
            self.on_phrase(text, seconds)
        except Exception:
            log.exception("Ошибка показа субтитров")

    def _show_one(self, text: str, generation: int) -> None:
        """Субтитры без голоса: держим фразу, пока её читают."""
        seconds = max(1.2, len(text) / 15)
        self._notify(text, seconds)
        deadline = time.monotonic() + seconds
        while self._is_current(generation) and time.monotonic() < deadline:
            self._shutdown.wait(0.05)

    def _speak_one(self, text: str, generation: int) -> None:
        try:
            prepared = self._prepare_text(text)
        except Exception:
            log.exception("Ошибка подготовки текста к озвучке")
            return
        if not prepared:
            return
        try:
            audio = self._synthesize(prepared)
        except Exception:
            log.exception("Ошибка синтеза речи")
            return
        if audio.size == 0 or not self._is_current(generation):
            return
        try:
            self._play(audio, generation, text)
        except Exception:
            log.exception("Ошибка воспроизведения речи")

    def _play(self, audio: np.ndarray, generation: int, text: str = "") -> None:
        with self._lock:
            if generation != self._generation or self._closed:
                return
            # sd.play не блокирует, поэтому stop() успевает прервать звук.
            sd.play(audio, samplerate=SAMPLE_RATE)
        self._notify(text, audio.size / SAMPLE_RATE)
        try:
            sd.wait()
        except Exception:
            log.debug("Ошибка ожидания воспроизведения", exc_info=True)
