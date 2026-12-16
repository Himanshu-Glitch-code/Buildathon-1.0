"""Synthetic multi-view test scenes: a textured road with a pothole of KNOWN shape, photographed by several
'citizens' from different angles (ray-cast, exact geometry). Used to test the multi-view 3D pipeline without
real photos, and as the depth stub in browser tests (true inverse depth with a random scale + offset, which is
what a monocular depth model gives)."""
from __future__ import annotations

import math

import cv2
import numpy as np

EXTENT = 8.0          # texture covers 8 m x 8 m of road


def make_texture(seed: int = 0, size: int = 4096) -> np.ndarray:
    rng = np.random.default_rng(seed)
    acc = np.zeros((size, size), np.float32)
    for cells, amp in ((16, 22), (64, 14), (256, 10), (1024, 8)):
        n = rng.normal(0, 1, (cells, cells)).astype(np.float32)
        acc += amp * cv2.resize(n, (size, size), interpolation=cv2.INTER_CUBIC)
    acc += rng.normal(0, 9, (size, size)).astype(np.float32)          # fine asphalt grain
    img = np.clip(115 + acc, 0, 255).astype(np.uint8)
    img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    for _ in range(9000):                                               # stones / patches
        c = int(rng.integers(40, 220))
        tint = tuple(int(max(0, min(255, c + rng.integers(-25, 25)))) for _ in range(3))
        cv2.circle(img, (int(rng.integers(0, size)), int(rng.integers(0, size))), int(rng.integers(2, 9)), tint, -1)
    for k in range(3):                                                  # painted lines
        y = int(size * (0.2 + 0.3 * k))
        cv2.line(img, (0, y), (size, y + int(rng.integers(-200, 200))), (215, 215, 210), 18)
    return img


def hole_height(x: np.ndarray, y: np.ndarray, R: float, D0: float) -> np.ndarray:
    rho = np.hypot(x, y)
    return np.where(rho < R, -D0 * (1 - (rho / R) ** 2), 0.0)


def look_at(pos, target, up=(0, 0, 1)) -> np.ndarray:
    f = np.asarray(target, float) - np.asarray(pos, float)
    f /= np.linalg.norm(f)
    right = np.cross(f, up)
    right /= np.linalg.norm(right)
    down = np.cross(f, right)
    return np.stack([right, down, f])            # world -> camera rotation (x right, y down, z forward)


def render(tex: np.ndarray, pos, target, W=1024, H=768, f35=26.0, R=0.35, D0=0.10):
    f = f35 * math.hypot(W, H) / 43.27
    Rwc = look_at(pos, target)
    C = np.asarray(pos, float)
    v, u = np.mgrid[0:H, 0:W].astype(np.float64)
    dc = np.stack([(u - W / 2) / f, (v - H / 2) / f, np.ones_like(u)], -1)
    dw = dc @ Rwc                                 # = Rwc^T dc per pixel
    dz = dw[..., 2]
    sky = dz >= -1e-6
    t = np.where(sky, 1e3, -C[2] / np.where(sky, -1, dz))
    for _ in range(10):                           # ray vs bowl: fixed-point on the surface height
        P = C + t[..., None] * dw
        zh = hole_height(P[..., 0], P[..., 1], R, D0)
        t = np.where(sky, 1e3, (zh - C[2]) / np.where(sky, -1, dz))
    P = C + t[..., None] * dw
    size = tex.shape[0]
    mx = ((P[..., 0] + EXTENT / 2) / EXTENT * size).astype(np.float32)
    my = ((P[..., 1] + EXTENT / 2) / EXTENT * size).astype(np.float32)
    img = cv2.remap(tex, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT).astype(np.float32)
    depth_in_hole = -hole_height(P[..., 0], P[..., 1], R, D0)
    img *= (1 - 2.5 * depth_in_hole)[..., None]  # darker inside the hole (shading)
    img[sky] = (235, 206, 160)
    Z = t                                         # camera-z depth (dc has z = 1)
    return np.clip(img, 0, 255).astype(np.uint8), Z.astype(np.float32), f


def citizen_cameras(n=4, seed=1):
    rng = np.random.default_rng(seed)
    cams = []
    for k in range(n):
        a = math.radians(-70 + 140 * k / max(1, n - 1) + rng.uniform(-8, 8))
        dist = rng.uniform(1.5, 2.1)
        h = rng.uniform(1.33, 1.47)
        cams.append(((dist * math.cos(a), dist * math.sin(a), h),
                     (rng.uniform(-0.06, 0.06), rng.uniform(-0.06, 0.06), 0.0)))
    return cams


def fake_disparity(Z: np.ndarray, seed: int, out_w: int = 518) -> np.ndarray:
    """What Depth Anything would give: inverse depth with unknown scale and offset, at model resolution."""
    rng = np.random.default_rng(seed)
    s, t = rng.uniform(1.5, 4.0), rng.uniform(-0.2, 0.6)
    H, W = Z.shape
    d = s / np.clip(Z, 0.05, 50) + t
    d = cv2.resize(d, (out_w, int(round(out_w * H / W))), interpolation=cv2.INTER_AREA)
    return (d + rng.normal(0, 0.002, d.shape)).astype(np.float32)
