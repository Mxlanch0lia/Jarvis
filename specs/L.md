# Jarvis, этап 3: общее
Ты воркер. Делай сам, не делегируй. Windows 11, Python 3.12, проект C:\Projects\Jarvis, .venv\Scripts\python.exe. Ничего не устанавливай.
Прочитай jarvis/core.py (Tool, Prepared, Result, Registry), jarvis/safety.py и образец действия с подтверждением jarvis/actions/telegram.py. Их НЕ меняй. Меняй только файлы своего задания.
Смысл: универсальные инструменты для LLM. Модель читает список пронумерованных элементов и действует по номеру. Решения о безопасности принимает КОД через jarvis.safety, не модель.
Правила безопасности, обязательны:
- Функция действия возвращает Result (безопасное уже выполнено) или Prepared (нужно «да»). Инструменты, которые могут вернуть Prepared, регистрируются с risk=CONFIRM, two_step=True.
- Вопрос в Prepared.question называет НАСТОЯЩЕЕ имя элемента, файла и программы/сайта, прочитанное кодом, а не слова модели. Перед commit ещё раз проверить, что элемент, окно или файл те же; иначе Result(False, ...) без действия.
- safety.is_secret: не читать значение и не вводить; Result(False, "Это поле для пароля или платёжных данных, заполните его сами.").
- В журнал не писать тексты, заголовки, адреса, имена файлов: только вид действия.
- Ответы Result.speech короткие, по-русски, читает их модель. Списки ограничивать по объёму (указано ниже) и писать, что список обрезан.
Нажатие, после которого содержимое меняется, делает старые номера недействительными: неизвестный или устаревший номер = Result(False, "Список устарел, прочитай заново.").
Код: type hints, короткие комментарии по-русски, без print, shell=True, eval, os.system. Логика отдельно от Windows/браузера, чтобы тестировать подделками; тесты не трогают настоящие окна, сайты и файлы вне tmp_path.
Каждый модуль даёт `def tools(...) -> list[Tool]` с полными описаниями и JSON Schema. В описаниях указать, когда использовать инструмент и что прочитать сначала.
Не коммить, git не создавать. В конце запусти свои тесты.

# Задание L: файлы, буфер обмена, система
Файлы: jarvis/actions/files.py, jarvis/actions/system.py, tests/test_files.py, tests/test_system.py.
## files.py, tools(home: Path)
Доступ только внутри папки пользователя (home) и C:\Projects; путь приводить resolve() и проверять после раскрытия ссылок и junction. Запрещены и невидимы в списках: AppData, папки и файлы с точкой в начале (.ssh, .aws, .git, .env), *.pem, *.key, *.kdbx, id_rsa*, cookies, "Login Data", файлы настроек самого Jarvis (C:\Projects\Jarvis\settings.json, prefs.json, config.toml, весь код jarvis/ только для чтения), vault можно читать. Пути принимать полными или относительно home, понимать "Рабочий стол", "Загрузки", "Документы", "Изображения", "Видео", "Музыка" (настоящие папки через _known_folder_path из jarvis.actions.windows).
- list_folder(path): до 100 записей, папки первыми, размер и дата.
- find_files(query, folder = "", newer_than_days = 0): по словам имени и расширению, без регистра, предел 5 с и 50 результатов, новые первыми; пропускать node_modules, .venv, запрещённые.
- read_file(path): текст до 20000 знаков (utf-8, utf-8-sig, cp1251), двоичный: отказ. docx и pdf не поддерживать: сообщить.
- write_file(path, text, append=false): новый файл создать сразу; существующий -> Prepared "Изменить файл X?" с details: старый и новый размер; записывать атомарно, сверив перед commit, что файл не изменился с момента вопроса. Исполняемые расширения (.exe .bat .cmd .ps1 .vbs .js .lnk .reg .scr .msi .hta .url) -> всегда Prepared.
- open_file(path): os.startfile; исполняемые расширения -> Prepared.
- make_folder(path); move_file(src, dst): не перезаписывать; внутри одной папки (переименование) -> сразу, иначе Prepared; copy_file так же без перезаписи, сразу.
- delete_file(path) -> всегда Prepared "Удалить в корзину X?", send2trash; папку: details с числом файлов; корни (home, Загрузки, Документы, C:\Projects, проекты целиком на первом уровне C:\Projects) удалять нельзя.
## system.py, tools()
- clipboard_get() -> Prepared всегда ("Прочитать буфер обмена?": там бывают пароли); clipboard_set(text) сразу. Через ctypes CF_UNICODETEXT.
- run_powershell(command, purpose): ВСЕГДА Prepared: question = "Выполнить команду: <purpose>?", details = полный текст команды (длиннее 1500 знаков: отказ). Исполнение: subprocess.Popen(["powershell","-NoProfile","-NonInteractive","-Command", ...]) с UTF-8 выводом, CREATE_NO_WINDOW, предел 60 с с завершением дерева процессов, вывод до 8000 знаков, код возврата. Отказывать БЕЗ вопроса, если команда: -EncodedCommand, Invoke-Expression/iex, скачивание с запуском, Set-MpPreference и прочее отключение защиты, Format-Volume/diskpart/bcdedit/vssadmin, Remove-Item -Recurse по корню диска или домашней папке, чтение Credential Manager, cookies, .ssh, отключение журналов, RunAs. Проверку вынести в чистую функцию refuse_reason(command) -> str | None с тестами на обход (регистр, обратные апострофы, псевдонимы, кавычки). Комментарий: список страхует, главная защита это «да» пользователя.
- system_info(): версия Windows, процессор, память занято/всего, диски свободно, батарея, время работы. Сразу.
- power(action: "lock"|"sleep"|"shutdown"|"restart"|"cancel_shutdown"): lock и cancel сразу, остальные Prepared; shutdown/restart через shutdown.exe с отсрочкой 30 с.
- top_processes(): 10 самых тяжёлых по памяти и процессору, имена без путей.
