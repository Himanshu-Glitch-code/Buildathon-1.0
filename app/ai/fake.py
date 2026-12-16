"""Fake / recycled photo defence.

Signals (each adds risk points, shown to the officer with a plain reason):
  * perceptual hash (pHash) matches an earlier report      -> recycled photo
  * pHash matches a known internet image (seeded corpus)   -> downloaded photo
  * missing / inconsistent EXIF, editing software, old capture date
  * EXIF GPS far from the reported GPS
  * low resolution, screenshot-like, "stock photo" look (CLIP)
  * in-app live camera capture lowers risk
risk >= FAKE_LIKELY  -> hidden from public map, not counted, sent to review (never auto-deleted)
risk >= FAKE_SUSPICIOUS -> "unverified" badge
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone

import imagehash
import numpy as np
from PIL import Image

from .. import config, db
from ..geo import haversine_m

EDIT_SOFTWARE = ("photoshop", "gimp", "canva", "picsart", "lightroom", "pixlr", "fotor", "affinity",
                 "illustrator", "paint.net", "midjourney", "dall", "stable diffusion", "firefly")


# ------------------------------------------------------------------ EXIF
def _ratio_to_deg(vals, ref) -> float | None:
    try:
        d, m, s = (float(v) for v in vals)
        deg = d + m / 60 + s / 3600
        return -deg if ref in ("S", "W") else deg
    except Exception:  # noqa: BLE001
        return None


def _parse_exif_dt(s) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.strptime(str(s).strip().replace("\x00", "")[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


_STD_LUMA_Q = np.array([16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56,
                        14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113,
                        92, 49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99], dtype=np.float64)


def jpeg_quality(img: Image.Image) -> int | None:
    """Estimate the IJG quality factor from the luminance quantisation table.
    Camera originals are usually ~90-98; WhatsApp-forwarded / web-resaved images ~60-80."""
    q = getattr(img, "quantization", None)
    if img.format != "JPEG" or not q or 0 not in q:
        return None
    table = np.array(q[0], dtype=np.float64)
    if table.size != 64:
        return None
    # tables may be stored in zigzag order; the mean ratio is order-independent enough for an estimate
    scale = float(np.mean(table / _STD_LUMA_Q)) * 100
    quality = (200 - scale) / 2 if scale <= 100 else 5000 / scale
    return int(max(1, min(100, round(quality))))


def read_exif(img: Image.Image) -> dict:
    """Read the metadata we care about from the ORIGINAL upload (before any re-encode)."""
    out: dict = {"has_exif": False, "format": img.format, "width": img.width, "height": img.height,
                 "jpeg_quality": jpeg_quality(img)}
    try:
        exif = img.getexif()
    except Exception:  # noqa: BLE001
        return out
    if not exif or len(exif) == 0:
        return out
    out["has_exif"] = True
    out["make"] = str(exif.get(271) or "").strip() or None
    out["model"] = str(exif.get(272) or "").strip() or None
    out["software"] = str(exif.get(305) or "").strip() or None
    out["datetime"] = str(exif.get(306) or "").strip() or None
    try:
        sub = exif.get_ifd(0x8769)
        out["datetime_original"] = str(sub.get(36867) or "").strip() or None
        out["datetime_digitized"] = str(sub.get(36868) or "").strip() or None
        f35 = sub.get(41989)                      # FocalLengthIn35mmFilm -> camera intrinsics for metric 3D
        if f35:
            out["focal_35mm"] = float(f35)
    except Exception:  # noqa: BLE001
        pass
    try:
        gps = exif.get_ifd(0x8825)
        if gps and 2 in gps and 4 in gps:
            lat = _ratio_to_deg(gps[2], gps.get(1, "N"))
            lng = _ratio_to_deg(gps[4], gps.get(3, "E"))
            if lat is not None and lng is not None and not (lat == 0 and lng == 0):
                out["gps"] = {"lat": round(lat, 6), "lng": round(lng, 6)}
    except Exception:  # noqa: BLE001
        pass
    return out


# ------------------------------------------------------------------ hashing
def hashes(img: Image.Image) -> tuple[str, str]:
    return str(imagehash.phash(img)), str(imagehash.dhash(img))


def _popcount64(x: np.ndarray) -> np.ndarray:
    if hasattr(np, "bitwise_count"):
        return np.bitwise_count(x)
    return np.unpackbits(x.view(np.uint8).reshape(-1, 8), axis=1).sum(axis=1)


@dataclass
class HashIndex:
    """All earlier pHashes in RAM as uint64; one XOR + popcount scans 1M hashes in a few ms."""
    hashes: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.uint64))
    meta: list[dict] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, phash_hex: str, meta: dict) -> None:
        with self.lock:
            self.hashes = np.append(self.hashes, np.uint64(int(phash_hex, 16)))
            self.meta.append(meta)

    def search(self, phash_hex: str, max_dist: int) -> list[tuple[int, dict]]:
        with self.lock:
            if self.hashes.size == 0:
                return []
            d = _popcount64(np.bitwise_xor(self.hashes, np.uint64(int(phash_hex, 16))))
            idx = np.nonzero(d <= max_dist)[0]
            return sorted(((int(d[i]), self.meta[i]) for i in idx), key=lambda t: t[0])


_reports_index: HashIndex | None = None
_web_index: HashIndex | None = None
_web_count = -1
_init_lock = threading.Lock()


def _ensure_indexes() -> tuple[HashIndex, HashIndex]:
    global _reports_index, _web_index, _web_count
    with _init_lock:
        if _reports_index is None:
            ri = HashIndex()
            for r in db.q("SELECT id, ticket_id, phash, lat, lng, reporter_id FROM reports WHERE phash IS NOT NULL"):
                ri.add(r["phash"], {"report_id": r["id"], "ticket_id": r["ticket_id"], "lat": r["lat"],
                                    "lng": r["lng"], "reporter_id": r["reporter_id"]})
            for t in db.q("SELECT id, after_phash, lat, lng, closed_by FROM tickets WHERE after_phash IS NOT NULL"):
                ri.add(t["after_phash"], {"report_id": None, "after_ticket": t["id"], "ticket_id": t["id"],
                                          "lat": t["lat"], "lng": t["lng"], "reporter_id": f"officer:{t['closed_by']}"})
            _reports_index = ri
        n = db.q1("SELECT COUNT(*) n FROM web_hashes")["n"]
        if _web_index is None or n != _web_count:   # picks up scripts/seed_web_hashes.py without a restart
            wi = HashIndex()
            for r in db.q("SELECT phash, source FROM web_hashes"):
                wi.add(r["phash"], {"source": r["source"]})
            _web_index, _web_count = wi, n
    return _reports_index, _web_index


def reset_indexes() -> None:
    global _reports_index, _web_index, _web_count
    with _init_lock:
        _reports_index = _web_index = None
        _web_count = -1


def ref(m: dict) -> str:
    """Human name for an indexed photo: a citizen report or an officer's after-photo."""
    return f"report #{m['report_id']}" if m.get("report_id") else f"the after-photo of ticket #{m.get('after_ticket')}"


def register_report_hash(phash_hex: str, meta: dict) -> None:
    _ensure_indexes()[0].add(phash_hex, meta)




# ------------------------------------------------------------------ assessment
def web_check(photo: bytes) -> dict | None:
    """Optional: Google Cloud Vision WEB_DETECTION (set CT_VISION_API_KEY). Off by default: the app is local-first,
    and only gallery uploads are sent. Returns None when disabled or on any error (the check is then skipped)."""
    if not config.VISION_API_KEY:
        return None
    import base64
    import json as _json
    import urllib.request
    body = _json.dumps({"requests": [{"image": {"content": base64.b64encode(photo).decode()},
                                      "features": [{"type": "WEB_DETECTION", "maxResults": 10}]}]}).encode()
    req = urllib.request.Request(
        f"https://vision.googleapis.com/v1/images:annotate?key={config.VISION_API_KEY}", data=body,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            wd = (_json.loads(r.read()).get("responses") or [{}])[0].get("webDetection") or {}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)[:120]}
    pages = [p.get("url") for p in wd.get("pagesWithMatchingImages", [])][:5]
    return {"full": len(wd.get("fullMatchingImages", [])), "partial": len(wd.get("partialMatchingImages", [])),
            "pages": pages}


def assess(*, exif: dict, phash: str, lat: float, lng: float, reporter_id: str | None,
           capture_mode: str, stock_p: float | None, now: datetime | None = None,
           live_verified: bool = False, trust: dict | None = None, web: dict | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    flags: list[dict] = []

    def flag(code: str, points: int, msg: str) -> None:
        flags.append({"code": code, "points": points, "msg": msg})

    reports_idx, web_idx = _ensure_indexes()

    # 1. recycled photo (same image already submitted)
    for dist, m in reports_idx.search(phash, config.PHASH_REUSE_MAX_DIST)[:1]:
        far = haversine_m(lat, lng, m["lat"], m["lng"])
        if far > 200:
            flag("reused_elsewhere", 70, f"Same photo was already used in {ref(m)} "
                                         f"{far / 1000:.1f} km away (hash distance {dist}/64).")
        elif reporter_id and m.get("reporter_id") == reporter_id:
            flag("resubmitted", 10, f"Same photo as your earlier {ref(m)} (re-submission).")
        else:
            flag("copied_photo", 45, f"Photo is identical to {ref(m)} by someone else "
                                     f"(hash distance {dist}/64) - likely forwarded, not taken on the spot.")

    # 2. known internet image
    known = web_idx.search(phash, config.PHASH_WEB_MAX_DIST)
    if known:
        dist, m = known[0]
        flag("web_image", 80, f"Photo matches a known internet image ({m.get('source') or 'web corpus'}, "
                              f"hash distance {dist}/64).")

    if web and not web.get("error"):
        if web.get("full"):
            dom = (web.get("pages") or ["the web"])[0]
            flag("web_found", 70, f"Exact copies of this photo exist online ({web['full']} matches, e.g. {dom}).")
        elif web.get("partial", 0) >= 3:
            flag("web_found", 25, f"Very similar images exist online ({web['partial']} partial matches).")

    claimed_live = capture_mode == "live_camera"
    live = claimed_live and live_verified
    if claimed_live and not live_verified:
        flag("live_unverified", 25, "Says it was taken with the in-app camera, but the capture token was missing, "
                                    "expired or already used.")
    q = exif.get("jpeg_quality")
    if not claimed_live and q is not None and q < 80:
        flag("recompressed", 10, f"Heavily re-compressed JPEG (quality ~{q}); camera originals are ~90+. "
                                 "Typical of forwarded or downloaded images.")
    if trust and trust.get("level") == "low":
        pts = 35 if trust["score"] < 0.2 else 20
        flag("low_trust", pts, f"This device's earlier reports were flagged as fake {trust['fakes']} time(s) "
                               f"(trust {trust['score']:.0%}).")
    # 3. EXIF presence / consistency (live in-app captures carry no EXIF by design: canvas re-encode)
    if not claimed_live:
        if not exif.get("has_exif"):
            flag("no_exif", 30, "Photo has no camera metadata (EXIF). Downloaded, forwarded and "
                                "screenshot images usually look like this.")
        else:
            if not exif.get("make") and not exif.get("model"):
                flag("no_camera_info", 10, "EXIF present but no camera make/model.")
            sw = (exif.get("software") or "").lower()
            hit = next((s for s in EDIT_SOFTWARE if s in sw), None)
            if hit:
                flag("edited", 20, f"Photo was processed with editing software ({exif.get('software')}).")
            taken = _parse_exif_dt(exif.get("datetime_original") or exif.get("datetime"))
            if taken:
                # EXIF times are local without a zone: allow ~14 h of slack either way
                age_days = (now.replace(tzinfo=None) - taken).total_seconds() / 86400
                if age_days > 365:
                    flag("old_photo", 40, f"Photo was taken {age_days / 365:.1f} years ago ({taken:%d %b %Y}).")
                elif age_days > config.EXIF_MAX_AGE_DAYS:
                    flag("old_photo", 25, f"Photo was taken {age_days:.0f} days ago ({taken:%d %b %Y}).")
                elif age_days < -0.6:
                    flag("future_date", 20, "Photo's capture date is in the future (clock tampering?).")
            orig = _parse_exif_dt(exif.get("datetime_original"))
            mod = _parse_exif_dt(exif.get("datetime"))
            if orig and mod and abs((mod - orig).total_seconds()) > 86400:
                flag("exif_inconsistent", 10, "Photo was modified more than a day after it was taken.")
            gps = exif.get("gps")
            if gps:
                far = haversine_m(lat, lng, gps["lat"], gps["lng"])
                if far > 2000:
                    flag("gps_mismatch", 60, f"Photo's embedded GPS is {far / 1000:.1f} km from the reported location.")
                elif far > config.EXIF_GPS_FAR_M:
                    flag("gps_mismatch", 45, f"Photo's embedded GPS is {far:.0f} m from the reported location.")

    # 4. image-level hints
    w, h = exif.get("width") or 0, exif.get("height") or 0
    if max(w, h) and max(w, h) < 600:
        flag("low_resolution", 15, f"Very small image ({w}x{h}); phone cameras produce far larger photos.")
    if not claimed_live and not exif.get("has_exif") and h and w and max(h, w) / max(1, min(h, w)) >= 1.9:
        flag("screenshot_like", 15, "Tall screen-shaped image without camera metadata (looks like a screenshot).")
    if stock_p is not None and stock_p >= 0.75:
        flag("stock_like", 15, f"Looks like a stock / news image rather than a phone photo (p={stock_p:.2f}).")

    risk = sum(f["points"] for f in flags)
    if live:
        flags.append({"code": "live_capture", "points": -15,
                      "msg": "Taken with the in-app live camera (verified capture token)."})
        risk -= 15
    risk = int(max(0, min(100, risk)))
    verdict = "likely_fake" if risk >= config.FAKE_LIKELY else "suspicious" if risk >= config.FAKE_SUSPICIOUS else "ok"
    return {"risk": risk, "verdict": verdict, "flags": flags}
