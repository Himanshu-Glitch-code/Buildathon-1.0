"""Priority list + white->red density heatmap."""
from app import heatmap
from conftest import jpeg, offset, other_angle, report, scene

BASE = (12.9000, 77.4000)


def test_gradient_white_to_red():
    assert heatmap.color(0) == "#ffffff" and heatmap.color(1) == "#a50f15"
    r, g, b = (int(heatmap.color(0.5)[i:i + 2], 16) for i in (1, 3, 5))
    assert r > g and r > b                                    # mid-way is clearly red-ish
    greens = [int(heatmap.color(t / 10)[3:5], 16) for t in range(11)]
    assert greens == sorted(greens, reverse=True)             # monotonically less white


def test_heatmap_counts_density_and_colours(client):
    img = scene(300)
    for k in range(5):                                        # 5 reports of one flood, ~same cell
        report(client, jpeg(other_angle(img, 0.04 + 0.01 * k)), *offset(*BASE, 10 * k, 5), note="flooded underpass",
               reporter=f"h{k}")
    report(client, jpeg(scene(301)), *offset(*BASE, 0, 900), note="garbage dump", reporter="h9")   # another cell
    h = client.get("/api/heatmap", params={"cell_m": 200, "scope": "active", "metric": "reports"}).json()
    near = [c for c in h["cells"] if abs(c["lat"] - BASE[0]) < 0.003 and abs(c["lng"] - BASE[1]) < 0.012]
    assert sum(c["count"] for c in near) == 6 and h["max"] >= 5
    top = max(near, key=lambda c: c["count"])
    assert top["color"] != "#ffffff" and top["density_km2"] == round(top["count"] / 0.04, 1)
    assert h["legend"][0]["color"] == "#ffffff" and h["legend"][-1]["value"] == h["max"]
    t = client.get("/api/heatmap", params={"metric": "tickets", "cell_m": 500}).json()
    assert all(c["count"] == c["tickets"] for c in t["cells"])
    assert client.get("/api/heatmap", params={"scope": "nope"}).status_code == 400


def test_priority_list_ranked_with_parts_and_colours(client):
    report(client, jpeg(scene(310)), *offset(*BASE, -800, 0), note="manhole khula hai, dhakkan nahi", reporter="d1")
    p = client.get("/api/priority", params={"limit": 50}).json()
    ts = p["tickets"]
    assert [t["queue_rank"] for t in ts] == list(range(1, len(ts) + 1))
    assert ts[0]["danger"] and ts[0]["priority_color"] == "#a50f15"
    assert all(abs(sum(t["priority_parts"].values()) - t["priority"]) < 1 for t in ts)
    pr = [t["priority"] for t in ts if not t["danger"]]
    assert pr == sorted(pr, reverse=True)
    inten = [t["priority_intensity"] for t in ts if not t["danger"]]
    assert inten == sorted(inten, reverse=True)               # lower in the list -> whiter
    assert "severity" in ts[0]["why"] and "formula" in p
