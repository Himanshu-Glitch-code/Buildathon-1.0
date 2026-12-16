# CivicTriage API v3 — additions on top of API.md + API_V2.md

## 1. Multi-view 3D: one 3D model from many citizens' photos taken at different angles
For pothole / open-manhole tickets with ≥ 2 genuine photos, the server runs structure-from-motion (SIFT
matches → essential matrix → triangulation → PnP for more views). Each photo's monocular depth map is
calibrated against the triangulated points (this removes its unknown scale and offset), and the views are
fused into one point cloud in road-plane coordinates. The job reruns automatically whenever a new photo joins.

`TicketSummary.mv3d` (also in the public ticket view):
```json
null | {
  "status": "queued|running|done|failed|insufficient",
  "views_total": 5, "views_used": 4,
  "rejected_views": [{"report_id": 12, "reason": "could not be matched to the other angles"}],
  "points": 18234,
  "depth_cm": {"mean": 5.8, "max": 10.1, "range": [9.0, 11.2]},
  "area_m2": {"value": 0.36, "range": [0.29, 0.44]},
  "size_m": [0.72, 0.61],
  "volume_l": {"value": 18.9, "range": [13.6, 25.6]},
  "cold_mix_kg": 43,
  "per_view": [{"report_id": 12, "depth_max_cm": 9.8, "area_m2": 0.33}],
  "spread_cm": 0.6,
  "confidence": "high|medium|low",
  "method": "multi-view SfM (4 views) + per-view depth calibration",
  "notes": ["..."],
  "updated_at": "ISO"
}
```
`spread_cm` is the standard deviation of the per-view maximum depths, i.e. how well the angles agree.
`range` reflects the only remaining assumption: average phone height of 1.25–1.55 m.

`GET /api/tickets/{id}/mv3d` (public) → `409` until done, else:
```json
{"ticket_id": 3, "summary": { ...as above },
 "points": [x, y, z, x, y, z, ...],    // metres, road-plane frame: z up, road surface z = 0, hole centre near origin
 "colors": [r, g, b, ...],             // 0-255 per point (photo colours)
 "hole":   [0, 1, ...],                // 1 = point inside the detected hole
 "cameras": [{"report_id": 12, "position": [x, y, z], "look": [x, y, z], "up": [x, y, z], "fov_deg": 62,
              "thumb_url": "/media/r..._t.jpg"}],
 "bounds": {"min": [x, y, z], "max": [x, y, z]}}
```
Report object (officer ticket detail): `"mv3d": null | {"status": "registered" | "rejected", "reason": "...", "reproj_px": 1.2}`.

`GET /api/public/tickets/{id}` (public) → `{"ticket": TicketSummary}` (public-safe; hidden → 404). The citizen page polls
this after submitting, to show "Your photo joined a 3D model built from N angles".

## 2. Ward restrictions: the same AI checks apply to officers
`GET /api/meta` gains `"fix_requires_live": true` and `"supervisor_required": true`.
`POST /api/officer/login` response gains `"role": "officer" | "supervisor"`.
Demo PINs: officer `1234` (`CT_OFFICER_PIN`), supervisor `9999` (`CT_SUPERVISOR_PIN`). `officers.json` entries may set `"role"`.

### Resolve (same multipart fields) — new behaviour
- `capture_token` is REQUIRED: the after photo must come from the in-app live camera (gallery uploads fail the
  `live_capture` check).
- New checks in `verification.checks`: `live_capture`, `gps_accuracy` (≤ 50 m), `authenticity` (the same fake-photo
  AI as citizens: pHash reuse incl. earlier after-photos, EXIF GPS vs officer GPS, old capture date, editing
  software, re-compression, web match). `authenticity` fails at risk ≥ 60; its msg lists the flags.
- `force=1` + `force_reason` NO LONGER CLOSES the ticket. It returns
  `202 {"ticket": TicketSummary, "verification": V, "pending": PendingAction}` — a supervisor must approve.

### Reject
`POST /api/tickets/{id}/status {"status": "rejected", ...}` returns `202 {"ticket": ..., "pending": PendingAction}`
instead of rejecting when the AI says the ticket is genuine: danger to life, or ≥ 3 distinct devices, or
`reject_kind: "fake"` while every report's fake risk is < 30. Otherwise 200 as before.

```json
PendingAction = {"id": "pa_1a2b", "action": "force_close" | "reject", "requested_by": "AE Ramesh",
                 "requested_at": "ISO", "reason": "...", "reject_kind": "fake" | null,
                 "ai_says": "Proof-of-fix failed: Officer was 840 m from the issue; photo has no camera metadata",
                 "verification": V | null}
```
`TicketSummary.pending_action`: PendingAction or null. While pending, the ticket stays in its current status.

`POST /api/tickets/{id}/approve` JSON `{"approve": true | false, "note": "..."}` → `200 {"ticket": TicketSummary}`.
Supervisor only and not the requester, else `403 {"detail": "..."}`. Approved force_close → resolved with
`closure_verified: false` and `closure.approved_by`; approved reject → rejected; denied → pending cleared, status unchanged.

`GET /api/approvals` (supervisor) → `{"tickets": [TicketSummary, ...]}` (tickets with a pending action).

`GET /api/quality` gains:
```json
"officers": [{"name": "AE Ramesh", "verified_closures": 3, "failed_attempts": 2, "force_requests": 1,
              "force_denied": 0, "reject_requests": 1, "reject_denied": 1, "disputed": 1}]
```

## 3. Citizen follow-up (citizens can challenge a closure)
`GET /api/my/reports?reporter_id=<device id>` (public) →
```json
{"trust": {"score": 0.83, "level": "trusted", "confirmed": 3, "fakes": 0},
 "reports": [{"report_id": 12, "ticket_id": 3, "created_at": "ISO", "category": "pothole", "category_label": "Pothole",
              "status": "resolved", "thumb_url": "...", "after_url": "..." | null, "closure_verified": true | false | null,
              "can_dispute": true, "disputed": false}]}
```
`POST /api/tickets/{id}/dispute` JSON `{"reporter_id": "...", "note": "Still there, photo attached"}` →
`200 {"ticket": TicketSummary}`; `403` if this device did not report the ticket; `400` if the ticket is not resolved or
was resolved more than 14 days ago. Effect: the ticket is reopened, flagged for review, and the dispute counts
against the closing officer.

## 4. Trusted citizens get higher priority
- `priority_parts` gains `"trust"`: `120 × (best reporter trust − 0.67)`, clipped to −40…+40.
- `weighted_reports`: each distinct device counts `trust / 0.67` (a new device = 1.0, a trusted one up to 1.5,
  a low-trust one about 0.3).
- `TicketSummary` gains `"best_trust": 0.92` and `"trusted_reporters": 2`.
- The `/api/priority` `formula` and `why` include the trust term (e.g. "trusted reporter 92%").
