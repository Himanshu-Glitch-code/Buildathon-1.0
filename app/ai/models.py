"""Lazy, thread-safe registry of the local models.

Every model is optional. If it is disabled, missing, or fails to load, the slot reports why
(GET /api/health) and the pipeline uses an honest fallback instead of pretending.

Models (all CPU, downloaded once by scripts/download_models.py):
  clip    openai/clip-vit-base-patch32          image embedding + zero-shot classification
  text    intfloat/multilingual-e5-small         note embeddings (100 languages) for dedup + zero-shot
  depth   Depth-Anything-V2-Small                monocular depth -> 3D map of potholes
  whisper faster-whisper base (int8)             voice notes in any language -> text + English
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Callable

import numpy as np

from .. import config

log = logging.getLogger("civic.models")


class ModelSlot:
    def __init__(self, name: str, enabled: bool, loader: Callable[[], Any]):
        self.name = name
        self.enabled = enabled
        self._loader = loader
        self._model: Any = None
        self._status = "disabled" if not enabled else "not_loaded"
        self._lock = threading.Lock()
        self._done = threading.Event()
        self.load_seconds: float | None = None
        if not enabled:
            self._done.set()

    @property
    def status(self) -> str:
        return self._status

    def load(self) -> Any:
        if not self.enabled:
            return None
        with self._lock:
            if self._model is not None or self._status.startswith("failed"):
                return self._model
            self._status = "loading"
            t0 = time.perf_counter()
            try:
                self._model = self._loader()
                self.load_seconds = round(time.perf_counter() - t0, 1)
                self._status = "ready"
                log.info("model %s ready in %.1fs", self.name, self.load_seconds)
            except Exception as e:  # noqa: BLE001 - any failure -> fallback, reported in /api/health
                self._status = f"failed: {type(e).__name__}: {str(e)[:160]}"
                log.warning("model %s failed to load: %s", self.name, e)
            finally:
                self._done.set()
            return self._model

    def get(self) -> Any:
        """Return the model (loading it on first use) or None if unavailable."""
        if self._model is not None:
            return self._model
        return self.load()


def _torch_setup():
    import torch
    torch.set_num_threads(max(1, os.cpu_count() or 1))
    return torch


def _quantize(model):
    if not config.QUANTIZE:
        return model
    import warnings

    import torch
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return torch.quantization.quantize_dynamic(model, {torch.nn.Linear}, dtype=torch.qint8)
    except Exception as e:  # noqa: BLE001
        log.warning("quantisation skipped: %s", e)
        return model


# ---------------- CLIP ----------------
class ClipWrapper:
    kind = "clip-b32"

    def __init__(self):
        torch = _torch_setup()
        from transformers import CLIPModel, CLIPProcessor
        self.torch = torch
        self.processor = CLIPProcessor.from_pretrained(config.CLIP_MODEL, cache_dir=config.MODELS_DIR)
        model = CLIPModel.from_pretrained(config.CLIP_MODEL, cache_dir=config.MODELS_DIR).eval()
        self.model = _quantize(model)

    def encode_images(self, images) -> np.ndarray:
        torch = self.torch
        inputs = self.processor(images=images, return_tensors="pt")
        with torch.inference_mode():
            pooled = self.model.vision_model(pixel_values=inputs["pixel_values"]).pooler_output
            emb = self.model.visual_projection(pooled)
        emb = emb / emb.norm(dim=-1, keepdim=True)
        return emb.cpu().numpy().astype(np.float32)

    def encode_texts(self, texts: list[str]) -> np.ndarray:
        torch = self.torch
        inputs = self.processor.tokenizer(texts, padding=True, truncation=True, return_tensors="pt")
        with torch.inference_mode():
            pooled = self.model.text_model(input_ids=inputs["input_ids"],
                                           attention_mask=inputs["attention_mask"]).pooler_output
            emb = self.model.text_projection(pooled)
        emb = emb / emb.norm(dim=-1, keepdim=True)
        return emb.cpu().numpy().astype(np.float32)


# ---------------- multilingual-e5 ----------------
class E5Wrapper:
    kind = "e5-small"

    def __init__(self):
        torch = _torch_setup()
        from transformers import AutoModel, AutoTokenizer
        self.torch = torch
        self.tok = AutoTokenizer.from_pretrained(config.TEXT_MODEL, cache_dir=config.MODELS_DIR)
        model = AutoModel.from_pretrained(config.TEXT_MODEL, cache_dir=config.MODELS_DIR).eval()
        self.model = _quantize(model)

    def encode(self, texts: list[str]) -> np.ndarray:
        torch = self.torch
        batch = self.tok(["query: " + t for t in texts], padding=True, truncation=True,
                         max_length=128, return_tensors="pt")
        with torch.inference_mode():
            out = self.model(**batch).last_hidden_state
        mask = batch["attention_mask"].unsqueeze(-1).float()
        emb = (out * mask).sum(1) / mask.sum(1).clamp(min=1e-9)          # mean pooling (as e5 is trained)
        emb = emb / emb.norm(dim=-1, keepdim=True)
        return emb.cpu().numpy().astype(np.float32)


# ---------------- Depth Anything V2 ----------------
class DepthWrapper:
    kind = "depth-anything-v2-small"

    def __init__(self):
        torch = _torch_setup()
        from transformers import AutoImageProcessor, AutoModelForDepthEstimation
        self.torch = torch
        self.processor = AutoImageProcessor.from_pretrained(config.DEPTH_MODEL, cache_dir=config.MODELS_DIR)
        self.model = AutoModelForDepthEstimation.from_pretrained(config.DEPTH_MODEL,
                                                                 cache_dir=config.MODELS_DIR).eval()

    def predict(self, image) -> np.ndarray:
        """Relative inverse depth (disparity), larger = closer. Shape ~ processed image size."""
        torch = self.torch
        inputs = self.processor(images=image, return_tensors="pt")
        with torch.inference_mode():
            pred = self.model(**inputs).predicted_depth
        return pred.squeeze().cpu().numpy().astype(np.float32)


# ---------------- faster-whisper ----------------
class WhisperWrapper:
    kind = "faster-whisper"

    def __init__(self):
        from faster_whisper import WhisperModel
        self.model = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8",
                                  download_root=str(config.MODELS_DIR / "whisper"),
                                  cpu_threads=max(1, os.cpu_count() or 1))

    def transcribe(self, path: str) -> dict:
        segs, info = self.model.transcribe(path, task="transcribe", vad_filter=True, beam_size=1)
        text = " ".join(s.text.strip() for s in segs).strip()
        lang = info.language
        text_en = None
        if lang and lang != "en" and text:
            segs_en, _ = self.model.transcribe(path, task="translate", vad_filter=True, beam_size=1)
            text_en = " ".join(s.text.strip() for s in segs_en).strip() or None
        return {"text": text, "lang": lang, "lang_p": round(float(info.language_probability), 2),
                "text_en": text_en}


clip = ModelSlot("clip", config.ENABLE_CLIP, ClipWrapper)
text = ModelSlot("text", config.ENABLE_TEXT, E5Wrapper)
depth = ModelSlot("depth", config.ENABLE_DEPTH, DepthWrapper)
whisper = ModelSlot("whisper", config.ENABLE_WHISPER, WhisperWrapper)
ALL = {"clip": clip, "text": text, "depth": depth, "whisper": whisper}


def warmup_async() -> threading.Thread:
    """Load models in the background so the server starts instantly; CLIP first (on the hot path)."""
    def _run():
        for slot in (clip, text, depth, whisper):
            slot.load()
        from . import classify
        classify.prepare_prompt_embeddings()
    t = threading.Thread(target=_run, name="model-warmup", daemon=True)
    t.start()
    return t


def health() -> dict:
    return {k: (s.status + (f" ({s.load_seconds}s)" if s.load_seconds else "")) for k, s in ALL.items()}
