"""Тесты настроек моделей, хранилища ключей и бюджета."""

from __future__ import annotations

import copy
import json
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from jarvis.llm import keys as keys_mod
from jarvis.llm.base import LLMError, ModelProfile, Usage
from jarvis.llm.budget import Budget
from jarvis.llm.keys import get_key, has_key, key_slot, set_key
from jarvis.llm.settings import (
    SettingsError,
    default_settings,
    load_settings,
    save_settings,
)


# --- settings ------------------------------------------------------------------


def _anthropic_haiku() -> ModelProfile:
    return ModelProfile(
        id="haiku",
        title="Claude Haiku 5.5",
        kind="anthropic",
        model="claude-haiku-5-5",
        effort="low",
        price_input=0.10,
        price_output=0.50,
        price_cache_read=0.01,
        price_cache_write=0.125,
    )


def _valid_payload() -> dict[str, Any]:
    return {
        "profiles": [
            {
                "id": "p1",
                "title": "Модель 1",
                "kind": "openai",
                "model": "m1",
                "base_url": "http://127.0.0.1:1234/v1",
                "needs_key": False,
                "effort": "",
                "max_tokens": 1024,
                "subscription": True,
                "price_input": 0.1,
                "price_output": None,
                "price_cache_read": None,
                "price_cache_write": None,
            }
        ],
        "fast_id": "p1",
        "strong_id": "p1",
        "monthly_limit_usd": 5.0,
    }


def test_default_settings_exact() -> None:
    settings = default_settings()
    assert settings.fast_id == "haiku"
    assert settings.strong_id == "sonnet"
    assert settings.monthly_limit_usd == 5.0
    by_id = {p.id: p for p in settings.profiles}
    assert list(by_id) == ["haiku", "sonnet", "opus", "deepseek-go", "ember-go", "ollama"]

    haiku = by_id["haiku"]
    assert haiku.title == "Claude Haiku 5.5"
    assert haiku.kind == "anthropic"
    assert haiku.model == "claude-haiku-5-5"
    assert haiku.effort == "low"
    assert haiku.max_tokens == 4096
    assert (haiku.price_input, haiku.price_output) == (0.10, 0.50)
    assert (haiku.price_cache_read, haiku.price_cache_write) == (0.01, 0.125)
    assert haiku.needs_key is True and haiku.subscription is False

    sonnet = by_id["sonnet"]
    assert sonnet.title == "Claude Sonnet 5.5"
    assert sonnet.model == "claude-sonnet-5-5"
    assert sonnet.effort == "medium"
    assert sonnet.max_tokens == 16000
    assert (sonnet.price_input, sonnet.price_output) == (2.0, 10.0)
    assert (sonnet.price_cache_read, sonnet.price_cache_write) == (0.10, 2.50)

    opus = by_id["opus"]
    assert opus.title == "Claude Opus 5.5"
    assert opus.model == "claude-opus-5-5"
    assert opus.effort == "medium"
    assert opus.max_tokens == 16000
    assert (opus.price_input, opus.price_output) == (4.0, 20.0)
    assert (opus.price_cache_read, opus.price_cache_write) == (0.20, 5.0)

    deepseek = by_id["deepseek-go"]
    assert deepseek.title == "DeepSeek (OpenCode Go)"
    assert deepseek.kind == "openai"
    assert deepseek.model == "deepseek-v4.1-flash"
    assert deepseek.base_url == "https://opencode.ai/inference/go/openai/v1"
    assert deepseek.subscription is True
    assert deepseek.needs_key is True

    ollama = by_id["ollama"]
    assert ollama.title == "Локальная (Ollama)"
    assert ollama.kind == "openai"
    assert ollama.model == "qwen3"
    assert ollama.base_url == "http://127.0.0.1:11434/v1"
    assert ollama.needs_key is False
    assert ollama.subscription is True


def test_load_settings_missing_file_returns_defaults(tmp_path: Path) -> None:
    assert load_settings(tmp_path / "settings.json") == default_settings()


def test_save_load_roundtrip_and_no_temp_files(tmp_path: Path) -> None:
    settings = default_settings()
    settings.profiles[0].title = "Другое имя"
    settings.profiles[1].price_output = None
    settings.fast_id = "sonnet"
    settings.strong_id = "opus"
    settings.monthly_limit_usd = 0.0
    path = tmp_path / "settings.json"
    save_settings(settings, path)
    assert load_settings(path) == settings
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]


def test_load_settings_corrupted_raises_and_keeps_file(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    broken_text = "{это не json, ключ sk-secret"
    path.write_text(broken_text, encoding="utf-8")
    with pytest.raises(SettingsError):
        load_settings(path)
    assert path.read_text(encoding="utf-8") == broken_text

    path.write_text("[]", encoding="utf-8")
    with pytest.raises(SettingsError):
        load_settings(path)
    assert path.read_text(encoding="utf-8") == "[]"


def test_unknown_fields_ignored_and_keys_never_saved(tmp_path: Path) -> None:
    payload = _valid_payload()
    payload["api_key"] = "SECRET-TOP"
    payload["unknown"] = {"nested": True}
    payload["profiles"][0]["api_key"] = "SECRET-PROFILE"
    payload["profiles"][0]["token"] = "SECRET-TOKEN"
    source = tmp_path / "in.json"
    source.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    loaded = load_settings(source)
    assert loaded.fast_id == "p1"
    assert len(loaded.profiles) == 2  # своя и появившаяся в новой версии
    assert loaded.profiles[0].model == "m1"

    target = tmp_path / "out.json"
    save_settings(loaded, target)
    saved = target.read_text(encoding="utf-8")
    assert "SECRET" not in saved
    assert "api_key" not in saved
    assert "unknown" not in saved
    assert '"token"' not in saved


def test_missing_optional_profile_fields_use_defaults(tmp_path: Path) -> None:
    payload = {
        "profiles": [
            {"id": "mini", "title": "Мини", "kind": "anthropic", "model": "m"}
        ]
    }
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    loaded = load_settings(path)
    profile = loaded.profiles[0]
    assert profile.base_url == ""
    assert profile.needs_key is True
    assert profile.subscription is False
    assert profile.effort == ""
    assert profile.max_tokens == 4096
    assert profile.price_input is None
    # Прочие поля берутся из значений по умолчанию.
    defaults = default_settings()
    assert loaded.fast_id == defaults.fast_id
    assert loaded.strong_id == defaults.strong_id
    assert loaded.monthly_limit_usd == defaults.monthly_limit_usd


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.__setitem__("monthly_limit_usd", "5"),
        lambda p: p.__setitem__("monthly_limit_usd", True),
        lambda p: p.__setitem__("monthly_limit_usd", -1),
        lambda p: p.__setitem__("fast_id", 3),
        lambda p: p.__setitem__("strong_id", None),
        lambda p: p.__setitem__("profiles", {}),
        lambda p: p["profiles"].__setitem__(0, {"id": "x"}),
        lambda p: p["profiles"][0].__setitem__("title", 1),
        lambda p: p["profiles"][0].__setitem__("kind", "unknown"),
        lambda p: p["profiles"][0].__setitem__("needs_key", "yes"),
        lambda p: p["profiles"][0].__setitem__("max_tokens", True),
        lambda p: p["profiles"][0].__setitem__("max_tokens", 0),
        lambda p: p["profiles"][0].__setitem__("price_input", "1"),
        lambda p: p["profiles"][0].__setitem__("price_input", -0.1),
        lambda p: p["profiles"][0].__setitem__("subscription", 1),
        lambda p: p["profiles"].append(copy.deepcopy(p["profiles"][0])),
    ],
)
def test_settings_type_and_value_checks(
    tmp_path: Path, mutate: Any
) -> None:
    payload = _valid_payload()
    mutate(payload)
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SettingsError):
        load_settings(path)


# --- keys ----------------------------------------------------------------------


class _MemoryKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.store:
            raise keys_mod.PasswordDeleteError("нет ключа")
        del self.store[(service, username)]


@pytest.fixture
def memory_keyring(monkeypatch: pytest.MonkeyPatch) -> _MemoryKeyring:
    memory = _MemoryKeyring()
    monkeypatch.setattr(keys_mod.keyring, "get_password", memory.get_password)
    monkeypatch.setattr(keys_mod.keyring, "set_password", memory.set_password)
    monkeypatch.setattr(keys_mod.keyring, "delete_password", memory.delete_password)
    return memory


def test_key_slot_rules() -> None:
    haiku = _anthropic_haiku()
    sonnet = default_settings().get("sonnet")
    assert key_slot(haiku) == "anthropic"
    assert sonnet is not None and key_slot(sonnet) == "anthropic"
    custom_anthropic = ModelProfile(
        id="custom",
        title="Custom",
        kind="anthropic",
        model="m",
        base_url="https://proxy.example/v1",
    )
    assert key_slot(custom_anthropic) == "proxy.example"
    deepseek = ModelProfile(
        id="deepseek-go",
        title="DS",
        kind="openai",
        model="m",
        base_url="https://opencode.ai/inference/go/openai/v1",
    )
    assert key_slot(deepseek) == "opencode.ai"
    ollama = ModelProfile(
        id="ollama",
        title="Local",
        kind="openai",
        model="qwen3",
        base_url="http://127.0.0.1:11434/v1",
        needs_key=False,
    )
    assert key_slot(ollama) == "127.0.0.1"
    same_host = ModelProfile(
        id="other",
        title="Other",
        kind="openai",
        model="x",
        base_url="https://opencode.ai/api/v1",
    )
    assert key_slot(same_host) == key_slot(deepseek)


def test_keys_set_get_has_delete_and_common_anthropic(
    memory_keyring: _MemoryKeyring,
) -> None:
    haiku = _anthropic_haiku()
    sonnet = default_settings().get("sonnet")
    assert sonnet is not None
    assert get_key(haiku) is None
    assert has_key(haiku) is False
    set_key(haiku, "  sk-common \n")
    assert get_key(haiku) == "sk-common"
    assert get_key(sonnet) == "sk-common"
    assert has_key(sonnet) is True
    assert memory_keyring.store[("Jarvis", "anthropic")] == "sk-common"

    deepseek = ModelProfile(
        id="deepseek-go",
        title="DS",
        kind="openai",
        model="m",
        base_url="https://opencode.ai/inference/go/openai/v1",
    )
    assert get_key(deepseek) is None
    set_key(deepseek, "sk-other")
    assert get_key(deepseek) == "sk-other"
    assert get_key(haiku) == "sk-common"

    set_key(haiku, "   ")
    assert get_key(haiku) is None
    assert has_key(haiku) is False
    # Повторное удаление отсутствующего ключа не ошибка.
    set_key(haiku, "")
    assert get_key(deepseek) == "sk-other"


def test_keys_storage_errors_are_russian_llm_errors(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken_get(service: str, username: str) -> str | None:
        raise RuntimeError("storage failed sk-secret")

    def broken_set(service: str, username: str, password: str) -> None:
        raise RuntimeError("storage failed sk-secret")

    def broken_delete(service: str, username: str) -> None:
        raise RuntimeError("storage failed sk-secret")

    profile = _anthropic_haiku()
    monkeypatch.setattr(keys_mod.keyring, "get_password", broken_get)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(LLMError) as info:
            get_key(profile)
    assert any("А" <= ch <= "я" for ch in str(info.value))
    assert "sk-secret" not in str(info.value)
    assert "sk-secret" not in caplog.text

    monkeypatch.setattr(keys_mod.keyring, "set_password", broken_set)
    with pytest.raises(LLMError) as info2:
        set_key(profile, "sk-secret")
    assert any("А" <= ch <= "я" for ch in str(info2.value))
    assert "sk-secret" not in str(info2.value)

    monkeypatch.setattr(keys_mod.keyring, "delete_password", broken_delete)
    with pytest.raises(LLMError) as info3:
        set_key(profile, "  ")
    assert any("А" <= ch <= "я" for ch in str(info3.value))
    assert "sk-secret" not in str(info3.value)


# --- budget --------------------------------------------------------------------


def _budget(path: Path, moment: list[datetime]) -> Budget:
    return Budget(path, clock=lambda: moment[0])


def test_budget_empty_and_basic_limit(tmp_path: Path) -> None:
    moment = [datetime(2026, 12, 17, 14, 0)]
    budget = _budget(tmp_path / "usage.json", moment)
    assert budget.month_total() == 0.0
    assert budget.month_summary() == "В этом месяце запросов ещё не было."
    assert budget.allowed(0) is True
    assert budget.allowed(5.0) is True
    budget.add("haiku", 0.12, Usage(input=10, output=5))
    assert budget.month_total() == pytest.approx(0.12)
    assert budget.allowed(0) is True
    assert budget.allowed(0.12) is False
    assert budget.allowed(0.13) is True


def test_budget_summary_exact_example_and_forms(tmp_path: Path) -> None:
    moment = [datetime(2026, 12, 17, 14, 0)]
    budget = _budget(tmp_path / "usage.json", moment)
    for _ in range(33):
        budget.add("haiku", 0.0, Usage())
    budget.add("haiku", 0.12, Usage(input=1, output=2))
    assert budget.month_summary() == "В этом месяце потрачено 12 центов, 34 запроса."


@pytest.mark.parametrize(
    ("cost", "expected_money", "requests_word"),
    [
        (0.01, "1 цент", "1 запрос"),
        (0.02, "2 цента", "1 запрос"),
        (0.05, "5 центов", "1 запрос"),
        (0.21, "21 цент", "1 запрос"),
        (0.22, "22 цента", "1 запрос"),
        (0.25, "25 центов", "1 запрос"),
        (1.00, "1 доллар", "1 запрос"),
        (1.05, "1 доллар 5 центов", "1 запрос"),
        (2.01, "2 доллара 1 цент", "1 запрос"),
        (5.00, "5 долларов", "1 запрос"),
        (0.004, "меньше цента", "1 запрос"),
    ],
)
def test_budget_summary_money_and_plural_forms(
    tmp_path: Path, cost: float, expected_money: str, requests_word: str
) -> None:
    moment = [datetime(2026, 12, 17, 14, 0)]
    budget = _budget(tmp_path / "usage.json", moment)
    budget.add("haiku", cost, Usage())
    assert budget.month_summary() == (
        f"В этом месяце потрачено {expected_money}, {requests_word}."
    )


def test_budget_none_cost_still_counts_request(tmp_path: Path) -> None:
    moment = [datetime(2026, 12, 17, 14, 0)]
    budget = _budget(tmp_path / "usage.json", moment)
    budget.add("unknown", None, Usage(input=5))
    assert budget.month_total() == 0.0
    assert budget.month_summary() == "В этом месяце потрачено меньше цента, 1 запрос."


def test_budget_keeps_past_months_and_local_month(tmp_path: Path) -> None:
    path = tmp_path / "usage.json"
    moment = [datetime(2026, 11, 30, 23, 59)]
    budget = _budget(path, moment)
    budget.add("haiku", 1.0, Usage(input=100))
    moment[0] = datetime(2026, 12, 1, 0, 1)
    budget.add("sonnet", 0.12, Usage(output=10))
    assert budget.month_total() == pytest.approx(0.12)
    assert budget.month_summary() == "В этом месяце потрачено 12 центов, 1 запрос."
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data["months"]) == {"2026-11", "2026-12"}
    assert data["months"]["2026-11"]["cost"] == pytest.approx(1.0)

    moment[0] = datetime(2026, 11, 30, 23, 59)
    # Другой экземпляр с тем же путём видит прошлый месяц.
    other = _budget(path, moment)
    assert other.month_total() == pytest.approx(1.0)
    assert other.month_summary() == "В этом месяце потрачено 1 доллар, 1 запрос."

    moment[0] = datetime(2027, 1, 2, 10, 0)
    assert other.month_total() == 0.0
    assert set(json.loads(path.read_text(encoding="utf-8"))["months"]) == {
        "2026-11",
        "2026-12",
    }


def test_budget_corrupted_file_renamed_and_restarted(tmp_path: Path) -> None:
    path = tmp_path / "usage.json"
    path.write_text("{испорчено", encoding="utf-8")
    moment = [datetime(2026, 12, 17, 14, 0)]
    budget = _budget(path, moment)
    assert budget.month_total() == 0.0
    broken = tmp_path / "usage.broken.json"
    assert broken.exists()
    assert broken.read_text(encoding="utf-8") == "{испорчено"
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8")) == {"months": {}}
    budget.add("haiku", 0.01, Usage())
    assert budget.month_total() == pytest.approx(0.01)


def test_budget_corrupted_wrong_shape_is_renamed(tmp_path: Path) -> None:
    path = tmp_path / "usage.json"
    path.write_text('{"months": "плохо"}', encoding="utf-8")
    budget = _budget(path, [datetime(2026, 12, 17)])
    assert budget.month_total() == 0.0
    assert (tmp_path / "usage.broken.json").exists()


def test_budget_thread_safety_and_atomic_files(tmp_path: Path) -> None:
    path = tmp_path / "usage.json"
    moment = [datetime(2026, 12, 17, 14, 0)]
    budget = _budget(path, moment)
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            for _ in range(10):
                budget.add("haiku", 0.01, Usage(input=1, output=1))
        except BaseException as exc:  # noqa: BLE001 - сохраняем для проверки
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert budget.month_total() == pytest.approx(0.4)
    assert "40 запросов" in budget.month_summary()
    assert [p.name for p in tmp_path.iterdir()] == ["usage.json"]
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["months"]["2026-12"]["requests"] == 40
