"""Ticket aggregation, queue ordering, SLA and serialisation."""
from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timedelta, timezone

from . import config, db, trust
from .geo import all_wards, ward_for

WARD_NAMES = {w["id"]: w["name"] for w in all_wards()}


def media_url(path: str | None) -> str | None:
    return f"/media/{path}" if path else None


def thumb_of(photo_path: str | None) -> str | None:
    return photo_path.replace(".jpg", "_t.jpg") if photo_path else None


def sla_due(created: datetime, category: str, danger: bool) -> datetime:
    hours = config.CATEGORIES[category]["sla_h"]
    if danger:
        hours = min(hours, 4)          # any danger-to-life ticket gets at most a 4 h SLA
    return created + timedelta(hours=hours)


def refresh_ticket(c: sqlite3.Connection, tid: int) -> None:
    """Recompute everything derived from member reports. Single source of truth after any change."""
    t = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    reps = c.execute("SELECT * FROM reports WHERE ticket_id=? ORDER BY id", (tid,)).fetchall()
    counted = [r for r in reps if r["counted"]]
    basis = counted or reps
    if not basis:
        c.execute("UPDATE tickets SET report_count=0, hidden=1, updated_at=? WHERE id=?", (db.now_iso(), tid))
        return
    lat = sum(r["lat"] for r in basis) / len(basis)
    lng = sum(r["lng"] for r in basis) / len(basis)
    severity = max(r["severity"] for r in basis)
    if len({r["reporter_id"] or r["id"] for r in counted}) >= 5:
        severity += 1                  # many independent citizens (distinct devices) -> more urgent
    severity = min(5, severity)
    danger_r = next((r for r in basis if r["danger"]), None)
    danger = 1 if danger_r else 0
    danger_reason = danger_r["danger_reason"] if danger_r else None
    created = db.parse_iso(t["created_at"])
    due = sla_due(created, t["category"], bool(danger))
    due = min(due, db.parse_iso(t["sla_due_at"])) if t["sla_due_at"] else due   # SLA never gets longer
    ward = ward_for(lat, lng)["id"]
    # a measured multi-view 3D model can raise pothole severity (deep or wide)
    mv = db.jload(t["mv3d_json"]) or {}
    if t["category"] == "pothole" and mv.get("status") == "done" and mv.get("confidence") in ("high", "medium") \
            and mv.get("depth_cm"):
        bump = (1 if mv["depth_cm"]["max"] >= 5 else 0) + (1 if (mv.get("area_m2") or {}).get("value", 0) >= 0.5 else 0)
        severity = min(5, max(severity, config.CATEGORIES["pothole"]["base_sev"] + bump))
    cr = trust.crowd(c, tid)
    c.execute("""UPDATE tickets SET lat=?, lng=?, severity=?, danger=?, danger_reason=?, report_count=?,
                 hidden=?, ward=?, sla_due_at=?, updated_at=?, weighted_count=?, best_trust=?, trusted_reporters=?
                 WHERE id=?""",
              (lat, lng, severity, danger, danger_reason, len(counted), 0 if counted else 1, ward,
               due.strftime("%Y-%m-%dT%H:%M:%SZ"), db.now_iso(), cr["weighted"], cr["best"], cr["trusted"], tid))


def priority_parts(t: sqlite3.Row, now: datetime) -> dict:
    """Danger first (1000), then severity, trust-weighted crowd size (log), and how much of the SLA is used up."""
    created, due = db.parse_iso(t["created_at"]), db.parse_iso(t["sla_due_at"])
    used = (now - created).total_seconds() / max(60.0, (due - created).total_seconds())
    crowd = t["weighted_count"] if t["weighted_count"] else t["report_count"]
    best = t["best_trust"]
    trust_part = 0.0 if best is None else max(-config.TRUST_PRIORITY_CAP, min(
        config.TRUST_PRIORITY_CAP, config.TRUST_PRIORITY_WEIGHT * (best - trust.prior_mean())))
    return {"danger": 1000.0 * t["danger"], "severity": 100.0 * t["severity"],
            "crowd": 30 * math.log2(1 + crowd), "sla": 50 * min(1.5, max(0.0, used)), "trust": trust_part}


def priority(t: sqlite3.Row, now: datetime) -> float:
    return sum(priority_parts(t, now).values())


def summary(t: sqlite3.Row, now: datetime | None = None, rank: int | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    cfg = config.CATEGORIES[t["category"]]
    cover = db.q1("""SELECT photo_path FROM reports WHERE ticket_id=? ORDER BY counted DESC,
                     fake_risk ASC, confidence DESC LIMIT 1""", (t["id"],))
    agg = db.q1("SELECT MAX(fake_risk) AS mr FROM reports WHERE ticket_id=?", (t["id"],))
    best_depth = db.q1("""SELECT depth_summary_json FROM reports WHERE ticket_id=? AND depth_status='done'
                          ORDER BY json_extract(depth_summary_json, '$.reliable') DESC,
                                   json_extract(depth_summary_json, '$.depression_index') DESC LIMIT 1""",
                       (t["id"],))
    due = db.parse_iso(t["sla_due_at"])
    end = db.parse_iso(t["resolved_at"]) if t["resolved_at"] else now
    remaining = int((due - end).total_seconds())
    photo = cover["photo_path"] if cover else None
    return {
        "id": t["id"],
        "category": t["category"], "category_label": cfg["label"],
        "severity": t["severity"], "danger": bool(t["danger"]), "danger_reason": t["danger_reason"],
        "status": t["status"],
        "lat": round(t["lat"], 6), "lng": round(t["lng"], 6),
        "ward": t["ward"], "ward_name": WARD_NAMES.get(t["ward"], t["ward"]),
        "report_count": t["report_count"],
        "priority": round(priority(t, now), 1), "queue_rank": rank,
        "created_at": t["created_at"], "updated_at": t["updated_at"], "sla_due_at": t["sla_due_at"],
        "resolved_at": t["resolved_at"],
        "sla_hours": round((due - db.parse_iso(t["created_at"])).total_seconds() / 3600, 1),
        "sla_remaining_s": remaining,
        "sla_breached": remaining < 0,
        "title": f"{cfg['label']} - {WARD_NAMES.get(t['ward'], t['ward'])}",
        "cover_url": media_url(photo), "cover_thumb_url": media_url(thumb_of(photo)),
        "after_url": media_url(t["after_path"]), "after_note": t["after_note"],
        "needs_review": bool(t["needs_review"]), "review_reason": t["review_reason"],
        "hidden": bool(t["hidden"]),
        "max_fake_risk": agg["mr"] if agg and agg["mr"] is not None else 0,
        "possible_duplicate_of": t["possible_duplicate_of"],
        "merged_into": t["merged_into"],
        "depth": db.jload(best_depth["depth_summary_json"]) if best_depth else None,
        "weighted_reports": t["weighted_count"],
        "category_source": t["category_source"],
        "reject_kind": t["reject_kind"],
        "closure": db.jload(t["closure_json"]),
        "closure_verified": None if t["closure_verified"] is None else bool(t["closure_verified"]),
        "mv3d": db.jload(t["mv3d_json"]),
        "pending_action": db.jload(t["pending_json"]),
        "best_trust": None if t["best_trust"] is None else round(t["best_trust"], 3),
        "trusted_reporters": t["trusted_reporters"],
        "closed_by": t["closed_by"], "disputes": t["disputes"],
    }


def report_dict(r: sqlite3.Row, officer: bool = True) -> dict:
    voice = r["voice_path"]
    d = {
        "id": r["id"], "ticket_id": r["ticket_id"], "created_at": r["created_at"],
        "lat": r["lat"], "lng": r["lng"], "accuracy": r["accuracy"],
        "note_text": r["note_text"], "note_lang": r["note_lang"], "note_en": r["note_en"],
        "has_voice": bool(voice), "voice_url": media_url(voice),
        "photo_url": media_url(r["photo_path"]), "thumb_url": media_url(r["thumb_path"]),
        "capture_mode": r["capture_mode"],
        "category": r["category"], "category_label": config.CATEGORIES[r["category"]]["label"],
        "confidence": r["confidence"], "uncertain": bool(r["uncertain"]),
        "top3": (db.jload(r["probs_json"], {}) or {}).get("top3", []),
        "classification": db.jload(r["probs_json"], {}),
        "severity": r["severity"], "danger": bool(r["danger"]), "danger_reason": r["danger_reason"],
        "authenticity": {"risk": r["fake_risk"], "verdict": r["fake_verdict"],
                         "flags": db.jload(r["fake_flags_json"], [])},
        "exif": db.jload(r["exif_json"], {}),
        "dedup": db.jload(r["dedup_json"], {}),
        "depth_status": r["depth_status"],
        "depth_summary": db.jload(r["depth_summary_json"]),
        "depth_overlay_url": media_url(f"depth/r{r['id']}_overlay.jpg") if r["depth_status"] == "done" else None,
        "counted": bool(r["counted"]),
        "timing_ms": db.jload(r["timing_json"], {}),
        "ai_category": r["ai_category"], "label": r["label"], "live_verified": bool(r["live_verified"]),
        "mv3d": db.jload(r["mv3d_json"]),
        "jpeg_quality": r["jpeg_quality"],
    }
    if officer:
        d["reporter_trust"] = trust.stats(r["reporter_id"])
        d["web_check"] = db.jload(r["web_check_json"])
    else:
        for k in ("exif", "classification"):
            d.pop(k, None)
    return d


def list_tickets(status: str = "active", ward: str | None = None, view: str = "queue",
                 public: bool = False) -> list[dict]:
    where, args = ["merged_into IS NULL", "simulated = 0"], []
    if status == "active":
        where.append(f"status IN ({','.join('?' * len(config.ACTIVE_STATUSES))})")
        args += list(config.ACTIVE_STATUSES)
    elif status != "all":
        where.append("status = ?")
        args.append(status)
    if ward and ward.lower() != "all":
        where.append("ward = ?")
        args.append(ward)
    if public:
        where.append("hidden = 0")
    elif view == "review":
        where.append("(needs_review = 1 OR hidden = 1)")
    elif view == "queue":
        where.append("hidden = 0")
    rows = db.q(f"SELECT * FROM tickets WHERE {' AND '.join(where)}", args)
    now = datetime.now(timezone.utc)
    active_first = {"open": 0, "acknowledged": 0, "in_progress": 0, "resolved": 1, "rejected": 2}
    rows = sorted(rows, key=lambda t: (active_first.get(t["status"], 3), -t["danger"], -priority(t, now)))
    out = [summary(t, now, rank=i + 1) for i, t in enumerate(rows)]
    if public:
        for x in out:
            for k in ("review_reason", "pending_action", "closed_by"):
                x.pop(k, None)
    return out


def stats(ward: str | None = None) -> dict:
    wc, wa = ("AND ward = ?", [ward]) if ward and ward.lower() != "all" else ("", [])
    act = ",".join("?" * len(config.ACTIVE_STATUSES))
    base = f"FROM tickets WHERE merged_into IS NULL AND simulated = 0 AND status IN ({act}) {wc}"
    a = [*config.ACTIVE_STATUSES, *wa]
    now = db.now_iso()
    return {
        "active": db.q1(f"SELECT COUNT(*) n {base} AND hidden=0", a)["n"],
        "danger_active": db.q1(f"SELECT COUNT(*) n {base} AND hidden=0 AND danger=1", a)["n"],
        "sla_breached": db.q1(f"SELECT COUNT(*) n {base} AND hidden=0 AND sla_due_at < ?", [*a, now])["n"],
        "needs_review": db.q1(f"SELECT COUNT(*) n {base} AND (needs_review=1 OR hidden=1)", a)["n"],
        "reports_total": db.q1("SELECT COUNT(*) n FROM reports")["n"],
        "duplicates_merged": db.q1("SELECT COALESCE(SUM(report_count - 1), 0) n FROM tickets "
                                   "WHERE report_count > 1 AND merged_into IS NULL AND simulated = 0")["n"],
        "fakes_flagged": db.q1("SELECT COUNT(*) n FROM reports WHERE fake_verdict != 'ok'")["n"],
        "resolved": db.q1(f"SELECT COUNT(*) n FROM tickets WHERE status='resolved' AND simulated = 0 {wc}", wa)["n"],
    }
