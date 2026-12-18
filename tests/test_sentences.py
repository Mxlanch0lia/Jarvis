"""Тесты деления потока на предложения и очистки markdown."""

from __future__ import annotations

import pytest

from jarvis.sentences import SentenceSplitter, strip_markdown


def collect(splitter: SentenceSplitter, *chunks: str) -> list[str]:
    """Скормить куски и завершить поток."""
    out: list[str] = []
    for chunk in chunks:
        out.extend(splitter.feed(chunk))
    out.extend(splitter.flush())
    return out


def test_simple_streaming_split() -> None:
    splitter = SentenceSplitter()
    assert splitter.feed("Первое предложение уже готово. ") == ["Первое предложение уже готово."]
    assert splitter.feed("Второе") == []
    assert splitter.feed(" предложение тоже готово! ") == ["Второе предложение тоже готово!"]
    assert splitter.flush() == []


def test_boundary_waits_for_next_chunk() -> None:
    splitter = SentenceSplitter()
    assert splitter.feed("Это предложение заканчивается точкой.") == []
    assert splitter.feed(" Продолжение идёт следом.") == ["Это предложение заканчивается точкой."]
    assert splitter.flush() == ["Продолжение идёт следом."]


def test_question_exclamation_and_ellipsis() -> None:
    text = "Как у тебя дела сегодня? Отлично, спасибо большое! Ну и хорошо… Пойдём дальше."
    assert collect(SentenceSplitter(), text) == [
        "Как у тебя дела сегодня?",
        "Отлично, спасибо большое!",
        "Ну и хорошо…",
        "Пойдём дальше.",
    ]


def test_newline_splits() -> None:
    splitter = SentenceSplitter()
    assert splitter.feed("Первая строка без точки\nВторая строка без точки\n") == [
        "Первая строка без точки",
        "Вторая строка без точки",
    ]
    assert splitter.flush() == []


@pytest.mark.parametrize(
    "text",
    [
        "Цена 3.5 доллара вполне нормальная. ",
        "Открой github.com и посмотри сайт. ",
        "Это т.е. пример для проверки. ",
        "Купи хлеб, молоко и т.д. Потом позвони маме. ",
        "В 2026 г. случилось важное событие. ",
        "А. С. Пушкин написал известный роман. ",
    ],
)
def test_does_not_split_inside_numbers_and_abbreviations(text: str) -> None:
    source = text.strip()
    splitter = SentenceSplitter()
    assert splitter.feed(source) == []
    result = splitter.flush()
    assert len(result) == 1
    assert result[0] == source


def test_abbreviation_then_real_sentence_end() -> None:
    text = "Купи хлеб и т.д. Потом позвони маме. "
    splitter = SentenceSplitter()
    # «т.д.» не режет фразу, поэтому после него предложение ещё не закончено.
    assert splitter.feed("Купи хлеб и т.д. ") == []
    out = splitter.feed("Потом позвони маме. ")
    assert out == ["Купи хлеб и т.д. Потом позвони маме."]
    assert splitter.flush() == []


def test_short_sentence_glued_to_next() -> None:
    splitter = SentenceSplitter()
    out = splitter.feed("Да. Это достаточно длинное предложение. ")
    assert out == ["Да. Это достаточно длинное предложение."]
    assert splitter.flush() == []


def test_several_short_sentences_glued() -> None:
    splitter = SentenceSplitter()
    out = splitter.feed("Да. Нет. А вот это уже длинное предложение. ")
    assert out == ["Да. Нет. А вот это уже длинное предложение."]


def test_trailing_short_sentence_flushed() -> None:
    splitter = SentenceSplitter()
    assert splitter.feed("Это длинное первое предложение. Да.") == [
        "Это длинное первое предложение."
    ]
    assert splitter.flush() == ["Да."]
    assert splitter.flush() == []


def test_chunks_inside_decimal_and_domain() -> None:
    splitter = SentenceSplitter()
    assert collect(splitter, "Версия 3", ".", "5 уже вышла. ", "Сайт github", ".", "com работает.") == [
        "Версия 3.5 уже вышла.",
        "Сайт github.com работает.",
    ]


def test_whitespace_is_normalized() -> None:
    splitter = SentenceSplitter()
    out = collect(splitter, "  Привет,   как   дела?   Всё   хорошо.  ")
    assert out == ["Привет, как дела?", "Всё хорошо."]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("**Жирный** текст и `код`", "Жирный текст и код"),
        ("## Заголовок\nТекст", "Заголовок Текст"),
        ("- Первый пункт\n- Второй пункт", "Первый пункт Второй пункт"),
        ("* Раз\n+ Два\n1. Три\n2) Четыре", "Раз Два Три Четыре"),
        ("Смотри [сайт](https://example.com) тут", "Смотри сайт тут"),
        ("Это [ссылка](url) и ещё [одна](other).", "Это ссылка и ещё одна."),
        (
            "Вот код:\n```python\nprint('hi')\n```\nГотово.",
            "Вот код: код на экране Готово.",
        ),
        ("Начало ```js\nlet x = 1;\n``` конец", "Начало код на экране конец"),
        ("", ""),
    ],
)
def test_strip_markdown(source: str, expected: str) -> None:
    assert strip_markdown(source) == expected


def test_strip_markdown_leaves_plain_text() -> None:
    assert strip_markdown("Обычный текст без разметки.") == "Обычный текст без разметки."
