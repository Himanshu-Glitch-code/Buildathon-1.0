"""Citizen trust score (stretch goal).

Beta-Bernoulli estimate per anonymous device id:
    trust = (a + confirmed) / (a + b + confirmed + w * fakes),   prior a=2, b=1 -> a new device starts at 0.67
confirmed = counted reports in tickets an officer acted on (acknowledged / in progress / resolved)
fakes     = reports held as likely fake (and not overturned) + reports in tickets an officer rejected as fake
Effects: a low-trust device gets extra fake-risk points; every ticket's crowd size is the trust-weighted
number of DISTINCT devices (ten reports from one phone count once, a trusted device counts up to 1.5); and the
most trusted reporter adds up to +40 priority (a low-trust one subtracts up to 40).
"""
from __future__ import annotations

import sqlite3

from . import config, db


def stats(reporter_id: str | None, c: sqlite3.Connection | None = None) -> dict:
    a, b = config.TRUST_PRIOR
    if not reporter_id:
        return {"score": round(a / (a + b), 2), "confirmed": 0, "fakes": 0, "reports": 0, "level": "new"}
    con = c or db.conn()
    r = con.execute(
        """SELECT COUNT(*) AS n,
                  SUM(CASE WHEN r.counted = 1 AND r.officer_fake = 0
                            AND t.status IN ('acknowledged','in_progress','resolved') THEN 1 ELSE 0 END) AS ok,
                  SUM(CASE WHEN r.officer_fake = 1 OR (r.fake_verdict = 'likely_fake' AND r.counted = 0)
                           THEN 1 ELSE 0 END) AS fake
           FROM reports r JOIN tickets t ON t.id = r.ticket_id WHERE r.reporter_id = ?""", (reporter_id,)).fetchone()
    n, ok, fake = r["n"] or 0, r["ok"] or 0, r["fake"] or 0
    score = (a + ok) / (a + b + ok + config.TRUST_FAKE_WEIGHT * fake)
    level = "new" if ok + fake == 0 else "low" if score < 0.35 else "trusted" if score >= 0.8 and ok >= 3 else "normal"
    return {"score": round(score, 3), "confirmed": ok, "fakes": fake, "reports": n, "level": level}


def prior_mean() -> float:
    a, b = config.TRUST_PRIOR
    return a / (a + b)


def crowd(c: sqlite3.Connection, ticket_id: int) -> dict:
    """Trust-weighted crowd of a ticket. Each DISTINCT device counts trust / prior (a new device = 1.0,
    a trusted one up to 1.5, a low-trust one ~0.3), so trusted citizens raise a ticket's priority."""
    rows = c.execute("SELECT id, reporter_id FROM reports WHERE ticket_id=? AND counted=1", (ticket_id,)).fetchall()
    seen: set[str] = set()
    total, best, trusted = 0.0, None, 0
    for r in rows:
        rid = r["reporter_id"]
        if rid:
            if rid in seen:
                continue
            seen.add(rid)
        st = stats(rid, c)
        total += min(config.TRUST_MAX_WEIGHT, st["score"] / prior_mean())
        best = st["score"] if best is None else max(best, st["score"])
        trusted += st["level"] == "trusted"
    return {"weighted": round(total, 2), "best": best, "trusted": trusted}


def weighted_count(c: sqlite3.Connection, ticket_id: int) -> float:
    return crowd(c, ticket_id)["weighted"]
