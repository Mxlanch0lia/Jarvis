"""Учёт расходов на модели по месяцам: usage.json."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from jarvis.config import PROJECT_ROOT
from jarvis.llm.base import Usage

log = logging.getLogger(__name__)

USAGE_PATH = PROJECT_ROOT / "usage.json"


def _plural(n: int, one: str, few: str, many: str) -> str:
    """Правильная форма слова после числа."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return few
    return many


def _money_words(total: float) -> str:
    """Сумма в долларах словами по-русски."""
    cents_total = int(round(total * 100))
    if cents_total <= 0:
        return "меньше цента"
    dollars, cents = divmod(cents_total, 100)
    if dollars > 0:
        parts = [f"{dollars} {_plural(dollars, 'доллар', 'доллара', 'долларов')}"]
        if cents:
            parts.append(f"{cents} {_plural(cents, 'цент', 'цента', 'центов')}")
        return " ".join(parts)
    return f"{cents} {_plural(cents, 'цент', 'цента', 'центов')}"


class Budget:
    """Потокобезопасный журнал расходов с атомарной записью."""

    def __init__(
        self,
        path: Path | str = USAGE_PATH,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._path = Path(path)
        self._clock = clock
        self._lock = threading.RLock()

    def _now(self) -> datetime:
        """Текущее локальное время (или подменённый источник)."""
        return self._clock() if self._clock is not None else datetime.now()

    def _month_key(self) -> str:
        """Ключ текущего месяца по локальному времени."""
        return self._now().strftime("%Y-%m")

    @staticmethod
    def _empty_data() -> dict[str, Any]:
        return {"months": {}}

    def _broken_path(self) -> Path:
        """Путь для испорченного файла рядом с основным."""
        return self._path.with_name(f"{self._path.stem}.broken{self._path.suffix}")

    def _validate_data(self, raw: Any) -> dict[str, Any]:
        """Проверяет структуру файла расходов."""
        if not isinstance(raw, dict):
            raise ValueError("ожидался объект")
        months_raw = raw.get("months", {})
        if not isinstance(months_raw, dict):
            raise ValueError("months должен быть объектом")
        data = self._empty_data()
        for month_key, entry in months_raw.items():
            if not isinstance(month_key, str) or not isinstance(entry, dict):
                raise ValueError("неверная запись месяца")
            cost = entry.get("cost", 0.0)
            requests = entry.get("requests", 0)
            if (
                isinstance(cost, bool)
                or not isinstance(cost, (int, float))
                or isinstance(requests, bool)
                or not isinstance(requests, int)
            ):
                raise ValueError("неверные итоги месяца")
            profiles_raw = entry.get("profiles", {})
            if not isinstance(profiles_raw, dict):
                raise ValueError("profiles должен быть объектом")
            profiles: dict[str, dict[str, Any]] = {}
            for profile_id, pdata in profiles_raw.items():
                if not isinstance(profile_id, str) or not isinstance(pdata, dict):
                    raise ValueError("неверная запись профиля")
                pcost = pdata.get("cost", 0.0)
                preq = pdata.get("requests", 0)
                if (
                    isinstance(pcost, bool)
                    or not isinstance(pcost, (int, float))
                    or isinstance(preq, bool)
                    or not isinstance(preq, int)
                ):
                    raise ValueError("неверные итоги профиля")
                profiles[profile_id] = {
                    "cost": float(pcost),
                    "requests": int(preq),
                    "input": int(pdata.get("input", 0) or 0),
                    "output": int(pdata.get("output", 0) or 0),
                    "cache_read": int(pdata.get("cache_read", 0) or 0),
                    "cache_write": int(pdata.get("cache_write", 0) or 0),
                }
            data["months"][month_key] = {
                "cost": float(cost),
                "requests": int(requests),
                "profiles": profiles,
            }
        return data

    def _read_locked(self) -> dict[str, Any]:
        """Читает файл; испорченный переименовывает и начинает заново."""
        if not self._path.exists():
            return self._empty_data()
        try:
            with self._path.open("r", encoding="utf-8") as handle:
                raw = json.load(handle)
            return self._validate_data(raw)
        except (OSError, ValueError, TypeError):
            log.warning("Файл расходов повреждён, начинаю новый")
            try:
                os.replace(self._path, self._broken_path())
            except OSError:
                log.warning("Не удалось переименовать повреждённый файл расходов")
            fresh = self._empty_data()
            self._write_locked(fresh)
            return fresh

    def _write_locked(self, data: dict[str, Any]) -> None:
        """Атомарно пишет данные во временный файл рядом и os.replace."""
        tmp_name = ""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                dir=str(self._path.parent),
                prefix=f"{self._path.name}.",
                suffix=".tmp",
            )
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self._path)
            tmp_name = ""
        except OSError:
            log.warning("Не удалось сохранить файл расходов")
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    def add(self, profile_id: str, cost: float | None, usage: Usage) -> None:
        """Добавляет один запрос в текущий месяц."""
        with self._lock:
            data = self._read_locked()
            month_key = self._month_key()
            entry = data["months"].setdefault(
                month_key, {"cost": 0.0, "requests": 0, "profiles": {}}
            )
            if cost is not None:
                entry["cost"] = float(entry["cost"]) + float(cost)
            entry["requests"] = int(entry["requests"]) + 1
            profile_entry = entry["profiles"].setdefault(
                profile_id,
                {
                    "cost": 0.0,
                    "requests": 0,
                    "input": 0,
                    "output": 0,
                    "cache_read": 0,
                    "cache_write": 0,
                },
            )
            if cost is not None:
                profile_entry["cost"] = float(profile_entry["cost"]) + float(cost)
            profile_entry["requests"] = int(profile_entry["requests"]) + 1
            if usage is not None:
                profile_entry["input"] = int(profile_entry["input"]) + int(
                    getattr(usage, "input", 0) or 0
                )
                profile_entry["output"] = int(profile_entry["output"]) + int(
                    getattr(usage, "output", 0) or 0
                )
                profile_entry["cache_read"] = int(profile_entry["cache_read"]) + int(
                    getattr(usage, "cache_read", 0) or 0
                )
                profile_entry["cache_write"] = int(profile_entry["cache_write"]) + int(
                    getattr(usage, "cache_write", 0) or 0
                )
            self._write_locked(data)

    def month_total(self) -> float:
        """Потрачено в текущем месяце, долларов."""
        with self._lock:
            data = self._read_locked()
            entry = data["months"].get(self._month_key())
            if not isinstance(entry, dict):
                return 0.0
            return float(entry.get("cost", 0.0))

    def month_summary(self) -> str:
        """Строка о расходах за текущий месяц."""
        with self._lock:
            data = self._read_locked()
            entry = data["months"].get(self._month_key())
            cost = float(entry.get("cost", 0.0)) if isinstance(entry, dict) else 0.0
            requests = int(entry.get("requests", 0)) if isinstance(entry, dict) else 0
        if requests == 0:
            return "В этом месяце запросов ещё не было."
        money = _money_words(cost)
        word = _plural(requests, "запрос", "запроса", "запросов")
        return f"В этом месяце потрачено {money}, {requests} {word}."

    def allowed(self, limit: float) -> bool:
        """Можно ли ещё тратить при месячном лимите; 0 значит без ограничения."""
        if not limit or limit <= 0:
            return True
        return self.month_total() < float(limit)
