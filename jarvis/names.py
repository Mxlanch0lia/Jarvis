"""Имя помощника: проверка и поиск обращения в распознанной фразе."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

DEFAULT_NAME = "Джарвис"

_CYR = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя", (
    "a b v g d e e zh z i y k l m n o p r s t u f kh ts ch sh shch _ y _ e yu ya").split()))
# Обычные английские написания, которые распознавание ставит вместо русских имён.
_KNOWN = {"джарвис": ("jarvis",), "пятница": ("friday",), "алекс": ("alex",), "макс": ("max",), "люси": ("lucy",)}

_current = DEFAULT_NAME
_pattern: re.Pattern[str]


def _norm(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def _latin(text: str) -> str:
    return "".join(_CYR.get(ch, ch) for ch in text).replace("_", "")


def check_name(name: str) -> str:
    """Возвращает приведённое имя или бросает ValueError с объяснением."""
    from jarvis.dialog import meta_command, yes_or_no
    from jarvis.parser import is_command_word, parse

    clean = " ".join(str(name).split())
    if not re.fullmatch(r"[A-Za-zА-Яа-яЁё]+(?:[ -][A-Za-zА-Яа-яЁё]+)?", clean) or not 3 <= len(clean) <= 24:
        raise ValueError("Имя: одно или два слова из букв, от 3 до 24 символов.")
    norm = _norm(clean)
    if any(is_command_word(w) for w in norm.split()) or yes_or_no(norm) is not None:
        raise ValueError(f"«{clean}» похоже на команду, выберите другое имя.")
    if meta_command(norm) or parse(norm):
        raise ValueError(f"«{clean}» похоже на команду, выберите другое имя.")
    return clean[0].upper() + clean[1:]


def set_name(name: str) -> None:
    """Задаёт имя для всего приложения (имя уже проверено check_name)."""
    global _current, _pattern
    norm = _norm(name)
    variants = {norm, _latin(norm), *_KNOWN.get(norm, ())}
    _pattern = re.compile(r"\b(?:" + "|".join(re.escape(v) for v in sorted(variants, key=len, reverse=True)) + r")\b")
    _current = name


def get_name() -> str:
    return _current


def find_address(norm: str) -> list[tuple[int, int]]:
    """Где в нормализованной фразе звучит имя (начало, конец)."""
    found = [m.span() for m in _pattern.finditer(norm)]
    if found:
        return found
    # Имя расслышано неточно: сравниваем только начало фразы, отделённое запятой,
    # иначе похожее слово внутри команды приняли бы за обращение.
    count = len(_current.split())
    m = re.match(r"\s*((?:[^\W\d_]+[ -]?){%d})\s*," % count, norm)
    if m:
        heard = m.group(1).strip()
        if SequenceMatcher(None, _latin(heard), _latin(_norm(_current))).ratio() >= 0.75:
            return [m.span(1)]
    return []


set_name(DEFAULT_NAME)
