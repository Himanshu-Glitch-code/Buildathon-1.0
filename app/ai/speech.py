"""Voice notes (any language) -> text with local faster-whisper; typed-note language by script."""
from __future__ import annotations

from . import models

_SCRIPTS = [  # (start, end, language guess)
    (0x0900, 0x097F, "hi"), (0x0980, 0x09FF, "bn"), (0x0A00, 0x0A7F, "pa"), (0x0A80, 0x0AFF, "gu"),
    (0x0B00, 0x0B7F, "or"), (0x0B80, 0x0BFF, "ta"), (0x0C00, 0x0C7F, "te"), (0x0C80, 0x0CFF, "kn"),
    (0x0D00, 0x0D7F, "ml"), (0x0600, 0x06FF, "ur"),
]


def script_language(text: str | None) -> str | None:
    """Cheap language guess for typed notes from the dominant Unicode script (Latin -> 'en/hinglish')."""
    if not text or not text.strip():
        return None
    counts: dict[str, int] = {}
    latin = 0
    for ch in text:
        o = ord(ch)
        if ch.isascii() and ch.isalpha():
            latin += 1
            continue
        for a, b, lang in _SCRIPTS:
            if a <= o <= b:
                counts[lang] = counts.get(lang, 0) + 1
                break
    if counts and max(counts.values()) >= 0.3 * latin:   # any real share of Indic script wins
        return max(counts, key=counts.get)
    return "en" if latin else None


def transcribe(path: str) -> dict | None:
    w = models.whisper.get()
    if w is None:
        return None
    return w.transcribe(path)
