"""SIMULATED report history for demoing hotspot prediction (a new deployment has no history yet).

Every row is written with simulated=1: excluded from queues, maps and stats, and the hotspot API reports
how many simulated tickets it used. Delete with:  DELETE FROM tickets WHERE simulated = 1
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone

from . import config, db
from .geo import ward_for


def _offset(lat: float, lng: float, n_m: float, e_m: float) -> tuple[float, float]:
    return lat + n_m / 111_320, lng + e_m / (111_320 * math.cos(math.radians(lat)))


def simulate(lat: float, lng: float, years: int = 2, seed: int = 7) -> int:
    rnd = random.Random(seed)
    now = datetime.now(timezone.utc)
    rows = []
    # flood-prone spots: underpasses / low roads that flood most monsoons (Jun-Sep, some Oct)
    flood_spots = [_offset(lat, lng, rnd.uniform(-1500, 1500), rnd.uniform(-1500, 1500)) for _ in range(5)]
    for y in range(1, years + 1):
        for k, (la, ln) in enumerate(flood_spots):
            for _ in range(rnd.randint(2, 4) if k < 3 else rnd.randint(0, 2)):
                month = rnd.choice([6, 7, 8, 8, 9, 9, 10])
                when = datetime(now.year - y, month, rnd.randint(1, 28), rnd.randint(6, 20), tzinfo=timezone.utc)
                rows.append(("waterlogging", *_offset(la, ln, rnd.uniform(-40, 40), rnd.uniform(-40, 40)), when,
                             rnd.randint(3, 25)))
    # potholes: more after rains, a few recurring stretches
    pot_spots = [_offset(lat, lng, rnd.uniform(-1500, 1500), rnd.uniform(-1500, 1500)) for _ in range(8)]
    for _ in range(40 * years):
        la, ln = rnd.choice(pot_spots)
        month = rnd.choice([6, 7, 8, 9, 10, 11, 1, 3])
        when = now - timedelta(days=rnd.randint(30, 365 * years))
        when = when.replace(month=month, day=min(when.day, 28))
        rows.append(("pothole", *_offset(la, ln, rnd.uniform(-60, 60), rnd.uniform(-60, 60)), when, rnd.randint(1, 6)))
    # garbage: year-round black spots
    for _ in range(25 * years):
        la, ln = _offset(lat, lng, rnd.gauss(0, 900), rnd.gauss(0, 900))
        rows.append(("garbage", la, ln, now - timedelta(days=rnd.randint(10, 365 * years)), rnd.randint(1, 4)))

    with db.tx() as c:
        for cat, la, ln, when, n in rows:
            when = min(when, now - timedelta(days=1))
            created = when.strftime("%Y-%m-%dT%H:%M:%SZ")
            resolved = (when + timedelta(hours=rnd.randint(4, 96))).strftime("%Y-%m-%dT%H:%M:%SZ")
            due = (when + timedelta(hours=config.CATEGORIES[cat]["sla_h"])).strftime("%Y-%m-%dT%H:%M:%SZ")
            c.execute("""INSERT INTO tickets(category, severity, danger, status, lat, lng, anchor_lat, anchor_lng, ward,
                         report_count, created_at, updated_at, sla_due_at, resolved_at, simulated)
                         VALUES (?,?,0,'resolved',?,?,?,?,?,?,?,?,?,?,1)""",
                      (cat, config.CATEGORIES[cat]["base_sev"], la, ln, la, ln, ward_for(la, ln)["id"], n, created,
                       resolved, due, resolved))
    return len(rows)
