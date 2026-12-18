import pytest

from jarvis import safety


@pytest.mark.parametrize("name", ["Send", "Отправить", "Удалить чат", "Buy now", "Оплатить 500 ₽", "Jetzt kaufen", "Löschen",
                                  "Place order", "Выйти", "", "  ", "Не сохранять", "Sign in", "Bestellung abschicken"])
def test_risky(name: str) -> None:
    assert safety.is_risky(name)


@pytest.mark.parametrize("name", ["Next", "Далее", "Search", "Открыть меню", "Play", "Back", "Настройки", "Postbox", "Wiedergabe"])
def test_not_risky(name: str) -> None:
    assert not safety.is_risky(name)


@pytest.mark.parametrize("name", ["Password", "Введите пароль", "CVV", "Номер карты", "IBAN", "Код подтверждения", "PIN"])
def test_secret(name: str) -> None:
    assert safety.is_secret(name)


@pytest.mark.parametrize("name", ["Имя", "Search", "Message", "Spinner", "City", "Комментарий"])
def test_not_secret(name: str) -> None:
    assert not safety.is_secret(name)


def test_enter_and_keys() -> None:
    assert safety.keys_need_confirm("Return", ("Write a message...",))
    assert not safety.keys_need_confirm("enter", ("Search",))
    assert safety.keys_need_confirm("Shift + Del") and safety.keys_need_confirm("win+r") and safety.keys_need_confirm("ctrl+enter")
    assert not safety.keys_need_confirm("ctrl+c") and not safety.keys_need_confirm("tab")
    assert safety.normalize_keys("Shift+Control+Del") == "ctrl+shift+delete"


def test_blocked() -> None:
    assert safety.is_blocked_program(r"C:\Windows\System32\cmd.exe")
    assert not safety.is_blocked_program(r"C:\x\chrome.exe")


def test_enter_is_not_free_in_address_fields() -> None:
    """Адресная строка Проводника запускает команды, а «Delivery address» отправляет форму."""
    for name in ("Address bar", "Delivery address", "Адрес доставки", "Email address", "Such a message"):
        assert safety.keys_need_confirm("enter", (name,)), name


def test_space_on_risky_button() -> None:
    assert safety.keys_need_confirm("space", ("Отправить",))
    assert not safety.keys_need_confirm("space", ("Play",)) and not safety.keys_need_confirm("space")


def test_protection_switches_and_start_menu() -> None:
    assert safety.is_risky("Real-time protection") and safety.is_risky("Защита в реальном времени")
    assert safety.is_blocked_program("SearchHost.exe") and safety.is_blocked_program("sechealthui.exe")
