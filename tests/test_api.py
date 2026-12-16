from datetime import datetime, timedelta

from PIL import Image

from conftest import jpeg, offset, other_angle, report, scene

BASE = (12.9300, 77.5400)


def test_same_scene_other_angle_merges_even_30m_apart(client):
    a = scene(1)
    r1 = report(client, jpeg(a), *BASE, note="big pothole")
    r2 = report(client, jpeg(other_angle(a)), *offset(*BASE, 30, 0), note="pothole", reporter="u2")
    assert r2["dedup"]["decision"] == "merged" and r2["ticket_id"] == r1["ticket_id"]
    assert any("matched keypoints" in x for x in r2["dedup"]["reasons"])


def test_different_pothole_same_street_not_merged(client):
    base = offset(*BASE, 0, 400)
    r1 = report(client, jpeg(scene(10)), *base, note="pothole")
    r2 = report(client, jpeg(scene(11)), *offset(*base, 0, 35), note="pothole", reporter="u3")
    assert r2["ticket_id"] != r1["ticket_id"]
    assert r2["dedup"]["decision"] in ("new", "new_possible_duplicate")


def test_different_category_same_spot_never_merged(client):
    base = offset(*BASE, 0, 800)
    img = scene(20)
    r1 = report(client, jpeg(img), *base, note="pothole")
    r2 = report(client, jpeg(other_angle(img)), *offset(*base, 5, 0), note="garbage dump, kachra", reporter="u4")
    assert r2["category"] == "garbage" and r2["ticket_id"] != r1["ticket_id"]


def test_flood_area_reports_chain_into_one_ticket(client):
    base = offset(*BASE, 600, 0)
    img = scene(30)
    ids = set()
    for i, (n, e) in enumerate([(0, 0), (30, 10), (55, 20), (80, 25)]):     # ~85 m long underpass
        r = report(client, jpeg(other_angle(img, 0.04 + 0.01 * i)), *offset(*base, n, e),
                   note="underpass flooded, paani bhara", reporter=f"f{i}")
        ids.add(r["ticket_id"])
    assert len(ids) == 1
    t = client.get(f"/api/tickets/{ids.pop()}").json()["ticket"]
    assert t["report_count"] == 4


def test_danger_jumps_queue(client):
    r = report(client, jpeg(scene(40)), *offset(*BASE, -300, 0), note="manhole khula hai, dhakkan nahi")
    assert r["danger"] and r["severity"] == 5
    q = client.get("/api/tickets").json()["tickets"]
    assert q[0]["danger"] and q[0]["id"] == r["ticket_id"] or q[0]["danger"]
    first_safe = next(i for i, t in enumerate(q) if not t["danger"])
    assert all(t["danger"] for t in q[:first_safe])


def test_recycled_photo_far_away_is_likely_fake_and_hidden(client):
    img = jpeg(scene(50))
    report(client, img, *offset(*BASE, 900, 900), note="pothole", reporter="a")
    r = report(client, img, *offset(*BASE, 4000, 0), note="pothole", mode="upload", reporter="b")
    assert r["authenticity"]["verdict"] == "likely_fake"
    assert {f["code"] for f in r["authenticity"]["flags"]} >= {"reused_elsewhere", "no_exif"}
    pub = {t["id"] for t in client.get("/api/public/tickets?status=all").json()["tickets"]}
    assert r["ticket_id"] not in pub
    review = {t["id"] for t in client.get("/api/tickets?view=review&status=all").json()["tickets"]}
    assert r["ticket_id"] in review


def _exif(lat, lng, taken: datetime):
    ex = Image.Exif()
    ex[271], ex[272] = "Xiaomi", "Redmi Note 12"
    ex[306] = taken.strftime("%Y:%m:%d %H:%M:%S")
    ex.get_ifd(0x8769)[36867] = taken.strftime("%Y:%m:%d %H:%M:%S")
    dms = lambda x: (float(int(x)), float(int((x % 1) * 60)), round(((x * 60) % 1) * 60, 2))  # noqa: E731
    ex.get_ifd(0x8825).update({1: "N", 2: dms(lat), 3: "E", 4: dms(lng)})
    return ex


def test_exif_gps_far_and_old_photo_flagged(client):
    taken = datetime.now() - timedelta(days=40)
    b = jpeg(scene(60), exif=_exif(13.05, 77.60, taken))          # EXIF says ~15 km away, 40 days old
    r = report(client, b, *offset(*BASE, -900, 900), note="pothole", mode="upload", reporter="c")
    codes = {f["code"] for f in r["authenticity"]["flags"]}
    assert {"gps_mismatch", "old_photo"} <= codes and r["authenticity"]["verdict"] == "likely_fake"


def test_genuine_upload_with_matching_exif_is_ok(client):
    lat, lng = offset(*BASE, -1500, 0)
    b = jpeg(scene(61), exif=_exif(lat, lng, datetime.now() - timedelta(minutes=5)))
    r = report(client, b, lat, lng, note="pothole", mode="upload", reporter="d")
    assert r["authenticity"]["verdict"] == "ok", r["authenticity"]


def test_officer_workflow(client):
    r = report(client, jpeg(scene(70)), *offset(*BASE, -2000, 0), note="streetlight not working")
    tid = r["ticket_id"]
    assert client.post(f"/api/tickets/{tid}/status", json={"status": "rejected"}).status_code == 400
    assert client.post(f"/api/tickets/{tid}/status", json={"status": "resolved"}).status_code == 400
    assert client.post(f"/api/tickets/{tid}/status", json={"status": "in_progress", "actor": "Asha"}).json()["ticket"]["status"] == "in_progress"
    lat, lng = offset(*BASE, -2000, 0)
    tok = client.post("/api/capture/start").json()["token"]
    ok = client.post(f"/api/tickets/{tid}/resolve", data={"note": "bulb replaced", "lat": lat, "lng": lng + 0.0001,
                                                         "accuracy": 8, "capture_token": tok},
                     files={"photo": ("after.jpg", jpeg(other_angle(scene(70), 0.15)), "image/jpeg")})
    assert ok.status_code == 200, ok.text
    res = ok.json()["ticket"]
    assert res["status"] == "resolved" and res["after_url"] and res["closure_verified"] is True
    kinds = [e["kind"] for e in client.get(f"/api/tickets/{tid}").json()["events"]]
    assert kinds[0] == "created" and "resolved" in kinds


def test_merge_and_split(client):
    a = report(client, jpeg(scene(80)), *offset(*BASE, -2500, 0), note="garbage dump")
    b = report(client, jpeg(scene(81)), *offset(*BASE, -2500, 300), note="garbage dump", reporter="z")
    assert a["ticket_id"] != b["ticket_id"]
    m = client.post(f"/api/tickets/{b['ticket_id']}/merge", json={"into_ticket_id": a["ticket_id"]}).json()["ticket"]
    assert m["id"] == a["ticket_id"] and m["report_count"] == 2
    s = client.post(f"/api/reports/{b['report_id']}/split", json={}).json()["ticket"]
    assert s["id"] not in (a["ticket_id"], b["ticket_id"]) and s["report_count"] == 1


def test_bad_inputs(client):
    assert client.post("/api/reports", data={"lat": 0, "lng": 0},
                       files={"photo": ("a.jpg", jpeg(scene(1)), "image/jpeg")}).status_code == 400
    assert client.post("/api/reports", data={"lat": 12.9, "lng": 77.5},
                       files={"photo": ("a.jpg", b"nope", "image/jpeg")}).status_code == 400
