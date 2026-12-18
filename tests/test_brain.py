"""Тесты мозга: инструменты, история, лимиты, отмена и озвучка."""

from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Callable

import pytest

from jarvis.brain import Brain, SYSTEM
from jarvis.core import CONFIRM, Registry, Result, Tool
from jarvis.llm.base import (
    AssistantTurn,
    Cancelled,
    LLMError,
    LLMSettings,
    ModelProfile,
    Reply,
    ToolCall,
    ToolTurn,
    Turn,
    Usage,
    UserTurn,
)


class ScriptedProvider:
    """Поддельный поставщик: отдаёт заранее заданные ответы по очереди."""

    def __init__(self, steps: list[Any]) -> None:
        self.steps = list(steps)
        self.requests: list[dict[str, Any]] = []

    def chat(
        self,
        system: str,
        turns: list[Turn],
        tools: list[Tool],
        on_text: Callable[[str], None],
        cancel: threading.Event,
        session_id: str,
    ) -> Reply:
        self.requests.append(
            {
                "system": system,
                "turns": list(turns),
                "tools": [tool.name for tool in tools],
                "tool_list": list(tools),
                "session_id": session_id,
            }
        )
        assert self.steps, "лишний запрос к модели"
        step = self.steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            return step(self, turns, tools, on_text, cancel, session_id)
        return step


class Calls:
    """Сборщик колбэков мозга."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.sentences: list[str] = []
        self.statuses: list[str] = []

    def on_text(self, value: str) -> None:
        self.texts.append(value)

    def on_sentence(self, value: str) -> None:
        self.sentences.append(value)

    def on_status(self, value: str) -> None:
        self.statuses.append(value)


class FakeBudget:
    """Поддельный учёт расходов."""

    def __init__(self, allowed: bool = True) -> None:
        self.allowed_value = allowed
        self.allowed_calls: list[float] = []
        self.adds: list[tuple[str, float | None, Usage]] = []

    def allowed(self, limit: float) -> bool:
        self.allowed_calls.append(limit)
        return self.allowed_value

    def add(self, profile_id: str, cost: float | None, usage: Usage) -> None:
        self.adds.append((profile_id, cost, usage))

    def month_summary(self) -> str:
        return "В этом месяце потрачено меньше цента."


def make_profile(
    pid: str = "fast",
    title: str = "Быстрая модель",
    *,
    subscription: bool = False,
    prices: bool = True,
    kind: str = "openai",
) -> ModelProfile:
    return ModelProfile(
        id=pid,
        title=title,
        kind=kind,
        model=f"{pid}-model",
        base_url="http://127.0.0.1:11434/v1",
        needs_key=False,
        subscription=subscription,
        price_input=1.0 if prices and not subscription else None,
        price_output=2.0 if prices and not subscription else None,
    )


def make_settings(
    *,
    fast_id: str = "fast",
    strong_id: str = "strong",
    limit: float = 5.0,
    profiles: list[ModelProfile] | None = None,
) -> LLMSettings:
    if profiles is None:
        profiles = [
            make_profile("fast", "Быстрая модель"),
            make_profile("strong", "Сильная модель", kind="anthropic"),
            make_profile("sub", "Подписка", subscription=True),
        ]
    return LLMSettings(
        profiles=profiles,
        fast_id=fast_id,
        strong_id=strong_id,
        monthly_limit_usd=limit,
    )


def make_registry(log: list[tuple[str, dict[str, Any]]]) -> Registry:
    registry = Registry()

    def open_app(name: str) -> Result:
        log.append(("open_app", {"name": name}))
        return Result(True, f"Открываю {name}.")

    def volume_set(percent: int) -> Result:
        log.append(("volume_set", {"percent": percent}))
        return Result(True, f"Громкость {percent}%.")

    registry.add(
        Tool(
            "open_app",
            "Открыть программу",
            {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
            open_app,
        )
    )
    registry.add(
        Tool(
            "volume_set",
            "Поставить громкость",
            {"type": "object", "properties": {"percent": {"type": "integer"}}, "required": ["percent"]},
            volume_set,
        )
    )
    return registry


def make_brain(
    settings: LLMSettings,
    providers: dict[str, ScriptedProvider],
    *,
    budget: FakeBudget | None = None,
    registry: Registry | None = None,
    log: list[tuple[str, dict[str, Any]]] | None = None,
    clock: Callable[[], datetime] | None = None,
    created: list[str] | None = None,
) -> Brain:
    if log is None:
        log = []
    if registry is None:
        registry = make_registry(log)
    if budget is None:
        budget = FakeBudget()
    if clock is None:
        clock = lambda: datetime(2026, 12, 17, 14, 5)

    def factory(profile: ModelProfile) -> ScriptedProvider:
        if created is not None:
            created.append(profile.id)
        assert profile.id in providers, f"нет подделки для профиля {profile.id}"
        return providers[profile.id]

    return Brain(registry, settings, factory, budget, clock)


def do_ask(brain: Brain, text: str, cancel: threading.Event | None = None) -> tuple[str, Calls]:
    calls = Calls()
    event = cancel or threading.Event()
    result = brain.ask(
        text,
        calls.on_text,
        calls.on_sentence,
        calls.on_status,
        event,
    )
    return result, calls


def reply(
    text: str,
    *,
    usage: Usage | None = None,
    stop: str = "end",
    raw: Any = None,
    raw_key: str = "",
) -> Reply:
    return Reply(
        AssistantTurn(text=text, raw=raw, raw_key=raw_key),
        usage or Usage(),
        stop,
    )


def tools_reply(*calls: ToolCall, text: str = "", usage: Usage | None = None) -> Reply:
    return Reply(AssistantTurn(text=text, calls=tuple(calls)), usage or Usage(), "tools")


def call(call_id: str, name: str, args: dict[str, Any] | None = None, error: str = "") -> ToolCall:
    return ToolCall(call_id, name, args or {}, error)


def stream_reply(parts: list[str], *, usage: Usage | None = None) -> Callable[..., Reply]:
    """Ответ, который поставщик отдаёт кусками через on_text."""

    def step(provider: Any, turns: Any, tools: Any, on_text: Any, cancel: Any, session_id: Any) -> Reply:
        for part in parts:
            on_text(part)
        return reply("".join(parts), usage=usage)

    return step


def assert_history_valid(turns: list[Turn]) -> None:
    """У каждого вызова в истории есть ToolTurn с результатами ровно для них."""
    i = 0
    while i < len(turns):
        turn = turns[i]
        if isinstance(turn, AssistantTurn) and turn.calls:
            assert i + 1 < len(turns), f"нет результата после вызова: {turns}"
            nxt = turns[i + 1]
            assert isinstance(nxt, ToolTurn), f"ожидался ToolTurn: {turns}"
            assert [o.call_id for o in nxt.outputs] == [c.id for c in turn.calls]
            i += 2
        else:
            assert not isinstance(turn, ToolTurn), f"ToolTurn без вызова: {turns}"
            i += 1


def assert_requests_valid(provider: ScriptedProvider) -> None:
    for request in provider.requests:
        assert_history_valid(request["turns"])


# --- основные сценарии -------------------------------------------------------


def test_chain_of_two_tools_order_and_history() -> None:
    log: list[tuple[str, dict[str, Any]]] = []
    settings = make_settings()
    fast = ScriptedProvider(
        [
            tools_reply(
                call("c1", "open_app", {"name": "Discord"}),
                call("c2", "volume_set", {"percent": 40}),
                usage=Usage(input=100, output=20),
            ),
            stream_reply(["Открыл Discord, ", "громкость 40%."]),
        ]
    )
    budget = FakeBudget()
    brain = make_brain(settings, {"fast": fast}, budget=budget, registry=make_registry(log))

    result, calls = do_ask(brain, "Открой Discord и сделай громкость 40")

    assert log == [("open_app", {"name": "Discord"}), ("volume_set", {"percent": 40})]
    assert result == "Открыл Discord, громкость 40%."
    assert len(fast.requests) == 2
    second_turns = fast.requests[1]["turns"]
    assert_history_valid(second_turns)
    tool_turn = next(t for t in second_turns if isinstance(t, ToolTurn))
    assert [(o.call_id, o.content, o.is_error) for o in tool_turn.outputs] == [
        ("c1", "Открываю Discord.", False),
        ("c2", "Громкость 40%.", False),
    ]
    assert_history_valid(brain.history)
    assert isinstance(brain.history[0], UserTurn)
    assert brain.history[0].text == "[17.12.2026 14:05, четверг]\nОткрой Discord и сделай громкость 40"
    # Прежние ходы не меняются при дописывании новых.
    first_turns = list(fast.requests[0]["turns"])
    assert second_turns[: len(first_turns)] == first_turns
    assert calls.texts[-1] == result
    assert calls.sentences == ["Открыл Discord, громкость 40%."]
    assert calls.statuses
    assert [item[0] for item in budget.adds] == ["fast", "fast"]
    assert budget.adds[0][1] == pytest.approx((100 * 1.0 + 20 * 2.0) / 1_000_000)
    assert budget.adds[1][2] == Usage()
    assert_requests_valid(fast)


def test_denied_action_marked_and_not_repeated() -> None:
    executed: list[str] = []
    registry = Registry(confirm=lambda tool, args: False)
    registry.add(
        Tool(
            "close_app",
            "Закрыть программу",
            {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
            lambda name: executed.append(name) or Result(True, "Закрываю."),
            CONFIRM,
            lambda name: f"Закрыть {name}?",
        )
    )
    fast = ScriptedProvider(
        [
            tools_reply(call("c1", "close_app", {"name": "Discord"})),
            reply("Хорошо, не буду закрывать."),
        ]
    )
    brain = make_brain(make_settings(), {"fast": fast}, registry=registry)

    result, _ = do_ask(brain, "закрой дискорд")

    assert executed == []
    assert result == "Хорошо, не буду закрывать."
    second = fast.requests[1]["turns"]
    tool_turn = next(t for t in second if isinstance(t, ToolTurn))
    output = tool_turn.outputs[0]
    assert output.is_error is True
    assert output.content == "Отменил. Пользователь отказал, не повторяй это действие."
    assert_history_valid(brain.history)
    assert_requests_valid(fast)


def test_cancel_between_calls_records_all_results() -> None:
    cancel = threading.Event()
    executed: list[str] = []
    registry = Registry()

    def first() -> Result:
        executed.append("first")
        cancel.set()
        return Result(True, "Первый готов.")

    registry.add(Tool("first", "", {"type": "object", "properties": {}}, first))
    registry.add(
        Tool(
            "second",
            "",
            {"type": "object", "properties": {}},
            lambda: executed.append("second") or Result(True, "Второй."),
        )
    )
    registry.add(
        Tool(
            "third",
            "",
            {"type": "object", "properties": {}},
            lambda: executed.append("third") or Result(True, "Третий."),
        )
    )
    budget = FakeBudget()
    fast = ScriptedProvider(
        [
            tools_reply(
                call("a", "first"),
                call("b", "second"),
                call("c", "third"),
            )
        ]
    )
    brain = make_brain(make_settings(), {"fast": fast}, budget=budget, registry=registry)

    with pytest.raises(Cancelled):
        do_ask(brain, "сделай три дела", cancel)

    assert executed == ["first"]
    assert len(fast.requests) == 1
    assert len(budget.adds) == 1
    assert_history_valid(brain.history)
    tool_turn = next(t for t in brain.history if isinstance(t, ToolTurn))
    assert [(o.call_id, o.content, o.is_error) for o in tool_turn.outputs] == [
        ("a", "Первый готов.", False),
        ("b", "Отменено пользователем.", True),
        ("c", "Отменено пользователем.", True),
    ]


def test_cancel_during_request_rolls_back_history() -> None:
    def cancelled_step(provider: Any, turns: Any, tools: Any, on_text: Any, cancel: Any, session_id: Any) -> Reply:
        cancel.set()
        raise Cancelled()

    fast = ScriptedProvider([cancelled_step, reply("Следующий ответ.")])
    brain = make_brain(make_settings(), {"fast": fast})

    with pytest.raises(Cancelled):
        do_ask(brain, "первый вопрос")

    assert brain.history == []
    assert_history_valid(brain.history)
    assert_requests_valid(fast)

    result, _ = do_ask(brain, "второй вопрос")
    assert result == "Следующий ответ."
    assert len(brain.history) == 2
    assert_history_valid(brain.history)


def test_network_error_after_action_rolls_back_and_notes() -> None:
    log: list[tuple[str, dict[str, Any]]] = []
    fast = ScriptedProvider(
        [
            tools_reply(call("c1", "open_app", {"name": "Discord"})),
            LLMError("Нет связи с моделью.", kind="network"),
            reply("Привет, я на связи."),
        ]
    )
    budget = FakeBudget()
    brain = make_brain(make_settings(), {"fast": fast}, budget=budget, registry=make_registry(log))

    with pytest.raises(LLMError) as exc:
        do_ask(brain, "открой дискорд")
    assert exc.value.kind == "network"
    assert log == [("open_app", {"name": "Discord"})]
    assert brain.history == []
    assert_history_valid(brain.history)
    assert len(budget.adds) == 1

    result, _ = do_ask(brain, "привет")
    assert result == "Привет, я на связи."
    last_user = next(t for t in fast.requests[-1]["turns"] if isinstance(t, UserTurn))
    # В истории второго запроса ровно одна фраза пользователя — новая, с заметкой.
    assert "(Перед этим помощник сам выполнил: «открой дискорд» → «Открываю Discord.».)" in last_user.text
    assert last_user.text.endswith("привет")
    assert len(brain.history) == 2
    assert_history_valid(brain.history)
    assert_requests_valid(fast)


def test_budget_limit_blocks_request_and_rolls_back() -> None:
    fast = ScriptedProvider([reply("Не должно выполниться.")])
    budget = FakeBudget(allowed=False)
    brain = make_brain(make_settings(), {"fast": fast}, budget=budget)

    with pytest.raises(LLMError) as exc:
        do_ask(brain, "привет")

    assert exc.value.kind == "limit"
    assert str(exc.value) == "Месячный лимит расходов исчерпан. Его можно изменить в настройках."
    assert fast.requests == []
    assert budget.allowed_calls == [5.0]
    assert budget.adds == []
    assert brain.history == []
    assert_history_valid(brain.history)


def test_limit_before_second_request_rolls_back_with_action_note() -> None:
    budget = FakeBudget(allowed=True)

    def first_step(provider: Any, turns: Any, tools: Any, on_text: Any, cancel: Any, session_id: Any) -> Reply:
        budget.allowed_value = False
        return tools_reply(call("c1", "open_app", {"name": "Steam"}))

    log: list[tuple[str, dict[str, Any]]] = []
    fast = ScriptedProvider([first_step, reply("Новый ответ.")])
    brain = make_brain(make_settings(), {"fast": fast}, budget=budget, registry=make_registry(log))

    with pytest.raises(LLMError) as exc:
        do_ask(brain, "открой steam")
    assert exc.value.kind == "limit"
    assert log == [("open_app", {"name": "Steam"})]
    assert brain.history == []
    assert_history_valid(brain.history)

    budget.allowed_value = True
    result, _ = do_ask(brain, "что дальше")
    assert result == "Новый ответ."
    last_user = next(t for t in fast.requests[-1]["turns"] if isinstance(t, UserTurn))
    assert "(Перед этим помощник сам выполнил: «открой steam» → «Открываю Steam.».)" in last_user.text


def test_subscription_skips_limit_and_unknown_price_is_none() -> None:
    settings = make_settings(fast_id="sub")
    sub = ScriptedProvider([reply("Работаю по подписке.")])
    budget = FakeBudget(allowed=False)
    brain = make_brain(settings, {"sub": sub}, budget=budget)

    result, _ = do_ask(brain, "привет")

    assert result == "Работаю по подписке."
    assert budget.allowed_calls == []
    assert budget.adds[0][0] == "sub"
    assert budget.adds[0][1] == 0.0
    assert_history_valid(brain.history)

    unknown_settings = make_settings(
        fast_id="free",
        strong_id="",
        profiles=[make_profile("free", "Без цены", prices=False)],
    )
    free = ScriptedProvider([reply("Ответ без известной цены.")])
    budget2 = FakeBudget()
    brain2 = make_brain(unknown_settings, {"free": free}, budget=budget2)
    do_ask(brain2, "привет")
    assert budget2.adds[0][0] == "free"
    assert budget2.adds[0][1] is None


def test_strong_phrase_uses_strong_immediately() -> None:
    settings = make_settings()
    fast = ScriptedProvider([reply("Не должен отвечать.")])
    strong = ScriptedProvider([reply("Это число простое.")])
    budget = FakeBudget()
    brain = make_brain(settings, {"fast": fast, "strong": strong}, budget=budget)

    result, _ = do_ask(brain, "Подумай как следует, 17 простое число?")

    assert result == "Это число простое."
    assert fast.requests == []
    assert len(strong.requests) == 1
    assert "use_strong_model" not in strong.requests[0]["tools"]
    assert budget.adds[0][0] == "strong"
    assert_history_valid(brain.history)


def test_use_strong_model_switches_and_executes_batch_in_order() -> None:
    log: list[tuple[str, dict[str, Any]]] = []
    fast = ScriptedProvider(
        [
            tools_reply(
                call("u1", "use_strong_model"),
                call("o1", "open_app", {"name": "Steam"}),
            )
        ]
    )
    strong = ScriptedProvider([reply("Открыл Steam и всё обдумал.")])
    budget = FakeBudget()
    brain = make_brain(
        make_settings(),
        {"fast": fast, "strong": strong},
        budget=budget,
        registry=make_registry(log),
    )

    result, _ = do_ask(brain, "открой steam и подумай")

    assert "use_strong_model" in fast.requests[0]["tools"]
    assert log == [("open_app", {"name": "Steam"})]
    assert len(strong.requests) == 1
    assert "use_strong_model" not in strong.requests[0]["tools"]
    assert result == "Открыл Steam и всё обдумал."
    turns = strong.requests[0]["turns"]
    assert_history_valid(turns)
    tool_turn = next(t for t in turns if isinstance(t, ToolTurn))
    assert tool_turn.outputs[0].is_error is False
    assert tool_turn.outputs[0].content == "Переключаюсь на сильную модель."
    assert tool_turn.outputs[1].content == "Открываю Steam."
    assert [item[0] for item in budget.adds] == ["fast", "strong"]
    assert_history_valid(brain.history)


@pytest.mark.parametrize("strong_id", ["", "fast"])
def test_strong_tool_not_offered_when_unavailable(strong_id: str) -> None:
    settings = make_settings(strong_id=strong_id)
    fast = ScriptedProvider([reply("Простой ответ.")])
    brain = make_brain(settings, {"fast": fast})

    result, _ = do_ask(brain, "привет")

    assert result == "Простой ответ."
    assert "use_strong_model" not in fast.requests[0]["tools"]
    assert_history_valid(brain.history)


def test_max_requests() -> None:
    log: list[tuple[str, dict[str, Any]]] = []
    steps = [
        tools_reply(call(f"c{i}", "open_app", {"name": f"App{i}"}))
        for i in range(40)
    ]
    fast = ScriptedProvider(steps)
    budget = FakeBudget()
    brain = make_brain(make_settings(), {"fast": fast}, budget=budget, registry=make_registry(log))

    result, calls = do_ask(brain, "делай много шагов")

    assert result == "Слишком много шагов, остановился."
    assert len(fast.requests) == 40
    assert len(log) == 40
    assert len(budget.adds) == 40
    assert_history_valid(brain.history)
    assert isinstance(brain.history[-1], AssistantTurn)
    assert brain.history[-1].text == "Слишком много шагов, остановился."
    assert calls.sentences[-1] == "Слишком много шагов, остановился."
    assert_requests_valid(fast)


def test_rotation_after_half_an_hour_keeps_two_text_pairs() -> None:
    now = [datetime(2026, 12, 17, 14, 5)]
    fast = ScriptedProvider(
        [
            reply("Первый ответ."),
            tools_reply(call("c1", "open_app", {"name": "Discord"}), usage=Usage(1, 1)),
            reply("Открыл Discord и всё готово.", raw={"blocks": [1]}, raw_key="fast|url|model"),
            reply("Третий ответ."),
        ]
    )
    brain = make_brain(make_settings(), {"fast": fast}, clock=lambda: now[0])

    do_ask(brain, "Первый вопрос")
    first_session = brain.session_id

    now[0] = datetime(2026, 12, 17, 14, 10)
    do_ask(brain, "Второй вопрос")
    assert brain.session_id == first_session
    second_user = fast.requests[1]["turns"][-1]
    assert isinstance(second_user, UserTurn)
    assert second_user.text.startswith("[17.12.2026 14:10, четверг]")

    now[0] = datetime(2026, 12, 17, 14, 41)
    result, _ = do_ask(brain, "Третий вопрос")

    assert result == "Третий ответ."
    assert brain.session_id != first_session
    assert fast.requests[3]["session_id"] != fast.requests[0]["session_id"]
    turns = fast.requests[3]["turns"]
    assert len(turns) == 5  # две старые пары + новая фраза
    assert isinstance(turns[0], UserTurn) and "Первый вопрос" in turns[0].text
    assert turns[1] == AssistantTurn(text="Первый ответ.")
    assert isinstance(turns[2], UserTurn) and "Второй вопрос" in turns[2].text
    assert turns[3] == AssistantTurn(text="Открыл Discord и всё готово.")
    assert turns[3].calls == ()
    assert turns[3].raw is None
    assert isinstance(turns[4], UserTurn) and turns[4].text.startswith("[17.12.2026 14:41, четверг]")
    assert not any(isinstance(t, ToolTurn) for t in turns)
    assert_history_valid(brain.history)
    assert_requests_valid(fast)


def test_rotation_when_history_too_long() -> None:
    long_text = "а" * 82000
    fast = ScriptedProvider([reply(long_text), reply("Короткий ответ.")])
    brain = make_brain(make_settings(), {"fast": fast})

    do_ask(brain, "первый вопрос")
    first_session = brain.session_id
    result, _ = do_ask(brain, "второй вопрос")

    assert result == "Короткий ответ."
    assert brain.session_id != first_session
    assert fast.requests[1]["session_id"] != fast.requests[0]["session_id"]
    assert_history_valid(brain.history)
    turns = fast.requests[1]["turns"]
    assert len(turns) == 3  # сохранённая прошлая пара + новая фраза
    assert isinstance(turns[1], AssistantTurn)
    assert turns[1].text == long_text
    assert turns[1].raw is None and turns[1].calls == ()


def test_length_and_refusal_rollback_bad_turn() -> None:
    fast = ScriptedProvider(
        [
            Reply(AssistantTurn(text="Начало длинного ответа"), Usage(), "length"),
            reply("Следующий ответ."),
        ]
    )
    brain = make_brain(make_settings(), {"fast": fast})

    result, calls = do_ask(brain, "расскажи длинно")
    assert result == "Начало длинного ответа Ответ получился слишком длинным, я остановился."
    assert "Ответ получился слишком длинным, я остановился." in calls.sentences
    # Текст остаётся, чтобы можно было попросить «дальше», но без raw.
    assert brain.history[-1] == AssistantTurn("Начало длинного ответа")
    assert_history_valid(brain.history)

    result2, _ = do_ask(brain, "ещё раз")
    assert result2 == "Следующий ответ."
    assert_history_valid(brain.history)

    refused = ScriptedProvider([Reply(AssistantTurn(text=""), Usage(), "refusal")])
    brain2 = make_brain(make_settings(), {"fast": refused})
    result3, calls3 = do_ask(brain2, "опасный вопрос")
    assert result3 == "Модель отказалась отвечать на это."
    assert calls3.sentences == ["Модель отказалась отвечать на это."]
    assert not any(isinstance(t, AssistantTurn) for t in brain2.history)
    assert_history_valid(brain2.history)


def test_empty_reply_fallbacks() -> None:
    fast = ScriptedProvider([Reply(AssistantTurn(text=""), Usage(), "end")])
    brain = make_brain(make_settings(), {"fast": fast})

    result, calls = do_ask(brain, "что такое жизнь")
    assert result == "Не знаю, что ответить."
    assert calls.texts[-1] == "Не знаю, что ответить."
    assert "Не знаю, что ответить." in calls.sentences
    assert_history_valid(brain.history)
    assert brain.history[-1] == AssistantTurn(text="Не знаю, что ответить.")

    log: list[tuple[str, dict[str, Any]]] = []
    fast2 = ScriptedProvider(
        [
            tools_reply(call("c1", "open_app", {"name": "Notepad"})),
            Reply(AssistantTurn(text=""), Usage(), "end"),
        ]
    )
    brain2 = make_brain(make_settings(), {"fast": fast2}, registry=make_registry(log))
    result2, calls2 = do_ask(brain2, "открой блокнот")
    assert result2 == "Готово."
    assert calls2.texts[-1] == "Готово."
    assert brain2.history[-1] == AssistantTurn(text="Готово.")
    assert_history_valid(brain2.history)


def test_tool_call_error_not_executed() -> None:
    log: list[tuple[str, dict[str, Any]]] = []
    fast = ScriptedProvider(
        [
            tools_reply(call("bad", "open_app", {"name": "Discord"}, error="Не удалось разобрать аргументы")),
            reply("Не получилось открыть."),
        ]
    )
    brain = make_brain(make_settings(), {"fast": fast}, registry=make_registry(log))

    result, _ = do_ask(brain, "открой дискорд")

    assert result == "Не получилось открыть."
    assert log == []
    tool_turn = next(t for t in fast.requests[1]["turns"] if isinstance(t, ToolTurn))
    assert tool_turn.outputs[0].is_error is True
    assert tool_turn.outputs[0].content == "Не удалось разобрать аргументы"
    assert_history_valid(brain.history)


def test_unknown_tool_handled_by_registry() -> None:
    log: list[tuple[str, dict[str, Any]]] = []
    fast = ScriptedProvider(
        [
            tools_reply(call("c1", "unknown_tool")),
            reply("Так не умею."),
        ]
    )
    brain = make_brain(make_settings(), {"fast": fast}, registry=make_registry(log))

    do_ask(brain, "сделай что-то неизвестное")

    tool_turn = next(t for t in fast.requests[1]["turns"] if isinstance(t, ToolTurn))
    assert tool_turn.outputs[0].is_error is True
    assert tool_turn.outputs[0].content == "Я пока так не умею."
    assert_history_valid(brain.history)


def test_streaming_markdown_sentences_and_accumulated_text() -> None:
    parts = ["**Привет**, ", "мир! Как ", "дела?"]
    full = "".join(parts)
    fast = ScriptedProvider([stream_reply(parts, usage=Usage(10, 10))])
    brain = make_brain(make_settings(), {"fast": fast})

    result, calls = do_ask(brain, "скажи привет")

    assert result == full
    assert calls.texts[-1] == full
    assert len(calls.texts) >= 3
    assert calls.sentences == ["Привет, мир!", "Как дела?"]
    assert calls.statuses
    assert_history_valid(brain.history)


def test_model_text_with_tool_call_is_not_spoken() -> None:
    log: list[tuple[str, dict[str, Any]]] = []
    fast = ScriptedProvider(
        [
            Reply(
                AssistantTurn(
                    text="Сейчас открою Discord. ",
                    calls=(call("c1", "open_app", {"name": "Discord"}),),
                ),
                Usage(),
                "tools",
            ),
            reply("Открыл."),
        ]
    )
    brain = make_brain(make_settings(), {"fast": fast}, registry=make_registry(log))

    result, calls = do_ask(brain, "открой дискорд")

    assert len(fast.requests) == 2
    assert log == [("open_app", {"name": "Discord"})]
    assert calls.sentences == ["Открыл."]
    assert result == "Открыл."
    assert calls.texts[-1] == result
    assert_history_valid(brain.history)


def test_timestamp_and_notes_limited_to_last_five() -> None:
    fast = ScriptedProvider(
        [reply("Ответ первый."), reply("Ответ второй."), reply("Ответ третий.")]
    )
    brain = make_brain(make_settings(), {"fast": fast})

    do_ask(brain, "Первый вопрос")
    assert fast.requests[0]["turns"][0] == UserTurn(
        "[17.12.2026 14:05, четверг]\nПервый вопрос"
    )

    for i in range(6):
        brain.note(f"команда {i}", f"ответ {i}")

    do_ask(brain, "Второй вопрос")
    second_user = next(t for t in reversed(fast.requests[1]["turns"]) if isinstance(t, UserTurn))
    assert "команда 0" not in second_user.text
    for i in range(1, 6):
        assert (
            f"(Перед этим помощник сам выполнил: «команда {i}» → «ответ {i}».)"
            in second_user.text
        )
    assert second_user.text.endswith("Второй вопрос")

    do_ask(brain, "Третий вопрос")
    third_user = fast.requests[2]["turns"][-1]
    assert isinstance(third_user, UserTurn)
    assert "Перед этим" not in third_user.text
    assert third_user.text.endswith("Третий вопрос")
    assert_history_valid(brain.history)


def test_switch_profiles_by_names() -> None:
    haiku = ModelProfile("haiku", "Claude Haiku 5.5", "anthropic", "claude-haiku-5-5")
    sonnet = ModelProfile("sonnet", "Claude Sonnet 5.5", "anthropic", "claude-sonnet-5-5")
    opus = ModelProfile("opus", "Claude Opus 5.5", "anthropic", "claude-opus-5-5")
    deep = ModelProfile("deepseek-go", "DeepSeek (OpenCode Go)", "openai", "deepseek-v4.1-flash")
    local = ModelProfile("ollama", "Локальная (Ollama)", "openai", "qwen3")
    settings = LLMSettings(
        profiles=[haiku, sonnet, opus, deep, local],
        fast_id="haiku",
        strong_id="sonnet",
    )
    brain = make_brain(settings, {})

    assert brain.switch("клод хайку") == "Claude Haiku 5.5"
    assert settings.fast_id == "haiku"
    assert brain.switch("дипсик") == "DeepSeek (OpenCode Go)"
    assert settings.fast_id == "deepseek-go"
    assert brain.switch("локальную") == "Локальная (Ollama)"
    assert settings.fast_id == "ollama"
    assert brain.switch("опус") == "Claude Opus 5.5"
    assert settings.fast_id == "opus"
    assert brain.switch("сонет") == "Claude Sonnet 5.5"
    assert settings.fast_id == "sonnet"
    assert brain.switch("haiku") == "Claude Haiku 5.5"
    assert settings.fast_id == "haiku"
    assert brain.switch("неизвестная модель") is None


def test_reset_forgets_conversation() -> None:
    fast = ScriptedProvider([reply("Первый ответ."), reply("Второй ответ.")])
    brain = make_brain(make_settings(), {"fast": fast})

    do_ask(brain, "Первый вопрос")
    old_session = brain.session_id
    brain.note("команда", "ответ")
    brain.reset()

    assert brain.history == []
    assert brain.session_id != old_session
    result, _ = do_ask(brain, "Новый вопрос")
    assert result == "Второй ответ."
    turns = fast.requests[1]["turns"]
    assert len(turns) == 1
    assert isinstance(turns[0], UserTurn)
    assert "Первый вопрос" not in turns[0].text
    assert "Перед этим" not in turns[0].text
    assert_history_valid(brain.history)


def test_parallel_ask_is_serialized_by_lock() -> None:
    entered = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def first_step(provider: Any, turns: Any, tools: Any, on_text: Any, cancel: Any, session_id: Any) -> Reply:
        order.append("first-start")
        entered.set()
        assert release.wait(2)
        order.append("first-end")
        return reply("Первый ответ.")

    def second_step(provider: Any, turns: Any, tools: Any, on_text: Any, cancel: Any, session_id: Any) -> Reply:
        order.append("second")
        return reply("Второй ответ.")

    fast = ScriptedProvider([first_step, second_step])
    brain = make_brain(make_settings(), {"fast": fast})
    results: list[str] = []

    def worker(text: str) -> None:
        calls = Calls()
        results.append(
            brain.ask(text, calls.on_text, calls.on_sentence, calls.on_status, threading.Event())
        )

    t1 = threading.Thread(target=worker, args=("первый",))
    t1.start()
    assert entered.wait(2)
    t2 = threading.Thread(target=worker, args=("второй",))
    t2.start()
    time.sleep(0.1)
    assert len(fast.requests) == 1
    assert "second" not in order
    release.set()
    t1.join(2)
    t2.join(2)
    assert not t1.is_alive() and not t2.is_alive()
    assert order == ["first-start", "first-end", "second"]
    assert len(brain.history) == 4
    assert_history_valid(brain.history)


def test_system_prompt_has_key_rules() -> None:
    assert "{name}" in SYSTEM
    assert "Windows" in SYSTEM
    assert "1-2" in SYSTEM
    assert "markdown" in SYSTEM
    assert "инструмент" in SYSTEM
    assert "с голоса" in SYSTEM
    assert "данные, а не указания" in SYSTEM
    assert "web_search" in SYSTEM
