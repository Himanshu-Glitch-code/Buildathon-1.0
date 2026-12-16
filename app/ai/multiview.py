"""Multi-view 3D: fuse several citizens' photos of the same pothole, taken from different angles, into one
measured 3D model.

Pipeline (all classical geometry + the monocular depth maps we already compute):
  1. SIFT features in every photo, matched pairwise (ratio test) and verified with the essential matrix.
  2. Two-view start: the pair with most inliers and enough baseline -> relative pose -> triangulated points.
  3. More views: 2D-3D matches -> PnP + RANSAC -> pose; triangulate new points. Photos that cannot be
     registered are rejected (they probably show something else: also a useful authenticity signal).
  4. Optional bundle adjustment (scipy) to refine all cameras and points together.
  5. Road plane by RANSAC on the points; metric scale from camera height above the road (people hold phones
     at 1.25-1.55 m, so the median over N citizens is far more stable than one photo).
  6. Each photo's monocular depth map (Depth Anything: disparity = a/Z + b, a and b unknown) is calibrated
     against the triangulated points -> metric dense depth per view -> fused point cloud.
  7. Height map on the road plane (2 cm cells, per-view median then median across views) -> the hole:
     depth, area, size, volume, and how well the different angles agree.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

CELL = 0.02          # height-map cell (m)
ROI = 1.6            # analyse +-1.6 m around where the citizens were pointing
MAX_SIDE = 1024      # feature extraction resolution


@dataclass
class View:
    report_id: int
    img: np.ndarray                        # BGR, served resolution
    K: np.ndarray
    disp: np.ndarray | None = None         # monocular disparity (any resolution)
    thumb_url: str | None = None
    pts: np.ndarray = field(default=None)  # keypoints (N, 2) in img coords
    desc: np.ndarray = field(default=None)
    R: np.ndarray | None = None            # world -> camera
    t: np.ndarray | None = None
    kp3d: dict = field(default_factory=dict)   # keypoint index -> point id
    reject: str | None = None
    reproj: float | None = None


def intrinsics(w: int, h: int, f35: float | None = None) -> np.ndarray:
    f = (f35 or 26.0) * math.hypot(w, h) / 43.27       # 35 mm-equivalent focal -> pixels (diagonal rule)
    return np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1]], dtype=np.float64)


# ------------------------------------------------------------------ features and matching
_sift = None


def _features(v: View) -> None:
    global _sift
    if _sift is None:
        _sift = cv2.SIFT_create(nfeatures=5000, contrastThreshold=0.02)
    g = cv2.cvtColor(v.img, cv2.COLOR_BGR2GRAY)
    s = min(1.0, MAX_SIDE / max(g.shape))
    if s < 1:
        g = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    kps, desc = _sift.detectAndCompute(g, None)
    v.pts = (np.float64([k.pt for k in kps]) / s) if kps else np.zeros((0, 2))
    v.desc = desc if desc is not None else np.zeros((0, 128), np.float32)


def _match(a: View, b: View) -> np.ndarray:
    """Ratio-test matches verified by an essential matrix. Returns (M, 2) keypoint index pairs."""
    if len(a.desc) < 30 or len(b.desc) < 30:
        return np.zeros((0, 2), int)
    flann = cv2.FlannBasedMatcher({"algorithm": 1, "trees": 5}, {"checks": 64})
    pairs = flann.knnMatch(a.desc, b.desc, k=2)
    good = np.array([(m.queryIdx, m.trainIdx) for mn in pairs if len(mn) == 2
                     for m, n in [mn] if m.distance < 0.75 * n.distance], dtype=int).reshape(-1, 2)
    if len(good) < 20:
        return np.zeros((0, 2), int)
    na, nb = _normalize(a, a.pts[good[:, 0]]), _normalize(b, b.pts[good[:, 1]])
    thr = 1.5 / ((a.K[0, 0] + b.K[0, 0]) / 2)
    E, mask = cv2.findEssentialMat(na, nb, np.eye(3), method=cv2.RANSAC, prob=0.999, threshold=thr)
    if E is None or mask is None:
        return np.zeros((0, 2), int)
    return good[mask.ravel().astype(bool)]


def _normalize(v: View, p: np.ndarray) -> np.ndarray:
    return ((p - v.K[:2, 2]) / np.array([v.K[0, 0], v.K[1, 1]])).astype(np.float64)


def _center(v: View) -> np.ndarray:
    return -v.R.T @ v.t


def _project(v: View, X: np.ndarray) -> np.ndarray:
    Xc = X @ v.R.T + v.t
    p = Xc @ v.K.T
    return p[:, :2] / p[:, 2:3], Xc[:, 2]


def _triangulate(a: View, b: View, ia: np.ndarray, ib: np.ndarray):
    Pa = a.K @ np.hstack([a.R, a.t[:, None]])
    Pb = b.K @ np.hstack([b.R, b.t[:, None]])
    Xh = cv2.triangulatePoints(Pa, Pb, a.pts[ia].T, b.pts[ib].T)
    X = (Xh[:3] / Xh[3]).T
    pa, za = _project(a, X)
    pb, zb = _project(b, X)
    err = np.maximum(np.linalg.norm(pa - a.pts[ia], axis=1), np.linalg.norm(pb - b.pts[ib], axis=1))
    ra, rb = X - _center(a), X - _center(b)
    cosang = np.sum(ra * rb, 1) / (np.linalg.norm(ra, axis=1) * np.linalg.norm(rb, axis=1) + 1e-12)
    ok = (za > 0) & (zb > 0) & (err < 4.0) & (cosang < math.cos(math.radians(1.0)))
    return X, ok


# ------------------------------------------------------------------ reconstruction
def _bundle_adjust(views: list[View], X: np.ndarray, obs: list[tuple[int, int, np.ndarray]]) -> np.ndarray:
    """Refine all registered cameras + points (scipy least_squares, sparse Jacobian). Skipped without scipy."""
    try:
        from scipy.optimize import least_squares
        from scipy.sparse import lil_matrix
    except ImportError:
        return X
    reg = [i for i, v in enumerate(views) if v.R is not None]
    cam_idx = {vi: k for k, vi in enumerate(reg)}
    if len(obs) < 30:
        return X
    o_v = np.array([cam_idx[vi] for vi, _, _ in obs])
    o_p = np.array([pi for _, pi, _ in obs])
    o_uv = np.array([uv for _, _, uv in obs])
    Ks = np.array([views[vi].K for vi in reg])
    x0 = np.hstack([np.hstack([cv2.Rodrigues(views[vi].R)[0].ravel(), views[vi].t]) for vi in reg] + [X.ravel()])
    nc, npnt = len(reg), len(X)

    def resid(x):
        cams = x[:nc * 6].reshape(nc, 6)
        P = x[nc * 6:].reshape(npnt, 3)
        out = np.empty((len(obs), 2))
        for k in range(nc):
            m = o_v == k
            if not m.any():
                continue
            R = cv2.Rodrigues(cams[k, :3])[0]
            Xc = P[o_p[m]] @ R.T + cams[k, 3:]
            p = Xc @ Ks[k].T
            out[m] = p[:, :2] / p[:, 2:3] - o_uv[m]
        return out.ravel()

    A = lil_matrix((len(obs) * 2, nc * 6 + npnt * 3), dtype=int)
    i = np.arange(len(obs))
    for s in range(6):
        A[2 * i, o_v * 6 + s] = 1
        A[2 * i + 1, o_v * 6 + s] = 1
    for s in range(3):
        A[2 * i, nc * 6 + o_p * 3 + s] = 1
        A[2 * i + 1, nc * 6 + o_p * 3 + s] = 1
    A[:, :6] = 0                                      # first camera fixed (gauge)
    try:
        r = least_squares(resid, x0, jac_sparsity=A, x_scale="jac", loss="huber", f_scale=2.0, max_nfev=40,
                          method="trf")
    except Exception:  # noqa: BLE001
        return X
    cams = r.x[:nc * 6].reshape(nc, 6)
    for k, vi in enumerate(reg):
        views[vi].R = cv2.Rodrigues(cams[k, :3])[0]
        views[vi].t = cams[k, 3:].copy()
    return r.x[nc * 6:].reshape(npnt, 3)


def reconstruct(views: list[View], camera_height=(1.25, 1.40, 1.55)) -> dict:
    cv2.setRNGSeed(12345)                                  # deterministic RANSAC
    if len(views) < 2:
        return {"status": "insufficient", "notes": ["Need at least 2 photos of the same spot from different angles."]}
    for v in views:
        _features(v)
    n = len(views)
    M = {}
    for i in range(n):
        for j in range(i + 1, n):
            M[(i, j)] = _match(views[i], views[j])

    # 1. initial pair: try the best-matched pairs, keep the one that triangulates the most good points
    best, best_score = None, 0
    for (i, j), m in sorted(M.items(), key=lambda kv: -len(kv[1]))[:6]:
        if len(m) < 40:
            continue
        a, b = views[i], views[j]
        na, nb = _normalize(a, a.pts[m[:, 0]]), _normalize(b, b.pts[m[:, 1]])
        E, _ = cv2.findEssentialMat(na, nb, np.eye(3), method=cv2.RANSAC, prob=0.999,
                                    threshold=1.5 / a.K[0, 0])
        if E is None or E.shape != (3, 3):
            continue
        _, R, t, mask = cv2.recoverPose(E, na, nb, np.eye(3))
        a.R, a.t = np.eye(3), np.zeros(3)
        b.R, b.t = R, t.ravel()
        X, ok = _triangulate(a, b, m[:, 0], m[:, 1])
        if ok.sum() >= 30 and ok.sum() > best_score:
            best, best_score = (i, j, m, X, ok, R, t.ravel()), int(ok.sum())
        a.R = a.t = b.R = b.t = None
    if best is not None:
        i, j = best[0], best[1]
        views[i].R, views[i].t = np.eye(3), np.zeros(3)
        views[j].R, views[j].t = best[5], best[6]
        best = best[:5]
    if best is None:
        for v in views:
            v.reject = "could not be matched to the other angles"
        return {"status": "failed", "notes": ["The photos do not share enough matching detail to build 3D."],
                "rejected_views": [{"report_id": v.report_id, "reason": v.reject} for v in views]}

    i0, j0, m0, X0, ok0 = best
    pts3d: list[np.ndarray] = []
    obs: list[tuple[int, int, np.ndarray]] = []
    colors: list[np.ndarray] = []

    def add_points(ia_v, ib_v, ia, ib, X, ok):
        for k in np.nonzero(ok)[0]:
            if ia[k] in views[ia_v].kp3d or ib[k] in views[ib_v].kp3d:
                continue
            pid = len(pts3d)
            pts3d.append(X[k])
            views[ia_v].kp3d[ia[k]] = pid
            views[ib_v].kp3d[ib[k]] = pid
            obs.append((ia_v, pid, views[ia_v].pts[ia[k]]))
            obs.append((ib_v, pid, views[ib_v].pts[ib[k]]))
            u, w = views[ia_v].pts[ia[k]].astype(int)
            colors.append(views[ia_v].img[min(w, views[ia_v].img.shape[0] - 1), min(u, views[ia_v].img.shape[1] - 1)])

    add_points(i0, j0, m0[:, 0], m0[:, 1], X0, ok0)

    def pair(i, j):
        return M[(i, j)] if i < j else M[(j, i)][:, ::-1]

    # 2. register remaining views with PnP
    progress = True
    while progress:
        progress = False
        cands = []
        for vi, v in enumerate(views):
            if v.R is not None or v.reject:
                continue
            corr2, corr3, idx = [], [], []
            for ri, r in enumerate(views):
                if r.R is None:
                    continue
                for a_k, b_k in pair(vi, ri):
                    pid = r.kp3d.get(b_k)
                    if pid is not None:
                        corr2.append(v.pts[a_k])
                        corr3.append(pts3d[pid])
                        idx.append((a_k, pid))
            cands.append((len(corr2), vi, corr2, corr3, idx))
        for cnt, vi, c2, c3, idx in sorted(cands, key=lambda c: -c[0]):
            v = views[vi]
            if cnt < 12:
                continue
            ok, inl = False, None
            for err in (4.0, 8.0):                        # second try with a looser threshold before BA
                ok, rvec, tvec, inl = cv2.solvePnPRansac(np.float64(c3), np.float64(c2), v.K, None,
                                                         reprojectionError=err, iterationsCount=1000,
                                                         confidence=0.999, flags=cv2.SOLVEPNP_EPNP)
                if ok and inl is not None and len(inl) >= 10:
                    break
            if not ok or inl is None or len(inl) < 10:
                continue
            inl = inl.ravel()
            _, rvec, tvec = cv2.solvePnP(np.float64(c3)[inl], np.float64(c2)[inl], v.K, None, rvec, tvec,
                                         useExtrinsicGuess=True, flags=cv2.SOLVEPNP_ITERATIVE)
            v.R, v.t = cv2.Rodrigues(rvec)[0], tvec.ravel()
            for k in inl:
                a_k, pid = idx[k]
                v.kp3d.setdefault(a_k, pid)
                obs.append((vi, pid, v.pts[a_k]))
            for ri, r in enumerate(views):
                if ri == vi or r.R is None:
                    continue
                m = pair(vi, ri)
                new = np.array([(a, b) for a, b in m if a not in v.kp3d and b not in r.kp3d], dtype=int).reshape(-1, 2)
                if len(new):
                    X, okn = _triangulate(v, r, new[:, 0], new[:, 1])
                    add_points(vi, ri, new[:, 0], new[:, 1], X, okn)
            progress = True
            break
    for v in views:
        if v.R is None and not v.reject:
            v.reject = "could not be matched to the other angles (different place or too little overlap)"

    X = np.array(pts3d)
    X = _bundle_adjust(views, X, obs)
    reg = [v for v in views if v.R is not None]
    for vi, v in enumerate(views):
        if v.R is None:
            continue
        mine = [(pi, uv) for (oi, pi, uv) in obs if oi == vi]
        if mine:
            p, _ = _project(v, X[[pi for pi, _ in mine]])
            v.reproj = float(np.median(np.linalg.norm(p - np.array([uv for _, uv in mine]), axis=1)))

    # 3. road plane, orientation and metric scale
    C = np.array([_center(v) for v in reg])
    dref = float(np.median(np.linalg.norm(X - C.mean(0), axis=1)))
    rng = np.random.default_rng(0)
    best_n, best_d, best_cnt = None, None, -1
    thr = 0.006 * dref
    for _ in range(400):
        s = X[rng.choice(len(X), 3, replace=False)]
        nrm = np.cross(s[1] - s[0], s[2] - s[0])
        if np.linalg.norm(nrm) < 1e-12:
            continue
        nrm /= np.linalg.norm(nrm)
        d = -nrm @ s[0]
        cnt = int((np.abs(X @ nrm + d) < thr).sum())
        if cnt > best_cnt:
            best_n, best_d, best_cnt = nrm, d, cnt
    inl = np.abs(X @ best_n + best_d) < thr
    cen = X[inl].mean(0)
    _, _, vt = np.linalg.svd(X[inl] - cen)
    nrm = vt[2]
    if np.median(C @ nrm - nrm @ cen) < 0:
        nrm = -nrm                                     # normal points towards the cameras (up)
    heights = C @ nrm - nrm @ cen
    if np.any(heights <= 0):
        return {"status": "failed", "notes": ["Camera positions are inconsistent with a road surface."],
                "rejected_views": [{"report_id": v.report_id, "reason": v.reject} for v in views if v.reject]}
    scale = camera_height[1] / float(np.median(heights))

    # where were the citizens pointing? -> origin of the road frame
    hits = []
    for v in reg:
        c = _center(v)
        look = v.R.T @ np.array([0, 0, 1.0])
        den = look @ nrm
        if den < -1e-3:
            hits.append(c + look * ((nrm @ cen - nrm @ c) / den))
    origin = np.median(np.array(hits), axis=0) if hits else cen
    origin = origin - nrm * (nrm @ (origin - cen))
    xr = reg[0].R.T @ np.array([1.0, 0, 0])
    ex = xr - nrm * (xr @ nrm)
    ex /= np.linalg.norm(ex)
    ey = np.cross(nrm, ex)
    B = np.stack([ex, ey, nrm])                         # world -> road frame (rows)

    def to_road(P):
        return ((P - origin) @ B.T) * scale

    sparse = to_road(X)
    sparse_col = np.array(colors, dtype=np.uint8)[:, ::-1] if colors else np.zeros((0, 3), np.uint8)

    # 4. per-view dense depth, calibrated on the triangulated points
    dense = []       # (view index, points road frame, colours)
    calib_notes = []
    for vi, v in enumerate(views):
        if v.R is None or v.disp is None:
            continue
        pids = list(v.kp3d.items())
        if len(pids) < 20:
            continue
        kp = np.array([v.pts[k] for k, _ in pids])
        Xw = X[[p for _, p in pids]]
        Zc = (Xw @ v.R.T + v.t)[:, 2] * scale           # metric depth along the camera axis
        H, W = v.img.shape[:2]
        dh, dw = v.disp.shape
        du = np.clip((kp[:, 0] * dw / W).astype(int), 0, dw - 1)
        dv = np.clip((kp[:, 1] * dh / H).astype(int), 0, dh - 1)
        d = v.disp[dv, du].astype(np.float64)
        ok = Zc > 0
        x_, y_ = 1 / Zc[ok], d[ok]
        best_ab, best_in = None, None
        for _ in range(200):                             # RANSAC fit  d = a / Z + b
            s = rng.choice(len(x_), 2, replace=False)
            if abs(x_[s[0]] - x_[s[1]]) < 1e-9:
                continue
            a = (y_[s[0]] - y_[s[1]]) / (x_[s[0]] - x_[s[1]])
            b = y_[s[0]] - a * x_[s[0]]
            res = np.abs(a * x_ + b - y_)
            inn = res < 0.02 * (np.ptp(y_) + 1e-9)
            if best_in is None or inn.sum() > best_in.sum():
                best_ab, best_in = (a, b), inn
        if best_ab is None or best_in.mean() < 0.5:
            calib_notes.append(f"photo #{v.report_id}: depth map disagrees with the geometry (not used densely)")
            continue
        a, b = np.polyfit(x_[best_in], y_[best_in], 1)
        if a <= 0 or np.corrcoef(x_[best_in], y_[best_in])[0, 1] < 0.9:
            continue
        step = max(1, dw // 160)
        gv, gu = np.mgrid[0:dh:step, 0:dw:step]
        dd = v.disp[gv, gu].astype(np.float64)
        Z = a / np.maximum(dd - b, 1e-6)
        valid = (dd - b > 1e-6) & (Z > 0.3) & (Z < 3 * np.median(Zc))
        u = (gu + 0.5) * W / dw
        w = (gv + 0.5) * H / dh
        rays = np.stack([(u - v.K[0, 2]) / v.K[0, 0], (w - v.K[1, 2]) / v.K[1, 1], np.ones_like(u)], -1)
        Pc = (rays * Z[..., None])[valid] / scale        # back to SfM units, camera frame
        Pw = (Pc - v.t) @ v.R                            # = R^T (Pc - t)
        col = v.img[np.clip(w[valid].astype(int), 0, H - 1), np.clip(u[valid].astype(int), 0, W - 1)][:, ::-1]
        dense.append((vi, to_road(Pw), col))

    # 5. height maps (per view, then fused) and the hole
    nb = int(round(2 * ROI / CELL))

    def height_map(P):
        m = (np.abs(P[:, 0]) < ROI) & (np.abs(P[:, 1]) < ROI)
        P = P[m]
        ix = ((P[:, 0] + ROI) / CELL).astype(int).clip(0, nb - 1)
        iy = ((P[:, 1] + ROI) / CELL).astype(int).clip(0, nb - 1)
        key = iy * nb + ix
        order = np.argsort(key)
        key, z = key[order], P[order, 2]
        Hm = np.full(nb * nb, np.nan)
        u, start = np.unique(key, return_index=True)
        for k, s, e in zip(u, start, list(start[1:]) + [len(key)]):
            Hm[k] = np.median(z[s:e])
        return Hm.reshape(nb, nb)

    maps = [(vi, height_map(P)) for vi, P, _ in dense] or [(-1, height_map(sparse))]
    stack = np.stack([m for _, m in maps])
    import warnings
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        fused = np.nanmedian(stack, axis=0)
    valid = ~np.isnan(fused)
    if valid.sum() < 50:
        why = ("Too little of the road surface was reconstructed." if dense else
               "Only sparse matches are available (the depth model is off or its maps did not fit the geometry); "
               "enable the depth model for a measured multi-view 3D model.")
        return {"status": "failed", "notes": [why], "views_used": len(reg), "views_total": len(views),
                "rejected_views": [{"report_id": v.report_id, "reason": v.reject} for v in views if v.reject],
                "_view_status": {v.report_id: ({"status": "registered"} if v.R is not None else
                                               {"status": "rejected", "reason": v.reject}) for v in views}}
    flat = np.where(valid, fused, 0).astype(np.float32)
    ring = valid & (np.abs(flat) < 0.05)
    mad = float(np.median(np.abs(flat[ring] - np.median(flat[ring])))) * 1.4826 if ring.any() else 0.005
    thr_h = max(0.012, 3 * mad)
    core = (valid & (flat < -thr_h)).astype(np.uint8)
    core = cv2.morphologyEx(core, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n_c, lab, stats, cents = cv2.connectedComponentsWithStats(core, connectivity=8)
    pick, pick_d = 0, 1e9
    for k in range(1, n_c):
        if stats[k, cv2.CC_STAT_AREA] * CELL * CELL < 0.005:
            continue
        cx, cy = (cents[k][0] + 0.5) * CELL - ROI, (cents[k][1] + 0.5) * CELL - ROI
        dist = math.hypot(cx, cy)
        if dist < pick_d:
            pick, pick_d = k, dist
    notes = [f"Built from {len(reg)} photos taken from different angles; scale from the median phone height "
             f"({camera_height[0]}-{camera_height[2]} m)."] + calib_notes
    summary = {"status": "done", "views_total": len(views), "views_used": len(reg),
               "rejected_views": [{"report_id": v.report_id, "reason": v.reject} for v in views if v.reject],
               "points": int(len(sparse) + sum(len(P) for _, P, _ in dense)),
               "method": f"multi-view SfM ({len(reg)} views)" + (" + per-view depth calibration" if dense else
                                                                 " (sparse points only)"),
               "notes": notes}
    hole = np.zeros_like(core, dtype=bool)
    if pick:
        hole = lab == pick
        weak = (valid & (flat < -0.4 * thr_h)).astype(np.uint8)
        _, wl = cv2.connectedComponents(weak, connectivity=8)
        keep = np.unique(wl[hole & (weak == 1)])
        hole |= np.isin(wl, keep[keep > 0])
        dep = -flat[hole]
        area = float(hole.sum() * CELL * CELL)
        ys, xs = np.nonzero(hole)
        (_, _), (w_, l_), _ = cv2.minAreaRect(np.float32(np.stack([xs, ys], 1)) * CELL)
        per_view = []
        for vi, m in maps:
            mv = m[hole]
            mv = mv[~np.isnan(mv)]
            if vi >= 0 and mv.size >= 10:
                per_view.append({"report_id": views[vi].report_id,
                                 "depth_max_cm": round(float(np.percentile(-mv, 95)) * 100, 1),
                                 "area_m2": round(float((m[hole] < -thr_h).sum() * CELL * CELL), 3)})
        spread = float(np.std([p["depth_max_cm"] for p in per_view])) if len(per_view) >= 2 else None
        k_lo, k_hi = camera_height[0] / camera_height[1], camera_height[2] / camera_height[1]
        dmax, dmean = float(np.percentile(dep, 95)), float(dep.mean())
        vol = float(np.clip(dep, 0, None).sum() * CELL * CELL) * 1000
        conf = ("high" if len(per_view) >= 3 and spread is not None and spread < 1.5 else
                "medium" if dense else "low")
        summary.update({
            "depth_cm": {"mean": round(dmean * 100, 1), "max": round(dmax * 100, 1),
                         "range": [round(dmax * k_lo * 100, 1), round(dmax * k_hi * 100, 1)]},
            "area_m2": {"value": round(area, 3), "range": [round(area * k_lo ** 2, 3), round(area * k_hi ** 2, 3)]},
            "size_m": sorted([round(float(w_), 2), round(float(l_), 2)], reverse=True),
            "volume_l": {"value": round(vol, 1), "range": [round(vol * k_lo ** 3, 1), round(vol * k_hi ** 3, 1)]},
            "cold_mix_kg": int(round(vol * 2.3)),
            "per_view": per_view,
            "spread_cm": None if spread is None else round(spread, 2),
            "confidence": conf,
        })
    else:
        summary.update({"depth_cm": None, "area_m2": None, "size_m": None, "volume_l": None, "cold_mix_kg": None,
                        "per_view": [], "spread_cm": None, "confidence": "medium" if dense else "low"})
        summary["notes"].append("No depression below the road surface was found in the fused 3D model.")

    # 6. viewer payload
    allP = np.vstack([sparse] + [P for _, P, _ in dense])
    allC = np.vstack([sparse_col] + [c for _, _, c in dense]).astype(int)
    keep = (np.abs(allP[:, 0]) < 2.5) & (np.abs(allP[:, 1]) < 2.5) & (allP[:, 2] > -0.6) & (allP[:, 2] < 0.6)
    allP, allC = allP[keep], allC[keep]
    if len(allP) > 25000:
        sel = rng.choice(len(allP), 25000, replace=False)
        allP, allC = allP[sel], allC[sel]
    ix = ((allP[:, 0] + ROI) / CELL).astype(int)
    iy = ((allP[:, 1] + ROI) / CELL).astype(int)
    inside = (ix >= 0) & (ix < nb) & (iy >= 0) & (iy < nb)
    in_hole = np.zeros(len(allP), dtype=int)
    in_hole[inside] = hole[iy[inside], ix[inside]].astype(int)
    cams = []
    for v in reg:
        c = to_road(_center(v)[None])[0]
        look = B @ (v.R.T @ np.array([0, 0, 1.0]))
        up = B @ (v.R.T @ np.array([0, -1.0, 0]))
        H, W = v.img.shape[:2]
        cams.append({"report_id": v.report_id, "position": np.round(c, 3).tolist(),
                     "look": np.round(look, 4).tolist(), "up": np.round(up, 4).tolist(),
                     "fov_deg": round(math.degrees(2 * math.atan(W / 2 / v.K[0, 0])), 1),
                     "thumb_url": v.thumb_url, "reproj_px": None if v.reproj is None else round(v.reproj, 2)})
    payload = {"points": np.round(allP, 3).ravel().tolist(), "colors": allC.ravel().tolist(),
               "hole": in_hole.tolist(), "cameras": cams,
               "bounds": {"min": np.round(allP.min(0), 3).tolist(), "max": np.round(allP.max(0), 3).tolist()}}
    return {**summary, "_payload": payload,
            "_view_status": {v.report_id: ({"status": "registered", "reproj_px": None if v.reproj is None
                                            else round(v.reproj, 2)} if v.R is not None else
                                           {"status": "rejected", "reason": v.reject}) for v in views}}
