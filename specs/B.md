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

# Задание B: действия в Windows
Файлы: jarvis/actions/__init__.py, jarvis/actions/apps.py, volume.py, media.py, desktop.py, clock.py (все в jarvis/actions/), tests/test_actions.py
`jarvis/actions/__init__.py`: `def register_all(registry: Registry, say: Callable[[str], None], screenshots_dir: Path, aliases: dict[str, str] | None = None) -> None`
регистрирует все 13 инструментов с описаниями и JSON Schema. Все риск SAFE. Действия вызываются из рабочего потока (не главного): COM инициализируй в нём (comtypes.CoInitialize) и освобождай.
Result.speech: короткие фразы по-русски: "Открываю Discord.", "Громкость 40%.", "Готово.". Для media speech пустой при успехе. Цифры и латиницу оставляй: их преобразует другой модуль.

- apps.py: индекс программ один раз в фоне: subprocess.run(["powershell","-NoProfile","-Command", "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"], creationflags=CREATE_NO_WINDOW, timeout=30). ConvertTo-Json для одного элемента даёт объект, а не список.
  `find_app(name, apps, aliases) -> App | None`: чистая функция. Порядок: псевдонимы (дискорд Discord, стим Steam, хром Google Chrome, телеграм Telegram, спотифай Spotify, блокнот Notepad, калькулятор Calculator, проводник File Explorer, настройки Settings, обс OBS Studio, вс код/vs code Visual Studio Code, майнкрафт Minecraft и т.п.; система может быть на русском, английском или немецком, поэтому для системных программ давай варианты имён), точное совпадение без регистра, начало имени, все слова запроса целиком в имени, затем difflib >= 0.8 также по транслитерации кириллица/латиница. Отбрасывай uninstall/удалить/deinstallieren/readme/help/website. При равном счёте бери самое короткое имя. Не уверен: None и "Не нашёл программу X.".
  Запуск: os.startfile("shell:AppsFolder\\" + app_id). Имя из речи НИКОГДА не попадает в командную строку, запускается только app_id из индекса. Если индекс ещё не готов, подожди до 10 секунд.
  open_site: словарь имя: https-адрес; домен проверяй строгим regex (только host из [a-z0-9-] и точек с TLD из букв, без схемы, порта, пути, пробелов, @) и открывай webbrowser.open("https://"+host). Иначе ошибка.
  web_search: https://www.google.com/search?q= + quote_plus.
- volume.py: pycaw, AudioUtilities.GetSpeakers() и IAudioEndpointVolume (посмотри API установленной версии 20260927). volume_change: текущая + delta с ограничением 0..100, при увеличении снимай mute. Говори итоговую громкость.
- media.py: winrt.windows.media.control GlobalSystemMediaTransportControlsSessionManager, asyncio.run внутри функции. play/pause ЯВНО (try_play_async/try_pause_async), не переключателем: "пауза" на уже стоящей музыке не должна её запускать. Нет сеанса: Result(False, "Сейчас ничего не играет."). Метод вернул False: "Плеер не ответил.".
- desktop.py: minimize/restore через COM Shell.Application (comtypes.client.CreateObject("Shell.Application")).MinimizeAll / UndoMinimizeALL. screenshot: PIL.ImageGrab.grab(all_screens=True) в screenshots_dir/"Jarvis 2026-12-17 14-30-05.png" (папку создать, не перезаписывать существующий файл). Ответ "Скриншот сохранён.".
- clock.py: time_now "Сейчас 14:05." формируй словами-числами так: "Сейчас 14 часов 5 минут." с правильными формами; date_today "Сегодня четверг, 17 декабря." Таймеры: несколько одновременно, threading.Timer daemon, под Lock; по срабатыванию winsound.MessageBeep и say("Таймер на 5 минут завершён."). timer_cancel отменяет все: "Таймер отменён." / "Таймеров нет.". Формы слов сделай своей маленькой функцией внутри clock.py.
Проверка диапазонов аргументов в самих функциях (их позже будет вызывать LLM): неверный тип или значение = Result(False, ...). bool не считать int.
Проверка: .venv\Scripts\python.exe -m pytest tests/test_actions.py -q  . Дополнительно можно выполнить ТОЛЬКО читающие вызовы: список программ и чтение текущей громкости.
