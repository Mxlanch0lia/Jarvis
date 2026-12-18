"""Разбор голосовых команд в вызовы инструментов."""

from __future__ import annotations

import logging
import re

from .core import Call

from jarvis.names import find_address

log = logging.getLogger(__name__)

_TRIM_CHARS = " \t\r\n.,!?;:…"
_QUOTE_PAIRS = (('"', '"'), ("'", "'"), ("«", "»"), ("“", "”"), ("„", "“"))

_POLITE_RE = re.compile(
    r"(?:\s*,\s*|\s+)?\b(?:пожалуйста|можешь|будь\s+добр(?:а)?|будьте\s+добры)\b(?:\s*,\s*|\s+)?"
)
# Слова-паразиты только в начале фразы: внутри они могут быть частью запроса.
_LEAD_RE = re.compile(r"^[\s,]*(?:(?:эй|слушай|ну|так|окей|давай)\b[\s,]*)+")

# Разделители нескольких команд. Точка считается разделителем только перед пробелом,
# чтобы не резать домены и числа.
_CONNECT = r"(?:(?:а\s+)?потом|затем|и)"
_SEP_RE = re.compile(
    r"(?:\s*[,;]\s*(?:" + _CONNECT + r"\s+)?|\s*\.\s+(?:" + _CONNECT + r"\s+)?|"
    r"\s+а\s+потом\s+|\s+потом\s+|\s+затем\s+|\s+и\s+)"
)


def _mask(text: str, start: int, end: int) -> str:
    """Заменить фрагмент пробелами, сохраняя длину строки."""
    return text[:start] + " " * (end - start) + text[end:]


def _prepare(text: str) -> tuple[str, str]:
    """Убрать обращение и вежливые слова; вернуть исходный и нормализованный текст."""
    orig = text
    norm = text.lower().replace("ё", "е")
    if len(norm) != len(orig):
        orig = norm
    lead = _LEAD_RE.match(norm)
    if lead:
        orig = _mask(orig, 0, lead.end())
        norm = _mask(norm, 0, lead.end())
    for start, end in find_address(norm):
        before = norm[:start].strip(" ,.!?;:…\t\r\n-—–")
        after = norm[end:].strip(" ,.!?;:…\t\r\n-—–")
        if not before or not after:
            orig = _mask(orig, start, end)
            norm = _mask(norm, start, end)
    for m in list(_POLITE_RE.finditer(norm)):
        orig = _mask(orig, m.start(), m.end())
        norm = _mask(norm, m.start(), m.end())
    # «Джарвис, слушай, ...»: паразит мог стоять после обращения.
    lead = _LEAD_RE.match(norm)
    if lead:
        orig = _mask(orig, 0, lead.end())
        norm = _mask(norm, 0, lead.end())
    return orig, norm


def _trim(orig: str, norm: str) -> tuple[str, str]:
    """Убрать пробелы, внешнюю пунктуацию и парные кавычки с краёв."""
    start = 0
    end = len(norm)
    while start < end and norm[start] in _TRIM_CHARS:
        start += 1
    while end > start and norm[end - 1] in _TRIM_CHARS:
        end -= 1
    if end - start >= 2 and (norm[start], norm[end - 1]) in _QUOTE_PAIRS:
        start += 1
        end -= 1
        while start < end and norm[start] in " \t\r\n":
            start += 1
        while end > start and norm[end - 1] in " \t\r\n":
            end -= 1
    return orig[start:end], norm[start:end]


def _clean_arg(value: str) -> str:
    """Очистить аргумент: пробелы, кавычки и конечная пунктуация."""
    s = re.sub(r"\s+", " ", value).strip()
    s = s.strip(_TRIM_CHARS)
    for left, right in _QUOTE_PAIRS:
        if len(s) >= 2 and s.startswith(left) and s.endswith(right):
            s = s[len(left): len(s) - len(right)].strip()
            break
    return s.strip(_TRIM_CHARS)


# --- числа и длительности словами -------------------------------------------

_UNITS: dict[str, int] = {
    "ноль": 0, "нуль": 0,
    "один": 1, "одна": 1, "одно": 1, "одну": 1,
    "два": 2, "две": 2,
    "три": 3, "четыре": 4, "пять": 5, "шесть": 6,
    "семь": 7, "восемь": 8, "девять": 9,
}
_TEENS: dict[str, int] = {
    "десять": 10, "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13,
    "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16,
    "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
}
_TENS: dict[str, int] = {
    "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
    "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90,
}
_HUNDREDS: dict[str, int] = {
    "сто": 100, "двести": 200, "триста": 300, "четыреста": 400,
    "пятьсот": 500, "шестьсот": 600, "семьсот": 700, "восемьсот": 800,
    "девятьсот": 900,
}
_NUMBER_WORDS: set[str] = set(_UNITS) | set(_TEENS) | set(_TENS) | set(_HUNDREDS)


def _parse_number_phrase(value: str) -> int | None:
    """Разобрать число цифрами или словами (0..999999)."""
    s = value.strip()
    if not s:
        return None
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    total = 0
    current = 0
    seen = False
    for token in s.split():
        if token in _UNITS:
            current += _UNITS[token]
            seen = True
        elif token in _TEENS:
            current += _TEENS[token]
            seen = True
        elif token in _TENS:
            current += _TENS[token]
            seen = True
        elif token in _HUNDREDS:
            current += _HUNDREDS[token]
            seen = True
        elif token in ("тысяча", "тысячи", "тысяч"):
            total += (current or 1) * 1000
            current = 0
            seen = True
        else:
            return None
    return total + current if seen else None


def _unit_mult(token: str) -> tuple[int | None, str | None]:
    """Вернуть множитель единицы времени в секундах и её вид."""
    if re.fullmatch(r"секунд(?:а|ы|у)?|сек(?:унда|унды|унду)?|секундочку", token):
        return 1, "sec"
    if re.fullmatch(r"минут(?:а|ы|у)?|мин(?:ута|уты|уту)?|минутку", token):
        return 60, "min"
    if re.fullmatch(r"час(?:а|ов)?|часик", token):
        return 3600, "hour"
    if re.fullmatch(r"сутки|суток|день|дня|дней", token):
        return 86400, "day"
    return None, None


_IMPLICIT_ONE_UNITS = {"минуту", "минутку", "секунду", "секундочку", "час", "часик", "сутки", "день"}
_HALF_HOURS = {"полчаса", "полчасика"}
_HALF_MINUTES = {"полминуты", "полминутки"}


def _parse_duration(norm: str) -> int | None:
    """Разобрать длительность ('5 минут', 'полчаса', 'пять минут тридцать секунд')."""
    tokens = norm.split()
    if not tokens:
        return None
    total = 0
    parts = 0
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "и":
            if parts == 0 or i == len(tokens) - 1:
                return None
            i += 1
            continue
        if token in _HALF_HOURS:
            total += 1800
            parts += 1
            i += 1
            continue
        if token in _HALF_MINUTES:
            total += 30
            parts += 1
            i += 1
            continue
        if token in ("полтора", "полторы"):
            if i + 1 >= len(tokens):
                return None
            mult, kind = _unit_mult(tokens[i + 1])
            if mult is None:
                return None
            if kind == "hour":
                total += 5400
            elif kind == "min":
                total += 90
            else:
                return None
            parts += 1
            i += 2
            continue
        num_tokens: list[str] = []
        while i < len(tokens) and tokens[i] in _NUMBER_WORDS:
            num_tokens.append(tokens[i])
            i += 1
        if i < len(tokens) and re.fullmatch(r"\d+", tokens[i]):
            if num_tokens:
                return None
            num_tokens.append(tokens[i])
            i += 1
        if num_tokens:
            number = _parse_number_phrase(" ".join(num_tokens))
            if number is None or i >= len(tokens):
                return None
            mult, _ = _unit_mult(tokens[i])
            if mult is None:
                return None
            total += number * mult
            parts += 1
            i += 1
            continue
        mult, _ = _unit_mult(token)
        if mult is None or token not in _IMPLICIT_ONE_UNITS:
            return None
        total += mult
        parts += 1
        i += 1
    if parts == 0 or total <= 0 or total > 86400:
        return None
    return total


# --- значения громкости -------------------------------------------------------

def _parse_percent_value(norm: str) -> int | None:
    """Разобрать значение в процентах: '40%', 'сорок процентов', 'максимум'."""
    s = norm.strip()
    if s in ("максимум", "макс", "максимальная", "максимальную"):
        return 100
    if s in ("минимум", "мин", "минимальная", "минимальную"):
        return 0
    s = re.sub(r"\s*%$", "", s)
    s = re.sub(r"\s+процент(?:а|ов)?$", "", s).strip()
    if not s:
        return None
    return _parse_number_phrase(s)


# --- регулярные выражения команд ---------------------------------------------

_TIME_RE = re.compile(
    r"^(?:который\s+(?:сейчас\s+)?час|сколько\s+(?:сейчас\s+)?времени|сколько\s+время)$"
)
_DATE_RE = re.compile(
    r"^(?:(?:сегодня\s+)?какое\s+(?:сегодня\s+)?число|какое\s+число\s+сегодня|"
    r"(?:сегодня\s+)?какой\s+(?:сегодня\s+)?день|какой\s+день\s+сегодня|"
    r"(?:сегодня\s+)?какая\s+(?:сегодня\s+)?дата|какая\s+дата\s+сегодня)$"
)
_TIMER_CANCEL_RE = re.compile(
    r"^(?:отмени|отменить|убери|убрать|сбрось|сбросить|останови|остановить)\s+(?:этот\s+)?таймер$"
)
_TIMER_RES = (
    re.compile(
        r"^(?:(?:поставь|поставить|запусти|запустить|установи|установить|создай|создать|"
        r"включи|включить)\s+)?(?:мне\s+)?таймер(?:\s+на)?\s+(?P<dur>.+)$"
    ),
    re.compile(r"^(?:засеки|засечь|отмерь|отмерить|замерь|замерить|отсчитай|отсчитать)\s+(?:на\s+)?(?P<dur>.+)$"),
    re.compile(r"^(?:напомни|напомнить)\s+(?:мне\s+)?через\s+(?P<dur>.+)$"),
)

_MUTE_ON_RE = re.compile(
    r"^(?:(?:выключи|выключить|отключи|отключить|убери|убрать)\s+звук|"
    r"звук\s+(?:выключи|выключить|отключи|отключить)|без\s+звука)$"
)
_MUTE_OFF_RE = re.compile(
    r"^(?:(?:включи|включить|верни|вернуть|восстанови|восстановить)\s+звук|"
    r"звук\s+(?:включи|включить|верни|вернуть)|со\s+звуком)$"
)

_MEDIA_PAUSE_RE = re.compile(
    r"^(?:пауза|"
    r"(?:сделай|сделать|поставь|поставить)\s+паузу|"
    r"(?:(?:сделай|сделать|поставь|поставить|переведи|перевести)\s+)?"
    r"(?:(?:музыку|песню|трек|видео|ролик)\s+)?на\s+паузу|"
    r"(?:останови|остановить|приостанови|приостановить)"
    r"(?:\s+(?:музыку|песню|трек|воспроизведение))?)$"
)
_MEDIA_PLAY_RE = re.compile(
    r"^(?:(?:продолжи|продолжить|возобнови|возобновить|играй|играть|плей)"
    r"(?:\s+(?:музыку|песню|трек|воспроизведение))?|"
    r"(?:включи|включить|запусти|запустить|поставь|поставить)\s+(?:музыку|песню|трек))$"
)
_MEDIA_OFF_RE = re.compile(r"^(?:выключи|выключить|отключи|убери)\s+(?:музыку|песню|трек|видео)$")
_MEDIA_SKIP_RE = re.compile(
    r"^(?:включи|включить|поставь|переключи(?:\s+на)?|давай)\s+"
    r"(?P<dir>следующ(?:ий|ую|ее)|предыдущ(?:ий|ую|ее)|прошл(?:ый|ую|ое))\s+(?:трек|песню|видео)$"
)
_MEDIA_NEXT_RE = re.compile(
    r"^(?:следующий(?:\s+трек)?|следующая(?:\s+песня)?|следующую(?:\s+песню)?|дальше|"
    r"переключи\s+(?:на\s+)?(?:следующий(?:\s+трек)?|следующую\s+песню|трек))$"
)
_MEDIA_PREV_RE = re.compile(
    r"^(?:предыдущий(?:\s+трек)?|предыдущая(?:\s+песня)?|прошлый(?:\s+трек)?|прошлая(?:\s+песня)?|"
    r"переключи\s+(?:на\s+)?(?:предыдущий(?:\s+трек)?|прошлый\s+трек|прошлую\s+песню))$"
)

_DESKTOP_MIN_RE = re.compile(
    r"^(?:(?:сверни|свернуть|сократи|сократить)\s+(?:все\s+)?(?:окна|все)|"
    r"(?:покажи|показать)\s+рабочий\s+стол)$"
)
_DESKTOP_RESTORE_RE = re.compile(
    r"^(?:верни|вернуть|разверни|развернуть|восстанови|восстановить)\s+(?:все\s+)?окна$"
)

_SCREENSHOT_RES = (
    re.compile(r"^(?:(?:сделай|сделать)\s+)?(?:скриншот|скрин)(?:\s+экрана)?$"),
    re.compile(r"^(?:сними|снять)\s+экран$"),
    re.compile(r"^(?:сделай|сделать)\s+снимок\s+экрана$"),
)

_VOLUME_SET_RE = re.compile(
    r"^(?:(?:сделай|сделать|поставь|поставить|установи|установить|выставь|выставить)\s+)?"
    r"(?:громкость(?:\s+на)?|звук\s+на)\s+(?P<val>.+)$"
)
_VOLUME_CHANGE_RE = re.compile(
    r"^(?:(?:сделай|сделать|поставь|поставить)\s+)?"
    r"(?:(?P<mod>намного|сильно|гораздо|существенно|немного|слегка|чуть(?:\s+чуть)?|еще)\s+)?"
    r"(?P<dir>погромче|громче|прибавь|прибавить|увеличь|увеличить|добавь|добавить|"
    r"потише|тише|убавь|убавить|уменьши|уменьшить|сбавь|сбавить)"
    r"(?:\s+(?:громкость|звук))?"
    r"(?:\s+на\s+(?P<amount>.+))?$"
)
_VOLUME_UP = {"погромче", "громче", "прибавь", "прибавить", "увеличь", "увеличить", "добавь", "добавить"}
_VOLUME_STRONG = {"намного", "сильно", "гораздо", "существенно"}

_SEARCH_WEB_RE = re.compile(
    r"^(?:найди|найти|поищи|поискать|посмотри|посмотреть)\s+в\s+(?:интернете|сети)[\s,:]+(?P<q>.+)$"
)
_SEARCH_SITES = {
    "ютубе": "youtube", "ютьюбе": "youtube", "youtube": "youtube",
    "гитхабе": "github", "github": "github",
    "википедии": "wikipedia", "wikipedia": "wikipedia",
    "твиче": "twitch", "twitch": "twitch",
    "реддите": "reddit", "reddit": "reddit",
    "стиме": "steam", "steam": "steam",
    "картах": "maps", "карте": "maps",
}
_ORDINALS = {"перв": 1, "втор": 2, "трет": 3, "четв": 4, "пято": 5}
_THERE = r"(?:(?:там|на|в)\s+(?:(?:ютубе|ютьюбе|youtube)\s+)?)?"
_PAGE_VIDEO_RE = re.compile(
    r"^(?:открой|включи|запусти|разверни|нажми\s+на)\s+" + _THERE + r"(?:самое\s+)?(?P<n>первое|второе|третье|четвертое|пятое)\s+видео"
    r"(?:\s+(?:там|на\s+(?:ютубе|ютьюбе|youtube|странице)|в\s+(?:ютубе|youtube)))?$"
)
_PLAY_RE = re.compile(
    r"^(?:включи|поставь|запусти)\s+(?:мне\s+)?(?:(?:на|в)\s+(?:ютубе|ютьюбе|youtube)\s+(?:видео\s+)?|"
    r"(?:какое-нибудь\s+|любое\s+)?видео\s+(?:на\s+(?:ютубе|ютьюбе|youtube)\s+)?)(?:про\s+|с\s+)?(?P<q>.+)$"
)
_SITE_SEARCH_RE = re.compile(
    r"^(?:найди|найти|поищи|поискать|открой|включи|покажи)\s+(?:на|в)\s+(?P<site>" + "|".join(_SEARCH_SITES) + r")"
    r"[\s,:]+(?P<q>.+)$"
)
_SEARCH_VERB_RE = re.compile(
    r"^(?:загугли|загуглить|погугли|погуглить|поищи|поискать|гугли|гуглить)\s+(?P<q>.+)$"
)

_SITE_NAMES: dict[str, str] = {
    "youtube": "youtube", "ютуб": "youtube", "ютубе": "youtube", "ютюб": "youtube",
    "ютьюб": "youtube", "ютьюбе": "youtube",
    "google": "google", "гугл": "google", "гугле": "google",
    "github": "github", "гитхаб": "github", "гитхабе": "github",
    "gmail": "gmail", "гмейл": "gmail",
    "twitch": "twitch", "твич": "twitch", "твитч": "twitch",
    "vk": "vk", "вк": "vk", "вконтакте": "vk",
    "reddit": "reddit", "реддит": "reddit",
    "wikipedia": "wikipedia", "википедия": "wikipedia", "википедию": "wikipedia",
    "википедии": "wikipedia",
    "chatgpt": "chatgpt", "chat gpt": "chatgpt", "чатгпт": "chatgpt", "чат гпт": "chatgpt",
    "чат джипити": "chatgpt",
    "claude": "claude", "клод": "claude", "клода": "claude",
    "netflix": "netflix", "нетфликс": "netflix",
    "браузер": "google",
    "habr": "habr.com", "хабр": "habr.com", "хабре": "habr.com",
}
_SITE_OPEN_RE = re.compile(
    r"^(?:открой|открыть|запусти|запустить|включи|включить|перейди\s+на|зайди\s+на|заходи\s+на)"
    r"\s+(?:(?P<siteword>сайт)\s+)?(?P<site>.+)$"
)
_SITE_BARE_RE = re.compile(r"^сайт\s+(?P<site>.+)$")
_DOMAIN_RE = re.compile(r"(?:[a-zа-я0-9-]+\.)+[a-zа-я]{2,}(?:/[^\s]*)?")

_CLOSE_RE = re.compile(r"^(?:закрой|закрыть)\s+(?:программу\s+|приложение\s+)?(?P<name>.+)$")
# «Закрой вкладку», «закрой всё», «закрой одно окно хрома»: это не название программы.
_NOT_PROGRAMS = {"вкладку", "вкладки", "окно", "окна", "одно", "все", "всё", "это", "его", "ее", "её", "их", "эту", "этот",
                 "последнее", "верхнее", "лишние", "другие", "остальные", "файл", "папку", "дверь", "глаза"}
_WINDOW_RE = re.compile(
    r"^(?P<verb>сверни|свернуть|разверни|развернуть|перейди\s+в|переключись\s+на)\s+(?:окно\s+)?(?P<name>(?!все\b|окна\b).+)$"
)
_OPEN_APP_RE = re.compile(
    r"^(?:открой|открыть|запусти|запустить|включи|включить)\s+(?P<name>.+)$"
)
_OPEN_APP_BAD_PREFIXES = ("сайт", "таймер", "звук", "музык", "песн")
_OPEN_APP_CMD_RE = re.compile(
    r"\s(?:и|потом|затем|а)\s+(?:открой|открыть|закрой|запусти|включи|выключи|сделай|"
    r"поставь|убери|отмени|найди|загугли|поищи|напомни|сверни|покажи|верни|разверни|"
    r"переключи|сними|засеки)\b"
)


def _resolve_site(raw_norm: str) -> str | None:
    """Превратить известное имя или домен в значение site."""
    s = raw_norm.strip().lower().replace("ё", "е")
    if not s:
        return None
    if s in _SITE_NAMES:
        return _SITE_NAMES[s]
    domain = re.sub(r"^https?://", "", s)
    domain = re.sub(r"^www\.", "", domain).rstrip("/")
    if _DOMAIN_RE.fullmatch(domain):
        return domain
    return None


def _slice(orig: str, m: re.Match[str], group: str) -> str:
    """Взять фрагмент исходного текста по позиции группы."""
    start, end = m.span(group)
    return _clean_arg(orig[start:end])


def _plain_name(name: str) -> str:
    """«мой браузер Google Chrome» → «Google Chrome»."""
    words = name.split()
    while len(words) > 1 and words[0].lower() in {"мой", "моё", "мое", "мою", "браузер", "программу", "приложение", "игру", "окно", "уже", "открытый"}:
        words.pop(0)
    return " ".join(words)


def _atomic(orig: str, norm: str) -> Call | None:
    """Разобрать одну команду без разделителей."""
    if _TIME_RE.fullmatch(norm):
        return Call("time_now")
    if _DATE_RE.fullmatch(norm):
        return Call("date_today")
    if _TIMER_CANCEL_RE.fullmatch(norm):
        return Call("timer_cancel")

    for pattern in _TIMER_RES:
        m = pattern.fullmatch(norm)
        if m:
            seconds = _parse_duration(m.group("dur"))
            if seconds is not None:
                return Call("timer_set", {"seconds": seconds})
            return None

    if _MUTE_ON_RE.fullmatch(norm):
        return Call("mute", {"on": True})
    if _MUTE_OFF_RE.fullmatch(norm):
        return Call("mute", {"on": False})

    if _MEDIA_PAUSE_RE.fullmatch(norm) or _MEDIA_OFF_RE.fullmatch(norm):
        return Call("media", {"action": "pause"})
    if _MEDIA_PLAY_RE.fullmatch(norm):
        return Call("media", {"action": "play"})
    m = _MEDIA_SKIP_RE.fullmatch(norm)
    if m:
        return Call("media", {"action": "next" if m.group("dir").startswith("след") else "previous"})
    if _MEDIA_NEXT_RE.fullmatch(norm):
        return Call("media", {"action": "next"})
    if _MEDIA_PREV_RE.fullmatch(norm):
        return Call("media", {"action": "previous"})

    if _DESKTOP_MIN_RE.fullmatch(norm):
        return Call("windows_desktop", {"action": "minimize"})
    if _DESKTOP_RESTORE_RE.fullmatch(norm):
        return Call("windows_desktop", {"action": "restore"})

    if any(pattern.fullmatch(norm) for pattern in _SCREENSHOT_RES):
        return Call("screenshot")

    m = _VOLUME_SET_RE.fullmatch(norm)
    if m:
        value = _parse_percent_value(m.group("val"))
        if value is None or not 0 <= value <= 100:
            return None
        return Call("volume_set", {"percent": value})

    m = re.fullmatch(r"на\s+(?P<edge>максимум|минимум)", norm)
    if m:
        return Call("volume_set", {"percent": 100 if m.group("edge") == "максимум" else 0})

    m = _VOLUME_CHANGE_RE.fullmatch(norm)
    if m:
        direction = m.group("dir")
        sign = 1 if direction in _VOLUME_UP else -1
        amount_text = m.group("amount")
        if amount_text is not None:
            magnitude = _parse_percent_value(amount_text)
            if magnitude is None or magnitude <= 0 or magnitude > 100:
                return None
        else:
            mod = m.group("mod")
            magnitude = 25 if mod in _VOLUME_STRONG else 10
        return Call("volume_change", {"delta": sign * magnitude})

    m = _SEARCH_WEB_RE.fullmatch(norm)
    if m:
        query = _slice(orig, m, "q")
        return Call("browser_search", {"query": query}) if query else None

    m = _PAGE_VIDEO_RE.fullmatch(norm)
    if m:
        return Call("youtube_video_on_page", {"number": _ORDINALS[m.group("n")[:4]]})

    m = _PLAY_RE.fullmatch(norm)
    if m:
        query = _slice(orig, m, "q")
        # «Включи первое видео»: речь о том, что уже на экране, это решает модель.
        if not query or re.match(r"(?:перв|втор|трет|последн|следующ|это|эту|там)", query.lower()):
            return None
        return Call("play_youtube", {"query": query})

    m = _SITE_SEARCH_RE.fullmatch(norm)
    if m:
        query = _slice(orig, m, "q")
        site = _SEARCH_SITES[m.group("site")]
        return Call("site_search", {"site": site, "query": query}) if query else None

    m = _SEARCH_VERB_RE.fullmatch(norm)
    if m:
        query = _slice(orig, m, "q")
        return Call("browser_search", {"query": query}) if query else None

    m = _SITE_OPEN_RE.fullmatch(norm)
    if m:
        site = _resolve_site(m.group("site"))
        if site is not None:
            return Call("open_site", {"site": site})
        if m.group("siteword"):
            return None

    m = _SITE_BARE_RE.fullmatch(norm)
    if m:
        site = _resolve_site(m.group("site"))
        return Call("open_site", {"site": site}) if site is not None else None

    m = _CLOSE_RE.fullmatch(norm)
    if m:
        name = _slice(orig, m, "name")
        first = name.lower().split()[0] if name else ""
        if not name or len(name.split()) > 4 or first in _RESERVED_FIRST | _NOT_PROGRAMS:
            return None
        return Call("close_app", {"name": name})

    m = _WINDOW_RE.fullmatch(norm)
    if m:
        name = _plain_name(_slice(orig, m, "name"))
        action = "minimize" if m.group("verb").startswith("сверн") else "focus"
        if not name or name.lower().split()[0] in _RESERVED_FIRST | {"его", "ее", "это", "окно", "обратно"}:
            return None
        return Call("window_control", {"name": name, "action": action})

    m = _OPEN_APP_RE.fullmatch(norm)
    if m:
        name = _plain_name(_slice(orig, m, "name"))
        low = name.lower().replace("ё", "е")
        if not name:
            return None
        if low.split()[0] in _RESERVED_FIRST:
            return None
        if re.search(r"(?:^|\s)(?:не|ни)(?:\s|$)", low):
            return None
        if any(low == prefix or low.startswith(prefix + " ") for prefix in _OPEN_APP_BAD_PREFIXES):
            return None
        if _OPEN_APP_CMD_RE.search(low):
            return None
        return Call("open_app", {"name": name})

    return None


_RESERVED_FIRST = {
    "не", "ни", "и", "а", "но", "потом", "затем", "или", "да",
    "открой", "открыть", "закрой", "закрыть", "запусти", "запустить", "включи", "включить",
    "выключи", "выключить", "сделай", "сделать", "поставь", "поставить",
    "убери", "убрать", "отмени", "отменить", "сбрось", "сбросить",
    "найди", "найти", "поищи", "поискать", "загугли", "загуглить", "погугли",
    "напомни", "напомнить", "засеки", "засечь", "сверни", "свернуть",
    "верни", "вернуть", "разверни", "развернуть", "покажи", "показать",
    "который", "сколько", "какое", "какой", "какая", "пауза", "продолжи",
    "играй", "дальше", "следующий", "следующая", "предыдущий", "предыдущая",
    "прошлая", "прошлый", "скриншот", "сними", "таймер", "громкость", "звук",
    "без", "погромче", "громче", "тише", "потише", "прибавь", "убавь",
    "намного", "немного", "сайт",
}


def is_command_word(word: str) -> bool:
    """Слово, с которого начинаются команды: именем помощника быть не может."""
    return word in _RESERVED_FIRST


def _looks_bare_name(norm: str) -> bool:
    """Похоже ли продолжение на простое имя для эллипсиса 'открой A и B'."""
    s = norm.strip()
    if not s or len(s) > 60:
        return False
    if not re.match(r"^[\"'«]?[a-zа-я0-9]", s):
        return False
    first = s.split()[0].strip("\"'«»")
    if first in _RESERVED_FIRST:
        return False
    if re.search(r"(?:^|\s)(?:не|ни)(?:\s|$)", s):
        return False
    return True


_MAX_DEPTH = 20


def _parse_clause(orig: str, norm: str, depth: int = 0) -> list[Call] | None:
    """Рекурсивно разобрать фразу, при необходимости разделяя её на команды."""
    orig, norm = _trim(orig, norm)
    if not norm:
        return None
    if depth < _MAX_DEPTH:
        for m in _SEP_RE.finditer(norm):
            left_orig, left_norm = _trim(orig[: m.start()], norm[: m.start()])
            right_orig, right_norm = _trim(orig[m.end():], norm[m.end():])
            if not left_norm or not right_norm:
                continue
            left = _parse_clause(left_orig, left_norm, depth + 1)
            if left is None:
                continue
            right = _parse_clause(right_orig, right_norm, depth + 1)
            if right is not None:
                return left + right
            # Глагол может относиться к обеим частям: "открой Discord и Steam".
            if (
                all(call.tool in ("open_app", "open_site") for call in left)
                and _looks_bare_name(right_norm)
            ):
                rest = _parse_clause("открой " + right_orig, "открой " + right_norm, depth + 1)
                if rest is not None and all(call.tool in ("open_app", "open_site") for call in rest):
                    return left + rest
    call = _atomic(orig, norm)
    if call is None:
        return None
    return [call]


def parse(text: str) -> list[Call] | None:
    """Разобрать фразу в список вызовов; None, если понята не вся фраза."""
    if not isinstance(text, str) or not text.strip():
        return None
    orig, norm = _prepare(text)
    result = _parse_clause(orig, norm)
    if result is None:
        log.debug("фраза не разобрана: %r", text)
        return None
    if not result:
        return None
    return result
