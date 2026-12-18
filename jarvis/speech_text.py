"""Текст для озвучки Silero: числа, проценты и латиница по-русски."""

from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

_MAX_TTS_LEN = 900

_ONES: dict[str, tuple[str, ...]] = {
    "m": ("ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"),
    "f": ("ноль", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"),
    "n": ("ноль", "одно", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"),
}
_TEENS = (
    "десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
    "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать",
)
_TENS = ("", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто")
_HUNDREDS = ("", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот")


def plural(n: int, one: str, few: str, many: str) -> str:
    """Выбрать правильную форму слова для числа n."""
    n = abs(int(n))
    if n % 100 in (11, 12, 13, 14):
        return many
    if n % 10 == 1:
        return one
    if n % 10 in (2, 3, 4):
        return few
    return many


def _under_1000(n: int, gender: str) -> str:
    """Числа 1..999 словами с нужным родом для единиц."""
    parts: list[str] = []
    hundreds, rest = divmod(n, 100)
    if hundreds:
        parts.append(_HUNDREDS[hundreds])
    if rest >= 20:
        tens, ones = divmod(rest, 10)
        parts.append(_TENS[tens])
        if ones:
            parts.append(_ONES[gender][ones])
    elif rest >= 10:
        parts.append(_TEENS[rest - 10])
    elif rest > 0:
        parts.append(_ONES[gender][rest])
    return " ".join(parts)


def number_words(n: int, gender: str = "m") -> str:
    """Число словами; gender: m, f или n ('одна минута', 'двадцать две секунды')."""
    if gender not in ("m", "f", "n"):
        raise ValueError(f"неизвестный род: {gender}")
    n = int(n)
    if n < 0:
        return "минус " + number_words(-n, gender)
    if n > 999_999_999:
        raise ValueError("число слишком большое")
    if n == 0:
        return "ноль"
    parts: list[str] = []
    millions, rest = divmod(n, 1_000_000)
    thousands, units = divmod(rest, 1000)
    if millions:
        parts.append(_under_1000(millions, "m"))
        parts.append(plural(millions, "миллион", "миллиона", "миллионов"))
    if thousands:
        parts.append(_under_1000(thousands, "f"))
        parts.append(plural(thousands, "тысяча", "тысячи", "тысяч"))
    if units:
        parts.append(_under_1000(units, gender))
    return " ".join(parts)


def _acc_number(n: int, gender: str) -> str:
    """Число в винительном падеже (для женского рода 'одна' -> 'одну')."""
    words = number_words(n, gender)
    if gender == "f" and words.endswith("одна"):
        words = words[:-4] + "одну"
    return words


def duration_words(seconds: int) -> str:
    """Длительность в секундах словами в винительном падеже."""
    seconds = int(seconds)
    if seconds < 0:
        raise ValueError("отрицательная длительность")
    if seconds == 0:
        return "ноль секунд"
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts: list[str] = []
    if hours:
        parts.append(_acc_number(hours, "m") + " " + plural(hours, "час", "часа", "часов"))
    if minutes:
        parts.append(_acc_number(minutes, "f") + " " + plural(minutes, "минуту", "минуты", "минут"))
    if secs:
        parts.append(_acc_number(secs, "f") + " " + plural(secs, "секунду", "секунды", "секунд"))
    return " ".join(parts)


# --- подготовка текста для TTS ---------------------------------------------

_NAME_MAP: dict[str, str] = {
    "visual studio code": "вижуал студио код",
    "vs code": "ви эс код",
    "vscode": "ви эс код",
    "visual studio": "вижуал студио",
    "obs studio": "о бэ эс студио",
    "obs": "о бэ эс",
    "microsoft edge": "майкрософт эдж",
    "microsoft word": "майкрософт ворд",
    "google chrome": "гугл хром",
    "internet explorer": "интернет эксплорер",
    "open ai": "оупен эй ай",
    "discord": "дискорд",
    "steam": "стим",
    "youtube": "ютуб",
    "google": "гугл",
    "chrome": "хром",
    "github": "гитхаб",
    "spotify": "спотифай",
    "telegram": "телеграм",
    "minecraft": "майнкрафт",
    "firefox": "файрфокс",
    "word": "ворд",
    "excel": "эксель",
    "powerpoint": "пауэрпоинт",
    "whatsapp": "вотсап",
    "instagram": "инстаграм",
    "tiktok": "тикток",
    "vk": "вэ ка",
    "notion": "ноушн",
    "figma": "фигма",
    "zoom": "зум",
    "skype": "скайп",
    "opera": "опера",
    "edge": "эдж",
    "windows": "виндовс",
    "linux": "линукс",
    "python": "пайтон",
    "pycharm": "пайчарм",
    "vlc": "вэ эл цэ",
    "photoshop": "фотошоп",
    "blender": "блендер",
    "gmail": "джимейл",
    "twitch": "твич",
    "reddit": "реддит",
    "wikipedia": "википедия",
    "chatgpt": "чат джипити",
    "claude": "клод",
    "netflix": "нетфликс",
    "jarvis": "джарвис",
    "siri": "сири",
    "alexa": "алекса",
    "habr": "хабр",
    "yandex": "яндекс",
    "openai": "оупен эй ай",
    "gpt": "джи пи ти",
    "ai": "эй ай",
    "microsoft": "майкрософт",
    "desktop": "десктоп",
    "studio": "студио",
    "explorer": "эксплорер",
    "code": "код",
    "web": "веб",
    "music": "мьюзик",
    "player": "плеер",
    "media": "медиа",
    "play": "плей",
    "pause": "пауза",
    "video": "видео",
    "photo": "фото",
    "pro": "про",
    "premium": "премиум",
    "ultra": "ультра",
    "max": "макс",
    "plus": "плюс",
    "docs": "докс",
    "drive": "драйв",
    "mail": "мейл",
    "store": "стор",
}
_NAME_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"(?<![A-Za-z])" + re.escape(key).replace(r"\ ", r"\s+") + r"(?![A-Za-z])", re.IGNORECASE),
        value,
    )
    for key, value in sorted(_NAME_MAP.items(), key=lambda item: -len(item[0]))
]

_LETTER_NAMES = {
    "a": "эй", "b": "би", "c": "си", "d": "ди", "e": "и", "f": "эф", "g": "джи",
    "h": "эйч", "i": "ай", "j": "джей", "k": "кей", "l": "эл", "m": "эм",
    "n": "эн", "o": "о", "p": "пи", "q": "кью", "r": "ар", "s": "эс", "t": "ти",
    "u": "ю", "v": "ви", "w": "дабл ю", "x": "экс", "y": "уай", "z": "зет",
}
_TRANSLIT_CHARS = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г",
    "h": "х", "i": "и", "j": "дж", "k": "к", "l": "л", "m": "м", "n": "н",
    "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у",
    "v": "в", "w": "в", "x": "кс", "y": "и", "z": "з",
}
_TRANSLIT_DIGRAPHS = (
    ("sch", "щ"), ("sh", "ш"), ("ch", "ч"), ("zh", "ж"), ("kh", "х"),
    ("ph", "ф"), ("th", "т"), ("ck", "к"), ("oo", "у"), ("ee", "и"),
    ("ya", "я"), ("yu", "ю"), ("yo", "е"), ("ts", "ц"),
)


def _translit(word: str) -> str:
    """Простая транслитерация латинского слова в кириллицу."""
    if word.isupper() and 2 <= len(word) <= 4:
        return " ".join(_LETTER_NAMES.get(ch, "") for ch in word.lower()).strip()
    w = word.lower()
    out: list[str] = []
    i = 0
    while i < len(w):
        for digraph, repl in _TRANSLIT_DIGRAPHS:
            if w.startswith(digraph, i):
                out.append(repl)
                i += len(digraph)
                break
        else:
            out.append(_TRANSLIT_CHARS.get(w[i], ""))
            i += 1
    return "".join(out)


def _int_words(n: int, gender: str = "m") -> str:
    """Число словами с запасным вариантом для очень больших чисел."""
    try:
        return number_words(n, gender)
    except ValueError:
        digits = []
        for ch in str(n):
            if ch.isdigit():
                digits.append(_ONES["m"][int(ch)])
            elif ch == "-":
                digits.append("минус")
        return " ".join(digits)


def _replace_percent(text: str) -> str:
    """Заменить '40%' на 'сорок процентов'."""
    def repl(m: re.Match[str]) -> str:
        n = int(m.group(1))
        return f"{_int_words(n)} {plural(n, 'процент', 'процента', 'процентов')}"
    out = re.sub(r"(\d+)\s*%", repl, text)
    if "%" in out:
        out = out.replace("%", " процентов")
    return out


def _replace_time(text: str) -> str:
    """Заменить время вида '14:30' на 'четырнадцать часов тридцать минут'."""
    def repl(m: re.Match[str]) -> str:
        hours = int(m.group(1))
        minutes = int(m.group(2))
        if hours > 23 or minutes > 59:
            return m.group(0)
        phrase = f"{number_words(hours, 'm')} {plural(hours, 'час', 'часа', 'часов')}"
        if minutes:
            phrase += f" {number_words(minutes, 'f')} {plural(minutes, 'минута', 'минуты', 'минут')}"
        return phrase
    return re.sub(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", repl, text)


def _replace_numbers(text: str) -> str:
    """Заменить все числа цифрами на слова (с учётом рода перед минутами/секундами)."""
    if not text:
        return text
    def repl(m: re.Match[str]) -> str:
        n = int(m.group(0))
        tail = text[m.end():].lstrip()
        word = re.match(r"[a-zа-я]+", tail)
        gender = "f" if word and re.match(r"(?:минут|секунд|песн|штук|недел)", word.group(0)) else "m"
        words = _int_words(n, gender)
        # Винительный падеж: «на одну минуту», «двадцать одну секунду».
        if words.endswith("одна") and word and word.group(0) in ("минуту", "секунду", "неделю"):
            words = words.removesuffix("одна") + "одну"
        return words
    return re.sub(r"\d+", repl, text)


def _replace_latin(text: str) -> str:
    """Заменить известные названия и транслитерировать остальную латиницу."""
    out = text
    for pattern, value in _NAME_PATTERNS:
        out = pattern.sub(value, out)
    return re.sub(r"[A-Za-z]+", lambda m: _translit(m.group(0)), out)


def for_tts(text: str) -> str:
    """Подготовить текст к озвучке Silero: только кириллица, числа словами, <= 900 символов."""
    if not text:
        return ""
    s = re.sub(r"\s+", " ", str(text)).strip()
    s = re.sub(r"(?<!\w)-(?=\d)", "минус ", s)
    s = _replace_percent(s)
    s = _replace_time(s)
    s = _replace_numbers(s)
    s = _replace_latin(s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    if len(s) > _MAX_TTS_LEN:
        cut = s[:_MAX_TTS_LEN]
        pos = cut.rfind(" ")
        if pos > 0:
            cut = cut[:pos]
        s = cut.rstrip()
    log.debug("для TTS: %r", s)
    return s
