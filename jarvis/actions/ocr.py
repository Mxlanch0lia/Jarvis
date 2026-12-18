"""Чтение надписей с картинки средствами Windows: на этом ПК, без модели и токенов."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from dataclasses import dataclass
from typing import Any

from PIL import Image

log = logging.getLogger(__name__)
Box = tuple[int, int, int, int]
_engines: list[Any] | None = None
_lock = threading.Lock()


@dataclass(frozen=True)
class Line:
    text: str
    box: Box
    # Как ту же строку прочитал второй язык: нужен, чтобы не пропустить опасное слово.
    other: str = ""


def _load() -> list[Any]:
    global _engines
    with _lock:
        if _engines is None:
            from winrt.windows.globalization import Language
            from winrt.windows.media.ocr import OcrEngine

            found = []
            for tag in ("en-US", "ru", "de-DE"):
                language = Language(tag)
                if OcrEngine.is_language_supported(language):
                    found.append(OcrEngine.try_create_from_language(language))
            _engines = [e for e in found if e is not None][:2]
        return _engines


def _strange(text: str) -> float:
    """Доля «сломанных» слов: так выглядит русский текст, прочитанный английским движком, и наоборот."""
    words = re.findall(r"\S+", text)
    bad = 0.0
    for word in words:
        letters = re.sub(r"[\W_]", "", word)
        if not letters:
            continue
        latin, cyr = bool(re.search(r"[A-Za-z]", letters)), bool(re.search(r"[А-Яа-яЁё]", letters))
        if latin and cyr:
            bad += 1
        elif re.search(r"[^\W\d_]\d+[^\W\d_]", letters) or re.search(r"[a-zа-яё][A-ZА-ЯЁ]", letters):
            bad += 0.8
        elif len(letters) > 3 and not re.search(r"[aeiouyAEIOUYаеёиоуыэюяАЕЁИОУЫЭЮЯ]", letters):
            bad += 0.5
    return bad / max(1, len(words))


def _overlap(a: Box, b: Box) -> bool:
    height = min(a[3], b[3]) - max(a[1], b[1])
    width = min(a[2], b[2]) - max(a[0], b[0])
    return height > 0.5 * min(a[3] - a[1], b[3] - b[1]) and width > 0.5 * min(a[2] - a[0], b[2] - b[0])


def merge(first: list[Line], second: list[Line]) -> list[Line]:
    """Из двух прочтений каждой строки берёт более похожее на человеческое."""
    rest = list(second)
    out = []
    for line in first:
        twin = next((o for o in rest if _overlap(line.box, o.box)), None)
        if twin is None:
            out.append(line)
            continue
        rest.remove(twin)
        better, worse = (twin, line) if _strange(twin.text) < _strange(line.text) else (line, twin)
        out.append(Line(better.text, better.box, worse.text))
    return sorted(out + rest, key=lambda l: (l.box[1] // 12, l.box[0]))


def _split(line: Any) -> list[Line]:
    """Строка OCR может склеить соседние кнопки: режем по широким промежуткам."""
    parts: list[list[Any]] = [[]]
    for word in line.words:
        if parts[-1]:
            last = parts[-1][-1].bounding_rect
            if word.bounding_rect.x - (last.x + last.width) > 1.4 * max(last.height, word.bounding_rect.height):
                parts.append([])
        parts[-1].append(word)
    out = []
    for words in parts:
        rects = [w.bounding_rect for w in words]
        box = (round(min(r.x for r in rects)), round(min(r.y for r in rects)),
               round(max(r.x + r.width for r in rects)), round(max(r.y + r.height for r in rects)))
        out.append(Line(" ".join(w.text for w in words), box))
    return out


def read(image: Image.Image) -> list[Line]:
    """Надписи сверху вниз с координатами на картинке; пусто, если прочитать нечем."""
    try:
        engines = _load()
        if not engines:
            return []
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.storage.streams import DataWriter

        r, g, b = image.convert("RGB").split()
        writer = DataWriter()
        writer.write_bytes(Image.merge("RGBA", (b, g, r, Image.new("L", image.size, 255))).tobytes())
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            writer.detach_buffer(), BitmapPixelFormat.BGRA8, image.width, image.height
        )

        async def run() -> list[Any]:
            return [await engine.recognize_async(bitmap) for engine in engines]

        results = [[part for line in result.lines for part in _split(line)] for result in asyncio.run(run())]
    except Exception:
        log.warning("не удалось прочитать надписи", exc_info=True)
        return []
    return results[0] if len(results) == 1 else merge(results[0], results[1])
