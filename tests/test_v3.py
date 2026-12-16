"""v3: multi-view 3D from several angles, the AI applied to ward officers, trusted citizens prioritised."""
from datetime import datetime, timedelta

import numpy as np
from PIL import Image

from conftest import as_role, jpeg, live_fix, offset, other_angle, report, scene

BASE = (12.8500, 77.7000)


# ------------------------------------------------------------------ multi-view 3D
def _views(n, seed=1, wrong=False):
    from synth3d import citizen_cameras, fake_disparity, make_texture, render

    from app.ai import multiview as mv
    tex = make_texture(0)
    out = []
    for i, (p, tg) in enumerate(citizen_cameras(n, seed)):
        img, Z, _ = render(tex, p, tg)
        out.append((mv.View(report_id=100 + i, img=img, K=mv.intrinsics(1024, 768), disp=fake_disparity(Z, i)), Z))
    if wrong:
        img, Z, _ = render(make_texture(9), (1.8, 0.2, 1.4), (0, 0, 0))
        out.append((mv.View(report_id=999, img=img, K=mv.intrinsics(1024, 768), disp=fake_disparity(Z, 99)), Z))
    return out


def test_multiview_measures_known_pothole_and_rejects_wrong_photo():
    from app.ai import multiview as mv
    r = mv.reconstruct([v for v, _ in _views(5, wrong=True)])
    assert r["status"] == "done" and r["views_used"] == 5
    assert [x["report_id"] for x in r["rejected_views"]] == [999]          # a photo of somewhere else
    assert abs(r["depth_cm"]["max"] - 10.0) < 1.5                           # true hole: 10 cm deep
    assert abs(r["area_m2"]["value"] - 0.385) < 0.08                        # true area 0.385 m2
    assert abs(r["volume_l"]["value"] - 19.2) < 4                           # true volume 19.2 L
    assert r["confidence"] == "high" and r["spread_cm"] < 1.5               # the angles agree
    pl = r["_payload"]
    assert len(pl["points"]) == 3 * len(pl["colors"]) // 3 and sum(pl["hole"]) > 100 and len(pl["cameras"]) == 5


def test_multiview_needs_two_photos():
    from app.ai import multiview as mv
    assert mv.reconstruct([v for v, _ in _views(1)])["status"] == "insufficient"


def test_multiview_end_to_end_through_the_api(client):
    from synth3d import fake_disparity

    from app import config, pipeline
    vs = _views(4, seed=1)
    ids = []
    for i, (v, Z) in enumerate(vs):
        r = report(client, jpeg(v.img), *offset(*BASE, 1.5 * i, 0), note="pothole", reporter=f"mv{i}")
        ids.append((r, Z))
        np.save(config.DEPTH_DIR / f"r{r['report_id']}_disp.npy", fake_disparity(Z, i).astype(np.float16))
    tids = {r["ticket_id"] for r, _ in ids}
    assert len(tids) == 1, "four photos of one pothole should be one ticket"
    tid = tids.pop()
    pipeline.run_mv3d_job(tid)
    t = client.get(f"/api/tickets/{tid}").json()
    mv = t["ticket"]["mv3d"]
    assert mv["status"] == "done" and mv["views_used"] == 4 and abs(mv["depth_cm"]["max"] - 10) < 2
    assert all(rep["mv3d"]["status"] == "registered" for rep in t["reports"])
    from fastapi.testclient import TestClient

    from app.main import app
    anon = TestClient(app)                                                    # public: citizens can view it
    m = anon.get(f"/api/tickets/{tid}/mv3d").json()
    assert len(m["cameras"]) == 4 and len(m["points"]) > 3000
    assert anon.get(f"/api/public/tickets/{tid}").json()["ticket"]["mv3d"]["views_used"] == 4


# ------------------------------------------------------------------ the AI checks the ward officer too
def _exif_old_far(lat, lng):
    ex = Image.Exif()
    ex[271], ex[272] = "Samsung", "A14"
    taken = (datetime.now() - timedelta(days=60)).strftime("%Y:%m:%d %H:%M:%S")
    ex[306] = taken
    ex.get_ifd(0x8769)[36867] = taken
    dms = lambda x: (float(int(x)), float(int((x % 1) * 60)), round(((x * 60) % 1) * 60, 2))  # noqa: E731
    ex.get_ifd(0x8825).update({1: "N", 2: dms(lat), 3: "E", 4: dms(lng)})
    return ex


def test_officer_gallery_or_old_photo_cannot_close(client):
    img = scene(400)
    r = report(client, jpeg(img), *offset(*BASE, 300, 0), note="pothole")
    tid = r["ticket_id"]
    lat, lng = offset(*BASE, 300, 0)
    # a random old photo from the gallery, EXIF GPS 20 km away, no capture token
    old = jpeg(other_angle(img, 0.15), exif=_exif_old_far(13.05, 77.90))
    res = client.post(f"/api/tickets/{tid}/resolve", data={"lat": lat, "lng": lng, "accuracy": 8},
                      files={"photo": ("a.jpg", old, "image/jpeg")})
    assert res.status_code == 409
    c = {x["code"]: x for x in res.json()["verification"]["checks"]}
    assert c["live_capture"]["status"] == "fail" and c["authenticity"]["status"] == "fail"
    assert "km from the reported location" in c["authenticity"]["msg"] or "days ago" in c["authenticity"]["msg"]


def test_officer_cannot_reuse_another_tickets_photo_or_a_poor_gps_fix(client):
    a = scene(410)
    r1 = report(client, jpeg(a), *offset(*BASE, 600, 0), note="pothole")
    r2 = report(client, jpeg(scene(411)), *offset(*BASE, 600, 900), note="pothole", reporter="other")
    lat, lng = offset(*BASE, 600, 900)
    reuse = live_fix(client, r2["ticket_id"], jpeg(a), lat, lng)            # photo of ticket 1 used for ticket 2
    c = {x["code"]: x["status"] for x in reuse.json()["verification"]["checks"]}
    assert reuse.status_code == 409 and c["not_same_photo"] == "fail"
    vague = live_fix(client, r1["ticket_id"], jpeg(other_angle(a, 0.15)), *offset(*BASE, 600, 0), acc=400)
    assert {x["code"]: x["status"] for x in vague.json()["verification"]["checks"]}["gps_accuracy"] == "fail"


def test_rejecting_a_genuine_ticket_needs_a_supervisor(client):
    img = scene(420)
    for k in range(3):                                                     # 3 independent citizens
        r = report(client, jpeg(other_angle(img, 0.04 + 0.01 * k)), *offset(*BASE, 900 + 3 * k, 0),
                   note="garbage dump", reporter=f"g{k}")
    tid = r["ticket_id"]
    res = client.post(f"/api/tickets/{tid}/status", json={"status": "rejected", "note": "not our job",
                                                         "reject_kind": "fake"})
    assert res.status_code == 202 and "independent citizens" in res.json()["pending"]["ai_says"]
    assert client.get(f"/api/tickets/{tid}").json()["ticket"]["status"] == "open"
    h, _ = as_role(client, "SE Rao", "9999")
    d = client.post(f"/api/tickets/{tid}/approve", json={"approve": False, "note": "it's real"}, headers=h).json()
    assert d["ticket"]["status"] == "open" and d["ticket"]["pending_action"] is None
    # a single, unremarkable report can still be rejected directly
    lone = report(client, jpeg(scene(421)), *offset(*BASE, 1300, 0), note="garbage dump", reporter="lone")
    assert client.post(f"/api/tickets/{lone['ticket_id']}/status",
                       json={"status": "rejected", "note": "duplicate of a private complaint"}).status_code == 200
    q = client.get("/api/quality").json()["officers"]
    me = next(o for o in q if o["name"] == "Asha")
    assert me["reject_requests"] >= 1 and me["reject_denied"] >= 1


def test_citizen_can_dispute_a_closure(client):
    img = scene(430)
    r = report(client, jpeg(img), *offset(*BASE, 1600, 0), note="streetlight not working", reporter="citizen-x")
    tid = r["ticket_id"]
    ok = live_fix(client, tid, jpeg(other_angle(img, 0.15)), *offset(*BASE, 1600, 0))
    assert ok.status_code == 200
    from fastapi.testclient import TestClient

    from app.main import app
    anon = TestClient(app)
    mine = anon.get("/api/my/reports", params={"reporter_id": "citizen-x"}).json()
    item = next(x for x in mine["reports"] if x["ticket_id"] == tid)
    assert item["can_dispute"] and item["closure_verified"] is True
    assert anon.post(f"/api/tickets/{tid}/dispute", json={"reporter_id": "someone-else"}).status_code == 403
    d = anon.post(f"/api/tickets/{tid}/dispute", json={"reporter_id": "citizen-x", "note": "still dark at night"})
    assert d.status_code == 200 and d.json()["ticket"]["status"] == "open" and d.json()["ticket"]["disputes"] == 1
    assert anon.post(f"/api/tickets/{tid}/dispute", json={"reporter_id": "citizen-x"}).status_code == 400
    q = client.get("/api/quality").json()["officers"]
    assert next(o for o in q if o["name"] == "Asha")["disputed"] >= 1


# ------------------------------------------------------------------ trusted citizens first
def test_trusted_citizen_gets_higher_priority(client):
    vet = "veteran-citizen"
    for k in range(4):                                  # 4 earlier genuine reports that officers acted on
        r = report(client, jpeg(scene(440 + k)), *offset(*BASE, -500, 400 * k), note="garbage dump", reporter=vet)
        client.post(f"/api/tickets/{r['ticket_id']}/status", json={"status": "acknowledged"})
    a = report(client, jpeg(scene(450)), *offset(*BASE, -1500, 0), note="garbage dump", reporter=vet)
    b = report(client, jpeg(scene(451)), *offset(*BASE, -1500, 800), note="garbage dump", reporter="first-timer")
    pri = {t["id"]: t for t in client.get("/api/priority", params={"limit": 100}).json()["tickets"]}
    ta, tb = pri[a["ticket_id"]], pri[b["ticket_id"]]
    assert ta["priority_parts"]["trust"] > 0 and tb["priority_parts"]["trust"] == 0
    assert ta["priority"] > tb["priority"] and ta["queue_rank"] < tb["queue_rank"]
    assert "trusted reporter" in ta["why"] and ta["weighted_reports"] > 1.0
