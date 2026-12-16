"""Seed the 'known internet images' corpus used by the fake-photo check.

Save the top Google Images results for e.g. "pothole india", "flooded underpass", "open manhole" into a folder,
then:
    python scripts/seed_web_hashes.py path/to/folder [--source "google images: pothole"]

Only the 64-bit perceptual hash of each image is stored, not the image. The running server picks up new
hashes automatically on the next report.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import imagehash  # noqa: E402
from PIL import Image, ImageOps  # noqa: E402

from app import db  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("folder")
ap.add_argument("--source", default=None)
a = ap.parse_args()

exts = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
files = [p for p in sorted(Path(a.folder).rglob("*")) if p.suffix.lower() in exts]
n = 0
with db.tx() as c:
    for p in files:
        try:
            img = ImageOps.exif_transpose(Image.open(p)).convert("RGB")
        except Exception as e:  # noqa: BLE001
            print(f"skip {p.name}: {e}")
            continue
        c.execute("INSERT INTO web_hashes(phash, source) VALUES (?,?)",
                  (str(imagehash.phash(img)), a.source or f"web corpus: {p.name}"))
        n += 1
print(f"seeded {n} web image hashes (total {db.q1('SELECT COUNT(*) n FROM web_hashes')['n']})")
