"""DevSetLabel: local labelling app. Standard library only (Python 3.11+)."""
import argparse
import csv
import hashlib
import http.server
import io
import json
import math
import os
import re
import socket
import sys
import threading
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

from auth import (
    AuthDB,
    AuthError,
    DatabaseKeepAlive,
    InvalidCredentialsError,
    JWTManager,
    SQLiteAuthDB,
    SupabaseAuthDB,
    UserExistsError,
    get_auth_db,
    get_available_languages,
)
from labels import LabelError, SQLiteLabelStore, StorageUnavailable, get_label_store

HERE = Path(__file__).resolve().parent
HANDOFF_COLUMNS = ["item_id", "language", "knowledge", "history", "reply"]
EXPORT_COLUMNS = HANDOFF_COLUMNS + ["annotator_id", "label", "comment", "time_spent", "timestamp"]
CLASSES = ["faithful", "hallucination", "uncertain"]
MAX_DELTA = 3600
MAX_COMMENT = 2000
MAX_BODY = 1024 * 1024
STORAGE_DOWN = {"error": "storage unavailable, try again"}
STATIC = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/logic.js": ("logic.js", "text/javascript"),
    "/guideline.html": ("guideline.html", "text/html"),
    "/admin": ("admin.html", "text/html"),
    "/admin.js": ("admin.js", "text/javascript"),
    "/admin.css": ("admin.css", "text/css"),
    "/consent.html": ("consent.html", "text/html"),
}
# Any wording change gives a new version, so everyone has to accept the new text.
CONSENT_VERSION = "v1-" + hashlib.sha256((HERE / "static" / "consent.html").read_bytes()).hexdigest()[:12]
CONSENT_REQUIRED = {"error": "consent required"}
# sheet file stem -> API language code; the CSV's own language ("en") stays in orig_language
SHEETS = {"dev_en": "en_dev", "pilot_en": "en_pilot"}


class SheetError(ValueError):
    pass


class StoreError(ValueError):
    pass


class AnnotatorLocked(StoreError):
    pass


class ExportError(ValueError):
    pass


class IncompleteError(ExportError):
    def __init__(self, missing):
        super().__init__(f"{missing} item(s) still unlabelled")
        self.missing = missing


def loadSheet(path):
    try:
        raw = Path(path).read_bytes()
    except OSError as e:
        raise SheetError(f"cannot read {path}: {e}")
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    header = next(reader, None)
    if header != HANDOFF_COLUMNS:
        got = header or []
        bad = [c for c in got if c not in HANDOFF_COLUMNS] + [c for c in HANDOFF_COLUMNS if c not in got]
        raise SheetError(f"columns must be exactly {HANDOFF_COLUMNS}; got {got} (offending/missing: {bad})")
    items, seen = [], set()
    for n, row in enumerate(reader, start=2):
        if not row:
            continue
        if len(row) != len(HANDOFF_COLUMNS):
            raise SheetError(f"line {n}: expected {len(HANDOFF_COLUMNS)} fields, got {len(row)}")
        item = dict(zip(HANDOFF_COLUMNS, row))
        if not item["item_id"].strip():
            raise SheetError(f"line {n}: empty item_id")
        if item["item_id"] in seen:
            raise SheetError(f"duplicate item_id {item['item_id']}")
        seen.add(item["item_id"])
        items.append(item)
    if not items:
        raise SheetError("sheet has no rows")
    return items, hashlib.sha256(raw).hexdigest()


def language_matches(item_language, code):
    """Same rule as logic.js languageMatches: "en" covers en, en_dev, en_pilot."""
    lang, c = str(item_language or "").lower().strip(), str(code or "").lower().strip()
    return bool(c) and (lang == c or lang.startswith(c + "_"))


def user_scope(items, languages):
    """Items a user works on: those matching their languages; all items if none match (as the screen does)."""
    picked = [i for i in items if any(language_matches(i["language"], c) for c in languages or [])]
    return picked or items


def loadSheets(dataDir):
    """Return (api_items, dev_items, dev_sha).

    Supports both:
    - Multi-language gold + practice sheets (practice_<lang>.csv, gold_<lang>.csv)
    - Legacy dev_en.csv + optional pilot_en.csv sheets
    """
    dataDir = Path(dataDir)
    practice_paths = sorted(dataDir.glob("practice_*.csv"))
    gold_paths = sorted(dataDir.glob("gold_*.csv"))
    dev_path = dataDir / "dev_en.csv"
    pilot_path = dataDir / "pilot_en.csv"

    sheets = []  # list of (name, rows, is_practice, file_sha, mapped_lang_or_None)
    devItems = None
    devSha = None

    if dev_path.exists():
        devItems, devSha = loadSheet(dev_path)
        if not practice_paths and not gold_paths:
            sheets.append(("dev_en", devItems, False, devSha, SHEETS["dev_en"]))
            if pilot_path.exists():
                pilotItems, pilotSha = loadSheet(pilot_path)
                sheets.append(("pilot_en", pilotItems, False, pilotSha, SHEETS["pilot_en"]))
            else:
                print("pilot_en.csv not found, serving dev only", flush=True)
        else:
            sheets.append(("dev_en", devItems, False, devSha, SHEETS["dev_en"]))
            if pilot_path.exists():
                pilotItems, pilotSha = loadSheet(pilot_path)
                sheets.append(("pilot_en", pilotItems, False, pilotSha, SHEETS["pilot_en"]))
    elif not practice_paths and not gold_paths:
        # Preserve original SheetError message when dev_en.csv is missing in empty dirs
        loadSheet(dev_path)

    # Practice sheets first, then gold sheets so item order starts with compulsory practice
    for p in practice_paths:
        rows, sha = loadSheet(p)
        sheets.append((p.stem, rows, True, sha, None))
    for p in gold_paths:
        rows, sha = loadSheet(p)
        sheets.append((p.stem, rows, False, sha, None))

    has_multi = bool(practice_paths or gold_paths)
    items, owner = [], {}
    hash_parts = []
    for name, rows, is_practice, sha, mapped_lang in sheets:
        hash_parts.append(f"{name}:{sha}")
        for it in rows:
            if it["item_id"] in owner:
                raise SheetError(f"duplicate item_id {it['item_id']} in {owner[it['item_id']]}.csv and {name}.csv")
            owner[it["item_id"]] = name
            lang = mapped_lang if mapped_lang else str(it["language"]).strip().lower()
            entry = {**it, "language": lang, "orig_language": it["language"]}
            if has_multi:
                entry["sheet"] = name
                entry["is_practice"] = is_practice
            items.append(entry)

    if devItems is None:
        devItems = items
    if devSha is None:
        devSha = hashlib.sha256("|".join(hash_parts).encode("utf-8")).hexdigest()
    return items, devItems, devSha


def _practice_remaining_for(items, target_item, labelled_ids):
    """Return (remaining, total) practice items for target_item's language. (0, 0) when target is practice or none exist."""
    if not target_item or target_item.get("is_practice"):
        return 0, 0
    base_lang = str(target_item.get("orig_language") or target_item.get("language") or "").strip().lower().split("_")[0]
    practice_items = [
        i for i in items
        if i.get("is_practice") and language_matches(i.get("language"), base_lang)
    ]
    if not practice_items:
        return 0, 0
    remaining = sum(1 for i in practice_items if i["item_id"] not in labelled_ids)
    return remaining, len(practice_items)


def _isoNow(clock):
    return datetime.fromtimestamp(clock(), timezone.utc).isoformat(timespec="seconds")


def _atomicWrite(path, text):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class LabelStore:
    def __init__(self, dataDir, items, inputSha, clock=time.time):
        self.dir, self.sha, self.clock = Path(dataDir), inputSha, clock
        self.ids = {i["item_id"] for i in items}
        self.total = len(items)
        self.labels = {}
        self.annotator = None
        self.lock = threading.Lock()
        self.logPath = self.dir / "labels.jsonl"
        self.sessionPath = self.dir / "session.json"
        self._load()

    def _load(self):
        if self.sessionPath.exists():
            try:
                s = json.loads(self.sessionPath.read_text("utf-8"))
                sessSha, self.annotator = s["input_sha256"], s["annotator_id"]
            except (ValueError, KeyError, TypeError) as e:
                raise StoreError(f"session.json unreadable: {e}")
            if sessSha != self.sha:
                raise StoreError("session.json belongs to a different dev_en.csv (input_sha256 mismatch)")
        if not self.logPath.exists():
            return
        data = self.logPath.read_bytes()
        *complete, tail = data.split(b"\n")
        goodEnd, recs = 0, []
        for n, ln in enumerate(complete, start=1):
            try:
                rec = json.loads(ln.decode("utf-8"))
            except ValueError:
                if n == len(complete):  # invalid final line = torn write
                    break
                raise StoreError(f"labels.jsonl line {n} is not valid JSON")
            self._check(rec, n)
            recs.append(rec)
            goodEnd += len(ln) + 1
        if goodEnd != len(data):  # torn tail: drop it so the next append starts clean
            with open(self.logPath, "r+b") as f:
                f.truncate(goodEnd)
                f.flush()
                os.fsync(f.fileno())
        for rec in recs:
            self.labels[rec["item_id"]] = rec
        if recs and self.annotator is None:
            self.annotator = recs[-1]["annotator_id"]

    def _check(self, rec, n):
        if not isinstance(rec, dict):
            raise StoreError(f"labels.jsonl line {n}: not an object")
        if rec.get("input_sha256") != self.sha:
            raise StoreError(f"labels.jsonl line {n}: recorded against a different dev_en.csv (input_sha256 mismatch)")
        if rec.get("item_id") not in self.ids:
            raise StoreError(f"labels.jsonl line {n}: unknown item_id {rec.get('item_id')!r}")
        if rec.get("label") not in CLASSES:
            raise StoreError(f"labels.jsonl line {n}: invalid label {rec.get('label')!r}")
        if not isinstance(rec.get("time_spent"), (int, float)) or not isinstance(rec.get("annotator_id"), str):
            raise StoreError(f"labels.jsonl line {n}: missing time_spent or annotator_id")

    def setAnnotator(self, annotatorId):
        if not isinstance(annotatorId, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", annotatorId):
            raise StoreError("annotator_id must be 1-32 letters, digits, '_' or '-'")
        with self.lock:
            if annotatorId == self.annotator:
                return
            if self.labels:
                raise AnnotatorLocked("annotator cannot change once labels exist")
            _atomicWrite(self.sessionPath, json.dumps({"annotator_id": annotatorId, "input_sha256": self.sha}))
            self.annotator = annotatorId

    def record(self, itemId, label, comment, delta):
        if not isinstance(itemId, str) or itemId not in self.ids:
            raise StoreError(f"unknown item_id {itemId!r}")
        if not isinstance(label, str) or label not in CLASSES:
            raise StoreError(f"label must be one of {CLASSES}")
        if not isinstance(comment, str) or len(comment) > MAX_COMMENT:
            raise StoreError(f"comment must be a string of at most {MAX_COMMENT} characters")
        if (isinstance(delta, bool) or not isinstance(delta, (int, float)) or math.isnan(delta)
                or not 0 <= delta <= MAX_DELTA):
            raise StoreError(f"delta must be a number between 0 and {MAX_DELTA}")
        with self.lock:
            if self.annotator is None:
                raise StoreError("annotator not set")
            prev = self.labels.get(itemId, {}).get("time_spent", 0)
            rec = {"item_id": itemId, "label": label, "comment": comment,
                   "time_spent": round(prev + delta, 1), "timestamp": _isoNow(self.clock),
                   "annotator_id": self.annotator, "input_sha256": self.sha}
            with open(self.logPath, "ab") as f:
                f.write((json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            self.labels[itemId] = rec
            return rec

    def progress(self):
        return {"done": len(self.labels), "total": self.total}


def validateExport(path, itemIds):
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        cols = reader.fieldnames or []
        need = ["item_id", "language", "annotator_id", "label"]
        if [c for c in need if c not in cols]:
            raise ExportError(f"export missing columns {[c for c in need if c not in cols]}")
        rows = list(reader)
    bad = {r["label"] for r in rows} - set(CLASSES)
    if bad:
        raise ExportError(f"labels outside classes: {sorted(bad)}")
    ids = [r["item_id"] for r in rows]
    if len(ids) != len(set(ids)) or set(ids) != set(itemIds):
        raise ExportError("export item_ids do not match the sheet (missing, extra or duplicate)")
    annotators = {r["annotator_id"] for r in rows}
    if len(annotators) != 1 or "" in annotators:
        raise ExportError("export must have exactly one non-empty annotator_id")


def exportLabels(dataDir, items, store, inputSha, clock=time.time):
    missing = sum(1 for i in items if i["item_id"] not in store.labels)
    if missing:
        raise IncompleteError(missing)
    outDir = Path(dataDir) / "export"
    outDir.mkdir(exist_ok=True)
    out, tmp = outDir / "dev_en.csv", outDir / "dev_en.csv.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=EXPORT_COLUMNS)
            w.writeheader()
            for it in items:
                r = store.labels[it["item_id"]]
                w.writerow({**it, "annotator_id": r["annotator_id"], "label": r["label"],
                            "comment": r["comment"], "time_spent": f"{r['time_spent']:.1f}",
                            "timestamp": r["timestamp"]})
            f.flush()
            os.fsync(f.fileno())
        validateExport(tmp, [i["item_id"] for i in items])
        for attempt in range(10):  # OneDrive/antivirus can briefly lock the target
            try:
                os.replace(tmp, out)
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.2)
    finally:
        if tmp.exists():
            tmp.unlink()
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    _atomicWrite(outDir / "manifest.json", json.dumps({
        "input_sha256": inputSha, "export_sha256": digest, "rows": len(items),
        "annotator_id": store.annotator, "exported_at": _isoNow(clock), "export_file": "dev_en.csv"}))
    return {"path": str(out), "sha256": digest, "rows": len(items)}


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows SO_REUSEADDR would let a 2nd process share the port
    daemon_threads = True


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, status, body, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, obj):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json")

    def _csv(self, filename: str, content: str):
        body = content.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _build_csv(items: list, records: list) -> str:
        items_by_id = {i["item_id"]: i for i in items}
        buf = io.StringIO(newline="")
        w = csv.DictWriter(buf, fieldnames=EXPORT_COLUMNS)
        w.writeheader()
        for r in records:
            item = items_by_id.get(r.get("item_id"), {})
            row = {
                "item_id": r.get("item_id", ""),
                "language": item.get("orig_language", item.get("language", "")),
                "knowledge": item.get("knowledge", ""),
                "history": item.get("history", ""),
                "reply": item.get("reply", ""),
                "annotator_id": r.get("annotator_id", ""),
                "label": r.get("label", ""),
                "comment": r.get("comment", ""),
                "time_spent": f"{float(r.get('time_spent', 0)):.1f}",
                "timestamp": r.get("timestamp", ""),
            }
            w.writerow(row)
        return buf.getvalue()

    def _get_auth_user(self):
        auth = self.headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            return None
        token = auth[7:].strip()
        srv = self.server
        if not hasattr(srv, "jwtMgr") or not hasattr(srv, "authDb"):
            return None
        payload = srv.jwtMgr.decode_token(token)
        if not payload or "user_id" not in payload:
            return None
        return srv.authDb.get_user_by_id(payload["user_id"])

    def _require_admin(self):
        """Check JWT and admin flag. Returns user dict if authorized, else sends 401/403 and returns None."""
        user = self._get_auth_user()
        if not user:
            self._json(401, {"error": "unauthorized"})
            return None
        if not user.get("is_admin"):
            self._json(403, {"error": "forbidden: admin only"})
            return None
        return user

    @staticmethod
    def _read_label_stats(data_dir: Path):
        """Read labels.jsonl and compute per-annotator counts."""
        log_path = data_dir / "labels.jsonl"
        stats = {}  # annotator_id -> {total, faithful, hallucination, uncertain, last_active}
        if not log_path.exists():
            return stats
        try:
            lines = log_path.read_text("utf-8").splitlines()
        except OSError:
            return stats
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            aid = rec.get("annotator_id", "")
            label = rec.get("label", "")
            ts = rec.get("timestamp", "")
            if not aid:
                continue
            if aid not in stats:
                stats[aid] = {"total": 0, "faithful": 0, "hallucination": 0, "uncertain": 0, "last_active": ""}
            stats[aid]["total"] += 1
            if label in ("faithful", "hallucination", "uncertain"):
                stats[aid][label] += 1
            if ts > stats[aid]["last_active"]:
                stats[aid]["last_active"] = ts
        return stats

    def _get_label_stats(self):
        """Get per-annotator stats from labelStore (Supabase/SQLite) or fall back to jsonl file."""
        srv = self.server
        if hasattr(srv, "labelStore"):
            return srv.labelStore.all_stats()
        return self._read_label_stats(srv.dataDir)

    def do_GET(self):
        try:
            self._get()
        except StorageUnavailable as e:
            print(f"storage unavailable: {e}", file=sys.stderr)
            self._json(503, STORAGE_DOWN)

    def _get(self):
        path = self.path.split("?", 1)[0]
        srv = self.server
        if path in STATIC:
            name, ctype = STATIC[path]
            self._send(200, (HERE / "static" / name).read_bytes(), f"{ctype}; charset=utf-8")
        elif path == "/api/consent":
            self._json(200, {"consent_version": CONSENT_VERSION})
        elif path == "/api/ping":
            ok = srv.authDb.ping() if hasattr(srv.authDb, "ping") else True
            backend = "supabase" if isinstance(srv.authDb, SupabaseAuthDB) else "sqlite"
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if ok:
                self._json(200, {"ok": True, "backend": backend, "status": "pong", "timestamp": now})
            else:
                self._json(503, {"ok": False, "backend": backend, "error": "database unreachable", "timestamp": now})
        elif path == "/api/languages":
            langs = get_available_languages(srv.items, srv.authDb)
            self._json(200, {"available": langs})
        elif path == "/api/auth/me":
            user = self._get_auth_user()
            if not user:
                return self._json(401, {"error": "unauthorized"})
            self._json(200, {"user": user})
        elif path == "/api/state":
            user = self._get_auth_user()
            if not user:
                return self._json(401, {"error": "unauthorized"})
            # Per-user label store (Supabase or SQLite)
            if hasattr(srv, "labelStore"):
                user_labels = srv.labelStore.get_labels(user["id"])
                prog = srv.labelStore.progress(user["id"])
                state = {
                    "items": srv.items,
                    "labels": {k: {f: v[f] for f in ("label", "comment", "time_spent", "timestamp")}
                               for k, v in user_labels.items()},
                    "progress": prog,
                    "pending": srv.labelStore.pending_count(user["id"]),
                    "annotator_id": user["username"],
                    "input_sha256": srv.sha, "classes": CLASSES,
                    "user": user,
                }
            else:
                # Legacy single-annotator LabelStore fallback
                s = srv.store
                with s.lock:
                    state = {
                        "items": srv.items,
                        "labels": {k: {f: v[f] for f in ("label", "comment", "time_spent", "timestamp")}
                                   for k, v in s.labels.items()},
                        "progress": s.progress(), "annotator_id": s.annotator,
                        "input_sha256": srv.sha, "classes": CLASSES,
                        "user": user}
            self._json(200, state)
        elif path == "/api/admin/users":
            admin = self._require_admin()
            if admin is None:
                return
            try:
                users = srv.authDb.list_all_users()
                label_stats = self._get_label_stats()
                total_items = srv.labelStore.total if hasattr(srv, "labelStore") else srv.store.total
                sheets = sorted({
                    i.get("sheet") or next((k for k, v in SHEETS.items() if v == i.get("language")), None)
                    for i in srv.items
                } - {None})
                for u in users:
                    uname = u["username"]
                    s = label_stats.get(uname, {})
                    u["labelled"] = s.get("total", 0)
                    u["faithful"] = s.get("faithful", 0)
                    u["hallucination"] = s.get("hallucination", 0)
                    u["uncertain"] = s.get("uncertain", 0)
                    u["last_active"] = s.get("last_active", "")
                self._json(200, {"users": users, "total_items": total_items, "sheets": sheets})
            except StorageUnavailable:
                raise
            except Exception as e:
                self._json(500, {"error": str(e)})
        elif path == "/api/admin/stats":
            admin = self._require_admin()
            if admin is None:
                return
            try:
                label_stats = self._get_label_stats()
                total_items = srv.labelStore.total if hasattr(srv, "labelStore") else srv.store.total
                total_labelled = sum(v["total"] for v in label_stats.values())
                self._json(200, {
                    "total_items": total_items,
                    "total_labelled": total_labelled,
                    "faithful": sum(v["faithful"] for v in label_stats.values()),
                    "hallucination": sum(v["hallucination"] for v in label_stats.values()),
                    "uncertain": sum(v["uncertain"] for v in label_stats.values()),
                    "annotators": len(label_stats),
                })
            except StorageUnavailable:
                raise
            except Exception as e:
                self._json(500, {"error": str(e)})
        elif path == "/api/admin/export":
            admin = self._require_admin()
            if admin is None:
                return
            try:
                query = self.path.split("?", 1)[1] if "?" in self.path else ""
                params = dict(qc.split("=", 1) for qc in query.split("&") if "=" in qc)
                target_uid = params.get("user_id")
                sheet = params.get("sheet")
                if sheet:
                    legacy_code = SHEETS.get(sheet)
                    sheet_items = [
                        i for i in srv.items
                        if (i.get("sheet") == sheet) or (not i.get("sheet") and legacy_code and i.get("language") == legacy_code)
                    ]
                    if not sheet_items:
                        return self._json(404, {"error": f"unknown or empty sheet {sheet!r}"})
                    ids = {i["item_id"] for i in sheet_items}
                    recs = [r for r in srv.labelStore.export_all() if r.get("item_id") in ids]
                    return self._csv(f"{sheet}.csv", self._build_csv(sheet_items, recs))
                if target_uid:
                    try:
                        uid = int(target_uid)
                    except ValueError:
                        return self._json(400, {"error": "invalid user_id"})
                    target_user = srv.authDb.get_user_by_id(uid)
                    if not target_user:
                        return self._json(404, {"error": "user not found"})
                    if hasattr(srv, "labelStore"):
                        raw_recs = srv.labelStore.export_user(uid, target_user["username"])
                        recs = [{**r, "annotator_id": target_user["username"]} for r in raw_recs.values()]
                    else:
                        recs = [r for r in srv.store.labels.values() if r.get("annotator_id") == target_user["username"]]
                    csv_text = self._build_csv(srv.items, recs)
                    return self._csv(f"{target_user['username']}_labels.csv", csv_text)
                else:
                    if hasattr(srv, "labelStore"):
                        recs = srv.labelStore.export_all()
                    else:
                        recs = list(srv.store.labels.values())
                    csv_text = self._build_csv(srv.items, recs)
                    return self._csv("all_annotators_labels.csv", csv_text)
            except StorageUnavailable:
                raise
            except Exception as e:
                self._json(500, {"error": str(e)})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        try:
            self._post()
        except StorageUnavailable as e:
            print(f"storage unavailable: {e}", file=sys.stderr)
            self._json(503, STORAGE_DOWN)

    @staticmethod
    def _consent_given(body):
        return body.get("consent") is True and body.get("consent_version") == CONSENT_VERSION

    def _admin_users_post(self, path, body, admin):
        """Admin user management: create, reset password, set languages, delete."""
        srv = self.server
        if path == "/api/admin/users/create":
            is_admin, langs = body.get("is_admin", False), body.get("languages", [])
            if not isinstance(is_admin, bool) or not isinstance(langs, list):
                return self._json(400, {"error": "is_admin must be a boolean and languages a list"})
            user = srv.authDb.create_user(body.get("username", ""), body.get("password", ""), is_admin)
            if langs:
                try:
                    user["languages"] = srv.authDb.set_user_languages(user["id"], langs)
                except AuthError:
                    srv.authDb.delete_user(user["id"])  # do not leave a half-created account behind
                    raise
            return self._json(200, {"user": {k: user[k] for k in ("id", "username", "is_admin", "languages")}})

        uid = body.get("user_id")
        if not isinstance(uid, int) or isinstance(uid, bool):
            return self._json(400, {"error": "user_id (int) required"})
        if path == "/api/admin/users/delete" and uid == admin["id"]:
            return self._json(400, {"error": "you cannot delete yourself"})
        if path != "/api/admin/users/password" and not srv.authDb.get_user_by_id(uid):
            return self._json(404, {"error": "user not found"})
        if path == "/api/admin/users/password":
            # ponytail: old JWTs of this user stay valid until they expire (no revocation column)
            if not srv.authDb.set_password(uid, body.get("password", "")):
                return self._json(404, {"error": "user not found"})
            return self._json(200, {"ok": True})
        if path == "/api/admin/users/languages":
            return self._json(200, {"languages": srv.authDb.set_user_languages(uid, body.get("languages"))})
        deleted = srv.labelStore.delete_user(uid)  # labels first, then the account
        srv.authDb.delete_user(uid)
        return self._json(200, {"ok": True, "deleted_labels": deleted})

    def _post(self):
        path = self.path.split("?", 1)[0]
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0:  # rfile.read(-1) would block until the client hangs up
            return self._json(400, {"error": "bad Content-Length"})
        if n > MAX_BODY:
            self.close_connection = True
            self._json(413, {"error": "body too large"})
            self.connection.settimeout(0.3)  # drain what the client sent so close() does not RST the 413 away
            try:
                while self.connection.recv(65536):
                    pass
            except OSError:
                pass
            return
        raw = self.rfile.read(n)
        allowed_posts = (
            "/api/annotator",
            "/api/label",
            "/api/export",
            "/api/auth/signup",
            "/api/auth/login",
            "/api/auth/consent",
            "/api/user/languages",
            "/api/admin/set_admin",
            "/api/admin/users/create",
            "/api/admin/users/password",
            "/api/admin/users/languages",
            "/api/admin/users/delete",
        )
        if path not in allowed_posts:
            return self._json(404, {"error": "not found"})
        srv, store = self.server, self.server.store
        try:
            if path == "/api/export":
                user = self._get_auth_user()
                if not user:
                    return self._json(401, {"error": "unauthorized"})
                if user.get("consent_version") != CONSENT_VERSION:
                    return self._json(403, CONSENT_REQUIRED)
                # Per-user export via new label store
                if hasattr(srv, "labelStore"):
                    user_labels = srv.labelStore.export_user(user["id"], user["username"])

                    try:
                        export_body = json.loads(raw.decode("utf-8")) if raw else {}
                    except ValueError:
                        export_body = {}
                    allow_partial = bool(export_body.get("allow_partial", False))

                    # only the user's own languages count (a dev-only labeller must not see pilot as "missing")
                    scope = user_scope(srv.items, user.get("languages"))
                    scope_ids = {i["item_id"] for i in scope}
                    done = {k: v for k, v in user_labels.items() if k in scope_ids}
                    missing = len(scope) - len(done)
                    if missing and not allow_partial:
                        return self._json(409, {
                            "error": f"{missing} item(s) still unlabelled",
                            "missing": missing,
                            "completed": len(done),
                            "total": len(scope),
                        })

                    recs = [{**r, "annotator_id": user["username"]} for r in done.values()]
                    items_to_export = [it for it in scope if it["item_id"] in done] if (missing and allow_partial) else scope
                    csv_text = self._build_csv(items_to_export, recs)
                    outDir = Path(srv.dataDir) / "export"
                    outDir.mkdir(exist_ok=True)
                    out = outDir / f"{user['username']}_labels.csv"
                    out.write_text(csv_text, encoding="utf-8", newline="")
                    return self._json(200, {
                        "path": str(out),
                        "rows": len(recs),
                        "csv": csv_text,
                        "filename": f"{user['username']}_labels.csv",
                        "partial": bool(missing),
                    })
                else:
                    with store.lock:
                        res = exportLabels(srv.dataDir, srv.devItems, store, srv.sha, srv.clock)
                        try:
                            csv_text = Path(res["path"]).read_text("utf-8")
                            res["csv"] = csv_text
                            res["filename"] = f"{store.annotator or 'dev_en'}.csv"
                        except OSError:
                            pass
                        return self._json(200, res)
            try:
                body = json.loads(raw.decode("utf-8"))
            except ValueError:
                return self._json(400, {"error": "body is not valid JSON"})
            if not isinstance(body, dict):
                return self._json(400, {"error": "body must be a JSON object"})

            # Auth: Signup
            if path == "/api/auth/signup":
                if not self._consent_given(body):
                    return self._json(400, CONSENT_REQUIRED)
                user = srv.authDb.create_user(body.get("username", ""), body.get("password", ""),
                                              consent_version=CONSENT_VERSION)
                token = srv.jwtMgr.create_token(user["id"], user["username"])
                return self._json(200, {"token": token, "user": user})

            # Auth: Login
            if path == "/api/auth/login":
                user = srv.authDb.verify_user(body.get("username", ""), body.get("password", ""))
                token = srv.jwtMgr.create_token(user["id"], user["username"])
                return self._json(200, {"token": token, "user": user})

            # Auth: accept the current consent text (admin-created accounts and reworded consent)
            if path == "/api/auth/consent":
                user = self._get_auth_user()
                if not user:
                    return self._json(401, {"error": "unauthorized"})
                if not self._consent_given(body):
                    return self._json(400, CONSENT_REQUIRED)
                srv.authDb.set_consent(user["id"], CONSENT_VERSION)
                return self._json(200, {"ok": True, "consent_version": CONSENT_VERSION})

            # User Languages Selection
            if path == "/api/user/languages":
                user = self._get_auth_user()
                if not user:
                    return self._json(401, {"error": "unauthorized"})
                langs = srv.authDb.set_user_languages(user["id"], body.get("languages", []))
                return self._json(200, {"languages": langs})

            # Admin: toggle admin flag
            if path == "/api/admin/set_admin":
                admin = self._require_admin()
                if admin is None:
                    return
                target_id = body.get("user_id")
                new_val = body.get("is_admin")
                if not isinstance(target_id, int) or not isinstance(new_val, bool):
                    return self._json(400, {"error": "user_id (int) and is_admin (bool) required"})
                if not new_val:
                    if target_id == admin["id"]:
                        return self._json(400, {"error": "you cannot remove your own admin access"})
                    others = [u for u in srv.authDb.list_all_users() if u["is_admin"] and u["id"] != target_id]
                    if not others:
                        return self._json(400, {"error": "at least one admin must remain"})
                found = srv.authDb.set_admin(target_id, new_val)
                if not found:
                    return self._json(404, {"error": "user not found"})
                return self._json(200, {"ok": True, "user_id": target_id, "is_admin": new_val})

            if path.startswith("/api/admin/users/"):
                admin = self._require_admin()
                if admin is None:
                    return
                return self._admin_users_post(path, body, admin)

            if path == "/api/annotator":
                if hasattr(srv, "labelStore"):
                    # With per-user label store, annotator is always the logged-in user
                    user = self._get_auth_user()
                    aid = user["username"] if user else body.get("annotator_id")
                    return self._json(200, {"annotator_id": aid})
                store.setAnnotator(body.get("annotator_id"))
                return self._json(200, {"annotator_id": store.annotator})

            # /api/label
            missing_fields = [k for k in ("item_id", "label", "comment", "delta") if k not in body]
            if missing_fields:
                return self._json(400, {"error": f"missing fields {missing_fields}"})

            if hasattr(srv, "labelStore"):
                # Per-user label store path
                user = self._get_auth_user()
                if not user:
                    return self._json(401, {"error": "unauthorized"})
                if user.get("consent_version") != CONSENT_VERSION:
                    return self._json(403, CONSENT_REQUIRED)
                target_item = next((i for i in srv.items if i["item_id"] == body["item_id"]), None)
                if target_item and not target_item.get("is_practice") and any(i.get("is_practice") for i in srv.items):
                    cache = getattr(srv.labelStore, "_cache", None)
                    existing_labels = (
                        cache[user["id"]]
                        if (isinstance(cache, dict) and user["id"] in cache)
                        else srv.labelStore.get_labels(user["id"])
                    )
                    rem, tot = _practice_remaining_for(srv.items, target_item, existing_labels)
                    if rem > 0:
                        return self._json(403, {
                            "error": f"Complete all {tot} practice dialogues first ({rem} remaining).",
                            "practice_remaining": rem,
                            "practice_total": tot,
                        })
                try:
                    rec = srv.labelStore.record(
                        user["id"], user["username"],
                        body["item_id"], body["label"], body["comment"], body["delta"],
                        srv.clock,
                    )
                    prog = srv.labelStore.progress(user["id"])
                except LabelError as e:
                    return self._json(400, {"error": str(e)})
                return self._json(200, {
                    "record": rec, "progress": prog,
                    "synced": rec["synced"],
                    "pending": rec["pending"],
                })
            else:
                # Legacy single-annotator path
                if store.annotator is None:
                    user = self._get_auth_user()
                    if user and not store.labels:
                        try:
                            store.setAnnotator(user["username"])
                        except StoreError:
                            pass
                if store.annotator is None:
                    return self._json(409, {"error": "annotator not set"})
                rec = store.record(body["item_id"], body["label"], body["comment"], body["delta"])
                self._json(200, {"record": rec, "progress": store.progress()})
        except UserExistsError as e:
            self._json(409, {"error": str(e)})
        except InvalidCredentialsError as e:
            self._json(401, {"error": str(e)})
        except AuthError as e:
            self._json(400, {"error": str(e)})
        except IncompleteError as e:
            self._json(409, {"error": str(e), "missing": e.missing})
        except AnnotatorLocked as e:
            self._json(409, {"error": str(e)})
        except StoreError as e:
            self._json(400, {"error": str(e)})
        except (ExportError, OSError) as e:
            self._json(500, {"error": str(e)})


def _clean_bind_host(raw_host: str) -> str:
    """Sanitize bind host for cloud container environments. URLs/domains fallback to 0.0.0.0."""
    if not raw_host:
        return "127.0.0.1"
    h = str(raw_host).strip()
    # Strip scheme/path if user accidentally supplied a full URL
    h = re.sub(r"^https?://", "", h).split("/")[0].split(":")[0].strip()
    is_cloud = bool("PORT" in os.environ or "RAILWAY_ENVIRONMENT" in os.environ or "RENDER" in os.environ)
    if is_cloud:
        # In cloud environments, any non-localhost host must bind to 0.0.0.0
        if h not in ("127.0.0.1", "localhost"):
            return "0.0.0.0"
    return h or "127.0.0.1"


def makeServer(dataDir, port=0, host="127.0.0.1", clock=time.time, authDb=None, jwtMgr=None, labelStore=None):
    if callable(host) and clock == time.time:
        clock, host = host, "127.0.0.1"
    bind_host = _clean_bind_host(host)
    dataDir = Path(dataDir)
    items, devItems, sha = loadSheets(dataDir)
    store = LabelStore(dataDir, devItems, sha, clock)
    try:
        srv = Server((bind_host, port), Handler)
    except socket.gaierror:
        try:
            srv = Server(("0.0.0.0", port), Handler)
        except OSError:
            if not port:
                raise
            srv = Server(("0.0.0.0", 0), Handler)
    except OSError:
        if not port:
            raise
        srv = Server((bind_host, 0), Handler)
    srv.dataDir, srv.items, srv.sha, srv.store, srv.clock = dataDir, items, sha, store, clock
    srv.devItems = devItems
    srv.authDb = authDb if authDb is not None else get_auth_db(dataDir / "users.db")
    srv.jwtMgr = jwtMgr if jwtMgr is not None else JWTManager(dataDir / ".jwt_secret")
    # Per-user label store matches authDb mode (Supabase if SupabaseAuthDB, else SQLite)
    item_ids = {i["item_id"] for i in items}
    if labelStore is not None:
        srv.labelStore = labelStore
    elif isinstance(srv.authDb, SupabaseAuthDB):
        srv.labelStore = get_label_store(item_ids, len(items), dataDir, srv.authDb.url, srv.authDb.key)
    else:
        srv.labelStore = SQLiteLabelStore(dataDir / "labels.db", item_ids, len(items))
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(HERE.parent / "data"))
    # PORT env var is set by Render/Railway (and other PaaS); --port overrides it; fallback 8765 for local
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8765)))
    # Automatically bind 0.0.0.0 in cloud environments (Railway, Render, etc.), 127.0.0.1 for local
    default_host = "0.0.0.0" if ("PORT" in os.environ or "RENDER" in os.environ or "RAILWAY_ENVIRONMENT" in os.environ) else "127.0.0.1"
    raw_host = os.environ.get("HOST", default_host)
    ap.add_argument("--host", default=_clean_bind_host(raw_host))
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--make-admin", metavar="USERNAME", help="Grant admin to this user then exit")
    ap.add_argument("--ping-db", action="store_true", help="Ping the database once to check connectivity then exit")
    a = ap.parse_args(argv)

    if a.ping_db:
        db = get_auth_db(Path(a.data) / "users.db")
        backend = "Supabase" if isinstance(db, SupabaseAuthDB) else "SQLite"
        target = getattr(db, "url", str(Path(a.data) / "users.db"))
        print(f"Pinging {backend} database ({target})...")
        if hasattr(db, "ping") and db.ping():
            print(f"OK: {backend} database responded successfully.")
            return 0
        else:
            print(f"ERROR: {backend} database failed to respond.", file=sys.stderr)
            return 2

    if a.make_admin:
        db = get_auth_db(Path(a.data) / "users.db")
        users = db.list_all_users()
        match = next((u for u in users if u["username"].lower() == a.make_admin.lower()), None)
        if not match:
            print(f"ERROR: user '{a.make_admin}' not found", file=sys.stderr)
            return 2
        db.set_admin(match["id"], True)
        print(f"OK: '{match['username']}' is now an admin.")  # ASCII: Windows consoles are often cp1252
        return 0
    try:
        srv = makeServer(a.data, a.port, a.host)
    except (SheetError, StoreError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    host_display = a.host if a.host != "0.0.0.0" else "127.0.0.1"
    url = f"http://{host_display}:{srv.server_address[1]}/"
    print(f"DevSetLabel running at {url}", flush=True)

    keepalive = DatabaseKeepAlive(srv.authDb)
    keepalive.start()

    if not a.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        keepalive.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
