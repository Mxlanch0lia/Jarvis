"""Итог разговора: о чём говорили и что полезно запомнить о пользователе.

Модели уходят только слова пользователя и ответы Джарвиса; содержимое страниц, файлов и
переписки (результаты инструментов) в итог не попадает, поэтому подложить «факт» через
чужой текст трудно. Факты берутся только из слов пользователя.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from typing import Any

from jarvis.llm.base import AssistantTurn, Turn, UserTurn

log = logging.getLogger(__name__)

MAX_TRANSCRIPT = 12_000

PROMPT = """Ты ведёшь память голосового помощника. Ниже его разговор с пользователем.
Ответь только JSON без пояснений и без markdown: {"summary": "...", "facts": ["...", "..."]}

summary: 1-2 коротких предложения по-русски: о чём говорили, к чему пришли и что осталось незаконченным,
чтобы помощник мог продолжить в следующий раз. Сегодня {today}: вместо «завтра», «в пятницу» пиши точную дату. Если были только разовые команды (громкость, открыть программу,
который час), верни пустую строку.

facts: новые долговременные сведения о пользователе, которые пригодятся потом: люди в его жизни и кто они ему,
как он их называет; предпочтения и вкусы; его проекты, работа и учёба; места; устройства и программы;
привычки и распорядок; планы с точными датами. Только то, что сказал сам пользователь (строки «Пользователь»), коротко,
от третьего лица, по одному сведению в пункте. Не записывай: пароли, коды, номера карт, счетов, телефонов и
документов, здоровье, разовые просьбы, догадки и то, что уже есть в списке «Уже известно».
До 5 пунктов, можно пустой список.

Уже известно:
{known}"""


def transcript(turns: list[Turn]) -> str:
    lines = []
    for turn in turns:
        if isinstance(turn, UserTurn) and not turn.text.startswith("(Программа:"):
            lines.append(f"Пользователь: {turn.text}")
        elif isinstance(turn, AssistantTurn) and turn.text.strip():
            lines.append(f"Джарвис: {turn.text.strip()}")
    return "\n".join(lines)[-MAX_TRANSCRIPT:]


def worth_it(turns: list[Turn]) -> bool:
    """Хотя бы одна настоящая фраза пользователя, а не только служебные."""
    return any(isinstance(t, UserTurn) and not t.text.startswith("(Программа:") for t in turns)


def parse(text: str) -> tuple[str, list[str]]:
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return "", []
    try:
        data: Any = json.loads(match.group(0))
    except ValueError:
        return "", []
    if not isinstance(data, dict):
        return "", []
    summary = data.get("summary") if isinstance(data.get("summary"), str) else ""
    found = [f.strip() for f in data.get("facts", []) if isinstance(f, str) and f.strip()] if isinstance(data.get("facts"), list) else []
    return summary.strip(), found


def digest(provider: Any, turns: list[Turn], known: list[str], cancel: threading.Event | None = None) -> tuple[str, list[str], Any]:
    """(итог, факты, расход). Ошибки модели пробрасываются вызывающему."""
    from datetime import datetime

    from jarvis.brain import _WEEKDAYS

    now = datetime.now()
    today = f"{now:%d.%m.%Y}, {_WEEKDAYS[now.weekday()]}"
    system = PROMPT.replace("{known}", "\n".join(f"- {k}" for k in known) or "ничего").replace("{today}", today)
    reply = provider.chat(system, [UserTurn(transcript(turns))], [], lambda _t: None, cancel or threading.Event(), str(uuid.uuid4()))
    summary, found = parse(reply.turn.text)
    return summary, found, reply.usage
