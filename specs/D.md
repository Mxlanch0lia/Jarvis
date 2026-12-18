# Jarvis, этап 2: общее для всех заданий
Ты воркер. Делай задание сам, никому не делегируй. Windows 11, Python 3.12. Проект: C:\Projects\Jarvis, интерпретатор .venv\Scripts\python.exe.
Все пакеты стоят (anthropic 2.22.0, httpx 0.29.0, keyring 25.7.0, PySide6-Essentials 6.12.1, pytest); ничего не устанавливай.
Прочитай jarvis/core.py и jarvis/llm/base.py: это контракт, НЕ меняй его. Меняй ТОЛЬКО файлы своего задания: рядом работают другие воркеры.
Смысл: голосовой помощник на русском. Короткие команды выполняет парсер, остальное уходит модели, которая вызывает те же инструменты через Registry.run.
Правила: type hints; короткие docstring и комментарии по-русски; logging, без print; без shell=True, eval, os.system. Сообщения пользователю на русском.
НИКОГДА не писать в журнал, исключения и repr: ключи, текст разговора, аргументы инструментов. В тестах никакой сети, звука, настоящего хранилища ключей, закрытия и открытия программ: всё подменять.
Тест должен проверять поведение, а для окон создавать настоящий виджет (QT_QPA_PLATFORM=offscreen), чтобы поймать несуществующие методы.
Ничего не коммить и не создавай git-репозиторий.

# Задание D: модели, ключи, настройки, расходы
Файлы: jarvis/llm/anthropic_provider.py, jarvis/llm/openai_provider.py, jarvis/llm/factory.py, jarvis/llm/settings.py, jarvis/llm/keys.py, jarvis/llm/budget.py, tests/test_providers.py, tests/test_llm_settings.py

## anthropic_provider.py: class AnthropicProvider(profile, api_key)
Официальный SDK: anthropic.Anthropic(api_key=..., base_url=... если задан, timeout=60, max_retries=2), client.messages.stream(...).
- Параметры: model, max_tokens, system, messages, tools (name, description, input_schema, eager_input_streaming=True), cache_control={"type":"ephemeral"} верхнего уровня, output_config={"effort": profile.effort} только если effort задан. НЕ передавать: temperature, top_p, top_k, thinking, tool_choice, fallbacks, prefill (дают ошибку 400).
- AssistantTurn с raw_key == profile.raw_key: отдавать raw (response.content) без изменений, вместе с thinking. Иначе собрать блоки text и tool_use из text и calls; пустой текст не отправлять.
- ToolTurn: ОДНО сообщение user со всеми tool_result (tool_use_id, content, is_error).
- Стоп: end_turn, stop_sequence -> "end"; tool_use -> "tools"; max_tokens, model_context_window_exceeded -> "length"; refusal -> "refusal". При "length" и "refusal" calls пустые (обрезанный вызов выполнять нельзя).
- Аргументы вызова проверь: input должен быть dict, иначе ToolCall.error. ValueError из итератора потока (битый JSON) -> LLMError.
- usage: input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens (могут быть None).
- Ошибки по цепочке от частного к общему: AuthenticationError, PermissionDeniedError -> auth "Ключ не подошёл. Проверьте его в настройках."; PaymentRequiredError, а также BadRequestError с "credit balance" -> credits "На балансе API закончились деньги."; RateLimitError, OverloadedError -> limit; NotFoundError -> bad_request "Модель не найдена."; APITimeoutError, APIConnectionError -> network "Нет связи с моделью."; APIStatusError -> other с кодом ответа.
## openai_provider.py: class OpenAIProvider(profile, api_key)
Совместимые API (Ollama, LM Studio, OpenRouter, DeepSeek, OpenCode Go) через httpx, POST {base_url}/chat/completions, stream=true, stream_options.include_usage=true, разбор SSE (строки data:, [DONE], комментарии с двоеточием, куски с пустым choices).
- tools в формате function; tool_calls приходят кусками по index: id и name в первом, arguments склеивать, разобрать JSON в конце; не dict или битый -> ToolCall.error, args={}. Нет id: придумать.
- ToolTurn -> по одному сообщению role=tool на вызов. raw: сообщение assistant вместе с reasoning_content, если оно пришло; вернуть его той же модели без изменений.
- reasoning_content НЕ передавать в on_text. effort -> reasoning_effort, если задан.
- Заголовки: Authorization только при наличии ключа; User-Agent "jarvis-assistant/0.2"; x-opencode-session: session_id только если хост base_url равен opencode.ai.
- usage: prompt_tokens минус prompt_tokens_details.cached_tokens = input, cached = cache_read. Нет usage: нули.
- finish_reason: stop -> end, tool_calls -> tools, length -> length, content_filter -> refusal; если вызовы есть, а причина stop -> tools. Обрыв потока без finish_reason -> LLMError network.
- Ключ отправлять только на https или на loopback (127.0.0.1, localhost, ::1); иначе LLMError. Редиректы не выполнять.
- Коды: 401, 403 auth; 402 credits; 429, 503, 529 limit; 404 bad_request; остальные other с кодом. Тело ошибки в сообщение не включать.
## Отмена (оба): cancel должен прерывать и ожидание первого байта. Запускай сторожевой поток, который при cancel закрывает поток или клиента, и превращай возникшую ошибку в Cancelled. Сторож всегда завершается вместе с запросом.
## factory.py: make_provider(profile, key: str | None) -> Provider; needs_key без ключа -> LLMError auth "Не задан ключ для модели X. Откройте настройки."
   test_profile(profile, key) -> str: короткий запрос с одним тестовым инструментом, вернуть "Работает: 0,8 с, вызывает инструменты." или "Отвечает, но инструменты не вызывает."; ошибки LLMError наружу.
## settings.py: load_settings(path=PROJECT_ROOT/"settings.json") и save_settings(settings, path). Нет файла: default_settings(). Запись атомарная (временный файл рядом и os.replace). Испорченный файл: SettingsError, файл не перезаписывать. Неизвестные поля игнорировать, типы проверять. Ключи в файл не писать. PROJECT_ROOT импортировать из jarvis.config.
   default_settings(): профили (id, title, kind, model, цены input/output/cache_read/cache_write):
   haiku "Claude Haiku 5.5" anthropic claude-haiku-5-5 effort low 0.10/0.50/0.01/0.125; sonnet "Claude Sonnet 5.5" claude-sonnet-5-5 effort medium max_tokens 16000 2/10/0.10/2.50; opus "Claude Opus 5.5" claude-opus-5-5 effort medium max_tokens 16000 4/20/0.20/5;
   deepseek-go "DeepSeek (OpenCode Go)" openai deepseek-v4.1-flash base_url https://opencode.ai/inference/go/openai/v1 subscription=True; ollama "Локальная (Ollama)" openai qwen3 base_url http://127.0.0.1:11434/v1 needs_key=False subscription=True. fast haiku, strong sonnet, лимит 5.0.
## keys.py: keyring, сервис "Jarvis". key_slot(profile) -> str: у всех профилей anthropic без base_url один общий ключ "anthropic"; у остальных по хосту base_url. get_key(profile), set_key(profile, value) (strip; пустое значение удаляет), has_key(profile). Ошибка хранилища -> LLMError с русским текстом.
## budget.py: class Budget(path=PROJECT_ROOT/"usage.json"), потокобезопасный, атомарная запись. add(profile_id, cost: float | None, usage), month_total() -> float, month_summary() -> str ("В этом месяце потрачено 12 центов, 34 запроса." с правильными формами слов; от доллара: "1 доллар 5 центов"; меньше цента: "меньше цента"), allowed(limit) -> bool (лимит 0 = без ограничения). Месяц по локальному времени, прошлые месяцы хранить. Испорченный файл: переименовать в usage.broken.json и начать заново.
Тесты: для Anthropic подмени HTTP через httpx-транспорт или фальшивый client с событиями; для OpenAI httpx.MockTransport (дай провайдеру необязательный параметр transport). Проверь отмену во время ожидания, общий tool_result, возврат raw, обрезанный вызов, что ключ не попадает в текст ошибок и журнал.
Проверка: .venv\Scripts\python.exe -m pytest tests/test_providers.py tests/test_llm_settings.py -q
