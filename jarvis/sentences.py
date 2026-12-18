"""Потоковое деление текста на предложения и очистка markdown для озвучки."""

from __future__ import annotations

import re

_SHORT_LEN = 12
_DELIMITERS = ".!?…"
_CLOSERS = "»\"'”’)]}"

# Сокращения, после которых точку не считаем концом предложения.
_ABBREVIATIONS = {
    "др", "пр", "см", "ср", "напр", "ул", "руб", "коп", "тыс", "млн", "млрд",
    "им", "проф", "акад", "рис", "табл", "стр", "тел", "кв", "обл", "респ",
    "гос", "гг", "mr", "mrs", "ms", "dr", "prof", "st", "vs", "etc", "fig", "no",
}

_WORD_END_RE = re.compile(r"([A-Za-zА-Яа-яЁё]+)$")


def _clean_sentence(text: str) -> str:
    """Убрать лишние пробелы и переводы строк внутри предложения."""
    return re.sub(r"\s+", " ", text).strip()


class SentenceSplitter:
    """Собирает предложения из кусков текста, не разрезая числа и сокращения."""

    def __init__(self) -> None:
        self._buf = ""
        self._short = ""

    def _is_abbreviation(self, dot_index: int) -> bool:
        """Проверить, что точка стоит после сокращения или инициала."""
        match = _WORD_END_RE.search(self._buf[:dot_index])
        if match is None:
            return False
        word = match.group(1)
        # Одна буква: инициал («А. С. Пушкин») или «г.», «в.».
        if len(word) == 1:
            return True
        return word.lower().replace("ё", "е") in _ABBREVIATIONS

    def _find_boundary(self, flush: bool) -> int | None:
        """Найти конец готового предложения в буфере или None."""
        s = self._buf
        n = len(s)
        i = 0
        while i < n:
            ch = s[i]
            if ch == "\n":
                return i + 1
            if ch in _DELIMITERS:
                j = i
                while j < n and s[j] in _DELIMITERS:
                    j += 1
                k = j
                while k < n and s[k] in _CLOSERS:
                    k += 1
                if k == n:
                    if not flush:
                        # Ждём следующий кусок: вдруг это «3.5» или «github.com».
                        return None
                    if ch == "." and self._is_abbreviation(i):
                        i = j
                        continue
                    return k
                if not s[k].isspace():
                    i = j
                    continue
                if ch == "." and self._is_abbreviation(i):
                    i = j
                    continue
                return k
            i += 1
        return None

    def _add(self, sentence: str, out: list[str]) -> None:
        """Добавить предложение, приклеив к нему короткий хвост."""
        if self._short:
            sentence = self._short + " " + sentence
            self._short = ""
        if len(sentence) < _SHORT_LEN:
            self._short = sentence
            return
        out.append(sentence)

    def feed(self, chunk: str) -> list[str]:
        """Принять очередной кусок текста и вернуть законченные предложения."""
        if not chunk:
            return []
        self._buf += chunk
        out: list[str] = []
        while True:
            end = self._find_boundary(flush=False)
            if end is None:
                break
            raw = self._buf[:end]
            self._buf = self._buf[end:]
            sentence = _clean_sentence(raw)
            if sentence:
                self._add(sentence, out)
        return out

    def flush(self) -> list[str]:
        """Завершить текст: вернуть всё оставшееся, включая короткие фразы."""
        out: list[str] = []
        while True:
            end = self._find_boundary(flush=True)
            if end is None:
                break
            raw = self._buf[:end]
            self._buf = self._buf[end:]
            sentence = _clean_sentence(raw)
            if sentence:
                self._add(sentence, out)
        rest = _clean_sentence(self._buf)
        self._buf = ""
        if rest:
            self._add(rest, out)
        if self._short:
            out.append(self._short)
            self._short = ""
        return out


def strip_markdown(text: str) -> str:
    """Убрать markdown-разметку, чтобы текст можно было читать вслух."""
    if not text:
        return ""
    s = str(text)
    # Блоки кода заменяем короткой фразой для озвучки.
    s = re.sub(r"```.*?```", " код на экране ", s, flags=re.S)
    s = re.sub(r"```.*$", " код на экране ", s, flags=re.S)
    # Ссылки и картинки: оставить только видимый текст.
    s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", s)
    # Жирный шрифт.
    s = s.replace("**", "").replace("__", "")
    lines: list[str] = []
    for line in s.splitlines():
        # Заголовки и маркеры списков в начале строки.
        line = re.sub(r"^\s*#{1,6}\s*", "", line)
        line = re.sub(r"^\s*(?:[-*+•]|\d+[.)])\s+", "", line)
        lines.append(line)
    s = " ".join(lines)
    # Оставшиеся одиночные решётки и обратные кавычки.
    s = s.replace("#", "").replace("`", "")
    return re.sub(r"\s+", " ", s).strip()
