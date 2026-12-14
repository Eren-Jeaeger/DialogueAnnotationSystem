"""Authentication and user management module supporting Supabase and local SQLite with bcrypt and JWT."""
import os
import re
import secrets
import sqlite3
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import bcrypt
import jwt
import requests

from labels import StorageUnavailable

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

# Fixed set of 12 supported languages with English and native names
DEFAULT_LANGUAGES = [
    {"code": "en", "name": "English"},
    {"code": "en_dev", "name": "English (dev)"},
    {"code": "en_pilot", "name": "English (pilot)"},
    {"code": "ur", "name": "Urdu (اردو)"},
    {"code": "fi", "name": "Finnish (Suomi)"},
    {"code": "pl", "name": "Polish (Polski)"},
    {"code": "de", "name": "German (Deutsch)"},
    {"code": "es", "name": "Spanish (Español)"},
    {"code": "nl", "name": "Dutch (Nederlands)"},
    {"code": "ar", "name": "Arabic (العربية)"},
    {"code": "hi", "name": "Hindi (हिन्दी)"},
    {"code": "bn", "name": "Bengali (বাংলা)"},
    {"code": "ne", "name": "Nepali (नेपाली)"},
    {"code": "hr", "name": "Croatian (Hrvatski)"},
]


class AuthError(ValueError):
    """Base error for authentication operations."""
    pass


class UserExistsError(AuthError):
    """Raised when registering an existing username."""
    pass


class InvalidCredentialsError(AuthError):
    """Raised when username/password is incorrect."""
    pass


def _hash_password(password: str) -> str:
    """Validate and bcrypt-hash a password."""
    pwd = SQLiteAuthDB.validate_password(password)
    return bcrypt.hashpw(pwd.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JWTManager:
    """Manages encoding and decoding of JSON Web Tokens (JWT)."""

    def __init__(self, secret_path: Path):
        self.secret_path = Path(secret_path)
        self.secret = self._load_or_create_secret()

    def _load_or_create_secret(self) -> str:
        # Check environment variable first
        env_secret = os.getenv("JWT_SECRET", "").strip()
        if len(env_secret) >= 32:
            return env_secret

        if self.secret_path.exists():
            try:
                secret = self.secret_path.read_text("utf-8").strip()
                if len(secret) >= 32:
                    return secret
            except OSError:
                pass

        # Generate 64-char (32-byte hex) cryptographically secure secret
        secret = secrets.token_hex(32)
        try:
            self.secret_path.parent.mkdir(parents=True, exist_ok=True)
            self.secret_path.write_text(secret, encoding="utf-8")
        except OSError:
            pass
        return secret

    def create_token(self, user_id: int, username: str, expires_hours: int = 72) -> str:
        """Create a signed JWT with expiration."""
        now = datetime.now(timezone.utc)
        payload = {
            "sub": str(user_id),
            "user_id": user_id,
            "username": username,
            "iat": now,
            "exp": now + timedelta(hours=expires_hours),
        }
        return jwt.encode(payload, self.secret, algorithm="HS256")

    # ponytail: tokens stay valid until they expire after a password reset (no revocation column);
    # a deleted user's token fails anyway because the user lookup returns None.
    def decode_token(self, token: str) -> Optional[Dict[str, Any]]:
        """Decode and validate a JWT. Returns payload dict or None if invalid/expired."""
        try:
            payload = jwt.decode(token, self.secret, algorithms=["HS256"])
            return payload
        except (jwt.PyJWTError, ValueError):
            return None


class SQLiteAuthDB:
    """Thread-safe SQLite database for user accounts, bcrypt password hashes, and language preferences."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_db(self):
        with self.lock:
            with self._get_connection() as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT UNIQUE NOT NULL COLLATE NOCASE,
                        password_hash TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        is_admin INTEGER NOT NULL DEFAULT 0
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS user_languages (
                        user_id INTEGER NOT NULL,
                        language_code TEXT NOT NULL,
                        PRIMARY KEY (user_id, language_code),
                        FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
                    )
                """)
                # Migration: add is_admin to existing DBs that predate this column
                for ddl in ("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0",
                            "ALTER TABLE users ADD COLUMN consent_version TEXT",
                            "ALTER TABLE users ADD COLUMN consented_at TEXT"):
                    try:
                        conn.execute(ddl)
                    except sqlite3.OperationalError:
                        pass  # column already exists
                conn.commit()

    @staticmethod
    def validate_username(username: str) -> str:
        if not isinstance(username, str):
            raise AuthError("Username must be a string")
        username = username.strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", username):
            raise AuthError("Username must be 1-32 letters, digits, '_' or '-'")
        return username

    @staticmethod
    def validate_password(password: str) -> str:
        if not isinstance(password, str) or len(password) < 4:
            raise AuthError("Password must be at least 4 characters")
        if len(password) > 128:
            raise AuthError("Password cannot exceed 128 characters")
        return password

    def create_user(self, username: str, password: str, is_admin: bool = False,
                    consent_version: Optional[str] = None) -> Dict[str, Any]:
        """Hash password using bcrypt and store new user in database."""
        uname = self.validate_username(username)
        pw_hash = _hash_password(password)
        now_iso = _now_iso()
        consented_at = now_iso if consent_version else None

        with self.lock:
            with self._get_connection() as conn:
                try:
                    cursor = conn.cursor()
                    cursor.execute(
                        "INSERT INTO users (username, password_hash, created_at, is_admin, consent_version, consented_at)"
                        " VALUES (?, ?, ?, ?, ?, ?)",
                        (uname, pw_hash, now_iso, 1 if is_admin else 0, consent_version, consented_at),
                    )
                    user_id = cursor.lastrowid
                    conn.commit()
                except sqlite3.IntegrityError:
                    raise UserExistsError(f"Username '{uname}' is already registered")

        return {"id": user_id, "username": uname, "languages": [], "is_admin": is_admin,
                "consent_version": consent_version}

    def verify_user(self, username: str, password: str) -> Dict[str, Any]:
        """Verify username and password via bcrypt. Returns user dict on success."""
        if not username or not password:
            raise InvalidCredentialsError("Username and password are required")
        uname = username.strip()

        with self.lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT id, username, password_hash, is_admin, consent_version FROM users WHERE username = ?",
                    (uname,),
                ).fetchone()

        if not row:
            raise InvalidCredentialsError("Invalid username or password")

        if not bcrypt.checkpw(password.encode("utf-8"), row["password_hash"].encode("utf-8")):
            raise InvalidCredentialsError("Invalid username or password")

        languages = self.get_user_languages(row["id"])
        return {"id": row["id"], "username": row["username"], "languages": languages,
                "is_admin": bool(row["is_admin"]), "consent_version": row["consent_version"]}

    def get_user_by_id(self, user_id: int) -> Optional[Dict[str, Any]]:
        """Retrieve user profile and selected languages by user ID."""
        with self.lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT id, username, is_admin, consent_version FROM users WHERE id = ?",
                    (user_id,),
                ).fetchone()

        if not row:
            return None

        languages = self.get_user_languages(row["id"])
        return {"id": row["id"], "username": row["username"], "languages": languages,
                "is_admin": bool(row["is_admin"]), "consent_version": row["consent_version"]}

    def get_user_languages(self, user_id: int) -> List[str]:
        """Get list of language codes selected by user."""
        with self.lock:
            with self._get_connection() as conn:
                rows = conn.execute(
                    "SELECT language_code FROM user_languages WHERE user_id = ? ORDER BY language_code",
                    (user_id,),
                ).fetchall()
        return [r["language_code"] for r in rows]

    def set_user_languages(self, user_id: int, languages: List[str]) -> List[str]:
        """Set (replace) the selected languages for a user. Supports multiple languages."""
        if not isinstance(languages, list):
            raise AuthError("languages must be a list of language codes")

        cleaned = []
        for lang in languages:
            if not isinstance(lang, str):
                continue
            code = lang.strip().lower()
            if code and code not in cleaned:
                cleaned.append(code)

        if not cleaned:
            raise AuthError("Please select at least one language")

        with self.lock:
            with self._get_connection() as conn:
                user_check = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
                if not user_check:
                    raise AuthError("User not found")

                conn.execute("DELETE FROM user_languages WHERE user_id = ?", (user_id,))
                for code in cleaned:
                    conn.execute(
                        "INSERT INTO user_languages (user_id, language_code) VALUES (?, ?)",
                        (user_id, code),
                    )
                conn.commit()

        return cleaned

    def list_all_users(self) -> List[Dict[str, Any]]:
        """Return all users with id, username, is_admin, created_at, and their languages."""
        with self.lock:
            with self._get_connection() as conn:
                rows = conn.execute(
                    "SELECT id, username, is_admin, created_at, consent_version, consented_at"
                    " FROM users ORDER BY created_at ASC, id ASC"
                ).fetchall()
        users = []
        for row in rows:
            langs = self.get_user_languages(row["id"])
            users.append({
                "id": row["id"],
                "username": row["username"],
                "is_admin": bool(row["is_admin"]),
                "created_at": row["created_at"],
                "consent_version": row["consent_version"],
                "consented_at": row["consented_at"],
                "languages": langs,
            })
        return users

    def set_password(self, user_id: int, password: str) -> bool:
        """Store a new bcrypt hash. Returns False if the user does not exist."""
        pw_hash = _hash_password(password)
        with self.lock:
            with self._get_connection() as conn:
                cur = conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (pw_hash, user_id))
                conn.commit()
                return cur.rowcount > 0

    def delete_user(self, user_id: int) -> bool:
        """Delete the user and their language rows. Returns False if the user does not exist."""
        with self.lock:
            with self._get_connection() as conn:
                conn.execute("DELETE FROM user_languages WHERE user_id = ?", (user_id,))
                cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
                conn.commit()
                return cur.rowcount > 0

    def set_consent(self, user_id: int, consent_version: str) -> bool:
        """Record that the user accepted this consent version now. False if no such user."""
        with self.lock:
            with self._get_connection() as conn:
                cur = conn.execute(
                    "UPDATE users SET consent_version = ?, consented_at = ? WHERE id = ?",
                    (consent_version, _now_iso(), user_id))
                conn.commit()
                return cur.rowcount > 0

    def set_admin(self, user_id: int, is_admin: bool) -> bool:
        """Toggle the is_admin flag for a user. Returns True if user was found."""
        with self.lock:
            with self._get_connection() as conn:
                cur = conn.execute(
                    "UPDATE users SET is_admin = ? WHERE id = ?",
                    (1 if is_admin else 0, user_id),
                )
                conn.commit()
                return cur.rowcount > 0

    def ping(self) -> bool:
        """Lightweight database connectivity check."""
        try:
            with self.lock:
                with self._get_connection() as conn:
                    conn.execute("SELECT 1").fetchone()
            return True
        except Exception:
            return False


class SupabaseAuthDB:
    """Supabase PostgreSQL storage via PostgREST API with bcrypt password hashing and multiple languages."""

    def __init__(self, supabase_url: str, supabase_key: str):
        self.url = supabase_url.rstrip("/")
        self.key = supabase_key
        self.session = requests.Session()
        self.session.headers.update({
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        })

    def _patch_user(self, user_id: int, fields: Dict[str, Any], what: str) -> bool:
        """PATCH one user row. False if no such user; StorageUnavailable on network/HTTP failure."""
        try:
            resp = self.session.patch(
                f"{self.url}/rest/v1/users",
                params={"id": f"eq.{user_id}"},
                headers={"Prefer": "return=representation"},
                json=fields,
                timeout=10,
            )
        except requests.RequestException as e:
            raise StorageUnavailable(f"Supabase {what} failed: {e}")
        if not resp.ok:
            raise StorageUnavailable(f"Supabase error ({resp.status_code}) on {what}")
        return len(resp.json()) > 0

    def create_user(self, username: str, password: str, is_admin: bool = False,
                    consent_version: Optional[str] = None) -> Dict[str, Any]:
        """Create new user in Supabase with bcrypt password hash."""
        uname = SQLiteAuthDB.validate_username(username)
        pw_hash = _hash_password(password)
        now_iso = _now_iso()
        row = {"username": uname, "password_hash": pw_hash, "created_at": now_iso, "is_admin": bool(is_admin)}
        if consent_version:
            row.update(consent_version=consent_version, consented_at=now_iso)

        try:
            resp = self.session.post(
                f"{self.url}/rest/v1/users",
                headers={"Prefer": "return=representation"},
                json=row,
                timeout=10,
            )
        except requests.RequestException as e:
            raise AuthError(f"Could not connect to Supabase: {e}")

        if resp.status_code == 409 or "23505" in resp.text:
            raise UserExistsError(f"Username '{uname}' is already registered")
        if not resp.ok:
            raise AuthError(f"Supabase error ({resp.status_code}): {resp.text}")

        data = resp.json()
        if not data:
            raise AuthError("Supabase returned empty user record")
        return {"id": data[0]["id"], "username": data[0]["username"], "languages": [],
                "is_admin": bool(data[0].get("is_admin", False)), "consent_version": data[0].get("consent_version")}

    def verify_user(self, username: str, password: str) -> Dict[str, Any]:
        """Verify username and password via bcrypt against Supabase."""
        if not username or not password:
            raise InvalidCredentialsError("Username and password are required")
        uname = username.strip()

        try:
            resp = self.session.get(
                f"{self.url}/rest/v1/users",
                params={"username": f"ilike.{uname}", "select": "id,username,password_hash,is_admin,consent_version"},
                timeout=10,
            )
        except requests.RequestException as e:
            raise AuthError(f"Could not connect to Supabase: {e}")

        if not resp.ok:
            raise AuthError(f"Supabase error ({resp.status_code}): {resp.text}")

        rows = resp.json()
        if not rows:
            raise InvalidCredentialsError("Invalid username or password")

        user = rows[0]
        if not bcrypt.checkpw(password.encode("utf-8"), user["password_hash"].encode("utf-8")):
            raise InvalidCredentialsError("Invalid username or password")

        languages = self.get_user_languages(user["id"])
        return {"id": user["id"], "username": user["username"], "languages": languages,
                "is_admin": bool(user.get("is_admin", False)), "consent_version": user.get("consent_version")}

    def get_user_by_id(self, user_id: int) -> Optional[Dict[str, Any]]:
        """Retrieve user profile and selected languages from Supabase."""
        try:
            resp = self.session.get(
                f"{self.url}/rest/v1/users",
                params={"id": f"eq.{user_id}", "select": "id,username,is_admin,consent_version"},
                timeout=10,
            )
        except requests.RequestException as e:
            raise StorageUnavailable(f"Supabase user lookup failed: {e}")

        if not resp.ok:
            raise StorageUnavailable(f"Supabase error ({resp.status_code}) on user lookup")
        rows = resp.json()
        if not rows:
            return None
        user = rows[0]
        languages = self.get_user_languages(user["id"])
        return {"id": user["id"], "username": user["username"], "languages": languages,
                "is_admin": bool(user.get("is_admin", False)), "consent_version": user.get("consent_version")}

    def get_user_languages(self, user_id: int) -> List[str]:
        """Fetch list of selected languages for user from Supabase."""
        try:
            resp = self.session.get(
                f"{self.url}/rest/v1/user_languages",
                params={"user_id": f"eq.{user_id}", "select": "language_code", "order": "language_code.asc"},
                timeout=10,
            )
        except requests.RequestException as e:
            raise StorageUnavailable(f"Supabase language lookup failed: {e}")

        if not resp.ok:
            raise StorageUnavailable(f"Supabase error ({resp.status_code}) on language lookup")
        rows = resp.json()
        return [r["language_code"] for r in rows]

    def set_user_languages(self, user_id: int, languages: List[str]) -> List[str]:
        """Set (replace) the selected languages for a user in Supabase."""
        if not isinstance(languages, list):
            raise AuthError("languages must be a list of language codes")

        cleaned = []
        for lang in languages:
            if not isinstance(lang, str):
                continue
            code = lang.strip().lower()
            if code and code not in cleaned:
                cleaned.append(code)

        if not cleaned:
            raise AuthError("Please select at least one language")

        user = self.get_user_by_id(user_id)
        if not user:
            raise AuthError("User not found")

        try:
            # Delete old languages
            del_resp = self.session.delete(
                f"{self.url}/rest/v1/user_languages",
                params={"user_id": f"eq.{user_id}"},
                timeout=10,
            )
            if not del_resp.ok:
                raise AuthError(f"Supabase error deleting languages: {del_resp.text}")

            # Insert new languages
            entries = [{"user_id": user_id, "language_code": code} for code in cleaned]
            ins_resp = self.session.post(
                f"{self.url}/rest/v1/user_languages",
                json=entries,
                timeout=10,
            )
            if not ins_resp.ok:
                raise AuthError(f"Supabase error saving languages: {ins_resp.text}")
        except requests.RequestException as e:
            raise AuthError(f"Could not connect to Supabase: {e}")

        return cleaned

    def list_all_users(self) -> List[Dict[str, Any]]:
        """Return all users with their languages from Supabase."""
        rows: List[Dict[str, Any]] = []
        page_size = SUPABASE_PAGE_SIZE
        offset = 0
        while True:
            try:
                resp = self.session.get(
                    f"{self.url}/rest/v1/users",
                    params={
                        "select": "id,username,is_admin,created_at,consent_version,consented_at",
                        "order": "created_at.asc,id.asc",
                        "limit": str(page_size),
                        "offset": str(offset),
                    },
                    timeout=10,
                )
            except requests.RequestException as e:
                raise AuthError(f"Could not connect to Supabase: {e}")
            if not resp.ok:
                raise AuthError(f"Supabase error ({resp.status_code}): {resp.text}")
            batch = resp.json()
            if not isinstance(batch, list):
                raise AuthError("Supabase returned non-list user payload")
            rows.extend(batch)
            if len(batch) < page_size:
                break
            offset += len(batch)
        users = []
        for row in rows:
            langs = self.get_user_languages(row["id"])
            users.append({
                "id": row["id"],
                "username": row["username"],
                "is_admin": bool(row.get("is_admin", False)),
                "created_at": row.get("created_at", ""),
                "consent_version": row.get("consent_version"),
                "consented_at": row.get("consented_at"),
                "languages": langs,
            })
        return users

    def set_password(self, user_id: int, password: str) -> bool:
        """Store a new bcrypt hash. Returns False if the user does not exist."""
        return self._patch_user(user_id, {"password_hash": _hash_password(password)}, "password update")

    def delete_user(self, user_id: int) -> bool:
        """Delete the user (languages and labels cascade in the schema). False if no such user."""
        try:
            resp = self.session.delete(
                f"{self.url}/rest/v1/users",
                params={"id": f"eq.{user_id}"},
                headers={"Prefer": "return=representation"},
                timeout=10,
            )
        except requests.RequestException as e:
            raise StorageUnavailable(f"Supabase user delete failed: {e}")
        if not resp.ok:
            raise StorageUnavailable(f"Supabase error ({resp.status_code}) on user delete")
        return len(resp.json()) > 0

    def set_consent(self, user_id: int, consent_version: str) -> bool:
        """Record that the user accepted this consent version now. False if no such user."""
        return self._patch_user(
            user_id, {"consent_version": consent_version, "consented_at": _now_iso()}, "consent update")

    def set_admin(self, user_id: int, is_admin: bool) -> bool:
        """Toggle the is_admin flag for a user in Supabase. Returns True if user was found."""
        try:
            resp = self.session.patch(
                f"{self.url}/rest/v1/users",
                params={"id": f"eq.{user_id}"},
                headers={"Prefer": "return=representation"},
                json={"is_admin": is_admin},
                timeout=10,
            )
        except requests.RequestException as e:
            raise AuthError(f"Could not connect to Supabase: {e}")
        if not resp.ok:
            raise AuthError(f"Supabase error ({resp.status_code}): {resp.text}")
        return len(resp.json()) > 0

    def ping(self) -> bool:
        """Lightweight HTTP REST check against Supabase to keep connection and project warm/awake."""
        try:
            resp = self.session.get(
                f"{self.url}/rest/v1/languages",
                params={"select": "code", "limit": "1"},
                timeout=10,
            )
            if resp.ok:
                return True
            fallback = self.session.get(
                f"{self.url}/rest/v1/users",
                params={"select": "id", "limit": "1"},
                timeout=10,
            )
            return fallback.ok
        except Exception as e:
            print(f"Supabase ping failed: {e}", file=sys.stderr)
            return False


class DatabaseKeepAlive:
    """Runs a periodic background ping against Supabase / database to prevent idle pauses and cold sleeps."""

    def __init__(self, auth_db, interval_seconds: int = 300):
        self.auth_db = auth_db
        env_val = os.environ.get("SUPABASE_PING_INTERVAL_SECONDS", "").strip()
        if env_val.isdigit():
            self.interval = max(30, int(env_val))
        else:
            self.interval = max(30, int(interval_seconds))
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="db-keepalive")
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)

    def ping_now(self) -> bool:
        backend_name = "Supabase" if isinstance(self.auth_db, SupabaseAuthDB) else "Database"
        try:
            ok = self.auth_db.ping() if hasattr(self.auth_db, "ping") else True
            now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            if ok:
                if os.environ.get("DEBUG_PING", "").lower() in ("1", "true"):
                    print(f"[{now}] {backend_name} keep-alive: OK", flush=True)
            else:
                print(f"[{now}] {backend_name} keep-alive: FAILED", file=sys.stderr, flush=True)
            return ok
        except Exception as e:
            print(f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}] {backend_name} keep-alive error: {e}", file=sys.stderr, flush=True)
            return False

    def _run(self):
        # Initial ping after brief startup delay (5 seconds)
        if not self._stop_event.wait(5):
            self.ping_now()

        while not self._stop_event.wait(self.interval):
            self.ping_now()


# Alias for backward compatibility
AuthDB = SQLiteAuthDB


def get_auth_db(db_path: Path, supabase_url: Optional[str] = None, supabase_key: Optional[str] = None):
    """Factory returning SupabaseAuthDB if credentials exist, otherwise local SQLiteAuthDB."""
    url = supabase_url or os.getenv("SUPABASE_URL")
    key = supabase_key or os.getenv("SUPABASE_KEY")
    if url and key and url.startswith("http"):
        return SupabaseAuthDB(url, key)
    return SQLiteAuthDB(db_path)


LANGUAGE_TIMEOUT = 5
SUPABASE_PAGE_SIZE = 1000


def _supabase_languages(auth_db) -> Optional[List[Dict[str, str]]]:
    """Language rows from the Supabase `languages` table, or None (logged) when unusable."""
    try:
        resp = auth_db.session.get(
            f"{auth_db.url}/rest/v1/languages",
            params={"select": "code,name,native_name"},
            timeout=LANGUAGE_TIMEOUT,
        )
        if not resp.ok:
            raise AuthError(f"HTTP {resp.status_code}")
        rows = resp.json()
        if not isinstance(rows, list):
            raise AuthError("response is not a list")
    except (OSError, ValueError, AuthError) as e:  # requests errors are OSErrors too
        print(f"languages: Supabase list unavailable, using defaults: {e}", file=sys.stderr)
        return None
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip().lower()
        name = str(row.get("name") or "").strip()
        native = str(row.get("native_name") or "").strip()
        if not code or not name:
            continue
        out.append({"code": code, "name": f"{name} ({native})" if native and native != name else name})
    if not out:
        print("languages: Supabase list is empty, using defaults", file=sys.stderr)
        return None
    order = {d["code"]: n for n, d in enumerate(DEFAULT_LANGUAGES)}
    out.sort(key=lambda d: (order.get(d["code"], len(order)), "" if d["code"] in order else d["name"]))
    return out


def get_available_languages(items: Optional[List[Dict[str, Any]]] = None, auth_db=None) -> List[Dict[str, str]]:
    """Return available languages, ensuring any language present in dataset is represented."""
    fetched = _supabase_languages(auth_db) if isinstance(auth_db, SupabaseAuthDB) else None
    known = {item["code"]: dict(item) for item in (fetched or DEFAULT_LANGUAGES)}
    defaults = {item["code"]: item for item in DEFAULT_LANGUAGES}
    if items:
        for it in items:
            lang = it.get("language")
            if lang and isinstance(lang, str):
                code = lang.strip().lower()
                if code and code not in known:
                    known[code] = dict(defaults.get(code, {"code": code, "name": code.upper()}))
    return list(known.values())
