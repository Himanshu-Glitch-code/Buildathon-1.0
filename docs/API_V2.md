# CivicTriage API v2 — additions on top of API.md

Everything in API.md still holds unless changed here.

## 1. Officer authentication
`GET /api/meta` gains `"auth_required": true|false`.

`POST /api/officer/login` JSON `{"name": "AE Ramesh", "pin": "1234"}`
→ `200 {"token": "...", "name": "AE Ramesh", "ward": "all"|"W2", "expires_at": "ISO"}` · `401 {"detail": "Wrong PIN"}` · `429` too many attempts.

Officer-only endpoints need header `Authorization: Bearer <token>` (else `401 {"detail": "Officer login required"}`):
`GET /api/tickets`, `GET /api/tickets/{id}`, every `POST /api/tickets/...`, `POST /api/reports/{id}/split`, `GET /api/quality`.
`GET /api/reports/{id}` stays public, but `exif`, `reporter_trust`, `web_check` are only included with an officer token.
Token lifetime 12 h. The frontend keeps it in sessionStorage (try/catch) and shows a login form on any 401.

## 2. Citizen capture (live-camera proof + phone tilt)
`POST /api/capture/start` (no body) → `{"token": "...", "expires_in": 600}`.
Call it when the live camera opens (and again after 10 min). Single use.

`POST /api/reports` new optional form fields:
| field | notes |
|---|---|
| `capture_token` | from /api/capture/start; required for `capture_mode=live_camera` to count as verified |
| `tilt_beta`, `tilt_gamma` | DeviceOrientationEvent `beta`/`gamma` (degrees) at the moment of capture |
| `screen_angle` | `screen.orientation.angle` (0 / 90 / 180 / 270) at capture |
New response fields: `"live_verified": true|false`.
New error: `429 {"detail": "Too many reports from this device, try again in N minutes."}`.
New authenticity flag codes: `live_unverified` (claimed live camera, token missing/invalid), `recompressed`, `web_found`, `low_trust`.

On iOS, `DeviceOrientationEvent.requestPermission()` must be called from the click that opens the camera.

## 3. Measured 3D: `depth_summary.metric` (also in `/api/reports/{id}/depth` → `summary.metric`)
```json
"metric": {
  "method": "imu",                 // "imu": phone tilt sensor + road plane (better); "plane": road plane only (rougher)
  "confidence": "medium",          // "medium" | "low"
  "depth_cm": {"mean": 6.1, "max": 11.8, "range": [4.9, 13.5]},
  "area_m2": {"value": 0.42, "range": [0.33, 0.52]},
  "size_m": [0.9, 0.55],           // length x width on the road surface
  "volume_l": {"value": 25.6, "range": [18.0, 34.0]},
  "cold_mix_kg": 59,               // volume x 2.3 kg/L, rounded
  "camera_tilt_deg": 48,           // camera pointing this many degrees below horizontal
  "consistency_deg": 7.2,          // imu only: angle between sensor tilt and the depth model's road plane
  "assumptions": ["phone held 1.25-1.55 m above the road", "26 mm-equivalent lens (no EXIF)"]
}
```
`metric` is `null` when no hole was found or the estimate is unreliable (then `notes` says why).
Show it as "≈ 6 cm deep (5–14), 0.42 m², ≈ 26 L → ~59 kg cold mix" + assumptions in small text.

## 4. Officer actions
`POST /api/tickets/{id}/category` JSON `{"category": "pothole", "actor": "..."}` → `{"ticket": TicketSummary}`.
Officer correction. It re-labels the ticket's reports, and the classifier learns from it (few-shot).

`POST /api/tickets/{id}/status` with `"status": "rejected"` also accepts
`"reject_kind": "fake" | "invalid" | "duplicate" | "other"` (default `other`). `fake` lowers the reporters' trust.

### Proof-of-fix: `POST /api/tickets/{id}/resolve` (multipart)
| field | notes |
|---|---|
| `photo` | after photo, required |
| `note`, `actor` | optional |
| `lat`, `lng`, `accuracy` | officer's GPS at the spot (Geolocation API), strongly expected |
| `capture_token` | optional, from /api/capture/start if taken with the live camera |
| `force` | `"1"` to close although checks failed |
| `force_reason` | required with `force` |

`200 {"ticket": TicketSummary, "verification": V}` when verified (or forced).
`409 {"detail": "Proof-of-fix failed: <short reason>", "verification": V}` when a check fails and not forced. Show the checks and
offer "Force close with reason" (closure is then marked unverified).

```json
V = {"verified": true, "forced": false,
     "checks": [{"code": "gps", "status": "pass|fail|skip", "msg": "Officer was 12 m from the issue (limit 60 m)"},
                {"code": "not_same_photo", "status": "pass", "msg": "..."},
                {"code": "same_spot", "status": "pass", "msg": "38 matched keypoints with the original photo"},
                {"code": "hole_filled", "status": "pass|fail|skip", "msg": "Depression gone in 3D (index 0.09 -> 0.01)"},
                {"code": "after_created", "status": "pass|skip", "msg": "..."}],
     "after_overlay_url": "/media/depth/after_t3_overlay.jpg" | null}
```
TicketSummary additions: `closure` (V or null), `closure_verified` (true / false / null), `weighted_reports` (trust-weighted count, float),
`category_source` ("ai" | "officer"), `reject_kind`.
Report object additions: `ai_category`, `label` (officer-confirmed category or null), `live_verified`,
`reporter_trust` (officer only): `{"score": 0.67, "confirmed": 2, "fakes": 0, "level": "new|trusted|normal|low"}`.

## 5. Hotspot prediction (public)
`GET /api/hotspots?category=waterlogging|pothole|...|all&month=1..12` (month default: next month)
```json
{"month": 6, "category": "waterlogging", "cell_m": 150,
 "based_on": {"tickets": 42, "simulated": 30},
 "hotspots": [{"lat": 12.93, "lng": 77.54, "score": 3.2, "level": "high|medium|low",
               "tickets": 5, "recurrences": 2, "categories": {"waterlogging": 5},
               "last_seen": "ISO", "reason": "5 waterlogging tickets, mostly Jun-Sep; 2 came back after closure"}]}
```
If `based_on.simulated > 0`, show "includes simulated history (demo)" next to the layer.

## 6. Model quality from officer feedback (officer)
`GET /api/quality` →
```json
{"classification": {"labeled": 12, "ai_correct": 10, "accuracy": 0.83, "fewshot_examples": {"pothole": 4}},
 "dedup": {"auto_merges": 30, "split_after_merge": 1, "false_merge_rate": 0.03, "officer_merges": 2},
 "fake": {"likely_fake": 4, "confirmed_fake": 3, "overturned": 1},
 "sla": {"resolved": 10, "within_sla": 8, "rate": 0.8, "median_hours": 5.2},
 "proof_of_fix": {"verified": 7, "forced": 1}}
```
`accuracy`/`rate` can be null when there's no data yet.

## 7. Priority list + density heatmap (white = low → red = high)

Colours come from the server so every view uses the same white→red gradient
(`#ffffff → #fee0d2 → #fcbba1 → #fc9272 → #fb6a4a → #de2d26 → #a50f15`). `GET /api/meta` gains
`"gradient": [{"t": 0.0, "color": "#ffffff"}, ..., {"t": 1.0, "color": "#a50f15"}]` for legends.

### `GET /api/priority?limit=20&ward=W2&category=all` (public-safe: hidden tickets excluded, active only)
```json
{"formula": "1000 x danger + 100 x severity + 30 x log2(1 + trust-weighted reports) + 50 x share of SLA used",
 "max_priority": 1590.2,
 "tickets": [ TicketSummary + {
     "queue_rank": 1,
     "priority": 1590.2,
     "priority_color": "#a50f15",          // by rank: #1 is darkest red, last is near white; danger always red
     "priority_intensity": 1.0,            // 0..1 used for the colour
     "priority_parts": {"danger": 1000, "severity": 500, "crowd": 47.5, "sla": 42.7},
     "why": "Danger to life · severity 5 · 3 reports · 85% of 4 h SLA used"
 } ]}
```

### `GET /api/heatmap?cell_m=200&scope=active|7d|30d|all&metric=reports|tickets&category=all` (public)
`scope`: `active` = reports in open/acknowledged/in-progress tickets; `7d`/`30d` = reports created in that window
(any status); `all` = every counted report. Likely-fake (not counted) reports and simulated history are never included.
`metric=reports` counts reports at their own GPS point; `metric=tickets` counts distinct tickets at their centre.
`cell_m` ∈ 50..1000 (default 200).
```json
{"cell_m": 200, "scope": "active", "metric": "reports", "category": "all",
 "max": 25, "total": 60, "cell_area_km2": 0.04,
 "cells": [{"lat": 12.93, "lng": 77.54, "bounds": [[12.929, 77.539], [12.931, 77.541]],
            "count": 25,                 // the number to print in the cell
            "reports": 25, "tickets": 2, "danger": 1,
            "density_km2": 625.0,        // count / cell area
            "intensity": 1.0,            // count / max (linear: white = sparse, dark red = densest cell)
            "color": "#a50f15",
            "top_category": "waterlogging"}],
 "legend": [{"value": 0, "color": "#ffffff"}, {"value": 6, "color": "#fcbba1"}, ..., {"value": 25, "color": "#a50f15"}]}
```
