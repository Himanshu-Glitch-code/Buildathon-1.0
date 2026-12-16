"""Replay the PS-6 scenario against a running server, through the real API.

  * N citizens report the same flooded underpass from different angles (photos in --flood-dir)
  * one user uploads a pothole photo downloaded from the internet (--fake)
  * a real open manhole ~300 m away (--manhole)
  * optional: a real pothole (--pothole) to show the 3D map

    python scripts/demo_seed.py --flood-dir demo/flood --fake demo/google_pothole.jpg \
        --manhole demo/manhole.jpg --pothole demo/pothole.jpg

Use REAL photos (take 6-10 photos of one waterlogged spot from different angles). --augment N makes
extra reports from crops of your photos; it is a simulation and is printed as such.
"""
from __future__ import annotations

import argparse
import io
import math
import random
import sys
import uuid
from pathlib import Path

import httpx
from PIL import Image, ImageEnhance, ImageOps

NOTES = [
    "Underpass flooded, knee deep water, cars stuck",
    "underpass mein ghutno tak paani bhara hai",
    "अंडरपास में पानी भर गया है, बाइक नहीं जा सकती",
    "ಅಂಡರ್‌ಪಾಸ್‌ನಲ್ಲಿ ನೀರು ನಿಂತಿದೆ",
    "Water logging since morning, bus diverted",
    "",
]


def jitter(lat: float, lng: float, max_m: float) -> tuple[float, float]:
    r, a = max_m * math.sqrt(random.random()), random.random() * 2 * math.pi
    return lat + (r * math.cos(a)) / 111_320, lng + (r * math.sin(a)) / (111_320 * math.cos(math.radians(lat)))


def offset(lat: float, lng: float, north_m: float, east_m: float) -> tuple[float, float]:
    return lat + north_m / 111_320, lng + east_m / (111_320 * math.cos(math.radians(lat)))


def augmented(path: Path) -> bytes:
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    w, h = img.size
    s = random.uniform(0.75, 0.9)
    x, y = random.randint(0, int(w * (1 - s))), random.randint(0, int(h * (1 - s)))
    img = img.crop((x, y, x + int(w * s), y + int(h * s))).rotate(random.uniform(-4, 4))
    img = ImageEnhance.Brightness(img).enhance(random.uniform(0.85, 1.15))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def post(client: httpx.Client, server: str, photo: bytes, name: str, lat: float, lng: float, note: str,
         mode: str, reporter: str) -> dict:
    data = {"lat": lat, "lng": lng, "accuracy": random.uniform(5, 15), "note": note, "capture_mode": mode,
            "reporter_id": reporter}
    if mode == "live_camera":
        data["capture_token"] = client.post(f"{server}/api/capture/start").json()["token"]
    r = client.post(f"{server}/api/reports", data=data, files={"photo": (name, photo, "image/jpeg")}, timeout=120)
    r.raise_for_status()
    j = r.json()
    print(f"  report #{j['report_id']:>3} -> ticket #{j['ticket_id']:>3} {j['dedup']['decision']:<22} "
          f"{j['category']:<13} conf={j['confidence']:.2f} risk={j['authenticity']['risk']:>3} "
          f"({j['authenticity']['verdict']}) {j['timing_ms']['total']} ms")
    return j


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://localhost:8000")
    ap.add_argument("--lat", type=float, default=12.9300)
    ap.add_argument("--lng", type=float, default=77.5400)
    ap.add_argument("--flood-dir", type=Path)
    ap.add_argument("--augment", type=int, default=0, help="extra simulated reports from crops of flood photos")
    ap.add_argument("--fake", type=Path)
    ap.add_argument("--manhole", type=Path)
    ap.add_argument("--pothole", type=Path)
    ap.add_argument("--pin", default="1234", help="officer PIN (CT_OFFICER_PIN) to print the queue")
    a = ap.parse_args()
    random.seed(7)
    with httpx.Client() as c:
        if a.flood_dir:
            photos = sorted(p for p in a.flood_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"))
            print(f"Flooded underpass: {len(photos)} real photos" + (f" + {a.augment} simulated crops" if a.augment else ""))
            for i, p in enumerate(photos):
                post(c, a.server, p.read_bytes(), p.name, *jitter(a.lat, a.lng, 40), NOTES[i % len(NOTES)],
                     "upload", f"citizen-{uuid.uuid4().hex[:6]}")
            for i in range(a.augment):
                p = photos[i % len(photos)]
                post(c, a.server, augmented(p), f"sim_{i}.jpg", *jitter(a.lat, a.lng, 40), NOTES[i % len(NOTES)],
                     "live_camera", f"citizen-{uuid.uuid4().hex[:6]}")
        if a.fake:
            print("Downloaded pothole photo:")
            post(c, a.server, a.fake.read_bytes(), a.fake.name, *offset(a.lat, a.lng, 120, -60),
                 "big pothole here", "upload", "citizen-suspect")
        if a.manhole:
            print("Open manhole ~300 m away:")
            post(c, a.server, a.manhole.read_bytes(), a.manhole.name, *offset(a.lat, a.lng, 0, 300),
                 "manhole khula hai, dhakkan nahi hai", "upload", f"citizen-{uuid.uuid4().hex[:6]}")
        if a.pothole:
            print("Real pothole (3D map):")
            post(c, a.server, a.pothole.read_bytes(), a.pothole.name, *offset(a.lat, a.lng, -200, 100),
                 "गहरा गड्ढा, bike slipped", "upload", f"citizen-{uuid.uuid4().hex[:6]}")
        tok = c.post(f"{a.server}/api/officer/login", json={"name": "Demo", "pin": a.pin}).json().get("token")
        q = c.get(f"{a.server}/api/tickets", headers={"Authorization": f"Bearer {tok}"} if tok else {}).json()
        print("\nOfficer queue:")
        for t in q["tickets"]:
            print(f"  {t['queue_rank']:>2}. #{t['id']:<3} {'DANGER ' if t['danger'] else '       '}{t['category']:<13} "
                  f"sev {t['severity']}  reports {t['report_count']:>2}  SLA {t['sla_remaining_s'] // 3600}h")
        print("stats:", q["stats"])


if __name__ == "__main__":
    sys.exit(main())
