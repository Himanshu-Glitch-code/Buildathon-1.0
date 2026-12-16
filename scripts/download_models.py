"""Download every local model once (needs internet), then the app runs fully offline.

    python scripts/download_models.py            # all models
    python scripts/download_models.py clip depth # only some

Downloads ~1.3 GB into ./models_cache (CLIP B/32 ~600 MB, e5-small ~470 MB, Depth Anything V2 small ~100 MB,
faster-whisper base ~145 MB). After this, set HF_HUB_OFFLINE=1 to guarantee no network calls.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.ai import models  # noqa: E402

WANTED = sys.argv[1:] or ["clip", "text", "depth", "whisper"]
ok = True
for name in WANTED:
    slot = models.ALL[name]
    slot.enabled = True
    t = time.perf_counter()
    print(f"-> {name} ...", flush=True)
    slot.load()
    print(f"   {slot.status}  ({time.perf_counter() - t:.0f}s)")
    ok &= slot.status == "ready"
sys.exit(0 if ok else 1)
