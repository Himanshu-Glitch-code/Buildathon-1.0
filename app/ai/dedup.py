"""De-duplication: decide whether a new report is the same issue as an open ticket.

Candidates: open tickets of the same category within the category radius (+ GPS accuracy slack),
found with an indexed lat/lng bounding box and exact haversine.

Evidence per candidate (all shown to the officer as reasons):
  geo   1 - distance / radius
  vis   image-embedding cosine (CLIP), best over the ticket's reports
  geom  ORB keypoints + RANSAC fundamental-matrix inliers: proves "same physical scene" from another angle
  txt   note-embedding cosine (only when both notes exist)
geom and txt are positive-only evidence: no feature match does NOT prove a different issue
(angles, water, night), so they only join the weighted average when present.

Rules that protect "two different issues on the same street":
  * different category -> never merged
  * point issues (pothole, manhole, wire, light) never drift: distance is measured to the ticket's anchor
  * point issues further than POINT_FAR_M apart need geometric proof, else at most "possible duplicate"
  * area issues (flooding, garbage) may chain: distance is to the nearest member report
"""
from __future__ import annotations

import threading
from collections import OrderedDict

import cv2
import numpy as np

from .. import config, db
from ..geo import bbox, haversine_m
from . import depth3d, embed

_orb = cv2.ORB_create(nfeatures=1500)
_matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
_feat_cache: "OrderedDict[int, tuple]" = OrderedDict()
_feat_lock = threading.Lock()


def orb_features(gray: np.ndarray) -> tuple:
    h, w = gray.shape[:2]
    s = 640 / max(h, w)
    if s < 1:
        gray = cv2.resize(gray, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    kps, des = _orb.detectAndCompute(gray, None)
    return np.float32([k.pt for k in kps]) if kps else np.zeros((0, 2), np.float32), des


def _features_for_report(report_id: int, photo_path: str) -> tuple:
    with _feat_lock:
        if report_id in _feat_cache:
            _feat_cache.move_to_end(report_id)
            return _feat_cache[report_id]
    gray = depth3d.imread(config.MEDIA_DIR / photo_path, cv2.IMREAD_GRAYSCALE)
    feats = orb_features(gray) if gray is not None else (np.zeros((0, 2), np.float32), None)
    with _feat_lock:
        _feat_cache[report_id] = feats
        if len(_feat_cache) > 256:
            _feat_cache.popitem(last=False)
    return feats


def geometric_inliers(fa: tuple, fb: tuple) -> int:
    """Number of keypoint matches consistent with one rigid 3D scene seen from two viewpoints."""
    pa, da = fa
    pb, dbs = fb
    if da is None or dbs is None or len(da) < 20 or len(dbs) < 20:
        return 0
    pairs = _matcher.knnMatch(da, dbs, k=2)
    good = [m for m_n in pairs if len(m_n) == 2 for m, n in [m_n] if m.distance < 0.75 * n.distance]
    if len(good) < 15:
        return 0
    A = np.float32([pa[m.queryIdx] for m in good])
    B = np.float32([pb[m.trainIdx] for m in good])
    F, mask = cv2.findFundamentalMat(A, B, cv2.FM_RANSAC, 3.0, 0.99)
    if F is None or mask is None:
        return 0
    inl = int(mask.sum())
    return inl if inl >= 0.25 * len(good) else 0


def _clamp01(x: float) -> float:
    return float(max(0.0, min(1.0, x)))


def _vis_score(cos: float, kind: str) -> float:
    # CLIP B/32: same scene from another angle ~0.85-0.95, unrelated street photos ~0.6-0.8
    return _clamp01((cos - 0.70) / 0.25) if kind.startswith("clip") else _clamp01((cos - 0.80) / 0.18)


def _txt_score(cos: float, kind: str) -> float:
    # e5 cosine has a high floor (~0.75 for unrelated text)
    return _clamp01((cos - 0.82) / 0.13) if kind.startswith("e5") else _clamp01((cos - 0.30) / 0.50)


def find_match(*, lat: float, lng: float, accuracy: float | None, category: str, top3: list[dict],
               uncertain: bool, img_emb: np.ndarray, img_kind: str, txt_emb: np.ndarray | None,
               txt_kind: str | None, gray: np.ndarray, any_category: bool = False) -> dict:
    """any_category: the report could not be classified -> it may join a ticket of any category,
    but only with the stricter score (or same-scene proof) required for a category mismatch."""
    allowed = [category]
    if any_category:
        allowed = list(config.CATEGORY_KEYS)
    elif uncertain and len(top3) > 1 and top3[1]["p"] >= 0.2:
        allowed.append(top3[1]["category"])
    slack = min(config.GPS_SLACK_CAP_M, float(accuracy or 0))
    search_r = max(config.CATEGORIES[c]["radius_m"] for c in allowed) + slack + 100   # +100: area chaining
    la0, la1, ln0, ln1 = bbox(lat, lng, search_r)
    ph = ",".join("?" * len(allowed))
    st = ",".join("?" * len(config.ACTIVE_STATUSES))
    rows = db.q(
        f"""SELECT r.id, r.ticket_id, r.lat, r.lng, r.img_emb, r.img_emb_kind, r.txt_emb, r.txt_emb_kind,
                   r.photo_path, t.category AS t_cat, t.anchor_lat, t.anchor_lng
            FROM reports r JOIN tickets t ON t.id = r.ticket_id
            WHERE r.counted = 1 AND t.hidden = 0 AND t.merged_into IS NULL
              AND t.status IN ({st}) AND t.category IN ({ph})
              AND r.lat BETWEEN ? AND ? AND r.lng BETWEEN ? AND ?""",
        (*config.ACTIVE_STATUSES, *allowed, la0, la1, ln0, ln1))

    by_ticket: dict[int, list] = {}
    for r in rows:
        by_ticket.setdefault(r["ticket_id"], []).append(r)

    new_feats = None
    evaluated: list[dict] = []
    for tid, members in by_ticket.items():
        t_cat = members[0]["t_cat"]
        cfg = config.CATEGORIES[t_cat]
        R = cfg["radius_m"] + slack
        if cfg["kind"] == "area":
            d = min(haversine_m(lat, lng, m["lat"], m["lng"]) for m in members)
        else:
            d = haversine_m(lat, lng, members[0]["anchor_lat"], members[0]["anchor_lng"])
        if d > R:
            continue

        vis_list = []
        for m in members:
            if m["img_emb_kind"] == img_kind:
                c = embed.cosine(img_emb, db.blob_to_emb(m["img_emb"]))
                if c is not None:
                    vis_list.append((c, m))
        vis_list.sort(key=lambda t: -t[0])
        vis = vis_list[0][0] if vis_list else None

        txt = None
        if txt_emb is not None:
            tc = [embed.cosine(txt_emb, db.blob_to_emb(m["txt_emb"])) for m in members
                  if m["txt_emb"] is not None and m["txt_emb_kind"] == txt_kind]
            tc = [x for x in tc if x is not None]
            txt = max(tc) if tc else None

        # geometric verification against the two visually closest members (bounded cost)
        if new_feats is None:
            new_feats = orb_features(gray)
        check = [m for _, m in vis_list[:2]] or members[:2]
        inliers = max((geometric_inliers(new_feats, _features_for_report(m["id"], m["photo_path"]))
                       for m in check), default=0)

        parts = [(0.30, 1 - d / R)]
        if vis is not None:
            parts.append((0.30, _vis_score(vis, img_kind)))
        if inliers >= config.GEOM_MIN_INLIERS:
            parts.append((0.25, _clamp01((inliers - 8) / 32)))
        txt_s = _txt_score(txt, txt_kind) if (txt is not None and txt_kind) else 0.0
        if txt_s > 0:   # notes are short and multilingual: dissimilar notes prove nothing
            parts.append((0.15, txt_s))
        score = sum(w * s for w, s in parts) / sum(w for w, _ in parts)

        strong_geom = inliers >= config.GEOM_STRONG_INLIERS
        blocked = None
        if cfg["kind"] == "point" and d > config.POINT_FAR_M and inliers < config.GEOM_MIN_INLIERS:
            blocked = f"point issue {d:.0f} m away without same-scene proof"
        need = config.MERGE_SCORE + (0.10 if t_cat != category else 0.0)   # 2nd-guess category: stricter
        mergeable = not blocked and (strong_geom or score >= need)

        reasons = [f"same category ({cfg['label']})" if t_cat == category
                   else f"AI unsure; ticket is '{cfg['label']}' (stricter threshold applied)",
                   f"{d:.0f} m away (limit {R:.0f} m{', nearest report' if cfg['kind'] == 'area' else ''})"]
        if vis is not None:
            reasons.append(f"visual similarity {vis:.2f}")
        if inliers:
            reasons.append(f"{inliers} matched keypoints{' (same scene)' if strong_geom else ''}")
        if txt is not None:
            reasons.append(f"note similarity {txt:.2f}")
        if blocked:
            reasons.append(f"not auto-merged: {blocked}")
        evaluated.append({"ticket_id": tid, "score": round(score, 3), "distance_m": round(d, 1),
                          "visual": None if vis is None else round(vis, 3), "inliers": inliers,
                          "text": None if txt is None else round(txt, 3), "mergeable": mergeable,
                          "reasons": reasons})

    evaluated.sort(key=lambda e: (-int(e["mergeable"]), -e["score"]))
    best = evaluated[0] if evaluated else None
    if best and best["mergeable"]:
        return {"decision": "merged", "ticket_id": best["ticket_id"], "score": best["score"],
                "distance_m": best["distance_m"], "reasons": best["reasons"], "possible_duplicate_of": None,
                "candidates": evaluated[:5]}
    if best and best["score"] >= config.POSSIBLE_DUP_SCORE:
        return {"decision": "new_possible_duplicate", "ticket_id": None, "score": best["score"],
                "distance_m": best["distance_m"], "reasons": best["reasons"],
                "possible_duplicate_of": best["ticket_id"], "candidates": evaluated[:5]}
    reasons = ["no open ticket of this category within range"] if not evaluated else \
        [f"closest candidate #{best['ticket_id']} scored {best['score']:.2f} (< {config.POSSIBLE_DUP_SCORE})"]
    return {"decision": "new", "ticket_id": None, "score": best["score"] if best else None,
            "distance_m": best["distance_m"] if best else None, "reasons": reasons,
            "possible_duplicate_of": None, "candidates": evaluated[:5]}
