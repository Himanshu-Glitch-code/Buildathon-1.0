"""SQLite storage. One file, WAL mode, a process-wide write lock.

Embeddings are stored as float32 BLOBs (L2-normalised) so similarity is a dot product.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

import numpy as np

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    severity INTEGER NOT NULL,
    danger INTEGER NOT NULL DEFAULT 0,
    danger_reason TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    lat REAL NOT NULL, lng REAL NOT NULL,
    anchor_lat REAL NOT NULL, anchor_lng REAL NOT NULL,   -- first genuine report: point issues never drift
    ward TEXT,
    report_count INTEGER NOT NULL DEFAULT 0,               -- genuine (counted) reports
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    sla_due_at TEXT NOT NULL, resolved_at TEXT,
    after_path TEXT, after_note TEXT,
    needs_review INTEGER NOT NULL DEFAULT 0, review_reason TEXT,
    hidden INTEGER NOT NULL DEFAULT 0,
    possible_duplicate_of INTEGER,
    merged_into INTEGER
);
CREATE INDEX IF NOT EXISTS idx_tickets_geo ON tickets(lat, lng);
CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id),
    created_at TEXT NOT NULL,
    lat REAL NOT NULL, lng REAL NOT NULL, accuracy REAL,
    note_text TEXT, note_lang TEXT, note_en TEXT, voice_path TEXT,
    orig_path TEXT NOT NULL, photo_path TEXT NOT NULL, thumb_path TEXT NOT NULL,
    capture_mode TEXT NOT NULL DEFAULT 'upload',
    reporter_id TEXT,
    category TEXT NOT NULL, confidence REAL, uncertain INTEGER NOT NULL DEFAULT 0, probs_json TEXT,
    severity INTEGER NOT NULL, danger INTEGER NOT NULL DEFAULT 0, danger_reason TEXT,
    phash TEXT, dhash TEXT, exif_json TEXT,
    fake_risk INTEGER NOT NULL DEFAULT 0, fake_verdict TEXT NOT NULL DEFAULT 'ok', fake_flags_json TEXT,
    counted INTEGER NOT NULL DEFAULT 1,
    img_emb BLOB, img_emb_kind TEXT, txt_emb BLOB, txt_emb_kind TEXT,  -- kind: which model made it (never compare across kinds)
    dedup_json TEXT,
    depth_status TEXT NOT NULL DEFAULT 'queued', depth_summary_json TEXT, depth_path TEXT,
    timing_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_reports_ticket ON reports(ticket_id);
CREATE INDEX IF NOT EXISTS idx_reports_geo ON reports(lat, lng);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ticket ON events(ticket_id);

-- perceptual hashes of known internet images (seeded by scripts/seed_web_hashes.py)
CREATE TABLE IF NOT EXISTS web_hashes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    phash TEXT NOT NULL,
    source TEXT
);
"""

# v2 columns, added to existing databases by _migrate()
MIGRATIONS = {
    "tickets": {
        "simulated": "INTEGER NOT NULL DEFAULT 0",      # demo history for hotspot prediction, never in queues
        "weighted_count": "REAL NOT NULL DEFAULT 0",    # sum of reporter trust over counted reports
        "category_source": "TEXT NOT NULL DEFAULT 'ai'",
        "reject_kind": "TEXT",
        "closure_json": "TEXT",
        "closure_verified": "INTEGER",
        # v3
        "mv3d_json": "TEXT",                            # multi-view 3D summary
        "pending_json": "TEXT",                         # action waiting for a supervisor (two-person rule)
        "best_trust": "REAL",                           # most trusted reporter's score
        "trusted_reporters": "INTEGER NOT NULL DEFAULT 0",
        "closed_by": "TEXT",
        "after_phash": "TEXT",
        "disputes": "INTEGER NOT NULL DEFAULT 0",
    },
    "reports": {
        "ai_category": "TEXT",                          # what the AI said originally (for quality metrics)
        "label": "TEXT", "label_source": "TEXT",        # officer-confirmed category (few-shot learning)
        "officer_fake": "INTEGER NOT NULL DEFAULT 0",   # officer rejected the ticket as fake
        "live_verified": "INTEGER NOT NULL DEFAULT 0",
        "tilt_json": "TEXT",
        "jpeg_quality": "INTEGER",
        "web_check_json": "TEXT",
        "urgent": "INTEGER NOT NULL DEFAULT 0",
        "mv3d_json": "TEXT",                            # registered into / rejected from the multi-view model
    },
}

_conn: sqlite3.Connection | None = None


def _migrate(c: sqlite3.Connection) -> None:
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for name, ddl in cols.items():
            if name not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    c.execute("CREATE INDEX IF NOT EXISTS idx_reports_reporter ON reports(reporter_id)")
_write_lock = threading.RLock()


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA foreign_keys=ON")
        c.executescript(SCHEMA)
        _migrate(c)
        _conn = c
    return _conn


def reset_connection() -> None:
    """Used by tests that point CT_DATA_DIR somewhere else."""
    global _conn
    if _conn is not None:
        _conn.close()
    _conn = None


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    """Serialised write transaction (SQLite allows one writer; this avoids 'database is locked')."""
    with _write_lock:
        c = conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise


def write(sql: str, args: tuple | list = ()) -> None:
    """Single-statement write outside a larger transaction, serialised with the same lock."""
    with _write_lock:
        conn().execute(sql, args)


def q(sql: str, args: tuple | list = ()) -> list[sqlite3.Row]:
    return conn().execute(sql, args).fetchall()


def q1(sql: str, args: tuple | list = ()) -> sqlite3.Row | None:
    return conn().execute(sql, args).fetchone()


def add_event(c: sqlite3.Connection, ticket_id: int, actor: str, kind: str, detail: str = "") -> None:
    c.execute("INSERT INTO events(ticket_id, at, actor, kind, detail) VALUES (?,?,?,?,?)",
              (ticket_id, now_iso(), actor, kind, detail))


# ---- (de)serialisation helpers ----
def emb_to_blob(v: np.ndarray | None) -> bytes | None:
    return None if v is None else np.asarray(v, dtype=np.float32).tobytes()


def blob_to_emb(b: bytes | None) -> np.ndarray | None:
    return None if b is None else np.frombuffer(b, dtype=np.float32)


def jdump(x: Any) -> str | None:
    return None if x is None else json.dumps(x, ensure_ascii=False)


def jload(s: str | None, default: Any = None) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return default
