## Getting started

**Requirements:** Python 3.10+ and Git. About 1.5 GB of free disk for the AI models (one-time download).

```bash
# 1. Download the code
git clone https://github.com/Himanshu-Glitch-code/Buildathon-1.0.git
cd Buildathon-1.0
```
If the project is inside a subfolder, `cd` into the folder that contains `requirements.txt`.

```bash
# 2. Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS / Linux

# 3. Install dependencies
pip install -r requirements.txt

# 4. One-time model download (about 1.3 GB, needs internet)
python scripts/download_models.py

# 5. Start the server
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open in your browser:
- Citizen report: http://localhost:8000/report
- Public map: http://localhost:8000/map
- Officer dashboard: http://localhost:8000/officer (any name + PIN `1234`; supervisor PIN `9999`)
- Model status: http://localhost:8000/api/health

**Optional demo data:** `python scripts/demo_seed.py --help`

**Run the tests (no models or internet needed):**
```bash
pytest -q
```
39 tests, all passing.

**Optional online reverse-image check:** set `CT_VISION_API_KEY` (Google Cloud Vision).
Without it, the fake-photo check works offline against earlier reports and known images.
## Links (after starting the server on port 8000)

| Page | URL | Who it's for |
|---|---|---|
| Home | http://localhost:8000/ | Landing page |
| Citizen report | http://localhost:8000/report | Citizens: photo + GPS + note or voice |
| Public map | http://localhost:8000/map | Everyone: open and closed issues |
| Officer dashboard | http://localhost:8000/officer | Ward officers (any name + PIN `1234`; supervisor PIN `9999`) |
| Health / model status | http://localhost:8000/api/health | Shows which AI models are loaded |
| API docs (Swagger) | http://localhost:8000/docs | Try every endpoint in the browser |

The priority queue and density heatmap are inside the officer dashboard, on the **Priority & heatmap** tab.


## **🎥 Demo video (2 min):** 
[Watch on Google Drive](https://drive.google.com/file/d/1VHe5YFwziP5VHevHqIH4BY6bHe7RBXiO/view?usp=drive_link)
# CivicTriage — civic issue triage that fights duplicates and fakes (PS-6)

Citizens report a civic issue with **photo + GPS + a short note (typed or voice, any language)**.
A fully **local** AI pipeline (no cloud APIs) classifies it, sets severity, pushes danger-to-life issues
to the top, merges duplicates into one ticket, flags recycled or downloaded photos, and builds a
**3D map of potholes from a single photo**. Ward officers work a prioritised queue with SLA timers;
the public sees a live map.

> Built during Hack4Hack Buildathon 1.0 finale (code written after 10:00 AM).

## Must-haves: status

| # | Must-have | Status | How |
|---|---|---|---|
| 1 | Report with photo + GPS + short note (text or voice, any language) | ✅ | Mobile web app: live in-app camera or gallery, browser GPS with accuracy + draggable pin, typed note or 30 s voice note → local **faster-whisper** (transcript + English translation) |
| 2 | Auto-classify issue + severity, danger-to-life jumps the queue | ✅ | **CLIP ViT-B/32** zero-shot (prompt ensembles) fused with a multilingual keyword lexicon (EN, Hinglish, HI, KN, TA, TE, MR) and **multilingual-e5** zero-shot. Open manhole / live wire = danger → always top of the queue, SLA ≤ 4 h. If the AI is unsure but danger is plausible (p ≥ 0.25), the issue is treated as dangerous until an officer checks it |
| 3 | De-duplicate within ~50 m + visual/text similarity, without merging different issues on one street | ✅ | Indexed lat/lng box + haversine; CLIP image cosine; **ORB keypoints + RANSAC fundamental matrix** ("same physical scene from another angle"); e5 note similarity. Different category → never merged. Point issues (pothole, manhole) are measured from the ticket's first report so they never drift, and need same-scene proof beyond 20 m. Area issues (flooding, garbage) may chain. Borderline → "possible duplicate", decided by an officer (merge/split buttons) |
| 4 | Fake-photo defence: pHash vs earlier reports, missing/inconsistent EXIF, GPS far from metadata | ✅ | 64-bit pHash index (XOR + popcount over all reports in RAM) + seeded "known internet images" corpus; EXIF checks (missing, no camera, editing software, capture date old/future, modified later, **EXIF GPS vs reported GPS**); low-res / screenshot / stock-look hints. Risk 0–100 with plain-language reasons. ≥ 60 → hidden from the public map, not counted, sent to Review (never auto-deleted) |
| 5 | Public map + ward-officer dashboard with SLA timers, status updates, before/after photos | ✅ | Leaflet public map; officer queue per ward with live SLA countdowns, statuses (open → acknowledged → in progress → resolved / rejected), event timeline, mandatory after-photo to resolve, before/after view |
| ★ | **3D pothole map from one photo** (our addition) | ✅ | **Depth Anything V2** → RANSAC road-plane fit in disparity space → hole = enclosed region below the plane → relief mesh (three.js), hole mask, area share, depth band, rough cm range. Deep or wide potholes get +1 severity |

### Stretch goals: status

| Stretch goal | Status | How |
|---|---|---|
| Officer proof-of-fix | ✅ | `resolve` runs 5 checks: officer GPS within 60 m of the issue; the after photo is a new image (pHash + dHash vs the citizen photos and every other report); **same spot** (ORB + RANSAC against the original photos); **hole gone in 3D** for potholes/manholes (depression index must drop below 60 %); EXIF date after the ticket opened. Any failure → `409` with the checks. The officer can force-close only with a written reason, and the closure is then shown as **UNVERIFIED** on the dashboard and the public map |
| Predict hotspots | ✅ | 150 m cells score past tickets by recency × season (monsoon categories peak in matching months) × crowd size, +0.5 per *recurrence* (the problem came back after a fix), smoothed over neighbouring cells. Each hotspot explains itself ("6 past tickets, mostly Jul, Aug, Sep; came back 2× after being fixed"). Map layer + officer Insights tab, any month and category |
| Priority list + density heatmap (added) | ✅ | **Priority list**: active tickets ranked by `1000×danger + 100×severity + 30×log2(1+trust-weighted reports) + 50×SLA used`, each with a breakdown bar, a "why" line and a rank colour from white (low) to red (high). **Heatmap**: reports or tickets binned into 100/200/500 m cells, each cell printed with its count, coloured white → red by density (count/km²), filterable by scope (active, 7 d, 30 d, all) and category. On the officer dashboard (new "Priority & heatmap" tab) and the public map |
| Citizen trust score | ✅ | Beta-prior trust per device (`(2 + confirmed) / (3 + confirmed + 2 × fakes)`). Confirmed = an officer acted on the ticket; fakes = held-as-fake reports and tickets an officer rejected as *fake*. Low trust adds fake-risk points. The ticket crowd size is the **trust-weighted count of distinct devices**, so 10 reports from one phone count once |

### v3: multi-view 3D, the AI checks officers too, trusted citizens first

| Feature | How |
|---|---|
| **3D from many angles** | When several citizens photograph the same pothole from different angles, their photos are fused into **one measured 3D model**: SIFT matching → essential matrix → triangulation → PnP for every further photo → bundle adjustment. Each photo's monocular depth map is then calibrated against the triangulated points, which removes its unknown scale and offset, and the views are fused on the road plane (2 cm height map). Output: depth, area, size, volume, cold-mix kg, **how well the angles agree (± cm)**, and a 3D point cloud with every citizen's camera position. It rebuilds automatically whenever a new photo joins the ticket. A photo that cannot be placed in the model is listed as "not the same scene" (an extra authenticity signal). On a synthetic pothole of known shape: **9.7 cm deep vs 10.0 true, 0.36 m² vs 0.385, 19.7 L vs 19.2, angles agree within ±0.5 cm**; a photo of a different road mixed in was rejected |
| **The AI checks the ward officer too** | Closing a ticket now requires an after photo from the **in-app live camera** (signed single-use token; the gallery is refused), a GPS fix ≤ 50 m, and the **same fake-photo AI citizens face** (reused photos incl. other tickets' after photos, EXIF GPS vs officer GPS, old capture date, editing software, re-compression, web match), on top of the proof-of-fix checks. **No officer can bypass the AI alone**: "force close" and rejecting a ticket the AI considers genuine (danger, ≥ 3 independent citizens, or "fake" with a clean fake-check) become **requests a different supervisor must approve** (two-person rule). **Citizens can dispute a closure** for 14 days ("My reports"), which reopens the ticket. Every failed attempt, bypass request, denial and dispute is counted per officer (Insights → Officer integrity) |
| **Trusted citizens first** | Each distinct device counts `trust / 0.67` in the crowd size (new = 1.0, trusted up to 1.5, low-trust ~0.3), and the most trusted reporter adds `120 × (trust − 0.67)` priority (±40). A citizen whose earlier reports officers confirmed gets their next report handled sooner; the priority list says why ("trusted reporter 92% (+30)") |

### Limitations from v1: fixed

| v1 limitation | Fix |
|---|---|
| Depth only relative | **Measured 3D.** The phone's tilt sensor (DeviceOrientation at capture) gives the road normal, EXIF gives the lens focal length, and the depth model's road plane gives the scale → depth in cm, area in m², length × width, volume in litres and cold-mix kg. Every number is a range over phone heights 1.25–1.55 m (and lens 24–28 mm when there is no EXIF). The sensor/plane agreement angle is checked. On synthetic scenes with known geometry the IMU method recovers a 10 cm hole as 9.5 cm (area within ~10 %). Without a tilt sensor (gallery upload), a road-plane-only estimate is labelled *low confidence* |
| CLIP zero-shot, not adapted | **Learns from officers.** Category corrections and verified closures become labels. Each class embedding is blended with the mean of its confirmed local photos (few-shot prototype adaptation, λ = n/5), so the classifier adapts to local streets with no retraining |
| Thresholds not tuned | **Measured from officer actions** (`GET /api/quality`, Insights tab): classification accuracy vs officer labels, false-merge rate (auto-merges later split), missed merges, fake flags confirmed vs overturned, SLA hit rate, proof-of-fix verified vs forced. These are the numbers to tune `config.py` against |
| Downloaded-photo detection offline only | Added a **JPEG re-compression** check (quality estimated from the quantisation table; WhatsApp/web images ≈ 60–80, camera originals 90+). An **optional online reverse-image check** (Google Cloud Vision web detection) runs for gallery uploads only when `CT_VISION_API_KEY` is set |
| `live_camera` spoofable | The camera page gets a **signed, single-use, 10-minute capture token** (HMAC) when the in-app camera opens. Only a valid token earns the live-capture trust bonus. A claimed live capture without one is flagged. **Rate limits**: 10 reports / 10 min per device, 60 per IP |
| No authentication | **Officer login** (name + PIN → signed 12 h token). Every officer route is protected. Per-officer PINs and wards can be set in `officers.json`. Public report views drop EXIF and trust data |
| Approximate ward centroids | Drop a ward-boundary GeoJSON in `wards.geojson` (e.g. BBMP wards); point-in-polygon is used automatically (centroids remain the fallback) |

## Architecture

```mermaid
flowchart LR
  subgraph Citizen["Citizen phone (browser)"]
    A[Live camera / gallery<br/>GPS + accuracy<br/>note or voice]
  end
  subgraph Server["FastAPI server (laptop, CPU, offline)"]
    B[Decode + EXIF + pHash<br/>EXIF-stripped copies]
    V[faster-whisper<br/>voice → text + English]
    C[CLIP image embedding<br/>+ e5 note embedding]
    K[Classifier + severity<br/>danger safety rule]
    F[Authenticity risk<br/>pHash index, EXIF, GPS]
    D[Dedup: radius + CLIP<br/>+ ORB/RANSAC + text]
    T[(SQLite: tickets,<br/>reports, events)]
    W[[Depth worker<br/>Depth Anything V2 →<br/>plane fit + phone tilt →<br/>cm, m², litres]]
    R[Trust score<br/>per device]
    P[Proof-of-fix<br/>GPS · new photo ·<br/>same spot · hole gone]
    H[Hotspot prediction<br/>season × recency ×<br/>recurrence]
    L[Few-shot labels<br/>from officer fixes]
  end
  subgraph Views
    M[Public map]
    O[Ward officer dashboard<br/>queue · SLA · review · 3D]
  end
  A -->|POST /api/reports| B --> V --> C --> K --> F --> D --> T
  T -. pothole / manhole .-> W --> T
  R --> F
  T --> H --> M
  T --> M
  T --> O
  O -->|resolve| P --> T
  O -->|category fix| L --> K
```

Hot path (CPU laptop, models loaded): decode + hash ≈ 30 ms, CLIP ≈ 100–200 ms, dedup ≈ 30–80 ms.
Each response returns its own `timing_ms`. The 3D map (≈ 1 s) runs in a background worker, so the
citizen does not wait for it.

| Path | What |
|---|---|
| `app/main.py` | API routes + static pages |
| `app/pipeline.py` | report ingestion pipeline + 3D depth worker |
| `app/tickets.py` | ticket aggregation, priority queue, SLA, serialisation |
| `app/ai/classify.py` | CLIP zero-shot + note fusion, severity, danger rule |
| `app/ai/lexicon.py` | multilingual keywords (danger / urgency / category) |
| `app/ai/dedup.py` | duplicate detection (radius, CLIP, ORB + RANSAC, text) |
| `app/ai/fake.py` | EXIF parsing, pHash index, authenticity risk |
| `app/ai/depth3d.py` | road-plane RANSAC, pothole segmentation, 3D grids |
| `app/ai/models.py` | lazy model registry with fallbacks + `/api/health` |
| `app/config.py` | every threshold, SLA, category, with its reason |
| `app/closure.py` | proof-of-fix verification |
| `app/hotspots.py` | hotspot prediction |
| `app/trust.py` | citizen trust score |
| `app/quality.py` | measured quality from officer actions |
| `app/security.py` | signed tokens (officer, capture), rate limits |
| `app/heatmap.py` | white→red gradient, density heatmap, priority list |
| `app/ai/multiview.py` | multi-view 3D (SfM + depth calibration + fusion) |
| `tests/synth3d.py` | ray-traced test scenes: a pothole of known shape seen from several angles |
| `static/` | citizen app, public map, officer dashboard, 3D viewer (vanilla JS, Leaflet, three.js) |
| `docs/API.md`, `docs/API_V2.md`, `docs/API_V3.md` | API contract |

## Setup

Requires Python 3.10–3.12.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python scripts/download_models.py        # one-time, ~1.3 GB, needs internet
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000 . Officer login: any name + PIN `1234`; **supervisor** login: PIN `9999` (set
`CT_OFFICER_PIN` / `CT_SUPERVISOR_PIN`, or per-person PINs, wards and roles in `officers.json`:
`[{"name": "AE Ramesh", "pin": "8812", "ward": "W2"}, {"name": "EE Kumar", "pin": "5521", "role": "supervisor"}]`).
**Change these PINs before any real use.** Pages: `/report` (citizen), `/map` (public), `/officer` (ward officer).
`/api/health` shows which models are ready.

**On a phone:** browsers allow the camera and GPS only over HTTPS. Expose the laptop with a tunnel, e.g.
`cloudflared tunnel --url http://localhost:8000`, and open the https URL on the phone.

**Speed/size knobs** (environment variables, see `app/config.py`): `CT_WHISPER_MODEL=small` (better for
Indian languages, slower), `CT_QUANTIZE=0` (turn off int8), `CT_ENABLE_DEPTH=0`, and so on. Any model
that is missing or disabled falls back honestly (shown in `/api/health`): for example, without CLIP the
category comes from the note only and is marked "AI not sure".

## Demo (the PS-6 scenario)

1. Seed the internet-image corpus: save ~30 top Google Images results for "pothole india", "open manhole",
   "flooded underpass" into `demo/web/`, then run `python scripts/seed_web_hashes.py demo/web`.
2. Take 6–10 real photos of one waterlogged spot from different angles → `demo/flood/`; one pothole photo
   (`demo/pothole.jpg`); one open-manhole or drain photo (`demo/manhole.jpg`); one pothole image downloaded
   from Google (`demo/google_pothole.jpg`).
3. `python scripts/demo_seed.py --flood-dir demo/flood --fake demo/google_pothole.jpg --manhole demo/manhole.jpg --pothole demo/pothole.jpg`
   (`--augment 15` adds simulated crops to reach 25 reports. The script labels them as simulated.)
4. Hotspots need history: `python scripts/simulate_history.py` adds 2 years of **simulated** past tickets
   (flagged `simulated=1`: never in queues, maps or stats, and the API says how many it used).
   `--delete` removes them.
5. Show: the flood is **one ticket with N reports**; the Google photo sits in **Review** as likely fake and
   is not on the public map; the manhole 300 m away is **#1 in the queue** with a 4 h SLA; the pothole
   has a **measured 3D map** (cm, m², litres) when reported with the live camera. Then submit a live report from a
   phone, try to close the pothole with a photo of somewhere else (proof-of-fix refuses), correct a category
   (Insights → model quality updates), and open the July waterlogging hotspots.
6. Multi-view 3D: 3–5 people photograph the same pothole (or a dip / drain) from different sides, each with the
   live camera, standing 1.5–2 m away and pointing at it. Neighbouring photos should be ≤ ~60° apart around the
   hole. The ticket gets "3D model from N angles"; open it and rotate. Then, as the officer, try closing it with a
   gallery photo (refused), with "force" (goes to a supervisor), log in as supervisor (PIN 9999, another name) to
   approve or deny, and dispute the closure from the citizen's "My reports".

## Tests

```bash
pytest -q
```
39 tests, run with every neural model switched off (no downloads). Dedup: same scene from another angle
merges 30 m apart; two potholes 35 m apart are not merged; a different category is never merged; an
85 m flood chains into one ticket. Plus: danger-first queue, recycled and EXIF-mismatched photos, officer
workflow, merge/split, auth, single-use capture tokens, rate limits, trust (fakes lower it; one phone counts
once), the officer correction → few-shot label → quality metric, proof-of-fix (wrong GPS / same photo / other
place blocked, force needs a reason), seasonal hotspots, the white→red heatmap (counts, density, colours) and the ranked priority list, ward polygons, and **metric 3D against a synthetic
scene with known geometry** (10 cm deep hole, 0.385 m²). v3 adds: **multi-view reconstruction of a ray-traced
pothole seen from 5 angles** (depth, area, volume vs ground truth, wrong photo rejected) and the same through the
API; officer gallery / old / far-away / reused after-photos refused; poor GPS refused; force-close and contested
rejections need a different supervisor; citizen disputes reopen tickets and count against the officer; a trusted
citizen's report outranks a first-timer's.

## What still does not work / honest limits

- **Neural models are not validated on real Indian street photos yet.** They were checked with random weights
  and synthetic scenes. Run `scripts/download_models.py` and test real photos before the demo.
- Multi-view 3D is validated on ray-traced synthetic photos, not yet on real ones. It needs ≥ 2 photos that
  overlap (neighbouring photos ≤ ~60° apart around the hole) and a textured road; photos from opposite sides
  alone cannot be matched (the app says so). Its scale still comes from the median phone height across citizens.
- The two-person rule is only as strong as the PIN setup: with the demo PINs anyone who knows `9999` is a
  supervisor. Use `officers.json` with personal PINs.
- Metric 3D assumes the phone is 1.25–1.55 m above the road (hence ranges). The tilt sensor is used only for
  portrait photos; gallery photos get a low-confidence estimate.
- Few-shot learning needs officer corrections. Day one is pure zero-shot.
- Capture tokens and rate limits raise the bar but do not stop a determined scripted attacker. Real device
  attestation needs a native app (Play Integrity / App Attest).
- The online reverse-image check needs a Google Cloud key and is untested here (no network in our build box).
- Hotspot prediction is a transparent baseline (seasonal kernel density + recurrences), not a trained forecaster,
  and the demo history is simulated.
- Single SQLite file: fine for a ward or a city pilot, not for a whole metro at peak load.

## Roadmap

1. Collect officer-labelled photos → fine-tune a small classifier head; calibrate thresholds from `/api/quality`.
2. Native app with device attestation and on-device capture signing.
3. Rainfall-forecast input for hotspot prediction (IMD API) and BBMP ward boundaries by default.
