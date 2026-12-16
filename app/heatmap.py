"""Density heatmap + priority list, coloured on one white (low) -> red (high) gradient.

Heatmap: reports (or tickets) are binned into square cells of `cell_m` metres. Each cell carries its count
(printed on the map), its density per km² and a colour. Colour is linear in density: intensity = count / max,
so white = the emptiest occupied cells, darkest red = the densest cell (the legend is evenly spaced).
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from . import config, db, tickets

# ColorBrewer "Reds", starting at pure white
GRADIENT = [(0.0, "#ffffff"), (1 / 6, "#fee0d2"), (2 / 6, "#fcbba1"), (3 / 6, "#fc9272"),
            (4 / 6, "#fb6a4a"), (5 / 6, "#de2d26"), (1.0, "#a50f15")]


def _rgb(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def color(t: float) -> str:
    """Interpolate the white->red gradient at t in [0, 1]."""
    t = max(0.0, min(1.0, float(t)))
    for (t0, c0), (t1, c1) in zip(GRADIENT, GRADIENT[1:]):
        if t <= t1:
            f = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
            a, b = _rgb(c0), _rgb(c1)
            return "#%02x%02x%02x" % tuple(round(x + (y - x) * f) for x, y in zip(a, b))
    return GRADIENT[-1][1]


def gradient_meta() -> list[dict]:
    return [{"t": round(t, 4), "color": c} for t, c in GRADIENT]


# ------------------------------------------------------------------ heatmap
def heatmap(cell_m: int = 200, scope: str = "active", metric: str = "reports", category: str = "all") -> dict:
    cell_m = int(max(50, min(1000, cell_m)))
    where = ["t.simulated = 0", "t.merged_into IS NULL", "t.hidden = 0", "t.status != 'rejected'"]
    args: list = []
    if scope == "active":
        where.append(f"t.status IN ({','.join('?' * len(config.ACTIVE_STATUSES))})")
        args += list(config.ACTIVE_STATUSES)
    elif scope in ("7d", "30d"):
        since = datetime.now(timezone.utc) - timedelta(days=7 if scope == "7d" else 30)
        where.append(("r" if metric == "reports" else "t") + ".created_at >= ?")
        args.append(since.strftime("%Y-%m-%dT%H:%M:%SZ"))
    if category != "all":
        where.append("t.category = ?")
        args.append(category)

    if metric == "tickets":
        rows = db.q(f"""SELECT t.id AS tid, t.lat, t.lng, t.category, t.danger, t.report_count AS n
                        FROM tickets t WHERE {' AND '.join(where)}""", args)
    else:
        rows = db.q(f"""SELECT r.ticket_id AS tid, r.lat, r.lng, t.category, t.danger, 1 AS n
                        FROM reports r JOIN tickets t ON t.id = r.ticket_id
                        WHERE r.counted = 1 AND {' AND '.join(where)}""", args)

    lat0 = config.MAP_CENTER["lat"]                     # fixed reference -> a stable grid between requests
    dlat = cell_m / 111_320
    dlng = cell_m / (111_320 * math.cos(math.radians(lat0)))
    bins: dict[tuple, dict] = defaultdict(lambda: {"count": 0, "reports": 0, "tickets": set(), "danger": set(),
                                                   "cats": Counter()})
    for r in rows:
        key = (math.floor(r["lat"] / dlat), math.floor(r["lng"] / dlng))
        b = bins[key]
        b["count"] += 1
        b["reports"] += r["n"]
        b["tickets"].add(r["tid"])
        if r["danger"]:
            b["danger"].add(r["tid"])
        b["cats"][r["category"]] += 1

    mx = max((b["count"] for b in bins.values()), default=0)
    area = (cell_m / 1000) ** 2
    cells = []
    for (i, j), b in sorted(bins.items(), key=lambda kv: -kv[1]["count"]):
        inten = b["count"] / mx if mx else 0.0
        s, w = i * dlat, j * dlng
        cells.append({"lat": round(s + dlat / 2, 6), "lng": round(w + dlng / 2, 6),
                      "bounds": [[round(s, 6), round(w, 6)], [round(s + dlat, 6), round(w + dlng, 6)]],
                      "count": b["count"], "reports": b["reports"], "tickets": len(b["tickets"]),
                      "danger": len(b["danger"]), "density_km2": round(b["count"] / area, 1),
                      "intensity": round(inten, 3), "color": color(inten),
                      "top_category": b["cats"].most_common(1)[0][0]})
    legend = []
    if mx:
        for t, _c in GRADIENT:
            v = round(mx * t, 1) if mx < 6 else round(mx * t)
            if not legend or v != legend[-1]["value"]:
                legend.append({"value": v, "color": color(t)})
    return {"cell_m": cell_m, "scope": scope, "metric": metric, "category": category, "max": mx,
            "total": sum(b["count"] for b in bins.values()), "cell_area_km2": round(area, 4),
            "cells": cells, "legend": legend}


# ------------------------------------------------------------------ priority list
FORMULA = ("1000 x danger + 100 x severity + 30 x log2(1 + trust-weighted reports) + 50 x share of SLA used "
           "(capped at 1.5) + 120 x (most trusted reporter's trust - 0.67), within +-40")


def _why(t: dict, parts: dict) -> str:
    bits = ["Danger to life"] if t["danger"] else []
    bits.append(f"severity {t['severity']}")
    n = t["report_count"]
    w = t.get("weighted_reports")
    bits.append(f"{n} report{'s' if n != 1 else ''}" + (f" ({w:.1f} weighted)" if w and abs(w - n) >= 0.25 * n
                                                         and n >= 2 else ""))
    bt = t.get("best_trust")
    if bt is not None and parts.get("trust", 0) >= 10:
        bits.append(f"trusted reporter {bt:.0%}" + (f" (+{parts['trust']:.0f})"))
    elif bt is not None and parts.get("trust", 0) <= -10:
        bits.append(f"low-trust reporters ({parts['trust']:.0f})")
    if t["sla_breached"]:
        bits.append(f"SLA breached {abs(t['sla_remaining_s']) // 3600}h {abs(t['sla_remaining_s']) % 3600 // 60:02d}m ago")
    else:
        used = parts["sla"] / 50
        bits.append(f"{used:.0%} of {t['sla_hours']:g} h SLA used")
    return " · ".join(bits)


def priority_list(limit: int = 20, ward: str | None = None, category: str = "all") -> dict:
    items = tickets.list_tickets(status="active", ward=ward, public=True)
    if category != "all":
        items = [t for t in items if t["category"] == category]
    items = items[: max(1, min(100, limit))]
    rows = {r["id"]: r for r in db.q(f"SELECT * FROM tickets WHERE id IN ({','.join('?' * len(items))})",
                                     [t["id"] for t in items])} if items else {}
    now = datetime.now(timezone.utc)
    n_safe = sum(1 for t in items if not t["danger"])
    safe_i = 0
    out = []
    for rank, t in enumerate(items, 1):
        parts = tickets.priority_parts(rows[t["id"]], now)
        if t["danger"]:
            inten = 1.0
        else:                                  # by position among non-danger tickets: next in line = red
            inten = 0.9 * (1 - safe_i / (n_safe - 1)) if n_safe > 1 else 0.9
            safe_i += 1
        out.append(t | {"queue_rank": rank, "priority_parts": {k: round(v, 1) for k, v in parts.items()},
                        "priority_intensity": round(inten, 3), "priority_color": color(inten),
                        "why": _why(t, parts)})
    return {"formula": FORMULA, "max_priority": max((t["priority"] for t in out), default=0), "tickets": out}
