# CivicTriage API contract

Base URL: same origin as the static pages (FastAPI serves both). All JSON. Times are ISO-8601 UTC strings
(`2026-12-16T05:30:00Z`). Media URLs are absolute paths on the same origin (e.g. `/media/r12.jpg`).

Pages (served by FastAPI): `/` (landing), `/report` (citizen), `/map` (public map), `/officer` (ward dashboard).
Static assets live under `/static/...`.

---

## GET /api/meta
```json
{
  "categories": {
    "pothole": {"label": "Pothole", "danger": false, "base_sev": 3, "sla_h": 72, "radius_m": 50,
                "kind": "point", "color": "#6c4f3d", "icon": "🕳️"},
    "...": {}
  },
  "statuses": ["open", "acknowledged", "in_progress", "resolved", "rejected"],
  "wards": [{"id": "W1", "name": "Ward 1 - Banashankari", "lat": 12.9255, "lng": 77.5468}],
  "map_center": {"lat": 12.9345, "lng": 77.5345, "zoom": 15},
  "thresholds": {"fake_suspicious": 30, "fake_likely": 60}
}
```

## GET /api/health
```json
{"ok": true, "models": {"clip": "ready|loading|disabled|failed: <reason>|fallback",
                         "text": "...", "depth": "...", "whisper": "..."},
 "counts": {"tickets": 10, "reports": 42}}
```

## POST /api/reports  (multipart/form-data) — citizen submits a report
Fields:
| field | type | required | notes |
|---|---|---|---|
| `photo` | file (jpeg/png/webp/heic) | yes | |
| `lat`, `lng` | float | yes | device GPS (or pin dropped on map) |
| `accuracy` | float (m) | no | `coords.accuracy` from Geolocation API |
| `note` | string | no | any language |
| `voice` | file (webm/ogg/mp4/wav) | no | ≤ 30 s, transcribed locally |
| `capture_mode` | `live_camera` \| `upload` | no (default `upload`) | `live_camera` = taken in-app via getUserMedia |
| `reporter_id` | string | no | anonymous random id kept in localStorage |

Response `201`:
```json
{
  "report_id": 12,
  "ticket_id": 4,
  "merged": true,
  "ticket_report_count": 7,
  "category": "waterlogging",
  "category_label": "Waterlogging / flooding",
  "confidence": 0.82,
  "uncertain": false,
  "top3": [{"category": "waterlogging", "p": 0.82}, {"category": "pothole", "p": 0.07}, {"category": "garbage", "p": 0.04}],
  "severity": 4,
  "danger": false,
  "danger_reason": null,
  "authenticity": {
    "risk": 15,
    "verdict": "ok",               // ok | suspicious | likely_fake
    "flags": [{"code": "no_exif", "points": 30, "msg": "Photo has no camera metadata (EXIF) ..."}]
  },
  "dedup": {
    "decision": "merged",          // merged | new | new_possible_duplicate
    "ticket_id": 4,
    "score": 0.78,
    "distance_m": 22.4,
    "reasons": ["same category", "22 m away (limit 75 m)", "visual similarity 0.91", "38 matched features (same scene)"],
    "possible_duplicate_of": null  // ticket id when decision == new_possible_duplicate
  },
  "note_text": "underpass mein ghutno tak paani",   // typed note or voice transcript
  "note_lang": "hi",
  "note_en": "knee-deep water in the underpass",   // English translation (voice only), else null
  "depth_status": "queued",        // queued | running | done | failed | skipped
  "timing_ms": {"total": 412, "decode": 20, "exif_hash": 8, "classify": 120, "dedup": 35, "voice": 0}
}
```
Errors: `400 {"detail": "..."}` (bad image, missing GPS).

## GET /api/reports/{id}
Single report (same shape as `report` objects in ticket detail below). Poll this for `depth_status`.

## GET /api/reports/{id}/depth  — 3D map data (only when depth_status == "done")
```json
{
  "report_id": 12,
  "grid_w": 96, "grid_h": 72,
  "depth": [0.12, 0.13, ...],      // grid_w*grid_h floats, row-major from top-left, 0..1, 1 = nearest to camera
  "relief": [0.0, -0.01, ...],     // grid_w*grid_h floats: height relative to the fitted road plane
                                    // (negative = below road = depression). Typically -0.3..0.1
  "mask": [0, 0, 1, ...],          // grid_w*grid_h 0/1: detected depression region
  "texture_url": "/media/r12.jpg",
  "summary": {
     "plane_inlier_ratio": 0.71,    // how much of the image is a flat road; < 0.35 => unreliable
     "depression_index": 0.083,     // mean relative depth of the depression (unitless, ~ dZ/Z)
     "max_depression": 0.19,
     "area_fraction": 0.12,         // depression area / visible road area
     "depth_band": "medium",        // none | shallow | medium | deep | unreliable
     "approx_depth_cm": [6, 14],    // rough range ASSUMING phone ~1.5-2.5 m from the hole; null if unreliable
     "reliable": true,
     "notes": ["Relative (monocular) depth: absolute centimetres are an estimate, not a measurement."]
  }
}
```

## GET /api/tickets?status=active|open|acknowledged|in_progress|resolved|rejected|all&ward=W1&view=queue|review
Default `status=active` (open+acknowledged+in_progress), `view=queue`.
`view=review` returns tickets with `needs_review == true` or `hidden == true` (suspected fakes, AI-unsure, possible duplicates).
Returned **already sorted in queue order** (danger first, then priority desc).
```json
{
  "tickets": [ TicketSummary, ... ],
  "stats": {"active": 12, "danger_active": 2, "sla_breached": 1, "reports_total": 55,
            "duplicates_merged": 31, "fakes_flagged": 3, "needs_review": 4}
}
```
TicketSummary:
```json
{
  "id": 4,
  "category": "waterlogging", "category_label": "Waterlogging / flooding",
  "severity": 4, "danger": false,
  "status": "open",
  "lat": 12.93, "lng": 77.53, "ward": "W1", "ward_name": "Ward 1 - Banashankari",
  "report_count": 25,             // genuine reports only (likely-fake reports are not counted)
  "priority": 512.3, "queue_rank": 3,
  "created_at": "...", "updated_at": "...", "sla_due_at": "...",
  "sla_hours": 12, "sla_remaining_s": 3600,   // negative when breached
  "sla_breached": false,
  "title": "Waterlogging / flooding near 12.9301, 77.5312",
  "cover_url": "/media/r12.jpg", "cover_thumb_url": "/media/r12_t.jpg",
  "after_url": null,              // set when resolved
  "needs_review": false, "review_reason": null,
  "hidden": false,                // true when every report is likely fake -> never shown on public map
  "max_fake_risk": 15,
  "possible_duplicate_of": null,
  "depth": null                   // best depth summary among reports (see above) or null
}
```

## GET /api/tickets/{id}
```json
{
  "ticket": TicketSummary,
  "reports": [ {
      "id": 12, "ticket_id": 4, "created_at": "...",
      "lat": 12.93, "lng": 77.53, "accuracy": 8.0,
      "note_text": "...", "note_lang": "hi", "note_en": null, "has_voice": true, "voice_url": "/media/voice/r12.webm",
      "photo_url": "/media/r12.jpg", "thumb_url": "/media/r12_t.jpg",
      "capture_mode": "live_camera",
      "category": "waterlogging", "confidence": 0.82, "uncertain": false, "top3": [...],
      "severity": 4, "danger": false,
      "authenticity": {"risk": 15, "verdict": "ok", "flags": [...]},
      "dedup": {...},
      "depth_status": "done", "depth_summary": {...} | null,
      "counted": true               // false for likely-fake reports
  } ],
  "events": [ {"at": "...", "actor": "system|officer:<name>|citizen", "kind": "created|merged|status|resolved|rejected|split|merge_tickets|depth", "detail": "Status open -> acknowledged"} ]
}
```

## POST /api/tickets/{id}/status   (JSON)
`{"status": "acknowledged" | "in_progress" | "open" | "rejected", "note": "optional", "actor": "Officer name"}`
→ returns `{"ticket": TicketSummary}`. `rejected` requires a note (reason). To resolve use `/resolve`.

## POST /api/tickets/{id}/resolve   (multipart)
Fields: `photo` (after photo, required), `note` (optional), `actor` (optional).
→ `{"ticket": TicketSummary}`; `after_url` is set; status becomes `resolved`.

## POST /api/tickets/{id}/merge   (JSON)
`{"into_ticket_id": 7, "actor": "..."}` → moves all reports of `{id}` into ticket 7, closes `{id}` as merged.
→ `{"ticket": TicketSummary}` (the surviving ticket).

## POST /api/reports/{id}/split   (JSON)
`{"actor": "..."}` → moves the report into a brand-new ticket (undo a wrong merge).
→ `{"ticket": TicketSummary}` (the new ticket).

## GET /api/public/tickets?status=active|all
Same TicketSummary list but: excludes `hidden` tickets, strips reporter ids. For the public map.

## Media
`/media/r{id}.jpg` (≤1280 px, EXIF stripped), `/media/r{id}_t.jpg` (≤320 px), `/media/after_t{ticket}.jpg`,
`/media/voice/r{id}.<ext>`.

## Notes added during integration
- `POST /api/reports` response also has `classification_source` (e.g. `"photo (CLIP) + note (keywords+e5)"`).
- `GET /api/reports/{id}/depth` also returns `overlay_url` (photo with a heatmap of depth below the road plane, hole outlined).
- Report objects also carry `classification` (full probabilities, keywords hit), `exif` (parsed metadata, private view), `depth_overlay_url`, `timing_ms`.
- `POST /api/tickets/{id}/status {"status": "open"}` reopens a resolved/rejected ticket. Any officer status change clears `needs_review`.
- A photo the AI cannot classify at all (no image model, no note) is filed as `other` + uncertain, and may join a nearby ticket of any category only with the stricter merge threshold or same-scene keypoint proof.
