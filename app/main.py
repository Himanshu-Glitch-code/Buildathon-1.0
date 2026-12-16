"""FastAPI app: citizen reporting, public map and ward-officer dashboard APIs + static pages.

Run:  uvicorn app.main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import closure, config, db, heatmap, hotspots, pipeline, quality, security, tickets
from .ai import fake, models
from .geo import all_wards

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
MAX_PHOTO_BYTES = 15 * 1024 * 1024
MAX_VOICE_BYTES = 5 * 1024 * 1024


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.conn()
    if config.WARMUP:
        models.warmup_async()
    yield


app = FastAPI(title="CivicTriage", version="1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")
app.mount("/media", StaticFiles(directory=config.MEDIA_DIR), name="media")


# ------------------------------------------------------------------ pages
def _page(name: str) -> FileResponse:
    return FileResponse(config.STATIC_DIR / name, headers={"Cache-Control": "no-cache"})


@app.get("/", include_in_schema=False)
def page_index():
    return _page("index.html")


@app.get("/report", include_in_schema=False)
def page_report():
    return _page("report.html")


@app.get("/map", include_in_schema=False)
def page_map():
    return _page("map.html")


@app.get("/officer", include_in_schema=False)
def page_officer():
    return _page("officer.html")


# ------------------------------------------------------------------ meta / health
@app.get("/api/meta")
def meta():
    return {"categories": config.CATEGORIES, "statuses": config.STATUSES, "wards": all_wards(),
            "auth_required": config.AUTH_REQUIRED, "gradient": heatmap.gradient_meta(),
            "fix_requires_live": config.FIX_REQUIRE_LIVE, "supervisor_required": config.AUTH_REQUIRED,
            "map_center": config.MAP_CENTER,
            "thresholds": {"fake_suspicious": config.FAKE_SUSPICIOUS, "fake_likely": config.FAKE_LIKELY}}


@app.get("/api/health")
def health():
    return {"ok": True, "models": models.health(),
            "counts": {"tickets": db.q1("SELECT COUNT(*) n FROM tickets")["n"],
                       "reports": db.q1("SELECT COUNT(*) n FROM reports")["n"]}}


# ------------------------------------------------------------------ officer auth
def _bearer(request: Request) -> str | None:
    h = request.headers.get("authorization", "")
    return h[7:].strip() if h.lower().startswith("bearer ") else None


def officer(request: Request) -> dict:
    """Dependency for officer-only routes."""
    if not config.AUTH_REQUIRED:
        return {"name": "officer", "ward": "all"}
    p = security.verify(_bearer(request), "officer")
    if not p:
        raise HTTPException(401, "Officer login required")
    return p


def maybe_officer(request: Request) -> dict | None:
    if not config.AUTH_REQUIRED:
        return {"name": "officer", "ward": "all"}
    return security.verify(_bearer(request), "officer")


def _actor(who: dict, fallback: str | None = None) -> str:
    name = who.get("name") if config.AUTH_REQUIRED else (fallback or who.get("name"))
    return f"officer:{(name or 'officer').strip()[:40]}"


class LoginIn(BaseModel):
    name: str
    pin: str


@app.post("/api/officer/login")
def officer_login(body: LoginIn, request: Request):
    ip = request.client.host if request.client else "?"
    if security.login_limiter.check(f"login:{ip}"):
        raise HTTPException(429, "Too many login attempts - wait a minute.")
    res = security.officer_login(body.name, body.pin)
    if not res:
        raise HTTPException(401, "Wrong name or PIN")
    return res


# ------------------------------------------------------------------ citizen
@app.post("/api/capture/start")
def capture_start():
    """Issued when the in-app camera opens; a live-camera report must carry it (single use, 10 min)."""
    return security.new_capture_token()


async def _read_limited(f: UploadFile | None, limit: int, what: str) -> bytes | None:
    if f is None:
        return None
    data = await f.read()
    if len(data) > limit:
        raise HTTPException(413, f"{what} is too large (max {limit // (1024 * 1024)} MB).")
    return data or None


@app.post("/api/reports", status_code=201)
async def create_report(request: Request, photo: UploadFile = File(...), lat: float = Form(...),
                        lng: float = Form(...), accuracy: float | None = Form(None), note: str | None = Form(None),
                        voice: UploadFile | None = File(None), capture_mode: str | None = Form("upload"),
                        reporter_id: str | None = Form(None), capture_token: str | None = Form(None),
                        tilt_beta: float | None = Form(None), tilt_gamma: float | None = Form(None),
                        screen_angle: float | None = Form(None)):
    if config.RATE_LIMIT:
        ip = request.client.host if request.client else None
        wait = max(security.device_limiter.check(f"dev:{reporter_id}" if reporter_id else None),
                   security.ip_limiter.check(f"ip:{ip}" if ip else None))
        if wait:
            raise HTTPException(429, f"Too many reports from this device, try again in {max(1, wait // 60)} minute(s).")
    tilt = None
    if tilt_beta is not None and -180 <= tilt_beta <= 180:
        tilt = {"beta": tilt_beta, "gamma": tilt_gamma or 0.0, "screen_angle": int(screen_angle or 0)}
    photo_bytes = await _read_limited(photo, MAX_PHOTO_BYTES, "Photo")
    voice_bytes = await _read_limited(voice, MAX_VOICE_BYTES, "Voice note")
    from starlette.concurrency import run_in_threadpool   # CPU-bound work off the event loop
    try:
        return await run_in_threadpool(
            pipeline.ingest_report, photo=photo_bytes or b"", photo_name=photo.filename, lat=lat, lng=lng,
            accuracy=accuracy, note=note, voice=voice_bytes, voice_name=voice.filename if voice else None,
            capture_mode=capture_mode, reporter_id=(reporter_id or "")[:64] or None, capture_token=capture_token,
            tilt=tilt)
    except pipeline.BadInput as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/reports/{rid}")
def get_report(rid: int, who: dict | None = Depends(maybe_officer)):
    r = db.q1("SELECT * FROM reports WHERE id=?", (rid,))
    if r is None:
        raise HTTPException(404, "Report not found")
    return tickets.report_dict(r, officer=who is not None)


@app.get("/api/reports/{rid}/depth")
def get_depth(rid: int):
    r = db.q1("SELECT id, photo_path, depth_status, depth_summary_json, depth_path FROM reports WHERE id=?", (rid,))
    if r is None:
        raise HTTPException(404, "Report not found")
    if r["depth_status"] != "done" or not r["depth_path"]:
        raise HTTPException(409, f"3D map not available (status: {r['depth_status']})")
    grids = json.loads((config.MEDIA_DIR / r["depth_path"]).read_text())
    return grids | {"report_id": rid, "texture_url": tickets.media_url(r["photo_path"]),
                    "overlay_url": tickets.media_url(f"depth/r{rid}_overlay.jpg"),
                    "summary": db.jload(r["depth_summary_json"], {})}


# ------------------------------------------------------------------ tickets
@app.get("/api/tickets")
def list_tickets(status: str = "active", ward: str | None = None, view: str = "queue",
                 who: dict = Depends(officer)):
    if ward is None and who.get("ward") not in (None, "all"):
        ward = who["ward"]
    return {"tickets": tickets.list_tickets(status=status, ward=ward, view=view), "stats": tickets.stats(ward)}


@app.get("/api/public/tickets")
def public_tickets(status: str = "active"):
    return {"tickets": tickets.list_tickets(status=status, public=True), "stats": tickets.stats()}


def _ticket_row(tid: int):
    t = db.q1("SELECT * FROM tickets WHERE id=?", (tid,))
    if t is None:
        raise HTTPException(404, "Ticket not found")
    return t


@app.get("/api/tickets/{tid}")
def get_ticket(tid: int, who: dict = Depends(officer)):
    t = _ticket_row(tid)
    reps = db.q("SELECT * FROM reports WHERE ticket_id=? ORDER BY counted DESC, id", (tid,))
    evs = db.q("SELECT at, actor, kind, detail FROM events WHERE ticket_id=? ORDER BY id", (tid,))
    return {"ticket": tickets.summary(t), "reports": [tickets.report_dict(r) for r in reps],
            "events": [dict(e) for e in evs]}


class StatusIn(BaseModel):
    status: str
    note: str | None = None
    actor: str | None = None
    reject_kind: str | None = None


def _name(who: dict, fallback: str | None = None) -> str:
    return _actor(who, fallback).split(":", 1)[1]


def _pending(action: str, who: dict, reason: str, ai_says: str, **extra) -> dict:
    return {"id": f"pa_{uuid.uuid4().hex[:6]}", "action": action, "requested_by": _name(who),
            "requested_role": who.get("role", "officer"), "requested_at": db.now_iso(), "reason": reason,
            "ai_says": ai_says, **extra}


def _ai_objects_to_reject(tid: int, kind: str) -> list[str]:
    """When the AI considers a ticket genuine, one officer alone may not reject it (two-person rule)."""
    t = _ticket_row(tid)
    reps = db.q("SELECT reporter_id, id, fake_risk FROM reports WHERE ticket_id=? AND counted=1", (tid,))
    devices = len({r["reporter_id"] or f"#{r['id']}" for r in reps})
    why = []
    if t["danger"]:
        why.append("it is a danger-to-life issue")
    if devices >= 3:
        why.append(f"{devices} independent citizens reported it")
    if kind == "fake" and reps and max(r["fake_risk"] for r in reps) < config.FAKE_SUSPICIOUS:
        why.append(f"the fake-photo AI found nothing suspicious (max risk {max(r['fake_risk'] for r in reps)})")
    return why


@app.post("/api/tickets/{tid}/status")
def set_status(tid: int, body: StatusIn, who: dict = Depends(officer)):
    t = _ticket_row(tid)
    if body.status not in ("open", "acknowledged", "in_progress", "rejected"):
        raise HTTPException(400, "Use /resolve (with an after photo) to close a ticket.")
    if body.status == "rejected" and not (body.note or "").strip():
        raise HTTPException(400, "A reason is required to reject a ticket.")
    kind = (body.reject_kind or "other") if body.status == "rejected" else None
    if kind not in (None, "fake", "invalid", "duplicate", "other"):
        raise HTTPException(400, "reject_kind must be fake, invalid, duplicate or other.")
    actor = _actor(who, body.actor)
    if body.status == "rejected" and config.AUTH_REQUIRED:
        objections = _ai_objects_to_reject(tid, kind)
        if objections:
            pa = _pending("reject", who, body.note.strip(), "AI disagrees: " + "; ".join(objections) + ".",
                          reject_kind=kind)
            with db.tx() as con:
                con.execute("UPDATE tickets SET pending_json=?, updated_at=? WHERE id=?", (db.jdump(pa), db.now_iso(), tid))
                db.add_event(con, tid, actor, "reject_requested",
                             f"Rejection ({kind}) sent to a supervisor - {pa['ai_says']} Reason: {pa['reason']}")
            return JSONResponse(status_code=202, content={"ticket": tickets.summary(_ticket_row(tid)), "pending": pa})
    _apply_status(tid, t["status"], body.status, kind, body.note, actor)
    return {"ticket": tickets.summary(_ticket_row(tid))}


def _apply_status(tid: int, old: str, new: str, kind: str | None, note: str | None, actor: str) -> None:
    with db.tx() as con:
        con.execute("""UPDATE tickets SET status=?, needs_review=0, updated_at=?, resolved_at=NULL, reject_kind=?,
                       pending_json=NULL WHERE id=?""", (new, db.now_iso(), kind, tid))
        # an officer calling it fake lowers the trust of every device that reported it; reopening undoes that
        con.execute("UPDATE reports SET officer_fake=? WHERE ticket_id=?", (1 if kind == "fake" else 0, tid))
        db.add_event(con, tid, actor, "status" if new != "rejected" else "rejected",
                     f"Status {old} -> {new}" + (f" ({kind})" if kind else "") + (f": {note.strip()}" if note else ""))
        tickets.refresh_ticket(con, tid)


class CategoryIn(BaseModel):
    category: str
    actor: str | None = None


@app.post("/api/tickets/{tid}/category")
def set_category(tid: int, body: CategoryIn, who: dict = Depends(officer)):
    """Officer correction. Re-labels the reports; the classifier learns from these labels (few-shot)."""
    t = _ticket_row(tid)
    if body.category not in config.CATEGORIES:
        raise HTTPException(400, "Unknown category.")
    cfg = config.CATEGORIES[body.category]
    with db.tx() as con:
        for r in con.execute("SELECT id, urgent, danger_reason FROM reports WHERE ticket_id=?", (tid,)).fetchall():
            note_danger = bool(r["danger_reason"] and r["danger_reason"].startswith("Citizen note"))
            danger = cfg["danger"] or note_danger
            sev = 5 if danger else min(5, cfg["base_sev"] + (1 if r["urgent"] else 0))
            reason = (f"{cfg['label']} - danger to life (officer)" if cfg["danger"] else
                      r["danger_reason"] if note_danger else None)
            con.execute("""UPDATE reports SET category=?, label=?, label_source='officer', severity=?, danger=?,
                           danger_reason=?, uncertain=0 WHERE id=?""",
                        (body.category, body.category, sev, int(danger), reason, r["id"]))
        due = tickets.sla_due(db.parse_iso(t["created_at"]), body.category, cfg["danger"])
        con.execute("""UPDATE tickets SET category=?, category_source='officer', sla_due_at=?, needs_review=0
                       WHERE id=?""", (body.category, due.strftime("%Y-%m-%dT%H:%M:%SZ"), tid))
        db.add_event(con, tid, _actor(who, body.actor), "recategorized",
                     f"Category {t['category']} -> {body.category} (officer correction, used for learning)")
        tickets.refresh_ticket(con, tid)
    return {"ticket": tickets.summary(_ticket_row(tid))}


@app.post("/api/tickets/{tid}/resolve")
async def resolve(tid: int, photo: UploadFile = File(...), note: str | None = Form(None),
                  actor: str | None = Form(None), lat: float | None = Form(None), lng: float | None = Form(None),
                  accuracy: float | None = Form(None), capture_token: str | None = Form(None),
                  force: str | None = Form(None), force_reason: str | None = Form(None),
                  who: dict = Depends(officer)):
    """Proof-of-fix with the same AI citizens face: live in-app camera only, fake-photo check, GPS at the spot,
    same scene as the citizens' photos, hole gone in 3D. A failed check never closes the ticket: the officer can
    only ask a supervisor to approve (two-person rule)."""
    t = _ticket_row(tid)
    if t["status"] in ("resolved", "rejected"):
        raise HTTPException(400, f"Ticket is already {t['status']}.")
    if t["pending_json"]:
        raise HTTPException(409, "A supervisor decision is already pending for this ticket.")
    data = await _read_limited(photo, MAX_PHOTO_BYTES, "Photo")
    try:
        img, exif = pipeline.decode_photo(data or b"")
    except pipeline.BadInput as e:
        raise HTTPException(400, str(e)) from e
    forced = (force or "").lower() in ("1", "true", "yes")
    if forced and not (force_reason or "").strip():
        raise HTTPException(400, "A reason is required to ask a supervisor to approve the closure.")
    if accuracy is not None and accuracy <= 0:
        accuracy = None
    live = security.consume_capture_token(capture_token) if capture_token else False
    stem = f"after_t{tid}_{uuid.uuid4().hex[:6]}"
    phash, dhash = fake.hashes(img)
    from starlette.concurrency import run_in_threadpool
    v = await run_in_threadpool(lambda: closure.verify(t, img, exif, phash, lat, lng, accuracy, stem, dhash,
                                                       live_verified=live, officer=_name(who, actor), photo=data))
    v["live_capture"] = live
    act = _actor(who, actor)
    failed = [c["msg"] for c in v["checks"] if c["status"] == "fail"]
    if not v["verified"] and not forced:
        with db.tx() as con:
            db.add_event(con, tid, act, "fix_failed", "Proof-of-fix failed: " + " | ".join(failed))
        return JSONResponse(status_code=409, content={"detail": "Proof-of-fix failed: " + failed[0], "verification": v})
    path, _thumb = pipeline._save_images(img, stem)
    now = db.now_iso()
    if not v["verified"]:          # forced -> a supervisor must approve; nothing closes yet
        pa = _pending("force_close", who, force_reason.strip(), "Proof-of-fix failed: " + "; ".join(failed),
                      verification=v, after_path=path, after_phash=phash, note=(note or "").strip() or None)
        with db.tx() as con:
            con.execute("UPDATE tickets SET pending_json=?, updated_at=? WHERE id=?", (db.jdump(pa), now, tid))
            db.add_event(con, tid, act, "force_requested",
                         f"Asked a supervisor to close without proof: {pa['reason']} ({pa['ai_says']})")
        return JSONResponse(status_code=202, content={"ticket": tickets.summary(_ticket_row(tid)),
                                                      "verification": v, "pending": pa})
    with db.tx() as con:
        con.execute("""UPDATE tickets SET status='resolved', after_path=?, after_note=?, resolved_at=?, updated_at=?,
                       needs_review=0, closure_json=?, closure_verified=1, closed_by=?, after_phash=?,
                       pending_json=NULL WHERE id=?""",
                    (path, (note or "").strip() or None, now, now, db.jdump(v), _name(who, actor), phash, tid))
        con.execute("""UPDATE reports SET label=?, label_source='resolved' WHERE ticket_id=? AND label IS NULL
                       AND counted=1""", (t["category"], tid))      # a verified fix confirms the category
        passed = sum(c["status"] == "pass" for c in v["checks"])
        db.add_event(con, tid, act, "resolved", f"Resolved, proof-of-fix verified ({passed}/{len(v['checks'])} "
                     "checks passed)" + (f". Note: {note.strip()}" if note and note.strip() else ""))
        tickets.refresh_ticket(con, tid)
    fake.register_report_hash(phash, {"report_id": None, "after_ticket": tid, "ticket_id": tid, "lat": t["lat"],
                                      "lng": t["lng"], "reporter_id": f"officer:{_name(who, actor)}"})
    return {"ticket": tickets.summary(_ticket_row(tid)), "verification": v}


class ApproveIn(BaseModel):
    approve: bool
    note: str | None = None


@app.post("/api/tickets/{tid}/approve")
def approve(tid: int, body: ApproveIn, who: dict = Depends(officer)):
    """Two-person rule: a supervisor (not the requester) approves or denies a forced closure / AI-contested rejection."""
    t = _ticket_row(tid)
    pa = db.jload(t["pending_json"])
    if not pa:
        raise HTTPException(400, "Nothing is waiting for approval on this ticket.")
    if config.AUTH_REQUIRED and who.get("role") != "supervisor":
        raise HTTPException(403, "Only a supervisor can approve or deny.")
    me = _name(who)
    if me.lower() == pa["requested_by"].lower():
        raise HTTPException(403, "You cannot approve your own request - another supervisor must decide.")
    note = (body.note or "").strip()
    sup = f"officer:{me}"
    if not body.approve:
        with db.tx() as con:
            con.execute("UPDATE tickets SET pending_json=NULL, updated_at=? WHERE id=?", (db.now_iso(), tid))
            db.add_event(con, tid, sup, f"{'force' if pa['action'] == 'force_close' else 'reject'}_denied",
                         f"Denied request by {pa['requested_by']}" + (f": {note}" if note else ""))
        return {"ticket": tickets.summary(_ticket_row(tid))}
    if pa["action"] == "reject":
        _apply_status(tid, t["status"], "rejected", pa.get("reject_kind"), pa["reason"],
                      f"officer:{pa['requested_by']}")
        with db.tx() as con:
            db.add_event(con, tid, sup, "reject_approved", f"Approved rejection requested by {pa['requested_by']}"
                         + (f": {note}" if note else ""))
        return {"ticket": tickets.summary(_ticket_row(tid))}
    v = pa.get("verification") or {}
    v.update({"forced": True, "force_reason": pa["reason"], "approved_by": me, "approval_note": note or None})
    now = db.now_iso()
    with db.tx() as con:
        con.execute("""UPDATE tickets SET status='resolved', after_path=?, after_note=?, resolved_at=?, updated_at=?,
                       needs_review=0, closure_json=?, closure_verified=0, closed_by=?, after_phash=?,
                       pending_json=NULL WHERE id=?""",
                    (pa.get("after_path"), pa.get("note"), now, now, db.jdump(v), pa["requested_by"],
                     pa.get("after_phash"), tid))
        db.add_event(con, tid, sup, "force_approved", f"Approved closure WITHOUT proof requested by "
                     f"{pa['requested_by']}: {pa['reason']}" + (f" ({note})" if note else ""))
        tickets.refresh_ticket(con, tid)
    return {"ticket": tickets.summary(_ticket_row(tid))}


@app.get("/api/approvals")
def approvals(who: dict = Depends(officer)):
    if config.AUTH_REQUIRED and who.get("role") != "supervisor":
        raise HTTPException(403, "Supervisors only.")
    rows = db.q("SELECT * FROM tickets WHERE pending_json IS NOT NULL AND merged_into IS NULL ORDER BY updated_at")
    return {"tickets": [tickets.summary(r) for r in rows]}


# ------------------------------------------------------------------ citizens keep wards honest
@app.get("/api/my/reports")
def my_reports(reporter_id: str):
    rid = (reporter_id or "")[:64]
    if len(rid) < 6:
        raise HTTPException(400, "reporter_id required")
    rows = db.q("""SELECT r.id, r.ticket_id, r.created_at, r.thumb_path, t.category, t.status, t.after_path,
                          t.closure_verified, t.resolved_at, t.merged_into
                   FROM reports r JOIN tickets t ON t.id = r.ticket_id WHERE r.reporter_id = ? ORDER BY r.id DESC
                   LIMIT 100""", (rid,))
    disputed = {e["ticket_id"] for e in db.q("SELECT ticket_id FROM events WHERE kind='disputed' AND actor=?",
                                             (f"citizen:{rid[:12]}",))}
    out = []
    for r in rows:
        can = (r["status"] == "resolved" and r["ticket_id"] not in disputed and r["resolved_at"] is not None and
               (datetime.now(timezone.utc) - db.parse_iso(r["resolved_at"])).days <= config.DISPUTE_DAYS)
        out.append({"report_id": r["id"], "ticket_id": r["ticket_id"], "created_at": r["created_at"],
                    "category": r["category"], "category_label": config.CATEGORIES[r["category"]]["label"],
                    "status": r["status"], "thumb_url": tickets.media_url(r["thumb_path"]),
                    "after_url": tickets.media_url(r["after_path"]),
                    "closure_verified": None if r["closure_verified"] is None else bool(r["closure_verified"]),
                    "can_dispute": can, "disputed": r["ticket_id"] in disputed})
    from . import trust as trust_mod
    return {"trust": trust_mod.stats(rid), "reports": out}


class DisputeIn(BaseModel):
    reporter_id: str
    note: str | None = None


@app.post("/api/tickets/{tid}/dispute")
def dispute(tid: int, body: DisputeIn):
    """A citizen who reported the issue says it is NOT fixed: the ticket reopens and the closing officer is flagged."""
    t = _ticket_row(tid)
    rid = (body.reporter_id or "")[:64]
    if not rid or not db.q1("SELECT 1 FROM reports WHERE ticket_id=? AND reporter_id=?", (tid, rid)):
        raise HTTPException(403, "Only citizens who reported this issue can dispute its closure.")
    if t["status"] != "resolved" or not t["resolved_at"]:
        raise HTTPException(400, "Only resolved tickets can be disputed.")
    if (datetime.now(timezone.utc) - db.parse_iso(t["resolved_at"])).days > config.DISPUTE_DAYS:
        raise HTTPException(400, f"Disputes are accepted for {config.DISPUTE_DAYS} days after closure.")
    actor = f"citizen:{rid[:12]}"
    if db.q1("SELECT 1 FROM events WHERE ticket_id=? AND kind='disputed' AND actor=?", (tid, actor)):
        raise HTTPException(400, "You already disputed this closure.")
    note = (body.note or "").strip()[:300]
    with db.tx() as con:
        con.execute("""UPDATE tickets SET status='open', resolved_at=NULL, needs_review=1, disputes=disputes+1,
                       review_reason=?, updated_at=? WHERE id=?""",
                    (f"Citizen disputed the closure by {t['closed_by'] or 'officer'}" + (f": {note}" if note else ""),
                     db.now_iso(), tid))
        db.add_event(con, tid, actor, "disputed", f"Citizen says it is NOT fixed (closed by {t['closed_by']})"
                     + (f": {note}" if note else ""))
        tickets.refresh_ticket(con, tid)
    return {"ticket": tickets.summary(_ticket_row(tid))}


class MergeIn(BaseModel):
    into_ticket_id: int
    actor: str | None = None


@app.post("/api/tickets/{tid}/merge")
def merge(tid: int, body: MergeIn, who: dict = Depends(officer)):
    if tid == body.into_ticket_id:
        raise HTTPException(400, "Cannot merge a ticket into itself.")
    src, dst = _ticket_row(tid), _ticket_row(body.into_ticket_id)
    if dst["merged_into"]:
        raise HTTPException(400, f"Ticket #{dst['id']} was itself merged into #{dst['merged_into']}.")
    actor = _actor(who, body.actor)
    with db.tx() as con:
        # an officer merging a held report vouches for it -> it now counts
        con.execute("UPDATE reports SET ticket_id=?, counted=1 WHERE ticket_id=?", (dst["id"], src["id"]))
        con.execute("""UPDATE tickets SET merged_into=?, status='rejected', report_count=0, updated_at=?,
                       review_reason=? WHERE id=?""", (dst["id"], db.now_iso(), f"merged into #{dst['id']}", src["id"]))
        db.add_event(con, src["id"], actor, "merge_tickets", f"Merged into #{dst['id']}")
        db.add_event(con, dst["id"], actor, "merge_tickets", f"Ticket #{src['id']} merged in")
        tickets.refresh_ticket(con, dst["id"])
    pipeline.schedule_mv3d(dst["id"])
    return {"ticket": tickets.summary(_ticket_row(dst["id"]))}


class SplitIn(BaseModel):
    actor: str | None = None


@app.post("/api/reports/{rid}/split")
def split(rid: int, body: SplitIn, who: dict = Depends(officer)):
    r = db.q1("SELECT * FROM reports WHERE id=?", (rid,))
    if r is None:
        raise HTTPException(404, "Report not found")
    old_tid = r["ticket_id"]
    if db.q1("SELECT COUNT(*) n FROM reports WHERE ticket_id=?", (old_tid,))["n"] <= 1:
        raise HTTPException(400, "This report is already alone in its ticket.")
    actor = _actor(who, body.actor)
    created = datetime.now(timezone.utc)
    now = db.now_iso()
    due = tickets.sla_due(created, r["category"], bool(r["danger"])).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.tx() as con:
        cur = con.execute(
            """INSERT INTO tickets(category, severity, danger, danger_reason, status, lat, lng, anchor_lat, anchor_lng,
               ward, report_count, created_at, updated_at, sla_due_at, needs_review, review_reason, hidden)
               VALUES (?,?,?,?, 'open', ?,?,?,?, ?, 0, ?,?,?, 0, NULL, 0)""",
            (r["category"], r["severity"], r["danger"], r["danger_reason"], r["lat"], r["lng"], r["lat"], r["lng"],
             None, now, now, due))
        new_tid = cur.lastrowid
        con.execute("UPDATE reports SET ticket_id=?, counted=1 WHERE id=?", (new_tid, rid))
        db.add_event(con, old_tid, actor, "split", f"Report #{rid} split out to ticket #{new_tid}")
        db.add_event(con, new_tid, actor, "split", f"Created from report #{rid} split out of #{old_tid}")
        if (db.jload(r["dedup_json"], {}) or {}).get("decision") == "merged":
            db.add_event(con, old_tid, actor, "split_auto", f"Auto-merge of report #{rid} undone (dedup error)")
        tickets.refresh_ticket(con, old_tid)
        tickets.refresh_ticket(con, new_tid)
    pipeline.schedule_mv3d(old_tid)
    return {"ticket": tickets.summary(_ticket_row(new_tid))}


# ------------------------------------------------------------------ multi-view 3D
@app.get("/api/tickets/{tid}/mv3d")
def get_mv3d(tid: int):
    t = _ticket_row(tid)
    if t["hidden"]:
        raise HTTPException(404, "Ticket not found")
    mv = db.jload(t["mv3d_json"]) or {}
    f = config.MEDIA_DIR / "mv3d" / f"t{tid}.json"
    if mv.get("status") != "done" or not f.exists():
        raise HTTPException(409, f"3D model not available (status: {mv.get('status', 'none')})")
    return {"ticket_id": tid, "summary": mv} | json.loads(f.read_text())


@app.get("/api/public/tickets/{tid}")
def public_ticket(tid: int):
    t = _ticket_row(tid)
    if t["hidden"] or t["simulated"]:
        raise HTTPException(404, "Ticket not found")
    s = tickets.summary(t)
    for k in ("review_reason", "pending_action", "closed_by"):
        s.pop(k, None)
    return {"ticket": s}


# ------------------------------------------------------------------ stretch: hotspots, quality
@app.get("/api/hotspots")
def get_hotspots(category: str = "waterlogging", month: int | None = None):
    if category != "all" and category not in config.CATEGORIES:
        raise HTTPException(400, "Unknown category.")
    if month is not None and not 1 <= month <= 12:
        raise HTTPException(400, "month must be 1-12.")
    return hotspots.predict(category, month)


@app.get("/api/priority")
def get_priority(limit: int = 20, ward: str | None = None, category: str = "all"):
    """Ranked active tickets with the priority breakdown and a white->red colour (public-safe)."""
    if category != "all" and category not in config.CATEGORIES:
        raise HTTPException(400, "Unknown category.")
    return heatmap.priority_list(limit=limit, ward=ward, category=category)


@app.get("/api/heatmap")
def get_heatmap(cell_m: int = 200, scope: str = "active", metric: str = "reports", category: str = "all"):
    """Report/ticket density per grid cell, with counts and white->red colours (public-safe)."""
    if scope not in ("active", "7d", "30d", "all") or metric not in ("reports", "tickets"):
        raise HTTPException(400, "scope must be active|7d|30d|all and metric reports|tickets.")
    if category != "all" and category not in config.CATEGORIES:
        raise HTTPException(400, "Unknown category.")
    return heatmap.heatmap(cell_m=cell_m, scope=scope, metric=metric, category=category)


@app.get("/api/quality")
def get_quality(who: dict = Depends(officer)):
    return quality.report()


@app.exception_handler(Exception)
async def unhandled(_req, exc: Exception):
    logging.getLogger("civic").exception("unhandled error")
    return JSONResponse(status_code=500, content={"detail": f"Server error: {type(exc).__name__}: {exc}"})
