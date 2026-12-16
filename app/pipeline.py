"""Report ingestion: photo + GPS + note/voice -> classified, authenticity-checked, de-duplicated ticket.

Hot path budget (CPU laptop, models warm): decode+hash ~30 ms, CLIP ~100-200 ms, dedup ~30-80 ms.
Voice transcription is only paid when a voice note is attached. The 3D depth map runs in a
background worker so the citizen gets an answer immediately.
"""
from __future__ import annotations

import io
import json
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import cv2
import numpy as np
from PIL import Image, ImageOps

from . import config, db, security, tickets, trust
from .ai import classify as cls
from .ai import dedup, depth3d, embed, fake, models, multiview, speech
from .geo import valid_latlng, ward_for

log = logging.getLogger("civic.pipeline")

try:  # iPhone HEIC uploads
    from pillow_heif import register_heif_opener
    register_heif_opener()
except Exception:  # noqa: BLE001
    pass

DEPTH_CATEGORIES = {"pothole", "open_manhole"}
_depth_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="depth")


class BadInput(ValueError):
    pass


def _save_images(img: Image.Image, stem: str) -> tuple[str, str]:
    """EXIF-stripped copies for browsers (privacy: no GPS/device leaks on the public map)."""
    served = img.copy()
    served.thumbnail((config.SERVE_MAX_SIDE, config.SERVE_MAX_SIDE))
    served.save(config.MEDIA_DIR / f"{stem}.jpg", "JPEG", quality=85)
    thumb = img.copy()
    thumb.thumbnail((config.THUMB_MAX_SIDE, config.THUMB_MAX_SIDE))
    thumb.save(config.MEDIA_DIR / f"{stem}_t.jpg", "JPEG", quality=80)
    return f"{stem}.jpg", f"{stem}_t.jpg"


def decode_photo(data: bytes) -> tuple[Image.Image, dict]:
    if not data:
        raise BadInput("Photo is empty.")
    try:
        raw = Image.open(io.BytesIO(data))
        exif = fake.read_exif(raw)
        img = ImageOps.exif_transpose(raw).convert("RGB")
    except Exception as e:  # noqa: BLE001
        raise BadInput(f"Could not read the photo ({type(e).__name__}). Use JPEG/PNG/WebP/HEIC.") from e
    if min(img.size) < 64:
        raise BadInput("Photo is too small to analyse.")
    return img, exif


def ingest_report(*, photo: bytes, photo_name: str | None, lat: float, lng: float, accuracy: float | None,
                  note: str | None, voice: bytes | None, voice_name: str | None, capture_mode: str | None,
                  reporter_id: str | None, capture_token: str | None = None, tilt: dict | None = None) -> dict:
    t0 = time.perf_counter()
    timing: dict[str, int] = {}

    def lap(name: str, since: float) -> float:
        now = time.perf_counter()
        timing[name] = int((now - since) * 1000)
        return now

    if not valid_latlng(lat, lng):
        raise BadInput("A valid GPS location is required (allow location access or drop a pin on the map).")
    capture_mode = capture_mode if capture_mode in ("live_camera", "upload") else "upload"
    live_verified = capture_mode == "live_camera" and security.consume_capture_token(capture_token)
    if not live_verified:
        tilt = None          # tilt only means something for a photo taken in-app at that moment
    note = (note or "").strip()[:1000] or None
    if accuracy is not None and (accuracy != accuracy or accuracy < 0):   # NaN / negative
        accuracy = None

    # 1. decode, metadata, hashes, save
    t = time.perf_counter()
    img, exif = decode_photo(photo)
    t = lap("decode", t)
    phash, dhash = fake.hashes(img)
    stem = f"r{uuid.uuid4().hex[:12]}"
    ext = (photo_name or "photo.jpg").rsplit(".", 1)[-1].lower()[:5] if photo_name and "." in photo_name else "jpg"
    (config.ORIG_DIR / f"{stem}.{ext}").write_bytes(photo)
    photo_path, thumb_path = _save_images(img, stem)
    t = lap("exif_hash_save", t)

    # 2. voice note -> text (local Whisper)
    voice_path, note_lang, note_en, transcript = None, None, None, None
    if voice:
        vext = (voice_name or "voice.webm").rsplit(".", 1)[-1].lower()[:5]
        voice_path = f"voice/{stem}.{vext}"
        (config.MEDIA_DIR / voice_path).write_bytes(voice)
        try:
            res = speech.transcribe(str(config.MEDIA_DIR / voice_path))
        except Exception as e:  # noqa: BLE001
            log.warning("transcription failed: %s", e)
            res = None
        if res:
            transcript, note_lang, note_en = res["text"] or None, res["lang"], res["text_en"]
        t = lap("voice", t)
    note_text = " | ".join(x for x in (note, transcript) if x) or None
    if note and not note_lang:
        note_lang = speech.script_language(note)

    # 3. embeddings + classification
    img_emb, img_kind = embed.image_embedding(img)
    text_for_model = " | ".join(x for x in (note_text, note_en) if x) or None
    txt_emb, txt_kind = embed.text_embedding(text_for_model)
    c = cls.classify(img_emb, img_kind, [note_text or "", note_en or ""], txt_emb)
    t = lap("classify", t)

    # 4. authenticity (+ reporter trust, + optional online check for gallery uploads)
    rep_trust = trust.stats(reporter_id)
    web = fake.web_check(photo) if not live_verified else None
    auth = fake.assess(exif=exif, phash=phash, lat=lat, lng=lng, reporter_id=reporter_id,
                       capture_mode=capture_mode, stock_p=c["stock_p"], live_verified=live_verified,
                       trust=rep_trust, web=web)
    likely_fake = auth["verdict"] == "likely_fake"
    t = lap("authenticity", t)

    # 5. de-duplication (likely fakes never inflate a real ticket)
    if likely_fake:
        dd = {"decision": "new", "ticket_id": None, "score": None, "distance_m": None,
              "reasons": ["held for review: photo looks fake/recycled, so it is not merged or counted"],
              "possible_duplicate_of": None, "candidates": []}
    else:
        gray = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2GRAY)
        dd = dedup.find_match(lat=lat, lng=lng, accuracy=accuracy, category=c["category"], top3=c["top3"],
                              uncertain=c["uncertain"], img_emb=img_emb, img_kind=img_kind, txt_emb=txt_emb,
                              txt_kind=txt_kind, gray=gray, any_category=not c["has_signal"])
    t = lap("dedup", t)

    # 6. persist
    review: list[str] = []
    if c["uncertain"]:
        review.append("AI not sure of the category")
    if c["danger"] and c["danger_reason"] and "not certain" in c["danger_reason"]:
        review.append("possible danger - confirm on site")
    if auth["verdict"] != "ok":
        review.append(f"photo {auth['verdict'].replace('_', ' ')} (risk {auth['risk']})")
    if dd["decision"] == "new_possible_duplicate":
        review.append(f"possible duplicate of #{dd['possible_duplicate_of']}")
    review.extend(c["reasons"][:1] if c["not_civic"] > 0.5 else [])

    depth_status = "queued" if (c["category"] in DEPTH_CATEGORIES or any(
        x["category"] in DEPTH_CATEGORIES and x["p"] >= 0.25 for x in c["top3"])) else "skipped"
    if depth_status == "queued" and (likely_fake or not config.ENABLE_DEPTH):
        depth_status = "skipped"
    now = db.now_iso()
    with db.tx() as con:
        if dd["decision"] == "merged":
            tid = dd["ticket_id"]
            merged = True
            if not c["has_signal"]:      # unclassifiable photo joined a ticket on visual/geo evidence
                c["category"] = con.execute("SELECT category FROM tickets WHERE id=?", (tid,)).fetchone()[0]
        else:
            merged = False
            created = datetime.now(timezone.utc)
            due = tickets.sla_due(created, c["category"], c["danger"]).strftime("%Y-%m-%dT%H:%M:%SZ")
            cur = con.execute(
                """INSERT INTO tickets(category, severity, danger, danger_reason, status, lat, lng, anchor_lat,
                   anchor_lng, ward, report_count, created_at, updated_at, sla_due_at, needs_review,
                   review_reason, hidden, possible_duplicate_of)
                   VALUES (?,?,?,?, 'open', ?,?,?,?,?, 0, ?,?,?,?,?,?,?)""",
                (c["category"], c["severity"], int(c["danger"]), c["danger_reason"], lat, lng, lat, lng,
                 ward_for(lat, lng)["id"], now, now, due, int(bool(review)), "; ".join(review) or None,
                 int(likely_fake), dd.get("possible_duplicate_of")))
            tid = cur.lastrowid
            db.add_event(con, tid, "citizen", "created",
                         f"New ticket from report ({c['category']}, conf {c['confidence']:.2f})")
        rcur = con.execute(
            """INSERT INTO reports(ticket_id, created_at, lat, lng, accuracy, note_text, note_lang, note_en,
               voice_path, orig_path, photo_path, thumb_path, capture_mode, reporter_id, category, confidence,
               uncertain, probs_json, severity, danger, danger_reason, phash, dhash, exif_json, fake_risk,
               fake_verdict, fake_flags_json, counted, img_emb, img_emb_kind, txt_emb, txt_emb_kind, dedup_json,
               depth_status, timing_json, ai_category, live_verified, tilt_json, jpeg_quality, web_check_json, urgent)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (tid, now, lat, lng, accuracy, note_text, note_lang, note_en, voice_path, f"orig/{stem}.{ext}",
             photo_path, thumb_path, capture_mode, reporter_id, c["category"], c["confidence"],
             int(c["uncertain"]), db.jdump({k: c[k] for k in ("top3", "probs", "source", "not_civic", "stock_p",
                                                                "keywords", "reasons")}),
             c["severity"], int(c["danger"]), c["danger_reason"], phash, dhash, db.jdump(exif), auth["risk"],
             auth["verdict"], db.jdump(auth["flags"]), int(not likely_fake), db.emb_to_blob(img_emb), img_kind,
             db.emb_to_blob(txt_emb), txt_kind, db.jdump(dd), depth_status, None, c["category"], int(live_verified),
             db.jdump(tilt), exif.get("jpeg_quality"), db.jdump(web), int(c["urgent"])))
        rid = rcur.lastrowid
        if merged:
            db.add_event(con, tid, "system", "merged",
                         f"Report #{rid} merged (score {dd['score']:.2f}, {dd['distance_m']:.0f} m): "
                         + "; ".join(dd["reasons"][1:4]))
        tickets.refresh_ticket(con, tid)
        count = con.execute("SELECT report_count FROM tickets WHERE id=?", (tid,)).fetchone()["report_count"]

    fake.register_report_hash(phash, {"report_id": rid, "ticket_id": tid, "lat": lat, "lng": lng,
                                      "reporter_id": reporter_id})
    if depth_status == "queued":
        _depth_pool.submit(run_depth_job, rid)        # schedules the multi-view model when it finishes
        schedule_mv3d(tid, submit=False)
    else:
        schedule_mv3d(tid)

    timing["total"] = int((time.perf_counter() - t0) * 1000)
    db.write("UPDATE reports SET timing_json=? WHERE id=?", (db.jdump(timing), rid))
    cat_cfg = config.CATEGORIES[c["category"]]
    return {
        "report_id": rid, "ticket_id": tid, "merged": merged, "ticket_report_count": count,
        "category": c["category"], "category_label": cat_cfg["label"], "confidence": c["confidence"],
        "uncertain": c["uncertain"], "top3": c["top3"], "severity": c["severity"], "danger": c["danger"],
        "live_verified": live_verified,
        "danger_reason": c["danger_reason"], "classification_source": c["source"],
        "authenticity": auth,
        "dedup": {k: dd[k] for k in ("decision", "score", "distance_m", "reasons", "possible_duplicate_of")}
        | {"ticket_id": tid},
        "note_text": note_text, "note_lang": note_lang, "note_en": note_en,
        "depth_status": depth_status, "timing_ms": timing,
    }


# ------------------------------------------------------------------ 3D depth worker
def run_depth_job(report_id: int) -> None:
    r = db.q1("SELECT id, ticket_id, photo_path, category, severity, exif_json, tilt_json FROM reports WHERE id=?",
              (report_id,))
    if r is None:
        return
    db.write("UPDATE reports SET depth_status='running' WHERE id=?", (report_id,))
    try:
        model = models.depth.get()
        if model is None:
            raise RuntimeError(f"depth model unavailable ({models.depth.status})")
        bgr = depth3d.imread(config.MEDIA_DIR / r["photo_path"])
        rgb = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        t = time.perf_counter()
        disp = model.predict(rgb)
        np.save(config.DEPTH_DIR / f"r{report_id}_disp.npy", disp.astype(np.float16))   # reused by multi-view 3D
        result = depth3d.analyze(disp, f35=(db.jload(r["exif_json"], {}) or {}).get("focal_35mm"),
                                 tilt=db.jload(r["tilt_json"]))
        paths = depth3d.save_outputs(result, bgr, config.DEPTH_DIR, f"r{report_id}")
        summary = result["summary"] | {"model_ms": int((time.perf_counter() - t) * 1000)}
        # a deep or wide pothole is more severe (only when the 3D estimate is reliable)
        bump = 0
        if r["category"] == "pothole" and summary["reliable"]:
            m = summary.get("metric")
            if m:   # measured: >= 5 cm deep or >= 0.5 m2 is a serious pothole for two-wheelers
                bump += 1 if m["depth_cm"]["max"] >= 5 else 0
                bump += 1 if m["area_m2"]["value"] >= 0.5 else 0
            else:
                bump += 1 if summary["depth_band"] == "deep" else 0
                bump += 1 if summary["area_fraction"] > 0.15 else 0
        with db.tx() as con:
            con.execute("""UPDATE reports SET depth_status='done', depth_summary_json=?, depth_path=?,
                           severity=MIN(5, severity + ?) WHERE id=?""",
                        (db.jdump(summary), paths["grid"], bump, report_id))
            db.add_event(con, r["ticket_id"], "system", "depth",
                         f"3D map for report #{report_id}: {summary['depth_band']}"
                         + (f", ~{summary['metric']['depth_cm']['max']:.0f} cm deep, "
                            f"{summary['metric']['area_m2']['value']:.2f} m2" if summary.get("metric")
                            else f", area {summary['area_fraction']:.0%}")
                         + (f", severity +{bump}" if bump else ""))
            tickets.refresh_ticket(con, r["ticket_id"])
    except Exception as e:  # noqa: BLE001
        log.warning("depth job %s failed: %s", report_id, e)
        db.write("UPDATE reports SET depth_status='failed', depth_summary_json=? WHERE id=?",
                          (db.jdump({"error": str(e)[:200]}), report_id))
    schedule_mv3d(r["ticket_id"])


# ------------------------------------------------------------------ multi-view 3D worker
_mv_queued: set[int] = set()
_mv_lock = __import__("threading").Lock()
MV3D_DIR = config.MEDIA_DIR / "mv3d"


def schedule_mv3d(ticket_id: int, submit: bool = True) -> None:
    """(Re)build the ticket's multi-view 3D model in the background once >= 2 genuine photos exist.
    Runs on the same single worker as the depth jobs, so the newest depth maps are ready first.
    submit=False only records the status (citizens see "waiting for another angle" / "queued" at once)."""
    if not config.MV3D_ENABLE:
        return
    t = db.q1("SELECT category, mv3d_json FROM tickets WHERE id=?", (ticket_id,))
    if t is None or t["category"] not in DEPTH_CATEGORIES:
        return
    n = db.q1("SELECT COUNT(*) n FROM reports WHERE ticket_id=? AND counted=1", (ticket_id,))["n"]
    if n < 2:
        db.write("UPDATE tickets SET mv3d_json=? WHERE id=?", (db.jdump({
            "status": "insufficient", "views_total": n, "views_used": 0, "per_view": [], "rejected_views": [],
            "notes": ["Need at least 2 photos of the same spot from different angles."]}), ticket_id))
        return
    if not submit:
        prev = db.jload(t["mv3d_json"]) or {}
        if prev.get("status") != "done":
            db.write("UPDATE tickets SET mv3d_json=? WHERE id=?",
                     (db.jdump(prev | {"status": "queued", "views_total": n}), ticket_id))
        return
    pending = db.q1("SELECT COUNT(*) n FROM reports WHERE ticket_id=? AND counted=1 AND depth_status IN "
                    "('queued', 'running')", (ticket_id,))["n"]
    with _mv_lock:
        if ticket_id in _mv_queued:
            return
        _mv_queued.add(ticket_id)
    prev = db.jload(t["mv3d_json"]) or {}
    db.write("UPDATE tickets SET mv3d_json=? WHERE id=?",
             (db.jdump(prev | {"status": "queued", "views_total": n, "waiting_for_depth": pending}), ticket_id))
    _depth_pool.submit(run_mv3d_job, ticket_id)


def run_mv3d_job(ticket_id: int) -> None:
    with _mv_lock:
        _mv_queued.discard(ticket_id)
    reps = db.q("""SELECT id, photo_path, thumb_path, exif_json FROM reports WHERE ticket_id=? AND counted=1
                   ORDER BY fake_risk ASC, id DESC LIMIT ?""", (ticket_id, config.MV3D_MAX_VIEWS))
    if len(reps) < 2:
        db.write("UPDATE tickets SET mv3d_json=? WHERE id=?", (db.jdump({
            "status": "insufficient", "views_total": len(reps), "views_used": 0,
            "notes": ["Need at least 2 photos of the same spot from different angles."], "updated_at": db.now_iso()}),
            ticket_id))
        return
    prev = db.jload((db.q1("SELECT mv3d_json FROM tickets WHERE id=?", (ticket_id,)) or {})["mv3d_json"]) or {}
    db.write("UPDATE tickets SET mv3d_json=? WHERE id=?", (db.jdump(prev | {"status": "running"}), ticket_id))
    t0 = time.perf_counter()
    try:
        views = []
        for r in reps:
            img = depth3d.imread(config.MEDIA_DIR / r["photo_path"])
            if img is None:
                continue
            f35 = (db.jload(r["exif_json"], {}) or {}).get("focal_35mm")
            dp = config.DEPTH_DIR / f"r{r['id']}_disp.npy"
            disp = np.load(dp).astype(np.float32) if dp.exists() else None
            views.append(multiview.View(report_id=r["id"], img=img, K=multiview.intrinsics(img.shape[1], img.shape[0], f35),
                                        disp=disp, thumb_url=tickets.media_url(r["thumb_path"])))
        res = multiview.reconstruct(views, camera_height=config.CAMERA_HEIGHT_M)
    except Exception as e:  # noqa: BLE001
        log.warning("multi-view job %s failed: %s", ticket_id, e)
        res = {"status": "failed", "notes": [f"Reconstruction error: {type(e).__name__}"]}
    payload = res.pop("_payload", None)
    view_status = res.pop("_view_status", {})
    res.setdefault("views_total", len(reps))
    res.setdefault("views_used", 0)
    res["updated_at"] = db.now_iso()
    res["seconds"] = round(time.perf_counter() - t0, 1)
    if payload:
        MV3D_DIR.mkdir(parents=True, exist_ok=True)
        (MV3D_DIR / f"t{ticket_id}.json").write_text(json.dumps(payload, separators=(",", ":")))
    with db.tx() as con:
        con.execute("UPDATE tickets SET mv3d_json=? WHERE id=?", (db.jdump(res), ticket_id))
        for rid, st in view_status.items():
            con.execute("UPDATE reports SET mv3d_json=? WHERE id=?", (db.jdump(st), rid))
        if res["status"] == "done":
            d = res.get("depth_cm")
            db.add_event(con, ticket_id, "system", "mv3d",
                         f"Multi-view 3D from {res['views_used']}/{res['views_total']} photos"
                         + (f": {d['max']:.1f} cm deep, {res['area_m2']['value']:.2f} m2, "
                            f"angles agree within {res['spread_cm'] or 0:.1f} cm" if d else ": no hole found")
                         + (f"; rejected {len(res['rejected_views'])} photo(s)" if res.get("rejected_views") else ""))
        tickets.refresh_ticket(con, ticket_id)
