"""Отзыв на имя без клавиши: постоянный микрофон и нарезка речи на фразы.

Пока функция включена, микрофон открыт, звук живёт только в памяти (на диск
не пишется). Речь режется на фразы, каждая распознаётся локально, а фраза
без имени сразу забывается: в журнал попадают только события, не тексты.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections import deque
from typing import Any, Callable

import numpy as np
import sounddevice as sd

from jarvis import journal
from jarvis.audio import MicrophoneError, TARGET_RATE, resample_mono
from jarvis.names import find_address

log = logging.getLogger(__name__)

# --- SpeechCutter: нарезка потока на фразы ---
FRAME_MS = 30
FRAME_SAMPLES = int(TARGET_RATE * FRAME_MS / 1000)  # 480 кадров 30 мс
FRAME_SEC = FRAME_MS / 1000.0
MIN_RMS = 0.006  # порог в тишине, когда шумового фона ещё нет
NOISE_PERCENTILE = 20  # низкий процентиль истории = шумовой фон
NOISE_FRAMES = 100  # ~3 с истории тишины (фон обновляется медленно)
SPEECH_FRAMES_ON = 3  # кадров подряд выше порога, чтобы начать фразу
END_SILENCE_FRAMES = 24  # конец фразы: 0.7 с тишины (24 × 0.03 = 0.72)
PRE_FRAMES = 10  # запас 0.3 с до начала фразы
MIN_PHRASE_SEC = 0.25  # короче — отбросить
MAX_PHRASE_FRAMES = 500  # 15 с — обрезать принудительно

# --- split_wake ---
_FILLERS = ("эй", "слушай", "ну", "окей", "привет")  # слова-паразиты перед именем
_FILLER_PREFIX = re.compile(
    r"^(?:[\s,.!?;:\-—–]*(?:" + "|".join(_FILLERS) + r")\b[\s,.!?;:\-—–]*)*$"
)
MAX_END_WORDS = 6  # имя в конце принимается только в короткой фразе

# --- WakeListener ---
MAX_PHRASES = 4  # очередь фраз: старые выбрасываем
ANSWER_SECONDS = 6.0  # ждём ответ после «только имя»
REOPEN_SECONDS = 5.0  # переоткрытие пропавшего микрофона
JOIN_SECONDS = 2.0  # stop() столько ждёт потоки
LOOP_SECONDS = 0.05  # период потока распознавания


class SpeechCutter:
    """Режет непрерывный поток 16 кГц на фразы. Чистая логика: без потоков и устройств."""

    def __init__(self) -> None:
        self._carry = np.zeros(0, dtype=np.float32)  # остаток кадра между вызовами
        self._history: list[float] = []  # RMS недавней тишины
        self._floor = 0.0  # шумовой фон
        self._speaking = False
        self._above = 0  # кадров подряд выше порога (ещё не фраза)
        self._pending: list[np.ndarray] = []  # эти кадры ждут подтверждения
        self._preroll: deque[np.ndarray] = deque(maxlen=PRE_FRAMES)
        self._buffer: list[np.ndarray] = []  # текущая фраза
        self._pre_len = 0  # кадров запаса в начале буфера
        self._frames = 0  # кадров речи после начала фразы
        self._silence = 0  # кадров тишины подряд в конце фразы
        self._cut: int | None = None  # где началась финальная тишина

    @property
    def speaking(self) -> bool:
        return self._speaking

    def reset(self) -> None:
        """Забывает всё накопленное (пауза, новая сессия)."""
        self.__init__()

    def feed(self, chunk: np.ndarray) -> list[np.ndarray]:
        """Кусок потока 16 кГц → законченные фразы этого куска."""
        data = np.asarray(chunk, dtype=np.float32).reshape(-1)
        if data.size == 0:
            return []
        buf = np.concatenate([self._carry, data]) if self._carry.size else data
        phrases: list[np.ndarray] = []
        pos = 0
        while pos + FRAME_SAMPLES <= buf.size:
            phrase = self._on_frame(buf[pos:pos + FRAME_SAMPLES])
            pos += FRAME_SAMPLES
            if phrase is not None:
                phrases.append(phrase)
        # Хвост меньше кадра остаётся до следующего вызова — кадры не рвутся.
        self._carry = np.ascontiguousarray(buf[pos:])
        return phrases

    def _on_frame(self, frame: np.ndarray) -> np.ndarray | None:
        rms = float(np.sqrt(np.mean(np.square(frame))))
        threshold = max(MIN_RMS, self._floor * 3.0)
        if not self._speaking:
            # Вне речи любые кадры обновляют шумовой фон: он учится на тишине.
            self._note(rms)
            if rms > threshold:
                self._above += 1
                self._pending.append(frame)
                if self._above >= SPEECH_FRAMES_ON:
                    return self._begin()
            else:
                if self._above:
                    # Всплеск не подтвердился: кадры возвращаются в запас.
                    self._preroll.extend(self._pending)
                    self._pending = []
                    self._above = 0
                self._preroll.append(frame)
            return None
        self._buffer.append(frame)
        self._frames += 1
        if rms > threshold:
            self._silence = 0
            self._cut = None
        else:
            self._note(rms)  # пауза внутри фразы — это тишина
            if self._cut is None:
                self._cut = len(self._buffer) - 1
            self._silence += 1
        if self._silence >= END_SILENCE_FRAMES:
            return self._finish(self._cut if self._cut is not None else len(self._buffer))
        if self._frames >= MAX_PHRASE_FRAMES:
            return self._finish(len(self._buffer))  # длиннее 15 с — обрезаем
        return None

    def _note(self, rms: float) -> None:
        """Тишина попадает в историю: фон — низкий процентиль за ~3 с."""
        self._history.append(rms)
        if len(self._history) > NOISE_FRAMES:
            del self._history[: len(self._history) - NOISE_FRAMES]
        self._floor = float(np.percentile(self._history, NOISE_PERCENTILE))

    def _begin(self) -> None:
        """Фраза началась: запас 0.3 с + подтверждённые кадры речи."""
        self._pre_len = len(self._preroll)
        self._buffer = [*self._preroll, *self._pending]
        self._frames = len(self._pending)
        self._pending = []
        self._above = 0
        self._preroll.clear()
        self._speaking = True
        self._silence = 0
        self._cut = None

    def _finish(self, cut: int) -> np.ndarray | None:
        """Обрезает фразу по cut; короче 0.25 с — отбрасывает."""
        phrase = np.concatenate(self._buffer[:cut]) if cut > 0 else None
        tail = self._buffer[cut:]  # финальная тишина — в запас следующей фразы
        speech_frames = max(0, cut - self._pre_len)
        self._speaking = False
        self._buffer = []
        self._frames = 0
        self._silence = 0
        self._cut = None
        self._above = 0
        self._pending = []
        self._preroll = deque(tail[-PRE_FRAMES:], maxlen=PRE_FRAMES)
        if phrase is None or speech_frames * FRAME_SEC < MIN_PHRASE_SEC:
            return None
        return np.ascontiguousarray(phrase, dtype=np.float32)


def _normalized(text: str) -> tuple[str, str]:
    """Нормализованный текст и тот же текст для срезов: позиции совпадают."""
    norm = text.lower().replace("ё", "е")
    if len(norm) != len(text):
        return norm, norm  # редкий символ меняет длину — работаем по нормализованному
    return norm, text


def _rest(text: str, start: int, end: int) -> str:
    """Фраза без имени и знаков, в исходном регистре; возможно пустая."""
    rest = text[:start] + text[end:]
    rest = re.sub(r"[^\w\s-]", " ", rest)
    return " ".join(rest.split())


def _word_count(norm: str) -> int:
    return len(re.findall(r"[^\W\d_]+", norm))


def split_wake(text: str) -> str | None:
    """Остаток фразы после обращения; None — фраза не к помощнику.

    Имя должно стоять в начале (допустимы слова-паразиты перед ним) либо в конце
    короткой фразы: «погромче, Джарвис». Имя в середине длинной фразы — не обращение.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    norm, source = _normalized(text)
    spans = find_address(norm)
    if not spans:
        return None
    start, end = spans[0]
    if _FILLER_PREFIX.match(norm[:start]):
        return _rest(source, start, end)
    if not re.search(r"\w", norm[end:]) and _word_count(norm) <= MAX_END_WORDS:
        return _rest(source, start, end)
    return None


def _anywhere_rest(text: str) -> str | None:
    """Остаток без первого имени в любом месте фразы; None, если имени нет."""
    norm, source = _normalized(text)
    spans = find_address(norm)
    if not spans:
        return None
    start, end = spans[0]
    return _rest(source, start, end)


class WakeListener:
    """Слушает имя в непрерывном потоке: фразы без имени сразу забываются."""

    def __init__(
        self,
        recognizer_text: Callable[[np.ndarray], str],
        on_command: Callable[[str], None],
        on_name: Callable[[], None],
        on_timeout: Callable[[], None],
        microphone: str = "",
        open_stream: Callable | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._recognizer = recognizer_text
        self._on_command = on_command
        self._on_name = on_name
        self._on_timeout = on_timeout
        self._microphone = (microphone or "").strip()
        self._open: Callable = open_stream or self._open_default
        self._clock = clock
        self._state = threading.RLock()  # флаги и поток микрофона
        self._audio = threading.Lock()  # резак и очередь фраз
        self._cutter = SpeechCutter()
        self._phrases: queue.Queue[np.ndarray] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._running = False
        self._paused = False
        self._opening = False
        self._stream: Any = None
        self._stale: Any = None  # неработающий поток, его закроет распознающий
        self._rate = TARGET_RATE
        self._lost = False
        self._next_reopen = 0.0
        # Пауза/стоп меняют сессию: незакрытое открытие из старой не назначается.
        self._epoch = 0
        self._answer_until: float | None = None
        self._answer_cb: Callable[[str], None] | None = None

    @property
    def running(self) -> bool:
        """Слушает ли сейчас (на паузе — тоже да: это не стоп)."""
        with self._state:
            return self._running

    def start(self) -> None:
        """Открывает микрофон и поток распознавания. Нет микрофона: MicrophoneError."""
        with self._state:
            if self._running or self._opening:
                return
            self._opening = True
        with self._audio:  # старое накопленное убираем до нового звука
            self._cutter.reset()
            self._drain()
        try:
            stream = self._open(self._on_audio)
        except Exception:
            with self._state:
                self._opening = False
            raise
        with self._state:
            self._opening = False
            self._stop.clear()
            self._stream = stream
            self._rate = _stream_rate(stream)
            self._running = True
            self._paused = False
            self._lost = False
            thread = threading.Thread(target=self._recognize_loop, name="jarvis-wake", daemon=True)
            self._thread = thread
        thread.start()
        journal.write("слушатель", "слушаю")

    def stop(self) -> None:
        """Закрывает микрофон и завершает потоки не дольше чем за 2 с."""
        with self._state:
            if not self._running and self._thread is None:
                return
            self._running = False
            self._paused = False
            self._stop.set()
            self._epoch += 1
            stream, self._stream = self._stream, None
            stale, self._stale = self._stale, None
            thread = self._thread
            self._answer_until = None
        with self._audio:
            self._cutter.reset()
            self._drain()
        _close_quiet(stream)
        _close_quiet(stale)
        if thread is not None and thread.is_alive():
            thread.join(timeout=JOIN_SECONDS)
            if thread.is_alive():
                log.warning("Поток распознавания не завершился за %s с", JOIN_SECONDS)
        with self._state:
            if self._thread is thread and not thread.is_alive():
                self._thread = None
        journal.write("слушатель", "стоп")

    def pause(self) -> None:
        """Закрывает микрофон и забывает накопленное (во время записи по клавише)."""
        with self._state:
            if not self._running or self._paused:
                return
            self._paused = True
            self._epoch += 1
            stream, self._stream = self._stream, None
            self._answer_until = None
        with self._audio:
            self._cutter.reset()
            self._drain()
        _close_quiet(stream)
        journal.write("слушатель", "пауза")

    def resume(self) -> None:
        """Открывает микрофон снова после pause()."""
        with self._state:
            if not self._running or not self._paused:
                return
            self._paused = False
            self._epoch += 1
            have = self._stream is not None
        if have or self._reopen():
            journal.write("слушатель", "слушаю")

    def expect_answer(self, callback: Callable[[str], None] | None) -> None:
        """Пока задан, отвечает только фраза с именем: чужое «да» из видео — мимо."""
        with self._state:
            self._answer_cb = callback
            if callback is not None:
                self._answer_until = None  # вопрос берёт ожидание ответа на себя

    # --- поток распознавания ---

    def _recognize_loop(self) -> None:
        """Единственный поток: распознаёт фразы, зовёт обработчики, чинит микрофон."""
        while not self._stop.is_set():
            try:
                phrase = self._phrases.get(timeout=LOOP_SECONDS)
            except queue.Empty:
                phrase = None
            try:
                self._expire_answer()
                if phrase is not None:
                    self._recognize(phrase)
                self._maintain()
            except Exception:
                log.exception("Ошибка потока распознавания")

    def _recognize(self, phrase: np.ndarray) -> None:
        try:
            text = (self._recognizer(phrase) or "").strip()
        except Exception:
            log.exception("Ошибка распознавания фразы")
            return
        if text:
            self._handle(text)

    def _handle(self, text: str) -> None:
        """Имя ведёт к команде; фраза без имени сразу забывается и не пишется."""
        with self._state:
            answer_cb = self._answer_cb
        if answer_cb is not None:
            # Ответ на вопрос: имя в любом месте, без имени — чужая речь.
            rest = _anywhere_rest(text)
            if rest is not None:
                self._call(answer_cb, rest)
            return
        with self._state:
            until = self._answer_until
            self._answer_until = None
        if until is not None and self._clock() <= until:
            # Ответ в течение 6 с после «только имя»: имя не требуется.
            rest = split_wake(text)
            if rest is None:
                self._call(self._on_command, _rest(text, 0, 0))
            elif rest == "":
                self._name_only()
            else:
                self._call(self._on_command, rest)
            return
        if until is not None:
            self._timed_out()  # фраза пришла уже после срока
        rest = split_wake(text)
        if rest is None:
            return  # без имени — сразу забываем
        if rest == "":
            self._name_only()
            return
        self._call(self._on_command, rest)

    def _expire_answer(self) -> None:
        """Срок ответа прошёл: on_timeout() ровно один раз."""
        with self._state:
            expired = self._answer_until is not None and self._clock() > self._answer_until
            if expired:
                self._answer_until = None
        if expired:
            self._timed_out()

    def _timed_out(self) -> None:
        journal.write("слушатель", "ответ не пришёл")
        self._call(self._on_timeout)

    def _name_only(self) -> None:
        """Только имя: зовём помощника, следующая фраза за 6 с — ответ."""
        with self._state:
            self._answer_until = self._clock() + ANSWER_SECONDS
        journal.write("слушатель", "имя услышано")
        self._call(self._on_name)

    def _call(self, callback: Callable[..., None], *args: Any) -> None:
        """Сбой в обработчике не должен убивать поток распознавания."""
        try:
            callback(*args)
        except Exception:
            log.exception("Ошибка обработчика WakeListener")

    # --- звук ---

    def _on_audio(self, indata: Any, frames: int = 0, time_info: Any = None, status: Any = None) -> None:
        """Callback звука: моно, пересчёт, нарезка. Никакого распознавания и журнала."""
        try:
            if status:
                log.debug("sounddevice status: %s", status)
            with self._state:
                if not self._running or self._paused or self._stop.is_set():
                    return
                rate = self._rate
            data = np.asarray(indata, dtype=np.float32)
            if data.ndim > 1:
                data = data.mean(axis=1)
            data = data.reshape(-1)
            if data.size == 0:
                return
            if rate != TARGET_RATE:
                # Линейный пересчёт совпадает на стыках кусков — щелчков нет.
                data = resample_mono(data, rate, TARGET_RATE)
            with self._audio:
                if self._paused or not self._running:
                    return  # пауза успела начаться — этот кусок не берём
                for phrase in self._cutter.feed(data):
                    self._put(phrase)
        except Exception:
            log.exception("Сбой обработки звука")
            self._mark_lost()

    def _put(self, phrase: np.ndarray) -> None:
        """Очередь не длиннее MAX_PHRASES фраз: старые выбрасываем."""
        while self._phrases.qsize() >= MAX_PHRASES:
            try:
                self._phrases.get_nowait()
            except queue.Empty:
                break
        self._phrases.put_nowait(phrase)

    def _drain(self) -> None:
        while True:
            try:
                self._phrases.get_nowait()
            except queue.Empty:
                return

    # --- микрофон ---

    def _open_default(self, callback: Callable[..., None]) -> Any:
        """Системный микрофон: сначала 16 кГц, иначе родная частота устройства."""
        device = _find_device(self._microphone)
        rates = [TARGET_RATE]
        fallback = _default_rate(device)
        if fallback != TARGET_RATE:
            rates.append(fallback)
        last: Exception | None = None
        for rate in rates:
            stream: Any = None
            try:
                stream = sd.InputStream(
                    device=device,
                    channels=1,
                    samplerate=rate,
                    dtype="float32",
                    callback=callback,
                )
                stream.start()
                return stream
            except Exception as exc:
                last = exc
                _close_quiet(stream)
                log.warning("Микрофон: частота %s Гц не подошла: %s", rate, exc)
        raise MicrophoneError(
            "Не удалось открыть микрофон. Проверьте, что он подключён и не занят другой программой."
        ) from last

    def _reopen(self) -> bool:
        """Открыть микрофон; не вышло — журнал и повтор через 5 с."""
        with self._state:
            was_lost = self._lost
            epoch = self._epoch
        try:
            stream = self._open(self._on_audio)
        except Exception as exc:
            with self._state:
                same_session = self._epoch == epoch
                if same_session:
                    self._lost = True
                    self._next_reopen = self._clock() + REOPEN_SECONDS
            log.warning("Не открыл микрофон: %s", exc)
            if same_session and not was_lost:
                journal.write("слушатель", "микрофон пропал")
            return False
        with self._state:
            if self._epoch == epoch and self._running and not self._paused:
                old, self._stream = self._stream, stream
                stale = None
                self._rate = _stream_rate(stream)
                self._lost = False
            else:
                # Пауза/стоп успели начаться: это открытие уже никому не нужно.
                old, stale = None, stream
        if stale is not None:
            _close_quiet(stale)
            return False
        _close_quiet(old)  # подстраховка: прошлый поток не должен утечь
        with self._audio:  # звук до пропажи — не для новой сессии
            self._cutter.reset()
            self._drain()
        return True

    def _mark_lost(self) -> None:
        """Сбой в callback звука: устройство закроет и переоткроет распознающий."""
        with self._state:
            if not self._running or self._lost:
                return
            if self._stream is not None:
                self._stale = self._stream
                self._stream = None
            self._lost = True
            self._next_reopen = self._clock() + REOPEN_SECONDS
        journal.write("слушатель", "микрофон пропал")

    def _maintain(self) -> None:
        """Пропавшее устройство: закрыть остаток, переоткрыть раз в 5 с."""
        with self._state:
            stale: list[Any] = []
            if self._stale is not None:
                stale.append(self._stale)
                self._stale = None
            lost_now = False
            due = False
            if self._running and not self._paused and not self._stop.is_set():
                stream = self._stream
                if stream is not None and getattr(stream, "active", True) is False:
                    self._stream = None
                    stale.append(stream)
                    self._lost = True
                    self._next_reopen = self._clock() + REOPEN_SECONDS
                    lost_now = True
                due = self._lost and self._stream is None and self._clock() >= self._next_reopen
        for leftover in stale:
            _close_quiet(leftover)
        if lost_now:
            journal.write("слушатель", "микрофон пропал")
        if due and self._reopen():
            journal.write("слушатель", "слушаю")


def _find_device(microphone: str) -> int | None:
    """Устройство ввода по части имени; пустое имя — системное (как в Recorder)."""
    if not microphone:
        return None
    try:
        devices = sd.query_devices()
    except Exception as exc:
        raise MicrophoneError("Не удалось получить список микрофонов.") from exc
    if isinstance(devices, dict):
        devices = [devices]
    needle = microphone.casefold()
    for index, info in enumerate(devices):
        name = str(info.get("name", ""))
        try:
            inputs = int(info.get("max_input_channels", 0))
        except (TypeError, ValueError):
            inputs = 0
        if inputs > 0 and needle in name.casefold():
            return index
    raise MicrophoneError(f"Микрофон «{microphone}» не найден.")


def _default_rate(device: int | None) -> int:
    """Частота выбранного устройства по умолчанию (запасной вариант)."""
    try:
        if device is None:
            selected = sd.default.device
            device = selected[0] if isinstance(selected, (list, tuple)) else selected
        info = sd.query_devices(device, "input")
        rate = int(round(float(info.get("default_samplerate", TARGET_RATE))))
        if rate > 0:
            return rate
    except Exception:
        log.debug("Не удалось узнать частоту микрофона", exc_info=True)
    return 48000


def _stream_rate(stream: Any) -> int:
    try:
        rate = int(getattr(stream, "samplerate", TARGET_RATE))
    except (TypeError, ValueError):
        return TARGET_RATE
    return rate or TARGET_RATE


def _close_quiet(stream: Any) -> None:
    if stream is None:
        return
    for method in ("stop", "close"):
        try:
            getattr(stream, method)()
        except Exception:
            log.debug("Ошибка закрытия потока микрофона", exc_info=True)
