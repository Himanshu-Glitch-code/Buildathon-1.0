"""3D map of a pothole from ONE citizen photo.

1. Depth Anything V2 (small) predicts relative inverse depth (disparity) for every pixel.
2. Key fact: for a flat surface, disparity is an affine function of pixel position
   (1/Z = a*u + b*v + c). So the road is a PLANE in (u, v, disparity) space even though the photo is
   taken at an angle. We fit that plane with RANSAC (robust to the hole, kerbs, vehicles, sky).
3. Residual = disparity - plane. A pothole is a region BELOW the road plane (negative residual)
   that is enclosed by road (not connected to the top edge, where sky/buildings live).
4. Output: a road-flattened relief map (the hole shows as a dip), a mask of the hole, and metrics.

Honesty: monocular depth is relative. Area fraction and the relief map are robust; centimetres are a
rough range under a stated assumption (phone held 1.5-2.5 m from the hole), never a measurement.
"""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

AN_W = 192          # analysis width (px)
GRID_W = 96         # mesh grid width sent to the 3D viewer


def _ransac_plane(U: np.ndarray, V: np.ndarray, Z: np.ndarray, iters: int = 300, tau: float = 0.02,
                  rng: np.random.Generator | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Fit z = a*u + b*v + c. Vectorised: all hypotheses are scored in one matrix product."""
    rng = rng or np.random.default_rng(0)
    n = Z.size
    sub = rng.choice(n, size=min(n, 4000), replace=False)
    X = np.stack([U[sub], V[sub], np.ones(sub.size)], axis=1)
    z = Z[sub]
    picks = rng.integers(0, sub.size, size=(iters, 3))
    A = X[picks]                                   # (iters, 3, 3)
    b = z[picks]                                   # (iters, 3)
    ok = np.abs(np.linalg.det(A)) > 1e-6
    params = np.zeros((iters, 3))
    params[ok] = np.linalg.solve(A[ok], b[ok][..., None])[..., 0]
    res = np.abs(X @ params.T - z[:, None])        # (points, iters)
    counts = (res < tau).sum(axis=0) * ok
    best = params[int(np.argmax(counts))]
    # refine on all inliers with least squares
    Xa = np.stack([U, V, np.ones(n)], axis=1)
    inl = np.abs(Xa @ best - Z) < tau
    if inl.sum() >= 3:
        best, *_ = np.linalg.lstsq(Xa[inl], Z[inl], rcond=None)
        inl = np.abs(Xa @ best - Z) < tau
    return best, inl


# ------------------------------------------------------------------ metric scale
def normal_from_tilt(beta: float, gamma: float) -> np.ndarray:
    """Gravity ("down") in camera coordinates (x right, y down, z forward) for a phone in portrait,
    rear camera, from DeviceOrientation beta/gamma. beta=90 -> camera level, beta=0 -> pointing straight down."""
    b, g = np.radians(beta), np.radians(gamma)
    n = np.array([np.cos(b) * np.sin(g), np.sin(b), np.cos(b) * np.cos(g)])
    return n / np.linalg.norm(n)


def _metric_once(d, road, hole, f, n, s_over_h, t, h, cx, cy):
    s = s_over_h * h
    vv, uu = np.nonzero(hole)
    u, v = uu.astype(np.float64), vv.astype(np.float64)

    def ray(u_, v_):
        return np.stack([(u_ - cx) / f, (v_ - cy) / f, np.ones_like(u_)], axis=-1)

    inv = (d[vv, uu] - t) / s
    ok = inv > 1e-6
    if ok.sum() < 3:
        return None
    r = ray(u, v)
    X = r / inv[:, None]
    below = X @ n - h                                     # metres below the road plane (positive = hole)
    # ground footprint of each pixel: |dP/du x dP/dv| where P = h r / (n.r) is the ray-plane intersection
    P = lambda u_, v_: h * ray(u_, v_) / (ray(u_, v_) @ n)[:, None]   # noqa: E731
    P0, Pu, Pv = P(u, v), P(u + 1, v), P(u, v + 1)
    foot = np.linalg.norm(np.cross(Pu - P0, Pv - P0), axis=1)
    pos = np.clip(below[ok], 0, None)
    if pos.size == 0 or pos.max() <= 0:
        return None
    # length x width: ground points expressed in a 2D basis of the road plane
    e1 = np.array([1.0, 0, 0]) - n[0] * n
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(n, e1)
    pts = np.stack([P0 @ e1, P0 @ e2], axis=1).astype(np.float32)
    (_, _), (w, l), _ = cv2.minAreaRect(pts)
    return {"depth_mean": float(pos[pos > 0].mean()), "depth_max": float(np.percentile(pos, 95)),
            "area": float(foot.sum()), "volume": float((foot[ok] * pos).sum()), "size": sorted([float(w), float(l)], reverse=True)}


def metric_estimate(d: np.ndarray, road: np.ndarray, hole: np.ndarray, f35: float | None = None,
                    tilt: dict | None = None) -> tuple[dict | None, str | None]:
    """Turn the relative depth into centimetres / square metres.

    Road plane: 1/Z = n.r / h  (n = gravity in camera frame, h = camera height, r = pixel ray).
    Model output: disparity = s/Z + t (unknown scale s and shift t). Fitting the road as d = a u + b v + c gives
        (a, b) = (s/h) (n_x, n_y) / f      c = (s/h)(n_z - n_x cx/f - n_y cy/f) + t
    * imu:   n from the phone's tilt sensor -> s/h from (a, b), t from c  (sensor/plane agreement is checked)
    * plane: assume t = 0 -> n and s/h follow from (a, b, c) alone (rougher)
    h is never known exactly, so every number is reported as a range over typical phone heights (and lens
    focal lengths when EXIF has none).
    """
    from .. import config
    if not hole.any() or road.sum() < 50:
        return None, "no hole or too little road for a metric estimate"
    ah, aw = d.shape
    cx, cy = aw / 2, ah / 2
    vv, uu = np.nonzero(road)
    A = np.stack([uu, vv, np.ones_like(uu)], axis=1).astype(np.float64)
    (a, b, c), *_ = np.linalg.lstsq(A, d[vv, uu].astype(np.float64), rcond=None)
    diag = float(np.hypot(aw, ah))
    lenses = [f35] if f35 else list(config.LENS_35MM)
    mid_lens = f35 or config.LENS_35MM[1]
    method, consistency, note = None, None, None

    sols = []   # (lens, f, n, s_over_h, t)
    for lens in lenses:
        f = lens * diag / 43.27                                 # 35 mm-equivalent focal -> pixels (diagonal rule)
        n = s_over_h = t = None
        if tilt and tilt.get("beta") is not None and (tilt.get("screen_angle") or 0) == 0:
            n_imu = normal_from_tilt(float(tilt["beta"]), float(tilt.get("gamma") or 0))
            nxy = np.hypot(n_imu[0], n_imu[1])
            if nxy >= 0.25 and np.hypot(a, b) > 0:
                cos = (a * n_imu[0] + b * n_imu[1]) / (np.hypot(a, b) * nxy)
                consistency = float(np.degrees(np.arccos(np.clip(cos, -1, 1))))
                if consistency <= 35:
                    n = n_imu
                    s_over_h = f * (a * n[0] + b * n[1]) / (n[0] ** 2 + n[1] ** 2)
                    t = c - s_over_h * (n[2] - n[0] * cx / f - n[1] * cy / f)
                    method = "imu"
                else:
                    note = f"phone tilt sensor and depth model disagree by {consistency:.0f} deg - used road plane only"
            elif nxy < 0.25:
                note = "photo taken almost straight down - hold the phone at an angle for a measured 3D map"
        if n is None:
            m = np.array([a * f, b * f, c + a * cx + b * cy])
            if np.linalg.norm(m) == 0:
                continue
            n_p = m / np.linalg.norm(m)
            if n_p[1] < 0.2 or n_p[2] <= 0:
                continue
            n, s_over_h, t = n_p, float(np.linalg.norm(m)), 0.0
            method = method or "plane"
        if s_over_h is None or s_over_h <= 0:
            continue
        sols.append((lens, f, n, s_over_h, t))
    if not sols:
        return None, note or "road plane geometry not usable for a metric estimate"

    res = []
    for lens, f, n, soh, t in sols:
        for h in config.CAMERA_HEIGHT_M:
            r = _metric_once(d, road, hole, f, n, soh, t, h, cx, cy)
            if r:
                r["central"] = lens == mid_lens and h == config.CAMERA_HEIGHT_M[1]
                r["n"] = n
                res.append(r)
    if not res:
        return None, "hole is not below the road plane in metric terms"
    cen = next((r for r in res if r["central"]), res[len(res) // 2])
    if cen["depth_max"] > 1.5 or cen["area"] > 50:
        return None, "metric estimate implausible (check the photo)"
    rng = lambda k: [round(min(r[k] for r in res), 3), round(max(r[k] for r in res), 3)]  # noqa: E731
    n = cen["n"]
    conf = "medium" if method == "imu" and (consistency or 0) <= 20 else "low"
    assumptions = [f"phone held {config.CAMERA_HEIGHT_M[0]}-{config.CAMERA_HEIGHT_M[-1]} m above the road"]
    assumptions.append(f"{f35:.0f} mm-equivalent lens (from EXIF)" if f35 else
                       f"{config.LENS_35MM[0]:.0f}-{config.LENS_35MM[-1]:.0f} mm-equivalent lens (no EXIF)")
    if method == "plane":
        assumptions.append("no tilt sensor: assumes the depth model's disparity has no offset")
    vol = [r["volume"] * 1000 for r in res]
    metric = {
        "method": method, "confidence": conf,
        "depth_cm": {"mean": round(cen["depth_mean"] * 100, 1), "max": round(cen["depth_max"] * 100, 1),
                     "range": [round(x * 100, 1) for x in rng("depth_mean")]},
        "area_m2": {"value": round(cen["area"], 3), "range": rng("area")},
        "size_m": [round(x, 2) for x in cen["size"]],
        "volume_l": {"value": round(cen["volume"] * 1000, 1), "range": [round(min(vol), 1), round(max(vol), 1)]},
        "cold_mix_kg": int(round(cen["volume"] * 1000 * config.COLD_MIX_KG_PER_L)),
        "camera_tilt_deg": round(float(np.degrees(np.arctan2(n[2], n[1]))), 1),
        "consistency_deg": None if consistency is None else round(consistency, 1),
        "assumptions": assumptions,
    }
    return metric, note


def analyze(disp: np.ndarray, f35: float | None = None, tilt: dict | None = None) -> dict:
    """disp: HxW relative inverse depth (larger = nearer). Returns grids + summary.
    f35 (EXIF 35 mm-equivalent focal length) and tilt (phone orientation) enable the metric estimate."""
    H, W = disp.shape
    ah = max(8, int(round(H * AN_W / W)))
    d = cv2.resize(disp.astype(np.float32), (AN_W, ah), interpolation=cv2.INTER_AREA)
    lo, hi = np.percentile(d, [1, 99])
    dn = np.clip((d - lo) / (hi - lo + 1e-6), 0, 1).astype(np.float32)

    vv, uu = np.mgrid[0:ah, 0:AN_W].astype(np.float32)
    U, V = (uu / AN_W).ravel(), (vv / ah).ravel()
    plane, inl = _ransac_plane(U, V, dn.ravel())
    plane_img = (plane[0] * U + plane[1] * V + plane[2]).reshape(ah, AN_W)
    resid = dn - plane_img                                   # < 0 : below the road plane
    inlier_ratio = float(inl.mean())

    # robust threshold from the spread of residuals on the road itself
    r_in = resid.ravel()[inl]
    mad = float(np.median(np.abs(r_in - np.median(r_in)))) * 1.4826 if r_in.size else 0.02
    tau = max(0.015, 3.0 * mad)

    # candidate region = non-road pixels NOT connected to the top edge (sky/buildings touch the top)
    nonroad = (~inl.reshape(ah, AN_W)).astype(np.uint8)
    ncomp, labels = cv2.connectedComponents(nonroad, connectivity=4)
    top_labels = set(np.unique(labels[0, :]).tolist()) - {0}
    enclosed = (nonroad == 1) & ~np.isin(labels, list(top_labels))

    dep = ((resid < -tau) & enclosed).astype(np.uint8)
    dep = cv2.morphologyEx(dep, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    dep = cv2.morphologyEx(dep, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    n, lab, stats, cents = cv2.connectedComponentsWithStats(dep, connectivity=8)

    best, best_score = 0, 0.0
    for i in range(1, n):
        area = stats[i, cv2.CC_STAT_AREA]
        if area < 0.002 * ah * AN_W:
            continue
        cx, cy = cents[i][0] / AN_W, cents[i][1] / ah
        centrality = 1.0 - 0.5 * min(1.0, np.hypot(cx - 0.5, cy - 0.55) / 0.7)   # citizens centre the hole
        sc = area * float(-resid[lab == i].mean()) * centrality
        if sc > best_score:
            best, best_score = i, sc
    mask = (lab == best) if best else np.zeros_like(dep, dtype=bool)
    if best:
        # hysteresis: grow the hole to its shallow rim (weaker threshold, but only pixels connected to the core)
        weak = (resid < -0.4 * tau).astype(np.uint8)       # rim pixels may be RANSAC "road" inliers
        _, wl = cv2.connectedComponents(weak, connectivity=8)
        keep = np.unique(wl[mask & (weak == 1)])
        keep = keep[keep > 0]
        if keep.size:
            mask = np.isin(wl, keep) | mask

    # relative depth on RAW disparity (scale-free ~ dZ/Z) for a rough centimetre range
    road_px = inl.reshape(ah, AN_W)
    Xa = np.stack([U, V, np.ones(U.size)], axis=1)
    raw_plane, *_ = np.linalg.lstsq(Xa[road_px.ravel()], d.ravel()[road_px.ravel()], rcond=None) \
        if road_px.sum() >= 3 else (np.array([0, 0, d.mean()]), None)
    raw_plane_img = (Xa @ raw_plane).reshape(ah, AN_W)

    reliable = inlier_ratio >= 0.35
    notes = ["Relative (monocular) depth: the 3D shape is reliable, absolute centimetres are a rough estimate."]
    if not reliable:
        notes.append(f"Only {inlier_ratio:.0%} of the photo is flat road - take the photo closer and "
                     "pointing down at the hole for a reliable 3D map.")
    if mask.any():
        dep_vals = -resid[mask]
        depression_index = float(dep_vals.mean())
        max_dep = float(dep_vals.max())
        area_fraction = float(mask.sum() / max(1, road_px.sum() + mask.sum()))
        rel = (raw_plane_img[mask] - d[mask]) / np.maximum(np.abs(raw_plane_img[mask]), 1e-6)
        rel_mean = float(np.clip(np.median(rel), 0, 0.5))
        band = "shallow" if depression_index < 0.06 else "medium" if depression_index < 0.12 else "deep"
        approx = [int(round(rel_mean * 150)), int(round(rel_mean * 250))] if reliable else None
        if approx is not None and approx[1] == 0:
            approx = None
        ys, xs = np.nonzero(mask)
        bbox_n = [round(float(xs.min()) / AN_W, 3), round(float(ys.min()) / ah, 3),
                  round(float(xs.max()) / AN_W, 3), round(float(ys.max()) / ah, 3)]
    else:
        depression_index = max_dep = area_fraction = 0.0
        band, approx, bbox_n = "none", None, None
        notes.append("No depression below the road surface was found.")
    if not reliable:
        band = "unreliable"
    metric, metric_note = (None, None)
    if reliable and mask.any():
        metric, metric_note = metric_estimate(d, road_px, mask, f35=f35, tilt=tilt)
        if metric:
            approx = [int(round(metric["depth_cm"]["range"][0])), int(round(metric["depth_cm"]["range"][1]))]
            notes[0] = ("Measured with the phone's tilt sensor + road plane; ranges cover typical phone heights."
                        if metric["method"] == "imu" else
                        "Estimated from the road plane only (no tilt sensor) - treat centimetres as rough.")
    if metric_note:
        notes.append(metric_note)

    gh = max(8, int(round(GRID_W * ah / AN_W)))
    g = lambda a, interp=cv2.INTER_AREA: cv2.resize(a.astype(np.float32), (GRID_W, gh), interpolation=interp)  # noqa: E731
    grids = {
        "grid_w": GRID_W, "grid_h": gh,
        "depth": np.round(g(dn), 3).ravel().tolist(),
        "relief": np.round(np.clip(g(resid), -0.5, 0.5), 3).ravel().tolist(),
        "mask": (g(mask.astype(np.float32), cv2.INTER_NEAREST) > 0.5).astype(int).ravel().tolist(),
    }
    summary = {
        "plane_inlier_ratio": round(inlier_ratio, 3),
        "depression_index": round(depression_index, 4),
        "max_depression": round(max_dep, 4),
        "area_fraction": round(area_fraction, 4),
        "depth_band": band,
        "approx_depth_cm": approx,
        "bbox": bbox_n,
        "reliable": reliable,
        "metric": metric,
        "notes": notes,
    }
    return {"summary": summary, "grids": grids, "dn": dn, "resid": resid, "mask": mask}


def render_overlay(photo_bgr: np.ndarray, resid: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Heatmap of depth below the road plane over the photo, hole outlined. Shown to officers."""
    h, w = photo_bgr.shape[:2]
    below = np.clip(-resid / 0.2, 0, 1)
    heat = cv2.applyColorMap((cv2.resize(below, (w, h)) * 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
    out = cv2.addWeighted(photo_bgr, 0.55, heat, 0.45, 0)
    m = cv2.resize(mask.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST)
    contours, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(out, contours, -1, (80, 255, 80), max(2, w // 300), lineType=cv2.LINE_AA)
    return out


def imwrite(path: Path, img: np.ndarray, params: list | None = None) -> None:
    """cv2.imwrite fails on non-ASCII paths on Windows; encode in memory and write bytes instead."""
    ok, buf = cv2.imencode(path.suffix, img, params or [])
    if not ok:
        raise IOError(f"could not encode {path.name}")
    path.write_bytes(buf.tobytes())


def imread(path: Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    try:
        return cv2.imdecode(np.frombuffer(Path(path).read_bytes(), np.uint8), flags)
    except OSError:
        return None


def save_outputs(result: dict, photo_bgr: np.ndarray, out_dir: Path, stem: str) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{stem}.json").write_text(json.dumps(result["grids"]))
    imwrite(out_dir / f"{stem}_depth.png", (result["dn"] * 65535).astype(np.uint16))
    imwrite(out_dir / f"{stem}_overlay.jpg", render_overlay(photo_bgr, result["resid"], result["mask"]),
            [cv2.IMWRITE_JPEG_QUALITY, 85])
    return {"grid": f"depth/{stem}.json", "png": f"depth/{stem}_depth.png", "overlay": f"depth/{stem}_overlay.jpg"}
