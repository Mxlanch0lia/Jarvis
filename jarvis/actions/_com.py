"""COM для рабочих потоков."""

from __future__ import annotations

import threading

import comtypes

_state = threading.local()


def ensure_com() -> None:
    """Инициализирует COM один раз на поток.

    CoUninitialize намеренно не вызываем: COM-объекты Python освобождает позже,
    и освобождение после CoUninitialize роняет процесс.
    """
    if not getattr(_state, "ready", False):
        comtypes.CoInitialize()
        _state.ready = True
