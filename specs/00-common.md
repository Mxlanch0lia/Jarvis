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
