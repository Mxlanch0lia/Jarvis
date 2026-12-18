"""Когда спрашивать «да/нет». Выбор пользователя от 2026-12-17: вопросов как можно меньше.

Всегда спрашиваем: удаление, закрытие важных программ, деньги, отключение защиты.
Остальное выполняем сразу, ЕСЛИ об этом просил сам пользователь. Если отправить сообщение
или установить программу решила модель (например, её уговорил текст на странице),
а в словах пользователя этого не было, вопрос остаётся.
"""

from __future__ import annotations

import re
import threading

PRESS = ""  # обычное нажатие: без вопроса
DELETE, CLOSE, MONEY, PROTECT = "delete", "close", "money", "protect"
SEND, SYSTEM, COMMAND, SECRET = "send", "system", "command", "secret"
CODE = "code"  # передать задачу агенту для кода
_ALWAYS = {DELETE, CLOSE, MONEY, PROTECT, COMMAND}

_lock = threading.Lock()
_said: list[str] = []

_ASKED = {
    SEND: r"напиш|отправ|скин|ответ|перешл|пошл|поделись|опублик|выложи|прокоммент|пригла|позвон|набери|зарегистр|запиш|"
          r"заполн|забронир|подпиш|отпиш|лайк|send|write|message|подтверд",
    SYSTEM: r"установ|поставь|скача|удали|деинстал|сброс|выйди|разлогин|выключ|перезагр|перезапус|усыпи|спящ|сон|запуст|"
            r"открой|обнов|install|заверши",
    SECRET: r"буфер|скопир|встав|копир|clipboard",
    CODE: r"сделай|созда|напиш|почин|исправ|доде|добав|допиш|передел|код|програм|бот|сайт|проект|приложен|скрипт|агент|"
          r"ответь ему|передай ему|скажи ему",
}


def heard(text: str) -> None:
    """Запоминает слова пользователя: две последние фразы, чтобы работало «да, отправь ей»."""
    with _lock:
        _said.append(text.lower().replace("ё", "е"))
        del _said[:-2]


def forget() -> None:
    with _lock:
        _said.clear()


def user_asked(pattern: str) -> bool:
    """Звучало ли это в последних словах пользователя (не модели и не страницы)."""
    with _lock:
        words = " ".join(_said)
    return re.search(pattern, words) is not None


def must_ask(kind: str) -> bool:
    if kind == PRESS:
        return False
    if kind in _ALWAYS:
        return True
    pattern = _ASKED.get(kind)
    with _lock:
        words = " ".join(_said)
    return pattern is None or re.search(pattern, words) is None


_KINDS = (
    # Порядок важен: «Удалить и оплатить» это прежде всего деньги.
    (MONEY, r"\b(?:buy|purchase|pay|order|checkout|place order|donate|bid|transfer)\b|купи|покуп|оплат|заплат|заказ|оформ|"
            r"перевест|перевод средств|kauf|bezahl|bestell|überweis"),
    (PROTECT, r"\b(?:protection|firewall|defender|antivirus)\b|защит|брандмауэр|антивирус"),
    (DELETE, r"\b(?:delete|remove|erase|discard|empty|uninstall|format|reset|don'?t save)\b|удал|стере|стира|очист|деинстал|"
             r"сброс|формат|не сохранять|lösch|entfern|zurücksetz|nicht speichern"),
    (SEND, r"\b(?:send|submit|post|publish|share|invite|call|book|reserve|subscribe|unsubscribe|apply)\b|отправ|опублик|"
           r"поделит|пригла|позвон|заброни|брониров|подпис|отпис|senden|abschick|veröffentlich|teilen|anruf|buchen|abonn|kündig"),
    (SYSTEM, r"\b(?:install|log ?out|sign ?out|shut ?down|restart)\b|установ|выйти|выключ|перезагр|installier|abmeld|"
             r"herunterfahren|neu starten"),
)
_KINDS = tuple((kind, re.compile(pattern, re.I)) for kind, pattern in _KINDS)


def kind_of(*names: str) -> str:
    """Вид действия по надписи на кнопке; самый строгий из всех прочтений."""
    from jarvis import safety

    for kind, pattern in _KINDS:
        if any(pattern.search(n or "") for n in names):
            return kind
    return MONEY if any(safety.is_price(n or "") for n in names) else PRESS


# Здесь Enter отправляет написанное людям.
_MESSAGE = re.compile(r"message|сообщени|reply|comment|комментар|ответ|чат|chat|nachricht|antwort|kommentar|tweet|post", re.I)


def kind_of_enter(*field_names: str) -> str:
    return SEND if any(_MESSAGE.search(n or "") for n in field_names) else PRESS


def kind_of_keys(keys: str, *field_names: str) -> str:
    if keys == "enter" or keys.endswith("+enter"):
        return kind_of_enter(*field_names) if keys == "enter" else SEND
    if keys in ("delete", "shift+delete", "ctrl+delete", "ctrl+shift+delete"):
        # В поле ввода Delete стирает букву, а в списке файлов удаляет файл.
        return PRESS if field_names and keys == "delete" else DELETE
    if keys in ("alt+f4", "ctrl+q", "ctrl+shift+w"):
        return CLOSE
    if keys == "space":
        return kind_of(*field_names)
    return PRESS


# Программы, где закрытие может стоить работы.
_IMPORTANT = re.compile(
    r"word|excel|powerpoint|outlook|onenote|visual studio|vs code|code|intellij|pycharm|rider|webstorm|android studio|eclipse|"
    r"cursor|zed|notepad|блокнот|photoshop|illustrator|premiere|after effects|davinci|lightroom|figma|blender|unity|unreal|"
    r"fl studio|ableton|reaper|audacity|cubase|obs|opencode|orca|claude|terminal|obsidian|libreoffice|krita|gimp|autocad|"
    r"virtualbox|vmware", re.I
)
_UNSAVED = re.compile(r"^\s*[*●•]|[*●•]\s*(?:[-–—]|$)|не сохранен|unsaved|nicht gespeichert", re.I)


def is_important(program: str, title: str = "") -> bool:
    return bool(_IMPORTANT.search(program or "")) or bool(_UNSAVED.search(title or ""))


# Команды, которые только показывают сведения.
_READ_ONLY = re.compile(
    r"^\s*(?:get-(?!clipboard|credential|secret)[\w-]+|test-[\w-]+|resolve-[\w-]+|measure-[\w-]+|select-[\w-]+|where-object|\?|"
    r"sort-object|format-(?:table|list)|ft|fl|out-string|group-object|compare-object|convertto-json|ipconfig|hostname|whoami|"
    r"systeminfo|tasklist|ping|ver|date)\b[^|;&><`$(){}]*$", re.I
)


def kind_of_command(command: str) -> str:
    """Команда, которая ничего не меняет, выполняется сразу; всё остальное с вопросом."""
    parts = [p for p in re.split(r"\||;|\n", command) if p.strip()]
    return PRESS if parts and all(_READ_ONLY.match(p) for p in parts) else COMMAND
