"""Распознавание речи через onnx-asr (GigaAM v4)."""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
import onnx_asr

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
MIN_SECONDS = 0.12
# Без тишины по краям модель не слышит короткие слова: «да» длится 0,3 секунды.
PAD_SECONDS = 0.4
MIN_RMS = 0.002


class Recognizer:
    """Обёртка над onnx-asr: загрузка модели и распознавание 16 кГц моно."""

    def __init__(self, model: str = "gigaam-v4-e2e-rnnt", quantization: str = "int8") -> None:
        self._model_name = model
        self._quantization = quantization
        log.info("Загружаю модель распознавания %s (%s)", model, quantization)
        self._model: Any = onnx_asr.load_model(model, quantization=quantization)
        self._warmup()

    def _warmup(self) -> None:
        """Один прогрев на тишине, чтобы первый запрос не тормозил."""
        try:
            silence = np.zeros(SAMPLE_RATE, dtype=np.float32)
            self._model.recognize(silence, sample_rate=SAMPLE_RATE)
            log.debug("Модель распознавания прогрета")
        except Exception:
            log.warning("Не удалось прогреть модель распознавания", exc_info=True)

    def text(self, samples: np.ndarray) -> str:
        """Распознаёт моно float32 16 кГц; тишину и короткое аудио пропускает."""
        data = np.asarray(samples, dtype=np.float32).reshape(-1)
        if data.size < int(MIN_SECONDS * SAMPLE_RATE):
            return ""
        rms = float(np.sqrt(np.mean(np.square(data)))) if data.size else 0.0
        if rms < MIN_RMS:
            log.debug("Слишком тихо (RMS %.4f), пропускаю распознавание", rms)
            return ""
        pad = np.zeros(int(PAD_SECONDS * SAMPLE_RATE), dtype=np.float32)
        result = self._model.recognize(np.concatenate([pad, data, pad]), sample_rate=SAMPLE_RATE)
        if result is None:
            return ""
        return str(result).strip()
