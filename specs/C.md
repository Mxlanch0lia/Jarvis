# Jarvis, этап 1: общее для всех заданий
Ты воркер. Делай задание сам, никому не делегируй. Windows 11, Python 3.12.
Проект: C:\Projects\Jarvis. Интерпретатор: .venv\Scripts\python.exe (все нужные пакеты уже стоят;
ничего не устанавливай). Прочитай jarvis/core.py: это контракт, НЕ меняй его.
Голосовой помощник: держишь горячую клавишу, говоришь по-русски, он выполняет команду и отвечает голосом.

Таблица инструментов (имя: аргументы). Имена и аргументы обязательны точь-в-точь:
- open_app: name (string)
- open_site: site (string; домен или известное имя: "youtube", "github.com")
- web_search: query (string)
- volume_set: percent (integer 0..100)
- volume_change: delta (integer -100..100)
- mute: on (boolean)
- media: action (string: "play" | "pause" | "toggle" | "next" | "previous")
- windows_desktop: action (string: "minimize" | "restore")
- screenshot: без аргументов
- timer_set: seconds (integer 1..86400)
- timer_cancel: без аргументов
- time_now: без аргументов
- date_today: без аргументов

Правила: type hints; короткие docstring и комментарии по-русски, только где нужно; логирование через logging;
никаких print, shell=True, os.system и eval; никаких сетевых запросов. Пути через pathlib. UTF-8.
Меняй ТОЛЬКО файлы, перечисленные в своём задании: параллельно работают другие воркеры.
В тестах не менять громкость, не открывать программы, не трогать окна и не проигрывать звук: всё подменять (monkeypatch).
Ничего не коммить и не создавай git-репозиторий.

# Задание C: звук, горячая клавиша, окно, сборка приложения
Файлы: jarvis/config.py, jarvis/audio.py, jarvis/stt.py, jarvis/tts.py, jarvis/hotkey.py, jarvis/ui.py, jarvis/app.py, jarvis/__main__.py, tests/test_app.py, tests/test_hotkey.py, config.example.toml
Чужие модули (пишутся параллельно, импортируй по этим сигнатурам): jarvis.parser.parse(text) -> list[Call] | None; jarvis.speech_text.for_tts(text) -> str;
jarvis.actions.register_all(registry, say, screenshots_dir: Path, aliases: dict[str,str] | None). В своих тестах подменяй их.

- config.py: dataclass Config, чтение config.toml из корня проекта (tomllib), нет файла = значения по умолчанию, ошибка в файле = понятное исключение ConfigError. Поля: hotkey="ctrl+j", microphone="" (часть имени, пусто = системный), voice="eugene" (aidar, baya, kseniya, eugene, xenia), speak=true, stt_model="gigaam-v4-e2e-rnnt", stt_quantization="int8", screenshots_dir="" (пусто = Pictures/Jarvis), [aliases].
- audio.py: Recorder на sounddevice.InputStream, mono float32. start() открывает поток, stop() -> np.ndarray 16 кГц. Микрофон открыт ТОЛЬКО пока держат клавишу. Пробуй 16000; если устройство не поддерживает, пиши на его частоте и пересчитай через onnx-независимую np.interp после усреднения. Максимум 30 секунд. Ошибка устройства = MicrophoneError.
- stt.py: класс Recognizer: onnx_asr.load_model(model, quantization=q); text(samples) -> str через model.recognize(samples, sample_rate=16000). После загрузки один прогрев на тишине. Короче 0.3 с или RMS ниже 0.002: вернуть "" без распознавания.
- tts.py: класс Speaker: `from silero import silero_tts; model = silero_tts(language="ru", speaker="v5_5_ru")[0]`; `model.apply_tts(text=..., speaker=voice, sample_rate=48000)` -> tensor. torch.set_num_threads(4), прогрев. Свой поток и очередь: say(text) не блокирует; stop() сразу прерывает звук и чистит очередь. Перед синтезом for_tts. Ошибка синтеза пишется в лог и не роняет поток.
- hotkey.py: parse_hotkey("ctrl+j") -> (модификаторы, vk), поддержать ctrl, alt, shift, win, буквы, цифры, space, f1..f24; одиночную букву/цифру/space без модификатора отклонять ValueError. Класс HoldHotkey(hotkey, on_press, on_release): свой поток с RegisterHotKey(MOD_NOREPEAT) и циклом сообщений (ctypes, WinDLL("user32", use_last_error=True), правильные argtypes); после WM_HOTKEY опрашивай GetAsyncKeyState основной клавиши каждые 15 мс до отпускания, затем on_release. Хуки клавиатуры не использовать. stop() завершает поток через PostThreadMessage WM_QUIT. Клавиша занята: HotkeyError.
- ui.py (PySide6, только QtCore/QtGui/QtWidgets): маленькое окно без рамки внизу экрана по центру, поверх всех, не забирает фокус (WindowDoesNotAcceptFocus, WA_ShowWithoutActivating, Tool) и прозрачно для мыши. Тёмная полупрозрачная скруглённая плашка, цветная точка состояния и текст. Состояния: loading, listening, thinking, done, error, idle (скрыто; done/error прячутся через 3 с). Метод set_state(state, text) вызывается только через Qt-сигнал. Иконка в трее нарисована QPainter; меню: "Говорить вслух" (галочка), "Открыть журнал", "Выход".
- app.py: класс Assistant без Qt (колбэк on_state(state, text)), чтобы тестировать: один рабочий поток с очередью записей. handle(text): parse -> None: "Не понял команду." и ничего не выполнять; иначе вызывать registry.run по очереди, остановиться на первой ошибке; соединить speech через пробел, показать и произнести. Пустой текст: состояние error "Не расслышал.", вслух ничего. Нажатие клавиши сразу прерывает речь Speaker.stop() и начинает запись. Пока модели грузятся, состояние loading, нажатие отвечает "Ещё загружаюсь". main(): логи в logs/jarvis.log (RotatingFileHandler 1 МБ x 3), одна копия программы (CreateMutexW), загрузка моделей в фоне, чистое завершение (снять клавишу, остановить потоки). Ошибки загрузки, микрофона и клавиши показывать в окне понятным русским текстом.
  Аргумент `--text "открой блокнот"`: без окна и микрофона выполнить одну команду и вывести ответ в stdout (здесь print разрешён, sys.stdout в UTF-8). Аргумент `--check`: загрузить модели, синтезировать "Проверка связи", распознать это же аудио (48 кГц -> 16 кГц), вывести текст и время, вернуть код 0 или 1; звук не проигрывать.
Распознанный текст пиши в лог только уровнем DEBUG (по умолчанию INFO): это личная речь. Аудио на диск не сохранять.
Проверка: .venv\Scripts\python.exe -m pytest tests/test_app.py tests/test_hotkey.py -q ; затем .venv\Scripts\python.exe -c "import jarvis.audio, jarvis.stt, jarvis.tts, jarvis.hotkey, jarvis.ui". Окно, микрофон и звук не запускать.
