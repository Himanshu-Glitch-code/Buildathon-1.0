"""Officer proof-of-fix (stretch goal): a ticket closes only with a NEW photo taken AT THE SAME SPOT,
verified against the citizens' original photos. Officers face the same AI as citizens: the after photo must
come from the in-app live camera and passes the full fake-photo check.

Checks (each pass / fail / skip, all shown to the officer and stored on the ticket):
  live_capture   taken with the in-app camera (signed single-use capture token), not picked from a gallery
  gps_accuracy   the phone's GPS fix is good enough (<= 50 m) to trust the location check
  authenticity   the citizens' fake-photo AI: reused photo, EXIF GPS vs officer GPS, old date, editing software,
                 re-compression, web match
  gps            officer's phone GPS within FIX_GPS_LIMIT_M of the issue (+ accuracy slack)
  not_same_photo after photo is not one of the citizen photos (pHash) and not a photo used elsewhere
  same_spot      ORB keypoints + RANSAC: the after photo shows the same scene as an original photo
  hole_filled    pothole / manhole: the 3D depression is gone (Depth Anything + road-plane fit)
  after_created  the after photo was taken after the ticket was opened (EXIF date, if present)
A failed check blocks closure unless the officer forces it with a written reason (stored, shown as UNVERIFIED).
"""
from __future__ import annotations

from datetime import timedelta

import cv2
import numpy as np
from PIL import Image

from . import config, db
from .ai import dedup, depth3d, fake, models
from .geo import haversine_m


def _check(code: str, status: str, msg: str) -> dict:
    return {"code": code, "status": status, "msg": msg}


def _hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def verify(ticket, after_img: Image.Image, after_exif: dict, after_phash: str, lat: float | None,
           lng: float | None, accuracy: float | None, stem: str, after_dhash: str | None = None,
           live_verified: bool = False, officer: str = "officer", photo: bytes | None = None) -> dict:
    reps = db.q("SELECT id, lat, lng, phash, dhash, photo_path, depth_summary_json FROM reports WHERE ticket_id=? "
                "ORDER BY counted DESC, id", (ticket["id"],))
    checks: list[dict] = []

    # 0a. live camera only (the gallery is where random / old / downloaded photos come from)
    if config.FIX_REQUIRE_LIVE:
        checks.append(_check("live_capture", "pass" if live_verified else "fail",
                             "Taken with the in-app live camera." if live_verified else
                             "After photos must be taken with the in-app live camera at the spot - gallery uploads "
                             "are not accepted."))
    # 0b. GPS quality
    if accuracy is None or lat is None:
        checks.append(_check("gps_accuracy", "skip", "GPS accuracy not reported."))
    else:
        ok = float(accuracy) <= config.FIX_MAX_GPS_ACCURACY_M
        checks.append(_check("gps_accuracy", "pass" if ok else "fail",
                             f"GPS accuracy {float(accuracy):.0f} m" + ("" if ok else
                             f" (need <= {config.FIX_MAX_GPS_ACCURACY_M} m - wait for a better fix outdoors).")))
    # 0c. the same fake-photo AI citizens face
    auth = fake.assess(exif=after_exif, phash=after_phash, lat=lat if lat is not None else ticket["lat"],
                       lng=lng if lng is not None else ticket["lng"], reporter_id=f"officer:{officer}",
                       capture_mode="live_camera" if live_verified else "upload", stock_p=None,
                       live_verified=live_verified, web=None if live_verified or photo is None else fake.web_check(photo))
    bad = [f["msg"] for f in auth["flags"] if f["points"] > 0]
    checks.append(_check("authenticity", "fail" if auth["verdict"] == "likely_fake" else "pass",
                         f"Fake-photo risk {auth['risk']}/100" + (": " + " ".join(bad[:3]) if bad else " - clean.")))

    # 1. officer at the spot
    if lat is None or lng is None:
        checks.append(_check("gps", "fail", "No GPS from the officer's phone - allow location access at the spot."))
    else:
        d = min(haversine_m(lat, lng, r["lat"], r["lng"]) for r in reps) if reps else \
            haversine_m(lat, lng, ticket["lat"], ticket["lng"])
        limit = config.FIX_GPS_LIMIT_M + min(float(accuracy or 0), 25)
        checks.append(_check("gps", "pass" if d <= limit else "fail",
                             f"Officer was {d:.0f} m from the issue (limit {limit:.0f} m)."))

    # 2. a genuinely new photo
    lim = config.FIX_SAME_PHOTO_DIST
    close = [(r["id"],) for r in reps if r["phash"] and _hamming(after_phash, r["phash"]) <= lim
             and (not after_dhash or not r["dhash"] or _hamming(after_dhash, r["dhash"]) <= lim)]
    elsewhere = [m for _, m in fake._ensure_indexes()[0].search(after_phash, config.PHASH_REUSE_MAX_DIST)
                 if m.get("ticket_id") != ticket["id"] or m.get("after_ticket")]
    if close:
        checks.append(_check("not_same_photo", "fail",
                             f"The after photo is the same image as citizen report #{close[0][0]}."))
    elif elsewhere:
        checks.append(_check("not_same_photo", "fail",
                             f"The after photo was already used in {fake.ref(elsewhere[0])}."))
    else:
        checks.append(_check("not_same_photo", "pass", "New photo (differs from every citizen photo)."))

    # 3. same place, seen again
    gray = cv2.cvtColor(np.asarray(after_img), cv2.COLOR_RGB2GRAY)
    fa = dedup.orb_features(gray)
    best = max((dedup.geometric_inliers(fa, dedup._features_for_report(r["id"], r["photo_path"])) for r in reps[:6]),
               default=0)
    checks.append(_check("same_spot", "pass" if best >= config.FIX_MIN_INLIERS else "fail",
                         f"{best} matched keypoints with the original photo" +
                         ("" if best >= config.FIX_MIN_INLIERS else
                          f" (need {config.FIX_MIN_INLIERS}) - photograph the same spot from the citizen's angle.")))

    # 4. pothole / manhole: is the hole gone in 3D?
    overlay_url = None
    before = [db.jload(r["depth_summary_json"], {}) for r in reps]
    before = [b for b in before if b and b.get("reliable") and b.get("depth_band") not in (None, "none", "unreliable")]
    if ticket["category"] not in ("pothole", "open_manhole"):
        checks.append(_check("hole_filled", "skip", "Not a hole-type issue."))
    elif not before:
        checks.append(_check("hole_filled", "skip", "No reliable 3D map of the original hole to compare with."))
    else:
        model = models.depth.get()
        if model is None:
            checks.append(_check("hole_filled", "skip", f"3D model unavailable ({models.depth.status})."))
        else:
            res = depth3d.analyze(model.predict(after_img))
            bgr = cv2.cvtColor(np.asarray(after_img), cv2.COLOR_RGB2BGR)
            depth3d.save_outputs(res, bgr, config.DEPTH_DIR, stem)
            overlay_url = f"/media/depth/{stem}_overlay.jpg"
            b_idx = max(b["depression_index"] for b in before)
            a = res["summary"]
            a_idx = a["depression_index"] if a["depth_band"] != "none" else 0.0
            ok = a_idx <= config.FIX_HOLE_RATIO * b_idx
            checks.append(_check("hole_filled", "pass" if ok else "fail",
                                 f"3D depression index {b_idx:.3f} -> {a_idx:.3f} "
                                 + ("(hole filled)." if ok else "- the hole still shows in 3D.")))

    # 5. taken after the ticket was opened
    taken = fake._parse_exif_dt(after_exif.get("datetime_original") or after_exif.get("datetime"))
    if taken is None:
        checks.append(_check("after_created", "skip", "No capture date in the photo (live camera or stripped)."))
    else:
        opened = db.parse_iso(ticket["created_at"]).replace(tzinfo=None) - timedelta(hours=14)  # EXIF is local time
        checks.append(_check("after_created", "pass" if taken >= opened else "fail",
                             f"Photo taken {taken:%d %b %Y %H:%M}" +
                             ("" if taken >= opened else " - before the ticket was opened.")))

    verified = all(c["status"] != "fail" for c in checks)
    return {"verified": verified, "forced": False, "checks": checks, "after_overlay_url": overlay_url,
            "authenticity": auth}
