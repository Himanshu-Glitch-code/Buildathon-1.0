"""v2: proof-of-fix, officer learning + quality, trust, capture tokens, rate limit, hotspots, metric 3D, wards."""
import sys

import numpy as np

from conftest import jpeg, offset, other_angle, report, scene

BASE = (12.9600, 77.6000)


def test_proof_of_fix_blocks_wrong_spot_same_photo_and_force_needs_supervisor(client):
    from conftest import as_role, live_fix
    img = scene(200)
    r = report(client, jpeg(img), *BASE, note="pothole")
    tid = r["ticket_id"]
    # 1. officer 1 km away
    far = live_fix(client, tid, jpeg(other_angle(img, 0.15)), BASE[0] + 0.01, BASE[1])
    assert far.status_code == 409
    checks = {c["code"]: c["status"] for c in far.json()["verification"]["checks"]}
    assert checks["gps"] == "fail" and checks["same_spot"] == "pass" and checks["live_capture"] == "pass"
    # 2. re-uploading the citizen's own photo
    same = live_fix(client, tid, jpeg(img), *BASE)
    assert {c["code"]: c["status"] for c in same.json()["verification"]["checks"]}["not_same_photo"] == "fail"
    # 3. a photo of somewhere else
    other = live_fix(client, tid, jpeg(scene(999)), *BASE)
    assert {c["code"]: c["status"] for c in other.json()["verification"]["checks"]}["same_spot"] == "fail"
    # 4. "force" no longer closes: it asks a supervisor (two-person rule)
    assert live_fix(client, tid, jpeg(scene(999)), *BASE, force="1").status_code == 400          # reason needed
    f = live_fix(client, tid, jpeg(scene(998)), *BASE, force="1", force_reason="GPS broken on my phone")
    assert f.status_code == 202 and f.json()["ticket"]["status"] != "resolved"
    assert f.json()["ticket"]["pending_action"]["action"] == "force_close"
    # the officer cannot approve it, nor can the same person as supervisor
    assert client.post(f"/api/tickets/{tid}/approve", json={"approve": True}).status_code == 403
    h, role = as_role(client, "Asha", "9999")
    assert role == "supervisor"
    assert client.post(f"/api/tickets/{tid}/approve", json={"approve": True}, headers=h).status_code == 403
    h2, _ = as_role(client, "EE Kumar", "9999")
    assert any(t["id"] == tid for t in client.get("/api/approvals", headers=h2).json()["tickets"])
    t = client.post(f"/api/tickets/{tid}/approve", json={"approve": True, "note": "checked by phone"},
                    headers=h2).json()["ticket"]
    assert t["status"] == "resolved" and t["closure_verified"] is False and t["closure"]["approved_by"] == "EE Kumar"


def test_officer_category_correction_is_learned_and_measured(client):
    r = report(client, jpeg(scene(210)), *offset(*BASE, 500, 0), note="garbage dump")
    assert r["category"] == "garbage"
    t = client.post(f"/api/tickets/{r['ticket_id']}/category", json={"category": "open_manhole"}).json()["ticket"]
    assert t["category"] == "open_manhole" and t["danger"] and t["category_source"] == "officer"
    assert t["sla_hours"] <= 4
    rep = client.get(f"/api/reports/{r['report_id']}").json()
    assert rep["label"] == "open_manhole" and rep["ai_category"] == "garbage"
    q = client.get("/api/quality").json()
    assert q["classification"]["labeled"] >= 1 and q["classification"]["accuracy"] is not None


def test_public_report_view_hides_private_fields(client):
    r = report(client, jpeg(scene(215)), *offset(*BASE, 700, 0), note="pothole")
    from fastapi.testclient import TestClient

    from app.main import app
    anon = TestClient(app)
    pub = anon.get(f"/api/reports/{r['report_id']}").json()
    assert "exif" not in pub and "reporter_trust" not in pub
    assert anon.get(f"/api/tickets/{r['ticket_id']}").status_code == 401


def test_capture_token_is_single_use(client):
    tok = client.post("/api/capture/start").json()["token"]
    a = report(client, jpeg(scene(220)), *offset(*BASE, 900, 0), note="pothole", token=False, capture_token=tok)
    b = report(client, jpeg(scene(221)), *offset(*BASE, 1300, 0), note="pothole", token=False, capture_token=tok)
    assert a["live_verified"] and not b["live_verified"]
    assert "live_unverified" in {f["code"] for f in b["authenticity"]["flags"]}


def test_trust_drops_after_fakes_and_crowd_counts_devices_once(client):
    dev = "spammer-1"
    for i in range(2):
        img = jpeg(scene(230 + i))
        report(client, img, *offset(*BASE, -500, 300 * i), note="pothole", reporter=f"orig{i}")
        report(client, img, *offset(*BASE, -5000, 300 * i), note="pothole", mode="upload", reporter=dev)  # recycled
    r = report(client, jpeg(scene(240)), *offset(*BASE, -900, 0), note="pothole", mode="upload", reporter=dev)
    codes = {f["code"] for f in r["authenticity"]["flags"]}
    assert "low_trust" in codes
    # one phone reporting the same flood 4 times counts once in the trust-weighted crowd
    img = scene(250)
    for k in range(4):
        x = report(client, jpeg(other_angle(img, 0.04 + 0.01 * k)), *offset(*BASE, 1500 + 5 * k, 0),
                   note="underpass flooded", reporter="same-phone")
    t = client.get(f"/api/tickets/{x['ticket_id']}").json()["ticket"]
    assert t["report_count"] == 4 and t["weighted_reports"] == 1.0          # one device = one report


def test_rate_limiter():
    from app.security import RateLimiter
    rl = RateLimiter(2, 60)
    assert rl.check("a") == 0 and rl.check("a") == 0 and rl.check("a") > 0 and rl.check("b") == 0


def test_hotspots_follow_season_and_skip_simulated_in_queues(client):
    from app.simulate import simulate
    n = simulate(13.10, 77.70, years=2, seed=1)
    assert n > 50
    jul = client.get("/api/hotspots", params={"category": "waterlogging", "month": 7}).json()
    jan = client.get("/api/hotspots", params={"category": "waterlogging", "month": 1}).json()
    assert jul["based_on"]["simulated"] > 0 and jul["hotspots"]
    assert jul["hotspots"][0]["score"] > (jan["hotspots"][0]["score"] if jan["hotspots"] else 0)
    assert "past tickets" in jul["hotspots"][0]["reason"]
    queue_ids = {t["id"] for t in client.get("/api/tickets?status=all").json()["tickets"]}
    sim_ids = {r["id"] for r in __import__("app.db", fromlist=["q"]).q("SELECT id FROM tickets WHERE simulated=1")}
    assert not queue_ids & sim_ids


def test_metric_depth_matches_known_geometry():
    sys.path.insert(0, "/tmp")
    from app.ai import depth3d
    W, H, f35, h, beta, gamma, D0, R = 504, 672, 26.0, 1.40, 40.0, 3.0, 0.10, 0.35
    f = f35 * np.hypot(W, H) / 43.27
    n = depth3d.normal_from_tilt(beta, gamma)
    v, u = np.mgrid[0:H, 0:W].astype(np.float64)
    r = np.stack([(u - W / 2) / f, (v - H / 2) / f, np.ones_like(u)], -1)
    Zg = h / (r @ n)
    C = (r * Zg[..., None])[int(H * 0.62), W // 2]
    e1 = np.array([1.0, 0, 0]) - n[0] * n
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(n, e1)
    Z = Zg.copy()
    for _ in range(6):
        dv = r * Z[..., None] - C
        rho = np.hypot(dv @ e1, dv @ e2)
        Z = (h + np.where(rho < R, D0 * (1 - (rho / R) ** 2), 0)) / (r @ n)
    d = 2.5 / Z + 0.3                                     # unknown scale AND shift, like Depth Anything
    d = (d + np.random.default_rng(0).normal(0, 0.003, d.shape)).astype(np.float32)
    m = depth3d.analyze(d, f35=f35, tilt={"beta": beta, "gamma": gamma, "screen_angle": 0})["summary"]["metric"]
    assert m["method"] == "imu" and abs(m["depth_cm"]["max"] - 10) < 1.5            # 10 cm deep
    assert 0.25 < m["area_m2"]["value"] < 0.45                                     # true 0.385 m2
    assert m["depth_cm"]["range"][0] <= m["depth_cm"]["mean"] <= m["depth_cm"]["range"][1]


def test_ward_polygon_lookup(monkeypatch):
    from app import config, geo
    square = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"WARD_NO": 196, "WARD_NAME": "Test Ward"},
              "geometry": {"type": "Polygon", "coordinates": [[[77.0, 12.0], [77.1, 12.0], [77.1, 12.1], [77.0, 12.1], [77.0, 12.0]]]}}]}
    monkeypatch.setattr(config, "WARD_POLYGONS", square)
    monkeypatch.setattr(geo, "_POLY_WARDS", None)
    assert geo.ward_for(12.05, 77.05) == {"id": "196", "name": "Test Ward"}
    assert geo.ward_for(12.5, 77.5)["id"] in {w["id"] for w in config.WARDS}       # outside -> nearest centroid
    monkeypatch.setattr(geo, "_POLY_WARDS", None)
