"""Signed tokens (officer sessions, live-camera capture), single-use nonces and rate limits.

Tokens are HMAC-SHA256 over a small JSON payload with a server secret kept in data/secret.key.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import defaultdict, deque

from . import config

_SECRET_FILE = config.DATA_DIR / "secret.key"


def _secret() -> bytes:
    env = __import__("os").getenv("CT_SECRET")
    if env:
        return env.encode()
    if not _SECRET_FILE.exists():
        _SECRET_FILE.write_bytes(secrets.token_bytes(32))
    return _SECRET_FILE.read_bytes()


SECRET = _secret()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sign(payload: dict) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    mac = _b64(hmac.new(SECRET, body.encode(), hashlib.sha256).digest())
    return f"{body}.{mac}"


def verify(token: str | None, kind: str) -> dict | None:
    """Return the payload if the signature is valid, the kind matches and it has not expired."""
    if not token or "." not in token:
        return None
    body, mac = token.rsplit(".", 1)
    good = _b64(hmac.new(SECRET, body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(mac, good):
        return None
    try:
        p = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if p.get("k") != kind or p.get("exp", 0) < time.time():
        return None
    return p


# ---------------- officers ----------------
def officer_login(name: str, pin: str) -> dict | None:
    name = (name or "").strip()[:40]
    if not name:
        return None
    ward, role = None, "officer"
    for o in config.OFFICERS:                       # per-officer PINs / wards / roles if officers.json exists
        if o.get("name", "").lower() == name.lower() and hmac.compare_digest(str(o.get("pin", "")), pin or ""):
            ward, role = o.get("ward", "all"), o.get("role", "officer")
    if ward is None and not config.OFFICERS:
        if hmac.compare_digest(config.OFFICER_PIN, pin or ""):
            ward = "all"
        elif hmac.compare_digest(config.SUPERVISOR_PIN, pin or ""):
            ward, role = "all", "supervisor"
    if ward is None:
        return None
    role = role if role in ("officer", "supervisor") else "officer"
    exp = int(time.time() + config.TOKEN_HOURS * 3600)
    return {"token": sign({"k": "officer", "name": name, "ward": ward, "role": role, "exp": exp}), "name": name,
            "ward": ward, "role": role, "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(exp))}


# ---------------- live-camera capture tokens ----------------
_used_nonces: dict[str, float] = {}
_nonce_lock = threading.Lock()


def new_capture_token() -> dict:
    exp = int(time.time() + config.CAPTURE_TOKEN_S)
    return {"token": sign({"k": "capture", "n": secrets.token_hex(8), "iat": int(time.time()), "exp": exp}),
            "expires_in": config.CAPTURE_TOKEN_S}


def consume_capture_token(token: str | None) -> bool:
    """Valid, unexpired and never used before. Single use stops one token vouching for many uploads."""
    p = verify(token, "capture")
    if not p:
        return False
    now = time.time()
    with _nonce_lock:
        for n, e in list(_used_nonces.items()):
            if e < now:
                del _used_nonces[n]
        if p["n"] in _used_nonces:
            return False
        _used_nonces[p["n"]] = p["exp"]
    return True


# ---------------- rate limiting (sliding window, in memory) ----------------
class RateLimiter:
    def __init__(self, limit: int, window_s: int):
        self.limit, self.window = limit, window_s
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, *keys: str | None) -> int:
        """Record a hit for every key; return seconds to wait (0 = allowed)."""
        now = time.time()
        wait = 0
        with self.lock:
            for k in filter(None, keys):
                q = self.hits[k]
                while q and q[0] < now - self.window:
                    q.popleft()
                if len(q) >= self.limit:
                    wait = max(wait, int(q[0] + self.window - now) + 1)
            if wait == 0:
                for k in filter(None, keys):
                    self.hits[k].append(now)
        return wait


device_limiter = RateLimiter(*config.REPORT_RATE_DEVICE)
ip_limiter = RateLimiter(*config.REPORT_RATE_IP)
login_limiter = RateLimiter(*config.LOGIN_RATE)
