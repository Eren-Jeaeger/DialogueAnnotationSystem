"""Per-user label storage backed by Supabase or local SQLite.

SupabaseLabelStore — stores labels in Supabase `labels` table.
  - Each user has completely independent labels keyed by (user_id, item_id).
  - Multiple annotators can work simultaneously, no locking.
  - Labels survive redeploys.

SQLiteLabelStore — thread-safe SQLite fallback for local dev.
  - Same interface as SupabaseLabelStore.
  - Stored in data/labels.db (separate from users.db).

LabelStore (original) — kept for regression tests and legacy single-annotator mode.
"""
import json
import math
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import requests as _requests
except ImportError:
    _requests = None  # type: ignore

CLASSES = ["faithful", "hallucination", "uncertain"]
MAX_COMMENT = 2000
MAX_DELTA = 3600


def _iso_now(clock=time.time) -> str:
    return datetime.fromtimestamp(clock(), timezone.utc).isoformat(timespec="seconds")


class LabelError(ValueError):
    pass


# ---------------------------------------------------------------------------
# SQLite per-user label store (local fallback)
# ---------------------------------------------------------------------------

class SQLiteLabelStore:
    """Per-user label store backed by SQLite. Used when Supabase is not configured."""

    def __init__(self, db_path: Path, item_ids: set, total: int):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.item_ids = item_ids
        self.total = total
        self.lock = threading.Lock()
        self._init_db()

    def _conn(self):
        c = sqlite3.connect(str(self.db_path), check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        return c

    def _init_db(self):
        with self.lock:
            with self._conn() as c:
                c.execute("""
                    CREATE TABLE IF NOT EXISTS labels (
                        id           INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id      INTEGER NOT NULL,
                        annotator_id TEXT NOT NULL DEFAULT '',
                        item_id      TEXT NOT NULL,
                        label        TEXT NOT NULL,
                        comment      TEXT NOT NULL DEFAULT '',
                        time_spent   REAL NOT NULL DEFAULT 0,
                        timestamp    TEXT NOT NULL,
                        UNIQUE (user_id, item_id)
                    )
                """)
                try:
                    c.execute("ALTER TABLE labels ADD COLUMN annotator_id TEXT NOT NULL DEFAULT ''")
                except Exception:
                    pass
                c.commit()

    def get_labels(self, user_id: int) -> Dict[str, Dict]:
        """Return {item_id: {label, comment, time_spent, timestamp}} for this user."""
        with self.lock:
            with self._conn() as c:
                rows = c.execute(
                    "SELECT item_id, label, comment, time_spent, timestamp, annotator_id FROM labels WHERE user_id = ?",
                    (user_id,)
                ).fetchall()
        return {r["item_id"]: dict(r) for r in rows}

    def record(self, user_id: int, username: str, item_id: str,
               label: str, comment: str, delta: float, clock=time.time) -> Dict[str, Any]:
        """Upsert a label for (user_id, item_id). Returns the saved record."""
        if item_id not in self.item_ids:
            raise LabelError(f"unknown item_id {item_id!r}")
        if label not in CLASSES:
            raise LabelError(f"label must be one of {CLASSES}")
        if not isinstance(comment, str) or len(comment) > MAX_COMMENT:
            raise LabelError(f"comment must be a string of at most {MAX_COMMENT} characters")
        if (isinstance(delta, bool) or not isinstance(delta, (int, float))
                or math.isnan(delta) or not 0 <= delta <= MAX_DELTA):
            raise LabelError(f"delta must be a number between 0 and {MAX_DELTA}")

        with self.lock:
            with self._conn() as c:
                existing = c.execute(
                    "SELECT time_spent FROM labels WHERE user_id = ? AND item_id = ?",
                    (user_id, item_id)
                ).fetchone()
                prev_time = existing["time_spent"] if existing else 0
                new_time = round(prev_time + delta, 1)
                ts = _iso_now(clock)
                c.execute("""
                    INSERT INTO labels (user_id, annotator_id, item_id, label, comment, time_spent, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (user_id, item_id) DO UPDATE SET
                        annotator_id = excluded.annotator_id,
                        label = excluded.label,
                        comment = excluded.comment,
                        time_spent = excluded.time_spent,
                        timestamp = excluded.timestamp
                """, (user_id, username, item_id, label, comment, new_time, ts))
                c.commit()

        return {"item_id": item_id, "label": label, "comment": comment,
                "time_spent": new_time, "timestamp": ts, "annotator_id": username}

    def progress(self, user_id: int) -> Dict[str, int]:
        with self.lock:
            with self._conn() as c:
                done = c.execute(
                    "SELECT COUNT(*) FROM labels WHERE user_id = ?", (user_id,)
                ).fetchone()[0]
        return {"done": done, "total": self.total}

    def all_stats(self) -> Dict[str, Dict]:
        """Return {username: {total, faithful, hallucination, uncertain, last_active}} for admin."""
        with self.lock:
            with self._conn() as c:
                rows = c.execute("""
                    SELECT annotator_id, label, timestamp FROM labels
                """).fetchall()
        stats: Dict[str, Dict] = {}
        for r in rows:
            uname = r["annotator_id"]
            if not uname:
                continue
            if uname not in stats:
                stats[uname] = {"total": 0, "faithful": 0, "hallucination": 0,
                                "uncertain": 0, "last_active": ""}
            stats[uname]["total"] += 1
            if r["label"] in CLASSES:
                stats[uname][r["label"]] += 1
            if r["timestamp"] > stats[uname]["last_active"]:
                stats[uname]["last_active"] = r["timestamp"]
        return stats

    def export_user(self, user_id: int, username: str) -> Dict[str, Dict]:
        """Return all labels for a user as {item_id: record} for CSV export."""
        return self.get_labels(user_id)

    def export_all(self) -> List[Dict[str, Any]]:
        """Return all labels across all users for admin master export."""
        with self.lock:
            with self._conn() as c:
                rows = c.execute("""
                    SELECT annotator_id, item_id, label, comment, time_spent, timestamp
                    FROM labels
                    ORDER BY timestamp ASC
                """).fetchall()
        return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Supabase per-user label store
# ---------------------------------------------------------------------------

class SupabaseLabelStore:
    """Per-user label store backed by the Supabase `labels` table with in-memory caching and background thread writes."""

    def __init__(self, supabase_url: str, supabase_key: str, item_ids: set, total: int):
        if _requests is None:
            raise LabelError("requests library is required for Supabase label store")
        self.url = supabase_url.rstrip("/")
        self.key = supabase_key
        self.item_ids = item_ids
        self.total = total
        self.session = _requests.Session()
        self.session.headers.update({
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        })
        self._cache: Dict[int, Dict[str, Dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="supabase-writer")

    def _rest(self, method: str, table: str, **kwargs):
        url = f"{self.url}/rest/v1/{table}"
        resp = self.session.request(method, url, timeout=10, **kwargs)
        return resp

    def _write_supabase(self, payload: Dict[str, Any]):
        try:
            self._rest("POST", "labels",
                       headers={"Prefer": "resolution=merge-duplicates,return=representation"},
                       json=payload)
        except Exception:
            pass

    def get_labels(self, user_id: int) -> Dict[str, Dict]:
        """Fetch all labels for user from Supabase."""
        try:
            r = self._rest("GET", "labels",
                           params={"user_id": f"eq.{user_id}",
                                   "select": "item_id,label,comment,time_spent,timestamp"})
        except Exception as e:
            raise LabelError(f"Supabase fetch failed: {e}")
        if not r.ok:
            raise LabelError(f"Supabase error ({r.status_code}): {r.text}")
        data = {row["item_id"]: row for row in r.json()}
        with self._lock:
            self._cache[user_id] = data.copy()
        return data

    def record(self, user_id: int, username: str, item_id: str,
               label: str, comment: str, delta: float, clock=time.time) -> Dict[str, Any]:
        """Upsert label with in-memory cache and background thread write to Supabase."""
        if item_id not in self.item_ids:
            raise LabelError(f"unknown item_id {item_id!r}")
        if label not in CLASSES:
            raise LabelError(f"label must be one of {CLASSES}")
        if not isinstance(comment, str) or len(comment) > MAX_COMMENT:
            raise LabelError(f"comment must be a string of at most {MAX_COMMENT} characters")
        if (isinstance(delta, bool) or not isinstance(delta, (int, float))
                or math.isnan(delta) or not 0 <= delta <= MAX_DELTA):
            raise LabelError(f"delta must be a number between 0 and {MAX_DELTA}")

        with self._lock:
            user_cache = self._cache.setdefault(user_id, {})
            prev_rec = user_cache.get(item_id)
            if prev_rec is not None:
                prev_time = prev_rec.get("time_spent", 0.0)
            else:
                prev_time = 0.0

            new_time = round(prev_time + delta, 1)
            ts = _iso_now(clock)
            payload = {
                "user_id": user_id,
                "item_id": item_id,
                "label": label,
                "comment": comment,
                "time_spent": new_time,
                "timestamp": ts,
                "annotator_id": username,
            }
            user_cache[item_id] = payload.copy()

        # Submit to background thread pool for non-blocking persistence
        self._executor.submit(self._write_supabase, payload)

        return {"item_id": item_id, "label": label, "comment": comment,
                "time_spent": new_time, "timestamp": ts, "annotator_id": username}

    def progress(self, user_id: int) -> Dict[str, int]:
        with self._lock:
            if user_id in self._cache:
                return {"done": len(self._cache[user_id]), "total": self.total}
        try:
            r = self._rest("GET", "labels",
                           params={"user_id": f"eq.{user_id}", "select": "item_id"})
            done = len(r.json()) if r.ok else 0
        except Exception:
            done = 0
        return {"done": done, "total": self.total}

    def all_stats(self) -> Dict[str, Dict]:
        """Fetch all labels joined with username for admin dashboard."""
        try:
            r = self._rest("GET", "labels",
                           params={"select": "annotator_id,label,timestamp"})
            if not r.ok:
                return {}
            rows = r.json()
        except Exception:
            return {}

        stats: Dict[str, Dict] = {}
        for row in rows:
            uname = row.get("annotator_id", "")
            if not uname:
                continue
            if uname not in stats:
                stats[uname] = {"total": 0, "faithful": 0, "hallucination": 0,
                                "uncertain": 0, "last_active": ""}
            stats[uname]["total"] += 1
            lbl = row.get("label", "")
            if lbl in CLASSES:
                stats[uname][lbl] += 1
            ts = row.get("timestamp", "")
            if ts and ts > stats[uname]["last_active"]:
                stats[uname]["last_active"] = ts
        return stats

    def export_user(self, user_id: int, username: str) -> Dict[str, Dict]:
        return self.get_labels(user_id)

    def export_all(self) -> List[Dict[str, Any]]:
        """Return all labels across all users for admin master export."""
        try:
            r = self._rest("GET", "labels",
                           params={"select": "annotator_id,item_id,label,comment,time_spent,timestamp",
                                   "order": "timestamp.asc"})
            if not r.ok:
                return []
            return r.json()
        except Exception:
            return []


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def get_label_store(item_ids: set, total: int, data_dir: Path,
                    supabase_url: Optional[str] = None,
                    supabase_key: Optional[str] = None):
    """Return SupabaseLabelStore if Supabase is configured, else SQLiteLabelStore."""
    url = supabase_url or os.getenv("SUPABASE_URL", "")
    key = supabase_key or os.getenv("SUPABASE_KEY", "")
    if url and key and url.startswith("http"):
        return SupabaseLabelStore(url, key, item_ids, total)
    return SQLiteLabelStore(data_dir / "labels.db", item_ids, total)
