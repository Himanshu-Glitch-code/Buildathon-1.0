"""Geometry helpers: distances, bounding boxes, ward lookup."""
from __future__ import annotations

import math

from .config import WARDS

EARTH_R = 6_371_000.0


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(min(1.0, a)))


def bbox(lat: float, lng: float, radius_m: float) -> tuple[float, float, float, float]:
    """Lat/lng box that contains the circle. Used as an indexed SQL pre-filter before exact haversine."""
    dlat = math.degrees(radius_m / EARTH_R)
    dlng = math.degrees(radius_m / (EARTH_R * max(0.01, math.cos(math.radians(lat)))))
    return lat - dlat, lat + dlat, lng - dlng, lng + dlng


def _ring_contains(ring: list, lng: float, lat: float) -> bool:
    """Ray casting on one polygon ring of [lng, lat] points (GeoJSON order)."""
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat) and lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def _poly_contains(coords: list, lng: float, lat: float) -> bool:
    """GeoJSON Polygon coords: outer ring then holes."""
    return _ring_contains(coords[0], lng, lat) and not any(_ring_contains(h, lng, lat) for h in coords[1:])


def _prop(props: dict, *keys: str, default=None):
    for k in keys:
        if props.get(k) not in (None, ""):
            return props[k]
    return default


_POLY_WARDS: list[dict] | None = None


def _polygon_wards() -> list[dict]:
    """Load wards.geojson once (e.g. BBMP ward boundaries) into {id, name, polys, bbox}."""
    global _POLY_WARDS
    if _POLY_WARDS is None:
        from .config import WARD_POLYGONS
        out = []
        for i, f in enumerate((WARD_POLYGONS or {}).get("features", [])):
            g, props = f.get("geometry") or {}, f.get("properties") or {}
            polys = [g["coordinates"]] if g.get("type") == "Polygon" else g.get("coordinates", []) \
                if g.get("type") == "MultiPolygon" else []
            if not polys:
                continue
            pts = [p for poly in polys for p in poly[0]]
            out.append({"id": str(_prop(props, "id", "ward_id", "WARD_NO", "ward_no", "KGISWardNo", default=i + 1)),
                        "name": str(_prop(props, "name", "WARD_NAME", "ward_name", "KGISWardName", default=f"Ward {i + 1}")),
                        "polys": polys,
                        "bbox": (min(p[0] for p in pts), max(p[0] for p in pts), min(p[1] for p in pts), max(p[1] for p in pts))})
        _POLY_WARDS = out
    return _POLY_WARDS


def ward_for(lat: float, lng: float) -> dict:
    """Ward containing the point (wards.geojson, point-in-polygon); else the nearest ward centroid."""
    for w in _polygon_wards():
        x0, x1, y0, y1 = w["bbox"]
        if x0 <= lng <= x1 and y0 <= lat <= y1 and any(_poly_contains(p, lng, lat) for p in w["polys"]):
            return {"id": w["id"], "name": w["name"]}
    return min(WARDS, key=lambda w: haversine_m(lat, lng, w["lat"], w["lng"]))


def valid_latlng(lat: float, lng: float) -> bool:
    return -90 <= lat <= 90 and -180 <= lng <= 180 and not (lat == 0 and lng == 0)


def all_wards() -> list[dict]:
    pw = _polygon_wards()
    if not pw:
        return WARDS
    return [{"id": w["id"], "name": w["name"], "lat": (w["bbox"][2] + w["bbox"][3]) / 2,
             "lng": (w["bbox"][0] + w["bbox"][1]) / 2} for w in pw]
