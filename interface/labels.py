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
import sys
import threading
import time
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


class StorageUnavailable(Exception):
    """A read from the remote store failed; the server answers 503 instead of showing empty data."""


WRITE_BACKOFF = (0.5, 1.0)  # sleeps between the 3 write attempts
PENDING_RETRY_SECONDS = 30
SUPABASE_PAGE_SIZE = 1000  # PostgREST caps single responses at 1,000 rows by default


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
                except sqlite3.OperationalError:
                    pass  # column already exists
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
                "time_spent": new_time, "timestamp": ts, "annotator_id": username,
                "synced": True, "pending": 0}

    def pending_count(self, user_id: int) -> int:
        return 0  # local writes are synchronous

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

    def delete_user(self, user_id: int) -> int:
        """Remove all of a user's labels; returns how many were removed."""
        with self.lock:
            with self._conn() as c:
                n = c.execute("DELETE FROM labels WHERE user_id = ?", (user_id,)).rowcount
                c.commit()
        return n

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
    """Per-user label store backed by the Supabase `labels` table.

    Writes are retried; a label that still fails is kept in `pending_labels.jsonl` and resent
    (oldest first) until Supabase accepts it. Reads that fail raise StorageUnavailable.
    """

    def __init__(self, supabase_url: str, supabase_key: str, item_ids: set, total: int,
                 data_dir: Optional[Path] = None, session=None, sleep=time.sleep,
                 retry_interval: Optional[float] = PENDING_RETRY_SECONDS):
        if _requests is None:
            raise LabelError("requests library is required for Supabase label store")
        self.url = supabase_url.rstrip("/")
        self.key = supabase_key
        self.item_ids = item_ids
        self.total = total
        self.session = session or _requests.Session()
        self._headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        }
        self._cache: Dict[int, Dict[str, Dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._sleep = sleep
        self._pending_path = Path(data_dir) / "pending_labels.jsonl" if data_dir else None
        self._pending: Dict[Tuple[int, str], Dict[str, Any]] = {}  # insertion order = oldest first
        self._item_locks: Dict[Tuple[int, str], threading.Lock] = {}  # one send at a time per (user, item)
        self._stop = threading.Event()
        self._load_pending()
        self.flush_pending()
        if retry_interval and retry_interval > 0:
            threading.Thread(target=self._retry_loop, args=(retry_interval,),
                             name="supabase-retry", daemon=True).start()

    def close(self):
        self._stop.set()

    def _rest(self, method: str, table: str, **kwargs):
        url = f"{self.url}/rest/v1/{table}"
        headers = {**self._headers, **kwargs.pop("headers", {})}
        return self.session.request(method, url, timeout=10, headers=headers, **kwargs)

    # -- pending queue ------------------------------------------------------

    def _load_pending(self):
        if not self._pending_path or not self._pending_path.exists():
            return
        for n, line in enumerate(self._pending_path.read_text("utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                p = json.loads(line)
                key = (p["user_id"], p["item_id"])
            except (ValueError, KeyError, TypeError):
                print(f"labels: skipping unreadable line {n} of {self._pending_path}", file=sys.stderr)
                continue
            self._pending.pop(key, None)  # a later line for the same item replaces the earlier one
            self._pending[key] = p

    def _append_pending(self, payload: Dict[str, Any]):
        if not self._pending_path:
            return
        self._pending_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._pending_path, "ab") as f:
            f.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())

    def _rewrite_pending(self):
        """Caller holds self._lock."""
        if not self._pending_path:
            return
        tmp = self._pending_path.with_name(self._pending_path.name + ".tmp")
        with open(tmp, "wb") as f:
            for p in self._pending.values():
                f.write((json.dumps(p, ensure_ascii=False) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self._pending_path)

    def pending_count(self, user_id: int) -> int:
        with self._lock:
            return sum(1 for (uid, _) in self._pending if uid == user_id)

    def _item_lock(self, key: Tuple[int, str]) -> threading.Lock:
        with self._lock:
            return self._item_locks.setdefault(key, threading.Lock())

    def flush_pending(self):
        """Resend queued labels oldest first; stop at the first failure."""
        with self._lock:
            queued = list(self._pending.items())
        for key, payload in queued:
            # the item lock stops a newer record() of the same item from being overwritten by this older payload
            with self._item_lock(key):
                with self._lock:
                    if self._pending.get(key) is not payload:
                        continue  # superseded by a newer label meanwhile
                if not self._post_once(payload):
                    return
                with self._lock:
                    if self._pending.get(key) is payload:
                        del self._pending[key]
                        self._rewrite_pending()

    def _retry_loop(self, interval: float):
        while not self._stop.wait(interval):
            self.flush_pending()

    # -- writes -------------------------------------------------------------

    def _post_once(self, payload: Dict[str, Any]) -> bool:
        try:
            r = self._rest("POST", "labels",
                           params={"on_conflict": "user_id,item_id"},
                           headers={"Prefer": "resolution=merge-duplicates,return=representation"},
                           json=payload)
        except OSError as e:  # requests errors are OSErrors too
            print(f"labels: Supabase write failed for {payload['item_id']}: {e}", file=sys.stderr)
            return False
        if not r.ok:
            print(f"labels: Supabase write failed for {payload['item_id']}: "
                  f"HTTP {r.status_code} {r.text[:200]}", file=sys.stderr)
            return False
        return True

    def _write_supabase(self, payload: Dict[str, Any]) -> bool:
        """Upsert with up to 3 attempts; True when Supabase accepted it."""
        for attempt in range(len(WRITE_BACKOFF) + 1):
            if self._post_once(payload):
                return True
            if attempt < len(WRITE_BACKOFF):
                self._sleep(WRITE_BACKOFF[attempt])
        return False

    def _fetch_rows(self, params: Dict[str, str]) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        page_size = SUPABASE_PAGE_SIZE
        offset = 0
        base_params = dict(params)
        if "order" not in base_params:
            base_params["order"] = "id.asc"
        while True:
            page_params = {**base_params, "limit": str(page_size), "offset": str(offset)}
            try:
                r = self._rest("GET", "labels", params=page_params)
                batch = r.json() if r.ok else None
            except (OSError, ValueError) as e:  # requests errors are OSErrors too
                raise StorageUnavailable(f"Supabase fetch failed: {e}")
            if not r.ok:
                raise StorageUnavailable(f"Supabase error ({r.status_code}): {r.text[:200]}")
            if not isinstance(batch, list):
                raise StorageUnavailable("Supabase fetch returned non-list response")
            rows.extend(batch)
            if len(batch) < page_size:
                break
            offset += len(batch)
        return rows

    def get_labels(self, user_id: int) -> Dict[str, Dict]:
        """Fetch all labels for user from Supabase, plus any not yet synced."""
        rows = self._fetch_rows({"user_id": f"eq.{user_id}",
                                 "select": "item_id,label,comment,time_spent,timestamp"})
        data = {row["item_id"]: row for row in rows}
        with self._lock:
            for (uid, item_id), p in self._pending.items():
                if uid == user_id:
                    data[item_id] = p.copy()
            self._cache[user_id] = data.copy()
        return data

    def record(self, user_id: int, username: str, item_id: str,
               label: str, comment: str, delta: float, clock=time.time) -> Dict[str, Any]:
        """Upsert a label. The returned dict adds `synced` (Supabase has it) and `pending` (this user's queue)."""
        if item_id not in self.item_ids:
            raise LabelError(f"unknown item_id {item_id!r}")
        if label not in CLASSES:
            raise LabelError(f"label must be one of {CLASSES}")
        if not isinstance(comment, str) or len(comment) > MAX_COMMENT:
            raise LabelError(f"comment must be a string of at most {MAX_COMMENT} characters")
        if (isinstance(delta, bool) or not isinstance(delta, (int, float))
                or math.isnan(delta) or not 0 <= delta <= MAX_DELTA):
            raise LabelError(f"delta must be a number between 0 and {MAX_DELTA}")

        key = (user_id, item_id)
        with self._item_lock(key):
            with self._lock:
                user_cache = self._cache.setdefault(user_id, {})
                prev_rec = user_cache.get(item_id)
                prev_time = prev_rec.get("time_spent", 0.0) if prev_rec is not None else 0.0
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
                superseded = self._pending.pop(key, None) is not None  # last write wins

            synced = self._write_supabase(payload)
            with self._lock:
                if synced:
                    if superseded:
                        self._rewrite_pending()
                else:
                    self._pending[key] = payload
                    self._append_pending(payload)
        if synced:
            self.flush_pending()  # outside the item lock: flush takes item locks itself

        return {"item_id": item_id, "label": label, "comment": comment,
                "time_spent": new_time, "timestamp": ts, "annotator_id": username,
                "synced": synced, "pending": self.pending_count(user_id)}

    # -- reads --------------------------------------------------------------

    def progress(self, user_id: int) -> Dict[str, int]:
        with self._lock:
            if user_id in self._cache:
                return {"done": len(self._cache[user_id]), "total": self.total}
        return {"done": len(self.get_labels(user_id)), "total": self.total}

    def all_stats(self) -> Dict[str, Dict]:
        """Fetch all labels joined with username for admin dashboard."""
        rows = self._fetch_rows({"select": "annotator_id,label,timestamp"})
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

    def delete_user(self, user_id: int) -> int:
        """Delete the user's labels in Supabase, then drop their cache and unsynced labels.

        Returns the number of labels removed from Supabase. Raises StorageUnavailable on failure.
        """
        try:
            r = self._rest("DELETE", "labels", params={"user_id": f"eq.{user_id}"},
                           headers={"Prefer": "return=representation"})
            rows = r.json() if r.ok else None
        except (OSError, ValueError) as e:  # requests errors are OSErrors too
            raise StorageUnavailable(f"Supabase label delete failed: {e}")
        if not r.ok:
            raise StorageUnavailable(f"Supabase error ({r.status_code}) on label delete")
        with self._lock:
            self._cache.pop(user_id, None)
            for key in [k for k in self._pending if k[0] == user_id]:
                del self._pending[key]
            self._rewrite_pending()
        return len(rows)

    def export_all(self) -> List[Dict[str, Any]]:
        """Return all labels across all users for admin master export."""
        return self._fetch_rows({"select": "annotator_id,item_id,label,comment,time_spent,timestamp",
                                 "order": "timestamp.asc,id.asc"})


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
        return SupabaseLabelStore(url, key, item_ids, total, data_dir=data_dir)
    return SQLiteLabelStore(data_dir / "labels.db", item_ids, total)
