"""Ядро голосового помощника, точка входа и проверочные режимы."""

from __future__ import annotations

import argparse
import logging
import queue
import re
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable

import numpy as np

from jarvis import journal, policy, trust
from jarvis.audio import MicrophoneError, Recorder, resample_mono
from jarvis.config import PROJECT_ROOT, Config, ConfigError, load_config
from jarvis.core import Registry, Result, Tool
from jarvis.dialog import is_stop, meta_command, stop_asking, yes_or_no
from jarvis.names import get_name
from jarvis.llm.base import Cancelled, LLMError
from jarvis.stt import Recognizer
from jarvis.tts import Speaker

log = logging.getLogger(__name__)

LOG_DIR = PROJECT_ROOT / "logs"
LOG_FILE = LOG_DIR / "jarvis.log"
MUTEX_NAME = "Local\\JarvisAssistantSingleton"
LOG_MAX_BYTES = 1024 * 1024
LOG_BACKUP_COUNT = 3
CONFIRM_TIMEOUT = 20.0
# Если эти команды не сработали (имя расслышано неточно), фразу получает модель.
# Результат и так видно или слышно: ответ показываем, но не произносим.
_SILENT = {"play_youtube", "youtube_video_on_page", "user_tab", "open_app", "open_site", "web_search", "browser_search", "site_search", "window_control", "windows_desktop",
           "volume_set", "volume_change", "mute", "media", "screenshot", "close_app"}
_RETRY_WITH_BRAIN = {"play_youtube", "youtube_video_on_page", "open_app", "open_site", "close_app", "window_control"}


class Assistant:
    """Логика помощника без Qt: состояния, очередь записей, один рабочий поток."""

    def __init__(
        self,
        config: Config,
        on_state: Callable[[str, str], None],
        *,
        recorder: Recorder | None = None,
        recognizer: Recognizer | None = None,
        speaker: Speaker | None = None,
        registry: Registry | None = None,
        ready: bool | None = None,
        brain: Any = None,
    ) -> None:
        self.config = config
        self.on_state = on_state
        self._recorder = recorder if recorder is not None else Recorder(config.microphone)
        self._recognizer = recognizer
        self._speaker = speaker
        if ready is None:
            ready = recognizer is not None and speaker is not None
        self._ready = bool(ready)
        self._load_error = ""
        self._state_lock = threading.Lock()
        self._input_lock = threading.Lock()
        self._recording = False
        self.brain = brain
        self._cancel: threading.Event | None = None  # есть, пока думает модель
        self._confirming = threading.Event()
        self.wake: Any = None  # WakeListener, если включён отзыв на имя
        self._web: Any = None  # браузер Джарвиса, запускается при первом обращении
        self.coder: Any = None  # агент для больших задач с кодом
        self.reminders: Any = None
        self._confirm_prompt = ""
        self._interrupted = False
        self.subtitles = False  # показывать фразы, даже когда голос выключен

        # Запись по клавише или уже распознанный текст, если позвали по имени.
        self._queue: queue.Queue[np.ndarray | str] = queue.Queue()
        self._shutdown = threading.Event()
        self._worker = threading.Thread(
            target=self._worker_loop, name="jarvis-worker", daemon=True
        )
        self._worker.start()

        if registry is None:
            registry = Registry(confirm=self.confirm)
            from jarvis.actions import register_all

            from jarvis.actions.coder import Coder

            self.coder = Coder(self._announce, config.code_agent, config.code_model, config.code_permission)
            from jarvis.actions.reminders import Reminders

            self.reminders = Reminders(self._announce)
            self.reminders.start()  # первая проверка через 10 секунд: успеют загрузиться голос и окно
            self._web = register_all(
                registry, self._announce, config.screenshots_path(), config.aliases or None, coder=self.coder,
                reminders=self.reminders,
            )
        self._registry = registry

    @property
    def registry(self) -> Registry:
        return self._registry

    @property
    def speaker(self) -> Speaker | None:
        return self._speaker

    def load_models(self) -> None:
        """Загружает модели озвучки и распознавания (вызывать в фоновом потоке)."""
        speaker: Speaker | None = None
        try:
            speaker = Speaker(self.config.voice)
            recognizer = Recognizer(self.config.stt_model, self.config.stt_quantization)
        except Exception:
            if speaker is not None:
                try:
                    speaker.shutdown()
                except Exception:
                    log.debug("Ошибка остановки TTS после сбоя загрузки", exc_info=True)
            raise
        with self._state_lock:
            if self._shutdown.is_set():
                closed = True
            else:
                self._speaker = speaker
                self._recognizer = recognizer
                self._ready = True
                self._load_error = ""
                closed = False
        if closed:
            try:
                speaker.shutdown()
            except Exception:
                log.debug("Ошибка остановки TTS при выходе", exc_info=True)
            return
        log.info("Модели загружены")

    def set_load_error(self, message: str) -> None:
        """Запоминает текст ошибки загрузки для ответа на нажатие клавиши."""
        with self._state_lock:
            self._load_error = message

    def set_speak(self, enabled: bool) -> None:
        """Включает или выключает озвучку ответов (галочка в трее)."""
        enabled = bool(enabled)
        self.config.speak = enabled
        log.info("Озвучка %s", "включена" if enabled else "выключена")
        if not enabled:
            speaker = self._speaker
            if speaker is not None:
                try:
                    speaker.stop()
                except Exception:
                    log.exception("Не удалось остановить озвучку")

    def on_press(self) -> None:
        """Нажатие клавиши: сразу прерывает речь и открывает микрофон."""
        if not self._ready:
            message = self._load_error or "Ещё загружаюсь"
            log.info("Нажатие до готовности моделей")
            self.on_state("error", message)
            return
        if self.wake is not None:
            # Микрофон нужен записи по клавише; слушатель вернётся после неё.
            self.wake.pause()
        self._interrupt()
        with self._input_lock:
            if self._recording:
                return
            try:
                self._recorder.start()
            except MicrophoneError as exc:
                log.error("Ошибка микрофона: %s", exc)
                self.on_state("error", str(exc))
                self._resume_wake()
                return
            except Exception as exc:
                log.exception("Неожиданная ошибка микрофона")
                self.on_state("error", f"Не удалось включить микрофон: {exc}")
                self._resume_wake()
                return
            self._recording = True
        self.on_state("listening", "Слушаю...")

    def _resume_wake(self) -> None:
        if self.wake is not None:
            self.wake.resume()

    def on_wake_command(self, text: str) -> None:
        """«Джарвис, сделай потише» без клавиши."""
        if not self._ready or self._confirming.is_set():
            return
        self._interrupt()
        self._queue.put(text)

    def on_wake_name(self) -> None:
        """Позвали по имени и замолчали: ждём команду."""
        if self._ready and not self._confirming.is_set():
            self._interrupt()
            self.on_state("listening", "Слушаю...")

    def on_wake_timeout(self) -> None:
        self.on_state("idle", "")

    def _interrupt(self) -> None:
        # Ответ на вопрос «да/нет» не отменяет задачу, любое другое обращение отменяет.
        cancel = self._cancel
        interrupted = cancel is not None and not self._confirming.is_set()
        if interrupted:
            cancel.set()
        speaker = self._speaker
        if speaker is not None:
            try:
                interrupted = speaker.stop() is True or interrupted
            except Exception:
                log.exception("Не удалось остановить озвучку")
        self._interrupted = interrupted

    def on_release(self) -> None:
        """Отпускание клавиши: останавливает запись и ставит её в очередь."""
        with self._input_lock:
            if not self._recording:
                return
            self._recording = False
        # Палец отпускают на последнем слове: даём микрофону дописать хвост.
        time.sleep(0.12)
        try:
            samples = self._recorder.stop()
        except Exception:
            log.exception("Ошибка остановки записи")
            self.on_state("error", "Не удалось завершить запись с микрофона.")
            return
        finally:
            self._resume_wake()
        if samples is None:
            samples = np.zeros(0, dtype=np.float32)
        self._queue.put(np.asarray(samples, dtype=np.float32))

    def _worker_loop(self) -> None:
        """Единственный рабочий поток: распознаёт записи и выполняет команды."""
        while not self._shutdown.is_set():
            try:
                samples = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if self._shutdown.is_set():
                break
            try:
                self.on_state("thinking", "Думаю...")
                recognizer = self._recognizer
                if recognizer is None:
                    self.on_state("error", "Модель распознавания ещё не готова.")
                    continue
                text = samples if isinstance(samples, str) else recognizer.text(samples)
                # Личная речь: только DEBUG, по умолчанию INFO.
                log.debug("Распознано: %s", text)
                if not (text or "").strip() and self._interrupted:
                    # Короткое нажатие, чтобы прервать: ругаться «не расслышал» незачем.
                    self.on_state("idle", "")
                    continue
                self.handle(text or "")
            except Exception:
                log.exception("Ошибка обработки записи")
                self.on_state("error", "Произошла ошибка при обработке команды.")

    def handle(self, text: str) -> str:
        """Выполняет текстовую команду, показывает и озвучивает ответ."""
        cleaned = (text or "").strip()
        journal.write("вы", cleaned or "(не расслышал)")
        policy.heard(cleaned)
        if is_stop(cleaned):
            self.on_state("idle", "")
            return ""
        if not cleaned:
            log.info("Пустая команда")
            self.on_state("error", "Не расслышал.")
            return ""
        try:
            from jarvis.parser import parse

            calls = parse(cleaned)
        except Exception:
            log.exception("Ошибка разбора команды")
            self.on_state("error", "Не смог разобрать команду.")
            return ""
        if not calls or (self.brain is not None and not self._sure(calls)):
            return self._handle_free(cleaned)

        parts: list[str] = []
        for call in calls:
            try:
                result: Result = self._registry.run(call, by_user=True)
            except Exception:
                log.exception("Ошибка выполнения команды")
                result = Result(False, "Не получилось выполнить команду.")
            if result.speech and result.speech.strip():
                parts.append(result.speech.strip())
            if not result.ok:
                break
        if not result.ok and self.brain is not None and call.tool in _RETRY_WITH_BRAIN and result.speech != "Отменил.":
            # Быстрый путь не справился: модель получает фразу целиком и знает, что уже сделано.
            if len(parts) > 1:
                self.brain.note(cleaned, "Сделана только часть: " + " ".join(parts[:-1]))
            return self._handle_free(cleaned)
        reply = " ".join(parts).strip()
        if self.brain is not None:
            self.brain.note(cleaned, reply or "Готово.")
        log.info("Команда обработана: %d шаг(ов), ответ %s", len(calls), "есть" if reply else "пуст")
        if reply and result.ok and all(call.tool in _SILENT for call in calls):
            self._finish("shown", reply, speak=False)
        elif reply:
            self._finish("done", reply)
        else:
            self.on_state("idle", "")
        return reply

    def _sure(self, calls: list[Any]) -> bool:
        """Понято ли всё без модели: каждая названная программа должна существовать.

        Иначе «открой там первое видео» превращалось в поиск программы с таким именем.
        """
        from jarvis.actions import apps, windows

        aliases = self.config.aliases or None
        for call in calls:
            if call.tool not in ("open_app", "close_app", "window_control"):
                continue
            name = str(call.args.get("name", ""))
            if len(name.split()) > 4:
                return False
            try:
                if call.tool == "open_app" and apps.find_app(name, apps.get_apps(timeout=1) or [], aliases):
                    continue
                if windows.find_windows(name, aliases)[1]:
                    continue
            except Exception:
                log.debug("проверка имени не удалась", exc_info=True)
            return False
        return True

    def _finish(self, state: str, reply: str, *, speak: bool = True) -> str:
        journal.write("помощник", reply)
        self.on_state(state, reply)
        if speak:
            self._speak(reply)
        return reply

    def _handle_free(self, text: str) -> str:
        """Фраза, которую не понял разбор команд: служебная или для модели."""
        brain = self.brain
        if brain is None:
            log.info("Команда не распознана")
            return self._finish("done", "Не понял команду.")
        meta = meta_command(text)
        if meta is not None:
            kind, name = meta
            if kind == "spent":
                return self._finish("done", brain.budget.month_summary())
            if kind == "reset":
                brain.reset()
                return self._finish("done", "Начинаем новый разговор.")
            if kind in ("trust", "untrust"):
                return self._finish("done", self._change_trust(name, kind == "trust"))
            title = brain.switch(name)
            if title:
                self._save_settings(brain.settings)
                return self._finish("done", f"Теперь отвечает {title}.")
            # «Переключи на следующий канал» и подобное: пусть решает модель.

        cancel = threading.Event()
        self._cancel = cancel

        def on_text(value: str) -> None:
            if not cancel.is_set():
                self.on_state("answering", value)

        def on_sentence(value: str) -> None:
            if not cancel.is_set():
                self._speak(value)

        def on_status(value: str) -> None:
            if not cancel.is_set():
                self.on_state("thinking", value)

        try:
            reply = brain.ask(text, on_text, on_sentence, on_status, cancel)
        except Cancelled:
            log.info("Ответ прерван пользователем")
            journal.write("помощник", "(прерван)")
            return ""
        except LLMError as exc:
            log.warning("Ошибка модели: %s", exc.kind)
            return self._finish("error", str(exc))
        finally:
            self._cancel = None
        log.info("Ответ модели готов")
        # Вслух уже сказано по предложениям.
        return self._finish("done", reply, speak=False)

    def set_wake(self, enabled: bool) -> str:
        """Включает или выключает отзыв на имя; возвращает текст ошибки или пустую строку."""
        wake, self.wake = self.wake, None
        if wake is not None:
            wake.stop()
        if not enabled or self._recognizer is None:
            return ""
        from jarvis.wake import WakeListener

        listener = WakeListener(
            self._recognizer.text, self.on_wake_command, self.on_wake_name, self.on_wake_timeout,
            microphone=self.config.microphone,
        )
        try:
            listener.start()
        except MicrophoneError as exc:
            return str(exc)
        self.wake = listener
        return ""

    def _change_trust(self, name: str, add: bool) -> str:
        """Только по голосу пользователя: у модели такого инструмента нет."""
        from jarvis.actions import apps, windows

        # Точка в адресе до нас не доходит: «ozon.ru» слышно как «ozon ru».
        host = re.fullmatch(r"([\w-]+(?:[ .][\w-]+)*)[ .](ru|com|de|org|net|io|eu|ua|tv|рф|app|dev)", name.strip(), re.I)
        if host:
            key = trust.site(re.sub(r"[ .]+", ".", host[0]))
        else:
            # «В Стиме», «в Дискорде»: пробуем и без падежного окончания.
            title = ""
            for form in dict.fromkeys((name, re.sub(r"(?:ом|[еуаыи])$", "", name))):
                title = windows.find_windows(form, self.config.aliases or None)[0]
                if not title:
                    app = apps.find_app(form, apps.get_apps() or [], self.config.aliases or None)
                    title = app.name if app else ""
                if title:
                    break
            if not title and not add:
                # Отозвать можно и то, что уже удалено с ПК.
                return "Не нашёл такого доверия." if not trust.revoke(trust.program(name)) else "Снова буду спрашивать."
            if not title:
                return f"Не нашёл программу {name}. Скажите точнее, в какой программе не спрашивать."
            key = trust.program(title)
        shown = trust.label(key)
        if not add:
            return f"Снова буду спрашивать: {shown}." if trust.revoke(key) else f"И так спрашиваю: {shown}."
        trust.allow(key)
        return f"Хорошо, {shown}: обычные нажатия без вопросов. Об отправке, покупке и удалении спрошу всё равно."

    def _save_settings(self, settings: Any) -> None:
        from jarvis.llm.settings import SettingsError, save_settings

        try:
            save_settings(settings)
        except SettingsError:
            log.warning("Выбор модели не сохранён, действует до перезапуска")

    def confirm(self, tool: Tool, args: dict[str, Any], question: str = "", details: str = "",
                trust_key: str = "") -> bool:
        """Спрашивает голосом «да/нет» из рабочего потока; молчание значит «нет»."""
        recognizer = self._recognizer
        if recognizer is None or threading.current_thread() is not self._worker:
            log.info("Подтверждение недоступно: %s", tool.name)
            return False
        cancel = self._cancel
        if cancel is not None and cancel.is_set():
            return False
        if not question:
            question = tool.confirm_text(**args) if tool.confirm_text else f"Выполнить {tool.name}?"
        # Записи, сделанные до вопроса, ответом на него не считаются.
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        shown = f"{question}\n{details}" if details else question
        self._confirm_prompt = f"{shown}\nСкажите «да» или «нет»." if details else f"{shown} Скажите «да» или «нет»."
        self._confirming.set()
        if self.wake is not None:
            # Без клавиши засчитывается только «Джарвис, да»: чужое «да» из видео не считается.
            self.wake.expect_answer(self._queue.put)
            self._confirm_prompt += f" Без клавиши: «{get_name()}, да»."
        try:
            for attempt in range(2):
                journal.write("вопрос", self._confirm_prompt)
                self.on_state("confirm", self._confirm_prompt)
                self._speak(question if attempt == 0 else "Не понял. Да или нет?")
                samples = self._wait_answer()
                if samples is None:
                    log.info("Подтверждение: ответа нет")
                    return False
                heard = samples if isinstance(samples, str) else recognizer.text(samples) or ""
                forever = stop_asking(heard)
                answer = True if forever else yes_or_no(heard)
                if forever and trust_key:
                    trust.allow(trust_key)
                journal.write("ответ на вопрос", f"«{heard}» → " + {True: "да", False: "нет", None: "не понял"}[answer])
                if answer is None:
                    log.info("Подтверждение: ответ не понят")
                if answer is not None:
                    log.info("Подтверждение %s: %s", tool.name, "да" if answer else "нет")
                    if answer:
                        self.on_state("thinking", "Выполняю...")
                    return answer
            return False
        finally:
            if self.wake is not None:
                self.wake.expect_answer(None)
            self._confirming.clear()

    def _wait_answer(self) -> np.ndarray | str | None:
        deadline = time.monotonic() + CONFIRM_TIMEOUT
        # Пока пользователь держит клавишу и говорит, время не истекает.
        while not self._shutdown.is_set() and (self._recording or time.monotonic() < deadline):
            try:
                return self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
        return None

    def _announce(self, text: str) -> None:
        """Сообщение не в ответ на команду (таймер): видно и без озвучки."""
        if self._confirming.is_set():
            # Вопрос должен остаться на экране.
            self.on_state("confirm", f"{text} {self._confirm_prompt}")
        else:
            self.on_state("done", text)
        self._speak(text)

    def _speak(self, text: str) -> None:
        """Озвучивает текст, если включена галочка «Говорить вслух»."""
        if not text.strip() or not (self.config.speak or self.subtitles):
            return
        speaker = self._speaker
        if speaker is None:
            return
        try:
            if self.config.speak:
                speaker.say(text)
            else:
                speaker.say(text, silent=True)
        except Exception:
            log.exception("Не удалось запустить озвучку")

    def shutdown(self) -> None:
        """Останавливает запись, рабочий поток и озвучку."""
        self._shutdown.set()
        self.set_wake(False)
        cancel = self._cancel
        if cancel is not None:
            cancel.set()
        with self._input_lock:
            if self._recording:
                self._recording = False
                try:
                    self._recorder.stop()
                except Exception:
                    log.debug("Ошибка остановки записи при выходе", exc_info=True)
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        if self._worker.is_alive() and self._worker is not threading.current_thread():
            self._worker.join(timeout=5.0)
            if self._worker.is_alive():
                log.warning("Рабочий поток не завершился вовремя")
        if self.coder is not None:
            self.coder.shutdown()
        if self.reminders is not None:
            self.reminders.stop()
        close = getattr(self.brain, "close", None)
        if callable(close):
            try:
                close()  # итог последнего разговора
            except Exception:
                log.exception("Итог разговора при выходе не подведён")
        if self._web is not None:
            try:
                self._web.shutdown()
            except Exception:
                log.exception("Ошибка закрытия браузера")
        with self._state_lock:
            speaker = self._speaker
            self._speaker = None
        if speaker is not None:
            try:
                speaker.shutdown()
            except Exception:
                log.exception("Ошибка остановки озвучки")


def configure_logging(level: int = logging.INFO) -> None:
    """Логи в logs/jarvis.log с ротацией 1 МБ x 3."""
    # Библиотеки HTTP пишут адреса запросов, а в них бывает город или поисковая фраза.
    for name in ("httpx", "httpx2", "httpcore", "httpcore2", "comtypes"):
        logging.getLogger(name).setLevel(logging.WARNING)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        if getattr(handler, "_jarvis_handler", False):
            root.removeHandler(handler)
            handler.close()
    handler = RotatingFileHandler(
        LOG_FILE,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler._jarvis_handler = True  # type: ignore[attr-defined]
    root.addHandler(handler)


def acquire_single_instance() -> tuple[Any | None, bool]:
    """Создаёт именованный мьютекс; возвращает (хэндл, уже_запущен)."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        log.warning("Не удалось создать мьютекс: код %s", ctypes.get_last_error())
        return None, False
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None, True
    return handle, False


def release_single_instance(handle: Any | None) -> None:
    """Закрывает хэндл мьютекса."""
    if handle is None:
        return
    import ctypes
    from ctypes import wintypes

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(handle)
    except Exception:
        log.debug("Не удалось закрыть мьютекс", exc_info=True)


def make_brain(registry: Registry, settings: Any, learn: bool = False) -> Any:
    """Собирает мозг с ключами из Windows Credential Manager и учётом расходов."""
    from jarvis.brain import Brain
    from jarvis.llm import keys
    from jarvis.llm.budget import Budget
    from jarvis.llm.factory import make_provider

    brain = Brain(registry, settings, lambda p: make_provider(p, keys.get_key(p)), Budget())
    brain.learn = learn
    return brain


def run_text(text: str) -> int:
    """Выполняет одну команду без окна, микрофона и звука; ответ в stdout."""
    try:
        config = load_config()
    except ConfigError as exc:
        log.error("Ошибка настроек: %s", exc)
        print(f"Ошибка в config.toml: {exc}")
        return 1
    assistant: Assistant | None = None
    try:
        assistant = Assistant(config, lambda state, value: None, ready=True)
        from jarvis.llm.settings import load_settings

        assistant.brain = make_brain(assistant.registry, load_settings())
        reply = assistant.handle(text)
        print(reply)
        return 0
    except Exception as exc:
        log.exception("Ошибка выполнения команды --text")
        print(f"Ошибка: {exc}")
        return 1
    finally:
        if assistant is not None:
            try:
                assistant.shutdown()
            except Exception:
                log.exception("Ошибка завершения помощника")


def run_check() -> int:
    """Загружает модели, синтезирует «Проверка связи» и распознаёт это же аудио."""
    try:
        config = load_config()
    except ConfigError as exc:
        log.error("Ошибка настроек: %s", exc)
        print(f"Ошибка в config.toml: {exc}")
        return 1
    speaker: Speaker | None = None
    try:
        start = time.perf_counter()
        log.info("Проверка: загружаю модели")
        speaker = Speaker(config.voice)
        recognizer = Recognizer(config.stt_model, config.stt_quantization)

        synth_start = time.perf_counter()
        audio = speaker.synthesize("Проверка связи", sample_rate=48000)
        synth_time = time.perf_counter() - synth_start

        samples = resample_mono(audio, 48000, 16000)
        rec_start = time.perf_counter()
        text = recognizer.text(samples)
        rec_time = time.perf_counter() - rec_start
        total = time.perf_counter() - start

        print(f"Распознано: {text}")
        print(
            f"Время: {total:.2f} с (синтез {synth_time:.2f} с, распознавание {rec_time:.2f} с)"
        )
        return 0 if text.strip() else 1
    except Exception as exc:
        log.exception("Проверка не удалась")
        print(f"Ошибка проверки: {exc}")
        return 1
    finally:
        if speaker is not None:
            try:
                speaker.shutdown()
            except Exception:
                log.debug("Ошибка остановки озвучки после проверки", exc_info=True)


def _configure_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        log.debug("Не удалось переключить stdout в UTF-8", exc_info=True)


def _run_gui() -> int:
    """Запускает окно, трей, горячую клавишу и загрузку моделей."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

    from jarvis.hotkey import HoldHotkey, HotkeyError
    from jarvis import autostart
    from jarvis.names import check_name, set_name
    from jarvis import prefs as prefs_store
    from jarvis.prefs import load_prefs, save_prefs
    from jarvis.subtitles import SubtitleWindow
    from jarvis.ui import StatusWindow, TrayIcon

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Jarvis")
    app.setQuitOnLastWindowClosed(False)

    mutex, already_running = acquire_single_instance()
    if already_running:
        QMessageBox.information(None, "Jarvis", "Jarvis уже запущен.")
        return 0
    if mutex is None:
        QMessageBox.warning(None, "Jarvis", "Не удалось проверить, запущен ли Jarvis.")
        return 1

    released = [False]

    def release_mutex() -> None:
        if not released[0]:
            released[0] = True
            release_single_instance(mutex)

    try:
        try:
            config = load_config()
        except ConfigError as exc:
            log.error("Ошибка настроек: %s", exc)
            QMessageBox.critical(None, "Jarvis", f"Ошибка в файле config.toml:\n{exc}")
            return 1

        prefs = load_prefs(speak=config.speak)
        prefs_store.use(prefs)
        config.speak = prefs.speak
        set_name(prefs.name)
        journal.set_enabled(prefs.journal)

        window = StatusWindow()
        subtitles = SubtitleWindow()
        subtitles.set_enabled(prefs.subtitles)
        tray = TrayIcon(speak=prefs.speak, log_path=LOG_FILE, subtitles=prefs.subtitles, name=prefs.name,
                        journal=prefs.journal, wake=prefs.wake, learn=prefs.learn,
                        autostart=autostart.is_enabled())

        def on_state(state: str, text: str) -> None:
            if prefs.subtitles and state in ("answering", "done"):
                # Тот же текст уже идёт субтитрами.
                state, text = "idle", ""
            # Сигнал можно испускать из любого потока: Qt доставит его в главный.
            window.state_requested.emit(state, text)

        try:
            assistant = Assistant(config, on_state)
            assistant.subtitles = prefs.subtitles
        except Exception as exc:
            log.exception("Не удалось запустить помощника")
            message = f"Не удалось запустить Jarvis: {exc}"
            window.state_requested.emit("error", message)
            QMessageBox.critical(None, "Jarvis", message)
            return 1

        from jarvis.llm.settings import SettingsError, default_settings, load_settings, save_settings

        try:
            settings = load_settings()
        except SettingsError as exc:
            log.error("Ошибка настроек моделей: %s", exc)
            QMessageBox.warning(
                None, "Jarvis", f"{exc}\n\nМодели работают с настройками по умолчанию, файл не изменён."
            )
            settings = default_settings()
        dialogs: list[Any] = []

        def open_settings() -> None:
            if dialogs:
                dialogs[0].raise_()
                dialogs[0].activateWindow()
                return
            brain = assistant.brain
            if brain is None:
                window.state_requested.emit("error", "Ещё загружаюсь")
                return
            from jarvis.llm import keys
            from jarvis.llm.factory import test_profile
            from jarvis.settings_ui import SettingsDialog

            dialog = SettingsDialog(
                brain.settings, keys, brain.budget.month_summary(), test_profile,
                autostart=(autostart.is_enabled(), set_autostart),
            )
            dialogs.append(dialog)
            try:
                if dialog.exec():
                    new_settings = dialog.result_settings()
                    save_settings(new_settings)
                    old = assistant.brain
                    assistant.brain = make_brain(assistant.registry, new_settings, prefs.learn)
                    threading.Thread(target=old.close, name="jarvis-recall", daemon=True).start()
                    log.info("Настройки моделей сохранены")
            except Exception as exc:
                log.exception("Не удалось сохранить настройки моделей")
                QMessageBox.critical(None, "Jarvis", f"Не удалось сохранить настройки: {exc}")
            finally:
                dialogs.clear()

        def reset_brain() -> None:
            # reset ждёт конца текущего ответа, поэтому не в потоке окна.
            if assistant.brain is not None:
                threading.Thread(target=assistant.brain.reset, name="jarvis-reset", daemon=True).start()

        def new_chat() -> None:
            reset_brain()
            window.state_requested.emit("done", "Начинаем новый разговор.")

        def store_prefs() -> None:
            try:
                save_prefs(prefs)
            except OSError:
                log.warning("Не удалось сохранить prefs.json")

        def set_subtitles(enabled: bool) -> None:
            prefs.subtitles = enabled
            assistant.subtitles = enabled
            subtitles.set_enabled(enabled)
            store_prefs()

        def set_speak(enabled: bool) -> None:
            prefs.speak = enabled
            assistant.set_speak(enabled)
            store_prefs()

        def set_wake(enabled: bool) -> None:
            prefs.wake = enabled
            store_prefs()
            error = assistant.set_wake(enabled)
            if error:
                window.state_requested.emit("error", error)
            elif enabled:
                window.state_requested.emit("done", f"Слушаю имя «{prefs.name}». Звук не покидает этот ПК.")

        def set_autostart(enabled: bool) -> None:
            try:
                autostart.set_enabled(enabled)
            except OSError as exc:
                log.warning("Автозапуск не изменён: %s", type(exc).__name__)
                window.state_requested.emit("error", "Не получилось изменить автозапуск.")
                return
            if tray.autostart_action.isChecked() != enabled:
                tray.autostart_action.blockSignals(True)
                tray.autostart_action.setChecked(enabled)
                tray.autostart_action.blockSignals(False)
            window.state_requested.emit("done", "Буду запускаться вместе с Windows." if enabled else "Автозапуск выключен.")

        def set_learn(enabled: bool) -> None:
            prefs.learn = enabled
            store_prefs()
            if assistant.brain is not None:
                assistant.brain.learn = enabled

        def open_memory() -> None:
            from jarvis import memory

            memory.ensure_file()
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(memory.PATH)))

        def set_journal(enabled: bool) -> None:
            prefs.journal = enabled
            journal.set_enabled(enabled)
            store_prefs()

        def rename() -> None:
            text = prefs.name
            while True:
                text, ok = QInputDialog.getText(
                    None, "Имя помощника", "Как меня звать? Имя можно говорить в начале фразы.", text=text
                )
                if not ok:
                    return
                try:
                    prefs.name = check_name(text)
                    break
                except ValueError as exc:
                    QMessageBox.warning(None, "Имя помощника", str(exc))
            set_name(prefs.name)
            store_prefs()
            tray.set_name(prefs.name)
            # Имя входит в указания модели, поэтому разговор начинается заново.
            reset_brain()
            window.state_requested.emit("done", f"Теперь меня зовут {prefs.name}.")

        tray.settings_requested.connect(open_settings)
        tray.new_chat_requested.connect(new_chat)

        hotkey: HoldHotkey | None = None
        try:
            hotkey = HoldHotkey(config.hotkey, assistant.on_press, assistant.on_release)
            hotkey.start()
        except (ValueError, HotkeyError) as exc:
            log.error("Ошибка горячей клавиши: %s", exc)
            if isinstance(exc, ValueError):
                message = f"Неверная горячая клавиша «{config.hotkey}» в настройках: {exc}"
            else:
                message = str(exc)
            window.state_requested.emit("error", message)
            QMessageBox.critical(None, "Jarvis", message)
            assistant.shutdown()
            tray.hide()
            return 1
        except Exception as exc:
            log.exception("Не удалось зарегистрировать горячую клавишу")
            message = f"Не удалось назначить горячую клавишу «{config.hotkey}»: {exc}"
            window.state_requested.emit("error", message)
            QMessageBox.critical(None, "Jarvis", message)
            assistant.shutdown()
            tray.hide()
            return 1

        tray.speak_changed.connect(set_speak)
        tray.subtitles_changed.connect(set_subtitles)
        tray.rename_requested.connect(rename)
        tray.journal_changed.connect(set_journal)
        tray.wake_changed.connect(set_wake)
        tray.autostart_changed.connect(set_autostart)
        tray.learn_changed.connect(set_learn)
        tray.memory_requested.connect(open_memory)
        tray.quit_requested.connect(app.quit)
        window.state_requested.emit("loading", "Загружаю модели...")
        tray.show()

        loader_error: list[str] = []

        def load_worker() -> None:
            try:
                assistant.load_models()
                speaker = assistant.speaker
                if speaker is not None:
                    speaker.on_phrase = subtitles.phrase_requested.emit
                    speaker.on_clear = subtitles.clear_requested.emit
                on_state("idle", "")
                if prefs.wake:
                    error = assistant.set_wake(True)
                    if error:
                        log.warning("Отзыв на имя не включён: нет микрофона")
                # Библиотека моделей импортируется секунды; простые команды уже работают.
                assistant.brain = make_brain(assistant.registry, settings, prefs.learn)
                log.info("Мозг готов")
            except Exception as exc:
                log.exception("Не удалось загрузить модели")
                message = f"Не удалось загрузить модели: {exc}"
                loader_error.append(message)
                assistant.set_load_error(message)
                on_state("error", message)

        loader = threading.Thread(target=load_worker, name="jarvis-loader", daemon=True)
        loader.start()

        def cleanup() -> None:
            log.info("Завершение работы Jarvis")
            if hotkey is not None:
                try:
                    hotkey.stop()
                except Exception:
                    log.exception("Ошибка остановки горячей клавиши")
            try:
                assistant.shutdown()
            except Exception:
                log.exception("Ошибка остановки помощника")
            try:
                tray.hide()
            except Exception:
                log.debug("Ошибка скрытия иконки трея", exc_info=True)
            release_mutex()

        app.aboutToQuit.connect(cleanup)
        log.info("Jarvis запущен")
        return int(app.exec())
    finally:
        release_mutex()


def main(argv: list[str] | None = None) -> int:
    """Точка входа: обычный режим, --text и --check."""
    configure_logging()
    parser = argparse.ArgumentParser(prog="jarvis", description="Голосовой помощник Jarvis")
    parser.add_argument("--text", help="выполнить одну команду без окна и микрофона")
    parser.add_argument("--check", action="store_true", help="проверить синтез и распознавание")
    args = parser.parse_args(argv)
    if args.check:
        _configure_stdout()
        return run_check()
    if args.text is not None:
        _configure_stdout()
        return run_text(args.text)
    try:
        return _run_gui()
    except Exception as exc:
        # Под pythonw консоли нет: без этого программа исчезла бы молча.
        log.exception("Jarvis остановлен из-за ошибки")
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            None, f"Jarvis остановлен из-за ошибки:\n{exc}\n\nПодробности: {LOG_FILE}", "Jarvis", 0x10
        )
        return 1
