"""Image and text embeddings, with cheap model-free fallbacks.

Each embedding carries a `kind`; similarities are only computed between embeddings of the same kind.
"""
from __future__ import annotations

import hashlib

import cv2
import numpy as np
from PIL import Image

from . import models

FALLBACK_IMG_KIND = "hist-v1"
FALLBACK_TXT_KIND = "char3-v1"


def image_embedding(img: Image.Image) -> tuple[np.ndarray, str]:
    clip = models.clip.get()
    if clip is not None:
        return clip.encode_images([img])[0], clip.kind
    return _fallback_image_embedding(img), FALLBACK_IMG_KIND


def _fallback_image_embedding(img: Image.Image) -> np.ndarray:
    """HSV colour histogram + coarse edge-orientation layout. Weak, but honest and model-free."""
    rgb = np.asarray(img.convert("RGB").resize((128, 128)))
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    hist = cv2.calcHist([hsv], [0, 1, 2], None, [8, 8, 4], [0, 180, 0, 256, 0, 256]).flatten()
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    gx, gy = cv2.Sobel(gray, cv2.CV_32F, 1, 0), cv2.Sobel(gray, cv2.CV_32F, 0, 1)
    mag = cv2.resize(np.sqrt(gx * gx + gy * gy), (16, 16), interpolation=cv2.INTER_AREA).flatten()
    v = np.concatenate([hist / (hist.sum() + 1e-6), mag / (np.linalg.norm(mag) + 1e-6)]).astype(np.float32)
    return v / (np.linalg.norm(v) + 1e-9)


def text_embedding(text: str | None) -> tuple[np.ndarray | None, str | None]:
    if not text or not text.strip():
        return None, None
    e5 = models.text.get()
    if e5 is not None:
        return e5.encode([text])[0], e5.kind
    return _fallback_text_embedding(text), FALLBACK_TXT_KIND


def _fallback_text_embedding(text: str, dim: int = 1024) -> np.ndarray:
    """Hashed character trigrams: language-agnostic, works for any script."""
    t = f"  {text.lower().strip()}  "
    v = np.zeros(dim, dtype=np.float32)
    for i in range(len(t) - 2):
        h = int.from_bytes(hashlib.blake2b(t[i:i + 3].encode(), digest_size=4).digest(), "little")
        v[h % dim] += 1.0
    return v / (np.linalg.norm(v) + 1e-9)


def cosine(a: np.ndarray | None, b: np.ndarray | None) -> float | None:
    if a is None or b is None or a.shape != b.shape:
        return None
    return float(np.dot(a, b))
