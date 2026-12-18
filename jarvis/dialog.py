"""Фразы, которые Джарвис понимает сам: «да/нет» и управление разговором."""

from __future__ import annotations

import re

from jarvis.names import find_address

_AGREE = {"да", "ага", "угу", "давай", "конечно", "ок", "окей", "хорошо", "подтверждаю", "согласен", "согласна", "можно",
          "разрешаю", "верно", "точно", "yes"}
# Повтор самого действия в ответ на вопрос: «Продолжить?» → «Продолжай».
_DO = {"продолжай", "продолжить", "продолжаем", "делай", "сделай", "выполняй", "выполни", "перемещай", "перемести",
       "переместить", "отправляй", "отправь", "отправить", "удаляй", "удали", "удалить", "закрывай", "закрой", "закрыть",
       "нажимай", "нажми", "нажать", "изменяй", "измени", "изменить", "запускай", "запусти", "запустить", "поехали"}
_FILLER = {"ну", "же", "так", "пожалуйста", "все", "их", "его", "ее", "это", "теперь", "уже", "и", "вперед",
           "а", "ой", "о", "эм", "вот", "просто", "слушай", "тогда", "туда", "сюда", "эту", "этот", "меня", "я", "говорю"}
_NO_WORDS = {"нет", "не", "неа", "ни", "отмена", "отмени", "отбой", "стоп", "нельзя"}

_SPENT_RE = re.compile(r"(?:сколько|много)\s+(?:я\s+|мы\s+|уже\s+)*(?:потратил|потратила|потратили|израсходовал)\w*(?:\s+(?:денег|за месяц|в этом месяце|на тебя))*")
_RESET_RE = re.compile(r"(?:начни\s+|давай\s+)?новый\s+разговор|забудь\s+(?:этот\s+|наш\s+|весь\s+)?разговор|очисти\s+историю")
_STOP_ASKING_RE = re.compile(
    r"(?:больше|никогда)\s+не\s+спрашивай|не\s+спрашивай\s+(?:больше|никогда)|(?:всегда\s+)?разрешай\s+(?:всегда|без\s+вопросов)"
)
_TRUST_RE = re.compile(
    r"(?:(?:больше\s+)?не\s+спрашивай(?:\s+(?:меня|больше))*\s+(?:в|на|про)|доверяй)\s+(?:программе\s+|сайту\s+|сайте\s+)?(?P<name>.+)"
)
_UNTRUST_RE = re.compile(
    r"(?:(?:снова\s+|опять\s+)?спрашивай(?:\s+(?:меня|снова|опять))*\s+(?:в|на|про)|(?:больше\s+)?не\s+доверяй)\s+"
    r"(?:программе\s+|сайту\s+|сайте\s+)?(?P<name>.+)"
)
_SWITCH_RE = re.compile(r"(?:переключись|переключи|перейди)\s+(?:на\s+)?(?:модель\s+)?(?P<name>.+)")


def _clean(text: str) -> str:
    s = text.lower().replace("ё", "е")
    for start, end in reversed(find_address(s)):
        s = s[:start] + " " + s[end:]
    s = re.sub(r"\bпожалуйста\b", " ", s)
    return " ".join(re.sub(r"[^\w\s-]", " ", s).split())


def yes_or_no(text: str) -> bool | None:
    """True только для явного согласия; None: не понял, надо переспросить."""
    s = _clean(text)
    if not s:
        return None
    words = s.replace("-", " ").split()
    if _NO_WORDS & set(words):
        return False
    # Каждое слово должно быть согласием: «да, но не все», «да, подожди» и «да, закрой Steam» не подходят.
    core = [w for w in words if w not in _FILLER]
    return True if core and all(w in _AGREE or w in _DO for w in core) else None


def stop_asking(text: str) -> bool:
    """«Да, и больше не спрашивай»: согласие и доверие на будущее."""
    s = _clean(text)
    rest = _STOP_ASKING_RE.sub(" ", s)
    return rest != s and yes_or_no(rest) is not False and not (_NO_WORDS & set(rest.split()))


_STOP = {"стоп", "хватит", "замолчи", "тихо", "отмена", "перестань", "остановись", "молчи", "достаточно"}


def is_stop(text: str) -> bool:
    """«Стоп», «хватит»: прервать и ничего больше не делать."""
    return _clean(text) in _STOP


def meta_command(text: str) -> tuple[str, str] | None:
    """("spent" | "reset" | "switch", имя модели) или None."""
    s = _clean(text)
    if _SPENT_RE.fullmatch(s):
        return "spent", ""
    if _RESET_RE.fullmatch(s):
        return "reset", ""
    m = _UNTRUST_RE.fullmatch(s)
    if m:
        return "untrust", m.group("name")
    m = _TRUST_RE.fullmatch(s)
    if m:
        return "trust", m.group("name")
    m = _SWITCH_RE.fullmatch(s)
    if m:
        return "switch", m.group("name")
    return None
