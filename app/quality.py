"""Measured quality of the AI decisions, from what officers actually did (no labelled dataset needed).

Officer actions are ground truth: a category correction says the classifier was wrong, splitting an
auto-merged report says dedup was wrong, merging two tickets says dedup missed one, merging a held report
says the fake check was wrong. These numbers are what the thresholds in config.py should be tuned against.
"""
from __future__ import annotations

from statistics import median

from . import db


def report() -> dict:
    lab = db.q1("""SELECT COUNT(*) n, SUM(CASE WHEN ai_category = label THEN 1 ELSE 0 END) ok
                   FROM reports WHERE label_source = 'officer'""")
    shots = {r["label"]: r["n"] for r in db.q("SELECT label, COUNT(*) n FROM reports WHERE label IS NOT NULL "
                                               "AND img_emb_kind LIKE 'clip%' GROUP BY label")}
    auto = db.q1("SELECT COUNT(*) n FROM events WHERE kind = 'merged' AND actor = 'system'")["n"]
    split_auto = db.q1("SELECT COUNT(*) n FROM events WHERE kind = 'split_auto'")["n"]
    off_merge = db.q1("SELECT COUNT(*) n FROM events WHERE kind = 'merge_tickets' AND detail LIKE 'Merged into%'")["n"]
    likely = db.q1("SELECT COUNT(*) n FROM reports WHERE fake_verdict = 'likely_fake'")["n"]
    confirmed = db.q1("SELECT COUNT(*) n FROM reports WHERE officer_fake = 1")["n"]
    overturned = db.q1("SELECT COUNT(*) n FROM reports WHERE fake_verdict = 'likely_fake' AND counted = 1")["n"]
    res = db.q("SELECT created_at, resolved_at, sla_due_at FROM tickets WHERE status = 'resolved' "
               "AND simulated = 0 AND resolved_at IS NOT NULL")
    within = sum(1 for r in res if r["resolved_at"] <= r["sla_due_at"])
    hours = [(db.parse_iso(r["resolved_at"]) - db.parse_iso(r["created_at"])).total_seconds() / 3600 for r in res]
    pof = db.q1("""SELECT SUM(CASE WHEN closure_verified = 1 THEN 1 ELSE 0 END) v,
                          SUM(CASE WHEN closure_verified = 0 THEN 1 ELSE 0 END) f FROM tickets""")
    n = lab["n"] or 0
    return {
        "classification": {"labeled": n, "ai_correct": lab["ok"] or 0,
                           "accuracy": round((lab["ok"] or 0) / n, 3) if n else None, "fewshot_examples": shots},
        "dedup": {"auto_merges": auto, "split_after_merge": split_auto,
                  "false_merge_rate": round(split_auto / auto, 3) if auto else None, "officer_merges": off_merge},
        "fake": {"likely_fake": likely, "confirmed_fake": confirmed, "overturned": overturned},
        "sla": {"resolved": len(res), "within_sla": within, "rate": round(within / len(res), 3) if res else None,
                "median_hours": round(median(hours), 1) if hours else None},
        "proof_of_fix": {"verified": pof["v"] or 0, "forced": pof["f"] or 0},
        "officers": officers(),
    }


def officers() -> list[dict]:
    """Officer integrity: the AI checks officers too. Failed proof-of-fix attempts, requests to bypass the AI,
    supervisor denials and citizen disputes are counted per officer."""
    stats: dict[str, dict] = {}

    def row(name: str) -> dict:
        return stats.setdefault(name, {"name": name, "verified_closures": 0, "failed_attempts": 0, "force_requests": 0,
                                       "force_denied": 0, "reject_requests": 0, "reject_denied": 0, "disputed": 0})
    for e in db.q("SELECT actor, kind, detail FROM events WHERE actor LIKE 'officer:%'"):
        n = e["actor"].split(":", 1)[1]
        k = e["kind"]
        if k == "resolved" and (e["detail"] or "").startswith("Resolved, proof-of-fix verified"):
            row(n)["verified_closures"] += 1
        elif k == "fix_failed":
            row(n)["failed_attempts"] += 1
        elif k == "force_requested":
            row(n)["force_requests"] += 1
        elif k == "reject_requested":
            row(n)["reject_requests"] += 1
        elif k in ("force_denied", "reject_denied"):
            req = (e["detail"] or "").removeprefix("Denied request by ").split(":")[0].strip()
            if req:
                row(req)[k] += 1
    for t in db.q("SELECT closed_by, SUM(disputes) d FROM tickets WHERE closed_by IS NOT NULL GROUP BY closed_by"):
        if t["d"]:
            row(t["closed_by"])["disputed"] += t["d"]
    return sorted(stats.values(), key=lambda r: (-(r["failed_attempts"] + r["disputed"] + r["force_denied"]),
                                                  r["name"]))
