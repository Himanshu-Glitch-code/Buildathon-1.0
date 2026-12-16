"""Hotspot prediction from report history (stretch goal), e.g. waterlogging before the monsoon.

The city is split into ~150 m cells. For a target month, each past ticket adds
    w = recency * season * crowd
      recency = exp(-age_days / 730)                      (older history fades over ~2 years)
      season  = 1 + cos(2*pi*(ticket_month - target_month) / 12)  for monsoon-driven categories, else 1
      crowd   = 1 + 0.25 * log2(1 + reports)
plus 0.5 per *recurrence* (a new ticket in a cell where the same problem was already resolved: the fix did
not hold). Scores are smoothed over the 8 neighbouring cells (a flood-prone underpass affects its
surroundings). This is a transparent, explainable baseline: every hotspot comes with the history behind it.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timezone

from . import config, db

CELL_M = 150
SEASONAL = {"waterlogging", "fallen_tree", "pothole"}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def predict(category: str = "waterlogging", month: int | None = None, limit: int = 25) -> dict:
    now = datetime.now(timezone.utc)
    month = month or (now.month % 12) + 1
    where = "merged_into IS NULL AND NOT (status = 'rejected' AND COALESCE(reject_kind, '') IN ('fake', 'invalid'))"
    args: list = []
    if category != "all":
        where += " AND category = ?"
        args.append(category)
    rows = db.q(f"SELECT id, category, lat, lng, created_at, resolved_at, status, report_count, simulated "
                f"FROM tickets WHERE {where} AND hidden = 0 ORDER BY created_at", args)
    if not rows:
        return {"month": month, "category": category, "cell_m": CELL_M,
                "based_on": {"tickets": 0, "simulated": 0}, "hotspots": []}

    lat0 = sum(r["lat"] for r in rows) / len(rows)
    dlat = CELL_M / 111_320
    dlng = CELL_M / (111_320 * math.cos(math.radians(lat0)))
    cells: dict[tuple, dict] = defaultdict(lambda: {"score": 0.0, "tickets": 0, "recurrences": 0,
                                                    "cats": defaultdict(int), "months": defaultdict(int),
                                                    "last": None, "sim": 0, "resolved_before": defaultdict(list)})
    for r in rows:
        key = (math.floor(r["lat"] / dlat), math.floor(r["lng"] / dlng))
        c = cells[key]
        created = db.parse_iso(r["created_at"])
        age = max(0.0, (now - created).total_seconds() / 86400)
        season = 1 + math.cos(2 * math.pi * (created.month - month) / 12) if r["category"] in SEASONAL else 1.0
        w = math.exp(-age / 730) * season * (1 + 0.25 * math.log2(1 + max(1, r["report_count"])))
        # recurrence: same category came back after an earlier ticket here was resolved
        if any(res < r["created_at"] for res in c["resolved_before"][r["category"]]):
            c["recurrences"] += 1
        if r["resolved_at"]:
            c["resolved_before"][r["category"]].append(r["resolved_at"])
        c["score"] += w
        c["tickets"] += 1
        c["sim"] += r["simulated"]
        c["cats"][r["category"]] += 1
        c["months"][created.month] += 1
        c["last"] = max(c["last"] or r["created_at"], r["created_at"])

    raw = {k: c["score"] + 0.5 * c["recurrences"] for k, c in cells.items()}
    smooth = {k: v + 0.3 * sum(raw.get((k[0] + i, k[1] + j), 0) for i in (-1, 0, 1) for j in (-1, 0, 1)
                               if (i, j) != (0, 0)) for k, v in raw.items()}
    top = sorted(smooth.items(), key=lambda kv: -kv[1])[:limit]
    mx = top[0][1] if top else 1.0
    out = []
    for (i, j), sc in top:
        if sc < 0.3:
            continue
        c = cells[(i, j)]
        cat_txt = ", ".join(f"{n} {config.CATEGORIES[k]['label'].lower()}" for k, n in
                            sorted(c["cats"].items(), key=lambda kv: -kv[1]))
        top_m = sorted(c["months"].items(), key=lambda kv: -kv[1])[:3]
        reason = (f"{c['tickets']} past ticket{'s' if c['tickets'] != 1 else ''} ({cat_txt}), "
                  f"{'mostly ' if len(top_m) > 1 else ''}in {', '.join(MONTHS[m - 1] for m, _ in top_m)}")
        if c["recurrences"]:
            reason += f"; came back {c['recurrences']}x after being fixed"
        if c["sim"]:
            reason += f" ({c['sim']} simulated)"
        out.append({"lat": round((i + 0.5) * dlat, 6), "lng": round((j + 0.5) * dlng, 6), "score": round(sc, 2),
                    "level": "high" if sc >= 0.6 * mx else "medium" if sc >= 0.3 * mx else "low",
                    "tickets": c["tickets"], "recurrences": c["recurrences"], "categories": dict(c["cats"]),
                    "last_seen": c["last"], "reason": reason})
    return {"month": month, "category": category, "cell_m": CELL_M,
            "based_on": {"tickets": len(rows), "simulated": sum(r["simulated"] for r in rows)}, "hotspots": out}
