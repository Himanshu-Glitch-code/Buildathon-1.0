import numpy as np

from app import geo
from app.ai import depth3d, lexicon, speech


def test_haversine_one_degree_latitude():
    assert abs(geo.haversine_m(12.0, 77.0, 13.0, 77.0) - 111_195) < 50


def test_bbox_contains_circle():
    la0, la1, ln0, ln1 = geo.bbox(12.93, 77.54, 50)
    assert geo.haversine_m(12.93, 77.54, la1, 77.54) >= 49.9
    assert geo.haversine_m(12.93, 77.54, 12.93, ln1) >= 49.9


def test_lexicon_word_boundaries_and_languages():
    assert "pothole" not in lexicon.scan("near the hospital")["categories"]
    assert "pothole" in lexicon.scan("सड़क पर गहरा गड्ढा")["categories"]
    assert "waterlogging" in lexicon.scan("underpass mein ghutno tak paani")["categories"]
    s = lexicon.scan("Bijli ka taar gira, sparking ho rahi hai")
    assert "live_wire" in s["categories"] and s["danger"]


def test_script_language():
    assert speech.script_language("ಬೀದಿ ದೀಪ ಕೆಲಸ ಮಾಡುತ್ತಿಲ್ಲ") == "kn"
    assert speech.script_language("बड़ा गड्ढा, bike slipped") == "hi"
    assert speech.script_language("big pothole") == "en"


def _road_disparity(hole_depth_m: float):
    H, W = 378, 504
    v, u = np.mgrid[0:H, 0:W].astype(np.float32)
    u, v = u / W, v / H
    Z = 2.0 / (0.3 + 1.2 * v)                                   # tilted camera: road nearer at the bottom
    Z = Z + hole_depth_m * np.exp(-(((u - 0.5) / 0.12) ** 2 + ((v - 0.6) / 0.08) ** 2))
    d = 1 / Z
    d[: int(0.15 * H)] = 0.05                                   # sky / far buildings at the top
    return d + np.random.default_rng(1).normal(0, 0.004, d.shape)


def test_depth_finds_pothole_below_road_plane():
    r = depth3d.analyze(_road_disparity(0.15))
    s = r["summary"]
    assert s["reliable"] and s["depth_band"] != "none"
    x0, y0, x1, y1 = s["bbox"]
    assert x0 < 0.5 < x1 and y0 < 0.6 < y1                       # found where the hole is
    assert len(r["grids"]["relief"]) == r["grids"]["grid_w"] * r["grids"]["grid_h"]


def test_depth_flat_road_has_no_pothole():
    assert depth3d.analyze(_road_disparity(0.0))["summary"]["depth_band"] == "none"


def test_deeper_hole_scores_deeper():
    a = depth3d.analyze(_road_disparity(0.08))["summary"]["depression_index"]
    b = depth3d.analyze(_road_disparity(0.25))["summary"]["depression_index"]
    assert b > a
