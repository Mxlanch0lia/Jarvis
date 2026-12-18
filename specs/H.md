# Jarvis, этап 2: общее для всех заданий
Ты воркер. Делай задание сам, никому не делегируй. Windows 11, Python 3.12. Проект: C:\Projects\Jarvis, интерпретатор .venv\Scripts\python.exe.
Все пакеты стоят (anthropic 2.22.0, httpx 0.29.0, keyring 25.7.0, PySide6-Essentials 6.12.1, pytest); ничего не устанавливай.
Прочитай jarvis/core.py и jarvis/llm/base.py: это контракт, НЕ меняй его. Меняй ТОЛЬКО файлы своего задания: рядом работают другие воркеры.
Смысл: голосовой помощник на русском. Короткие команды выполняет парсер, остальное уходит модели, которая вызывает те же инструменты через Registry.run.
Правила: type hints; короткие docstring и комментарии по-русски; logging, без print; без shell=True, eval, os.system. Сообщения пользователю на русском.
НИКОГДА не писать в журнал, исключения и repr: ключи, текст разговора, аргументы инструментов. В тестах никакой сети, звука, настоящего хранилища ключей, закрытия и открытия программ: всё подменять.
Тест должен проверять поведение, а для окон создавать настоящий виджет (QT_QPA_PLATFORM=offscreen), чтобы поймать несуществующие методы.
Ничего не коммить и не создавай git-репозиторий.

# Задание H: погода
Файлы: jarvis/actions/weather.py, tests/test_weather.py. Другие не трогать, регистрацию добавлю я.
`weather(city: str = "", day: str = "now", *, load_city: Callable[[], str], save_city: Callable[[str], None], client: httpx.Client | None = None) -> Result`
day: "now" | "today" | "tomorrow" | "week"; иначе Result(False, ...).
- Город пуст: взять load_city(); тоже пуст: Result(False, "Не знаю ваш город. Спроси у пользователя, в каком он городе, и вызови снова с city."). Если город передан и сохранённого ещё нет, после УСПЕШНОГО ответа сохранить его через save_city.
- Open-Meteo, без ключа. Геокодинг: https://geocoding-api.open-meteo.com/v1/search?name=&count=5&language=ru&format=json; взять результат с наибольшим population. Не найден: "Не нашёл город X.".
- Прогноз: https://api.open-meteo.com/v1/forecast с latitude, longitude, timezone=auto, forecast_days=7, wind_speed_unit=ms, current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,precipitation, daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max.
- Коды WMO словами по-русски (все 0..99 из документации, неизвестный: "без описания"). Температуру округлять, минус словами не писать: "-3".
- speech, примеры: "Казань: сейчас 4 градуса, ощущается как 1, пасмурно, ветер 5 метров в секунду."; "Казань, завтра: от 1 до 6 градусов, небольшой дождь, вероятность осадков 70%."; week: по дням коротко через точку. Правильные формы "градус/градуса/градусов" (используй jarvis.speech_text.plural), для отрицательных по модулю.
- httpx, timeout 8 с, без редиректов на другой хост. Ошибка сети: "Не получилось узнать погоду: нет связи.". Неожиданный ответ: "Сервис погоды ответил непонятно.". Город в журнал не писать.
Тесты через httpx.MockTransport. Один раз можно проверить настоящим запросом для города Kazan.
Проверка: .venv\Scripts\python.exe -m pytest tests/test_weather.py -q
