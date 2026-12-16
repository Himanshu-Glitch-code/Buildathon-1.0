"""Central configuration: categories, SLAs, thresholds, paths.

Every threshold the jury may ask about lives here, with the reason next to it.
Override any path/flag with environment variables (see .env.example).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("CT_DATA_DIR", ROOT / "data"))
DB_PATH = DATA_DIR / "civic.db"
ORIG_DIR = DATA_DIR / "orig"        # untouched uploads (private, keeps EXIF for audit)
MEDIA_DIR = DATA_DIR / "media"      # EXIF-stripped, resized copies served to browsers
DEPTH_DIR = MEDIA_DIR / "depth"
VOICE_DIR = MEDIA_DIR / "voice"
STATIC_DIR = ROOT / "static"
MODELS_DIR = Path(os.getenv("CT_MODELS_DIR", ROOT / "models_cache"))

for _d in (DATA_DIR, ORIG_DIR, MEDIA_DIR, DEPTH_DIR, VOICE_DIR, MODELS_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def _flag(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


# ---- Local models (all run on CPU, downloaded once by scripts/download_models.py) ----
CLIP_MODEL = os.getenv("CT_CLIP_MODEL", "openai/clip-vit-base-patch32")
TEXT_MODEL = os.getenv("CT_TEXT_MODEL", "intfloat/multilingual-e5-small")
DEPTH_MODEL = os.getenv("CT_DEPTH_MODEL", "depth-anything/Depth-Anything-V2-Small-hf")
WHISPER_MODEL = os.getenv("CT_WHISPER_MODEL", "base")   # tiny | base | small

ENABLE_CLIP = _flag("CT_ENABLE_CLIP")
ENABLE_TEXT = _flag("CT_ENABLE_TEXT")
ENABLE_DEPTH = _flag("CT_ENABLE_DEPTH")
ENABLE_WHISPER = _flag("CT_ENABLE_WHISPER")
QUANTIZE = _flag("CT_QUANTIZE")          # int8 dynamic quantisation of Linear layers (~2x faster on CPU)
WARMUP = _flag("CT_WARMUP")              # load models in a background thread at startup

# ---- Issue categories ----
# danger: danger-to-life -> always jumps the queue.
# kind: "point" issues (a single hole/pole) vs "area" issues (a flooded stretch, a dump)
#        -> area issues may chain across reports, point issues may not drift.
# radius_m: dedup search radius (statement says ~50 m).
# sla_h: hours until the SLA is breached.
CATEGORIES: dict[str, dict] = {
    "open_manhole": {"label": "Open manhole", "danger": True, "base_sev": 5, "sla_h": 4,
                      "radius_m": 50, "kind": "point", "color": "#d7263d", "icon": "⚠️"},
    "live_wire":    {"label": "Live / fallen electric wire", "danger": True, "base_sev": 5, "sla_h": 2,
                      "radius_m": 50, "kind": "point", "color": "#ff6b00", "icon": "⚡"},
    "waterlogging": {"label": "Waterlogging / flooding", "danger": False, "base_sev": 4, "sla_h": 12,
                      "radius_m": 75, "kind": "area", "color": "#1b6ca8", "icon": "🌊"},
    "pothole":      {"label": "Pothole", "danger": False, "base_sev": 3, "sla_h": 72,
                      "radius_m": 50, "kind": "point", "color": "#6c4f3d", "icon": "🕳️"},
    "fallen_tree":  {"label": "Fallen tree / branch", "danger": False, "base_sev": 4, "sla_h": 12,
                      "radius_m": 50, "kind": "point", "color": "#2e7d32", "icon": "🌳"},
    "garbage":      {"label": "Garbage dump", "danger": False, "base_sev": 2, "sla_h": 48,
                      "radius_m": 50, "kind": "area", "color": "#8d6e00", "icon": "🗑️"},
    "streetlight":  {"label": "Streetlight not working", "danger": False, "base_sev": 2, "sla_h": 72,
                      "radius_m": 50, "kind": "point", "color": "#7b1fa2", "icon": "💡"},
    "other":        {"label": "Other / unclear", "danger": False, "base_sev": 2, "sla_h": 72,
                      "radius_m": 50, "kind": "point", "color": "#607d8b", "icon": "❓"},
}
CATEGORY_KEYS = list(CATEGORIES.keys())

STATUSES = ["open", "acknowledged", "in_progress", "resolved", "rejected"]
ACTIVE_STATUSES = ("open", "acknowledged", "in_progress")

# ---- Classification ----
CLS_UNCERTAIN_TOP = 0.45     # top-1 probability below this -> "AI not sure", officer reviews
CLS_UNCERTAIN_MARGIN = 0.12  # top-1 minus top-2 below this -> not sure
DANGER_SAFETY_P = 0.25       # if p(open_manhole)+p(live_wire) >= this, treat as danger until a human clears it

# ---- De-duplication ----
GPS_SLACK_CAP_M = 25         # add up to 25 m of reported GPS accuracy to the search radius
POINT_FAR_M = 20             # point issues further apart than this need geometric (same-scene) proof
MERGE_SCORE = 0.60           # combined score to auto-merge
POSSIBLE_DUP_SCORE = 0.45    # between this and MERGE_SCORE -> new ticket, flagged "possible duplicate"
GEOM_STRONG_INLIERS = 25     # ORB + RANSAC inliers that prove "same physical scene"
GEOM_MIN_INLIERS = 12

# ---- Fake-photo defence ----
PHASH_REUSE_MAX_DIST = 6     # Hamming distance (of 64 bits) for "same image"
PHASH_WEB_MAX_DIST = 8
EXIF_GPS_FAR_M = 300
EXIF_MAX_AGE_DAYS = 3
FAKE_SUSPICIOUS = 30         # risk >= 30 -> "unverified" badge
FAKE_LIKELY = 60             # risk >= 60 -> hidden from public map, not counted, sent to review

# ---- Images ----
SERVE_MAX_SIDE = 1280
THUMB_MAX_SIDE = 320

# ---- Wards (approximate demo centroids; replace with real ward polygons/centroids) ----
_WARDS_FILE = ROOT / "wards.json"
DEFAULT_WARDS = [
    {"id": "W1", "name": "Ward 1 - Banashankari", "lat": 12.9255, "lng": 77.5468},
    {"id": "W2", "name": "Ward 2 - Hosakerehalli", "lat": 12.9290, "lng": 77.5390},
    {"id": "W3", "name": "Ward 3 - Girinagar", "lat": 12.9420, "lng": 77.5440},
    {"id": "W4", "name": "Ward 4 - Rajarajeshwari Nagar", "lat": 12.9270, "lng": 77.5150},
]
WARDS = json.loads(_WARDS_FILE.read_text()) if _WARDS_FILE.exists() else DEFAULT_WARDS
MAP_CENTER = {"lat": float(os.getenv("CT_MAP_LAT", "12.9345")), "lng": float(os.getenv("CT_MAP_LNG", "77.5345")),
              "zoom": 15}

# ---- v2: security, abuse limits, optional online check ----
AUTH_REQUIRED = _flag("CT_AUTH", "1")
OFFICER_PIN = os.getenv("CT_OFFICER_PIN", "1234")          # demo default - CHANGE for any real use
_OFFICERS_FILE = ROOT / "officers.json"                     # optional: [{"name":..., "pin":..., "ward": "W2"|"all"}]
OFFICERS = json.loads(_OFFICERS_FILE.read_text()) if _OFFICERS_FILE.exists() else []
TOKEN_HOURS = 12
CAPTURE_TOKEN_S = 600
RATE_LIMIT = _flag("CT_RATE_LIMIT", "1")
REPORT_RATE_DEVICE = (10, 600)  # max 10 reports per 10 min per device id
REPORT_RATE_IP = (60, 600)      # max 60 per 10 min per IP (a whole office/college may share one IP)
LOGIN_RATE = (5, 60)          # max 5 login attempts per minute per IP
VISION_API_KEY = os.getenv("CT_VISION_API_KEY", "")         # optional Google Cloud Vision web detection
_WARDS_GEOJSON = ROOT / "wards.geojson"                     # optional real ward boundaries
WARD_POLYGONS = json.loads(_WARDS_GEOJSON.read_text()) if _WARDS_GEOJSON.exists() else None

# ---- v2: metric 3D ----
CAMERA_HEIGHT_M = (1.25, 1.40, 1.55)   # phone held at chest height: low / typical / high
LENS_35MM = (24.0, 26.0, 28.0)         # typical phone main camera, used when EXIF has no focal length
COLD_MIX_KG_PER_L = 2.3

# ---- v2: proof-of-fix ----
FIX_GPS_LIMIT_M = 60
FIX_MIN_INLIERS = 12
FIX_SAME_PHOTO_DIST = 4       # pHash AND dHash both within 4/64 bits -> the "after" photo IS a citizen photo
                              # (kept tight: an honest after photo from the same angle can look similar)
FIX_HOLE_RATIO = 0.6          # after-photo depression index must drop below 60% of the original

# ---- v2: trust ----
TRUST_PRIOR = (2.0, 1.0)      # Beta(alpha, beta): a new reporter starts at 0.67
TRUST_FAKE_WEIGHT = 2.0       # one fake counts like two confirmations against

# ---- v3: ward restrictions (the same AI checks apply to officers) ----
SUPERVISOR_PIN = os.getenv("CT_SUPERVISOR_PIN", "9999")    # demo default - CHANGE for any real use
FIX_REQUIRE_LIVE = _flag("CT_FIX_REQUIRE_LIVE", "1")       # after photos only from the in-app live camera
FIX_MAX_GPS_ACCURACY_M = 50
DISPUTE_DAYS = 14

# ---- v3: multi-view 3D ----
MV3D_MAX_VIEWS = 8
MV3D_ENABLE = _flag("CT_ENABLE_MV3D", "1")

# ---- v3: trusted citizens get priority ----
TRUST_PRIORITY_WEIGHT = 120.0          # priority += 120 x (best reporter trust - 0.67), clipped to +-40
TRUST_PRIORITY_CAP = 40.0
TRUST_MAX_WEIGHT = 1.5                 # a trusted device counts as up to 1.5 reports in the crowd size
