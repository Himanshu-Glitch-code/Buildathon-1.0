"""Tests run with every neural model disabled: they check the logic and the honest fallbacks,
and need no downloads. (The model code paths are exercised by scripts/download_models.py + the demo.)"""
import io
import os
import sys
import tempfile
from pathlib import Path

os.environ.update(CT_DATA_DIR=tempfile.mkdtemp(prefix="ct_test_"), CT_ENABLE_CLIP="0", CT_ENABLE_TEXT="0",
                  CT_ENABLE_DEPTH="0", CT_ENABLE_WHISPER="0", CT_WARMUP="0", CT_RATE_LIMIT="0",
                  CT_OFFICER_PIN="4321")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PIL import Image  # noqa: E402


def scene(seed: int, w: int = 1000, h: int = 750) -> np.ndarray:
    """A random, feature-rich 'street' image (ORB needs texture)."""
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), 120, np.uint8)
    for _ in range(260):
        c = tuple(int(x) for x in rng.integers(0, 255, 3))
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        if rng.random() < 0.5:
            cv2.circle(img, (x, y), int(rng.integers(4, 30)), c, -1)
        else:
            cv2.rectangle(img, (x, y), (x + int(rng.integers(5, 50)), y + int(rng.integers(5, 50))), c, -1)
    return img


def other_angle(img: np.ndarray, k: float = 0.08) -> np.ndarray:
    """Same scene, camera moved: perspective warp + slight crop."""
    h, w = img.shape[:2]
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = np.float32([[w * k, h * k * 0.5], [w * (1 - k * 0.4), 0], [w, h], [w * k * 0.3, h * (1 - k)]])
    return cv2.warpPerspective(img, cv2.getPerspectiveTransform(src, dst), (w, h), borderMode=cv2.BORDER_REFLECT)


def jpeg(arr: np.ndarray, exif=None) -> bytes:
    buf = io.BytesIO()
    im = Image.fromarray(cv2.cvtColor(arr, cv2.COLOR_BGR2RGB))
    if exif is not None:
        im.save(buf, "JPEG", quality=90, exif=exif)
    else:
        im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def offset(lat, lng, north_m, east_m):
    import math
    return lat + north_m / 111_320, lng + east_m / (111_320 * math.cos(math.radians(lat)))


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from app.main import app
    with TestClient(app) as c:
        assert c.get("/api/tickets").status_code == 401                       # officer routes are locked
        assert c.post("/api/officer/login", json={"name": "Asha", "pin": "0000"}).status_code == 401
        tok = c.post("/api/officer/login", json={"name": "Asha", "pin": "4321"}).json()["token"]
        c.headers["Authorization"] = f"Bearer {tok}"
        yield c


def report(client, img_bytes, lat, lng, note="", mode="live_camera", reporter="t", acc=8, token=True, **extra):
    data = {"lat": lat, "lng": lng, "accuracy": acc, "note": note, "capture_mode": mode, "reporter_id": reporter}
    if mode == "live_camera" and token:
        data["capture_token"] = client.post("/api/capture/start").json()["token"]
    data.update(extra)
    r = client.post("/api/reports", data=data, files={"photo": ("p.jpg", img_bytes, "image/jpeg")})
    assert r.status_code == 201, r.text
    return r.json()


def live_fix(client, tid, img_bytes, lat, lng, acc=8, **extra):
    """Officer closes a ticket with an in-app live-camera photo."""
    data = {"lat": lat, "lng": lng, "accuracy": acc, "capture_token": client.post("/api/capture/start").json()["token"]}
    data.update(extra)
    return client.post(f"/api/tickets/{tid}/resolve", data=data, files={"photo": ("a.jpg", img_bytes, "image/jpeg")})


def as_role(client, name, pin):
    """Return Authorization headers for another officer / supervisor."""
    tok = client.post("/api/officer/login", json={"name": name, "pin": pin}).json()
    return {"Authorization": f"Bearer {tok['token']}"}, tok.get("role")
