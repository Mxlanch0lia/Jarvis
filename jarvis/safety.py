"""Что Джарвис делает сам, о чём спрашивает и чего не делает никогда.

Решает код, а не модель: текст на странице или в окне может попытаться её обмануть.
"""

from __future__ import annotations

import re

# Необратимое или заметное другим людям: только после «да».
_RISKY = re.compile(
    r"\b(?:send|submit|post|publish|share|delete|remove|erase|discard|empty|buy|purchase|pay|order|checkout|"
    r"place order|confirm|transfer|subscribe|unsubscribe|install|uninstall|log ?out|sign ?out|sign ?in|log ?in|accept|agree|"
    r"allow|grant|authorize|reset|format|shut ?down|restart|invite|call|book|reserve|apply|donate|bid|"
    r"don'?t save)\b"
    r"|отправ|удал|стере|стира|очист|купи|покуп|оплат|заплат|заказ|оформ|подтвер|перевест|перевод средств|опублик|"
    r"подпис|отпис|установ|деинстал|выйти|войти|принять|принима|соглас|разреш|сброс|формат|выключ|перезагр|"
    r"защит|брандмауэр|антивирус|\bprotection\b|\bfirewall\b|\bdefender\b|"
    r"пригла|позвон|заброни|брониров|не сохранять|поделит|выполнить"
    r"|senden|absenden|abschick|lösch|entfern|kauf|bezahl|bestell|bestätig|überweis|veröffentlich|abonn|kündig|"
    r"installier|abmeld|anmeld|akzeptier|zustimm|erlaub|zurücksetz|herunterfahren|neu starten|anruf|buchen|"
    r"reservier|bewerb|nicht speichern|teilen",
    re.I,
)
# Из опасного: то, о чём спрашиваем ВСЕГДА, даже в доверенной программе. Остальное
# (войти, принять, разрешить, поделиться, безымянная кнопка) доверие пропускает.
_HARD = re.compile(
    r"\b(?:send|submit|post|publish|delete|remove|erase|discard|empty|buy|purchase|pay|order|checkout|place order|"
    r"confirm|transfer|subscribe|unsubscribe|install|uninstall|reset|format|shut ?down|restart|invite|call|book|"
    r"reserve|donate|bid|don'?t save|protection|firewall|defender)\b"
    r"|отправ|удал|стере|стира|очист|купи|покуп|оплат|заплат|заказ|оформ|подтвер|перевест|перевод средств|опублик|"
    r"подпис|отпис|установ|деинстал|сброс|формат|выключ|перезагр|пригла|позвон|заброни|брониров|не сохранять|"
    r"защит|брандмауэр|антивирус"
    r"|senden|absenden|abschick|lösch|entfern|kauf|bezahl|bestell|bestätig|überweis|veröffentlich|abonn|kündig|"
    r"installier|zurücksetz|herunterfahren|neu starten|anruf|buchen|reservier|nicht speichern",
    re.I,
)
# Кнопка, на которой только цена, обычно покупает.
_PRICE = re.compile(r"(?:[€$£₽]|\b(?:eur|usd|руб)\b)\s*\d|\d\s*(?:[€$£₽]|eur\b|usd\b|руб)", re.I)


# Поиск: Enter здесь ничего не отправляет людям.
# «Delivery address» и адресная строка Проводника (она запускает команды) сюда не входят.
_SEARCH = re.compile(r"\bsearch|\bfind\b|поиск|найти|искать|\bsuche|suchfeld|\bfilter|фильтр", re.I)
_SECRET = re.compile(
    r"passwor|passcode|\bpin\b|парол|пин-?код|passwort|kennwort|"
    r"card ?number|credit ?card|\bcvv\b|\bcvc\b|security code|номер карты|карт[аы] номер|срок действия|"
    r"kartennummer|prüfziffer|\biban\b|account number|номер сч[её]та|one.?time|verification code|код подтвержд|"
    r"код из (?:смс|sms)|bestätigungscode|\btan\b|seed phrase|private key|api.?key|паспорт|reisepass|steuer-?id|ssn",
    re.I,
)
# Ввод в терминал равен запуску любой команды, а в эти окна нельзя лезть вообще.
_BLOCKED_EXE = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe", "openconsole.exe", "wt.exe",
    "mintty.exe", "searchhost.exe", "startmenuexperiencehost.exe", "sechealthui.exe", "powertoys.powerlauncher.exe",
 "regedit.exe", "mmc.exe", "consent.exe", "credentialuibroker.exe", "logonui.exe", "taskmgr.exe",
    "1password.exe", "bitwarden.exe", "keepass.exe", "keepassxc.exe", "lastpass.exe",
}
_RISKY_KEYS = {
    "delete", "shift+delete", "ctrl+delete", "ctrl+enter", "alt+f4", "ctrl+w", "ctrl+q", "ctrl+shift+w",
    "alt+enter", "shift+enter", "win+l", "win+r", "win+x", "ctrl+alt+delete", "ctrl+shift+delete", "win+d+enter",
}


def is_secret(*names: str) -> bool:
    """Поле для пароля, карты, кода или документа: вводит только пользователь."""
    return any(_SECRET.search(n or "") for n in names)


def is_risky(name: str) -> bool:
    """Нажатие требует «да». Безымянная кнопка тоже: неизвестно, что она делает."""
    return not (name or "").strip() or bool(_RISKY.search(name)) or is_hard(name)


def is_price(name: str) -> bool:
    return _price_only(name)


def _price_only(name: str) -> bool:
    return bool(_PRICE.search(name)) and len(re.sub(r"[\W\d_]|eur|usd|руб", "", name, flags=re.I)) < 3


def is_hard(name: str) -> bool:
    """Спрашивать всегда, доверие не помогает."""
    return bool(_HARD.search(name or "")) or _price_only(name or "")


def is_search_field(*names: str) -> bool:
    return any(_SEARCH.search(n or "") for n in names)


def is_blocked_program(exe: str) -> bool:
    return (exe or "").replace("\\", "/").rsplit("/", 1)[-1].lower() in _BLOCKED_EXE


def normalize_keys(combo: str) -> str:
    """«Control + Return» → «ctrl+enter»; модификаторы в постоянном порядке."""
    names = {"control": "ctrl", "return": "enter", "del": "delete", "windows": "win", "cmd": "win", "super": "win",
             "escape": "esc", "pgdn": "pagedown", "pgup": "pageup", "option": "alt"}
    parts = [names.get(p, p) for p in re.split(r"\s*\+\s*", (combo or "").strip().lower()) if p]
    order = ["ctrl", "alt", "shift", "win"]
    mods = [m for m in order if m in parts]
    return "+".join(mods + [p for p in parts if p not in order])


def keys_need_confirm(combo: str, field_names: tuple[str, ...] = ()) -> bool:
    """Enter спрашивает везде, кроме поиска: в чате или форме он отправляет."""
    keys = normalize_keys(combo)
    if keys == "enter":
        return not is_search_field(*field_names)
    if keys == "space":
        # Пробел на кнопке «Отправить» нажимает её.
        return any(is_risky(n) for n in field_names if n)
    return keys in _RISKY_KEYS or "win+" in keys or keys.endswith("+enter")
