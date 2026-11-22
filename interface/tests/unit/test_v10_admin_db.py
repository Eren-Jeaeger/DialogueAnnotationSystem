"""v10 unit tests: admin user management storage (both backends) and label-store delete_user, plus consent basics.

Seams assumed (code agent must match; names are from contract_v10.md):
  SQLiteAuthDB / SupabaseAuthDB: create_user(username, password, is_admin=False), set_password(user_id, password) -> bool,
    delete_user(user_id) -> bool.
  SupabaseAuthDB uses self.session.post / .patch / .delete (MagicMock in tests). set_password PATCHes
    /rest/v1/users with params id=eq.N and json {"password_hash": <bcrypt>}, Prefer return=representation, and answers
    True iff the returned list is non-empty. delete_user DELETEs /rest/v1/users with params id=eq.N and
    Prefer return=representation, True iff the returned list is non-empty (languages cascade server side).
    Network errors and non-2xx raise labels.StorageUnavailable.
  Label stores: delete_user(user_id) -> int (labels removed); Supabase issues
    session.request("DELETE", ".../rest/v1/labels", params={"user_id": "eq.N"}, headers Prefer return=representation).
  Consent: app.CONSENT_VERSION == "v1-" + sha256(static/consent.html bytes).hexdigest()[:12], computed at import.
  SQLiteAuthDB adds users.consent_version TEXT and users.consented_at TEXT by ALTER TABLE migration.
"""
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from unittest.mock import MagicMock

import bcrypt
import pytest
import requests

import auth
import labels
from conftest import IF


@pytest.fixture(autouse=True)
def noRealSupabase(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "off")
    monkeypatch.setenv("SUPABASE_KEY", "off")


class R:
    def __init__(self, ok=True, status=200, body=None):
        self.ok, self.status_code, self.text, self._b = ok, status, "boom", ([] if body is None else body)

    def json(self):
        return self._b


@pytest.fixture
def sqlite(tmp_path):
    return auth.SQLiteAuthDB(tmp_path / "users.db")


@pytest.fixture
def supa():
    db = auth.SupabaseAuthDB("https://mock-proj.supabase.co", "mock-anon-key")
    db.session = MagicMock()
    return db


# ------------------------------------------------------------ SQLite auth db

def test_sqlite_create_user_with_is_admin_true_is_stored_as_admin(sqlite):
    u = sqlite.create_user("boss", "pw-1234", is_admin=True)
    assert u["is_admin"] is True
    assert sqlite.get_user_by_id(u["id"])["is_admin"] is True


def test_sqlite_create_user_defaults_to_non_admin(sqlite):
    assert sqlite.get_user_by_id(sqlite.create_user("w", "pw-1234")["id"])["is_admin"] is False


def test_sqlite_duplicate_username_is_rejected_case_insensitively(sqlite):
    sqlite.create_user("Anna", "pw-1234")
    with pytest.raises(auth.AuthError, match="(?i)taken|exists|already"):
        sqlite.create_user("anna", "pw-5678")


def test_sqlite_set_password_makes_old_fail_and_new_verify(sqlite):
    u = sqlite.create_user("anna", "old-pass")
    assert sqlite.set_password(u["id"], "new-pass") is True
    with pytest.raises(auth.InvalidCredentialsError):
        sqlite.verify_user("anna", "old-pass")
    assert sqlite.verify_user("anna", "new-pass")["id"] == u["id"]


def test_sqlite_set_password_stores_a_bcrypt_hash_not_plaintext(sqlite, tmp_path):
    u = sqlite.create_user("anna", "old-pass")
    sqlite.set_password(u["id"], "new-pass")
    h = sqlite3.connect(tmp_path / "users.db").execute("select password_hash from users where id=?", (u["id"],)).fetchone()[0]
    assert h != "new-pass" and bcrypt.checkpw(b"new-pass", h.encode())


def test_sqlite_set_password_for_unknown_user_returns_false(sqlite):
    assert sqlite.set_password(999, "new-pass") is False


@pytest.mark.parametrize("bad", ["abc", "x" * 129, None, 12345678])
def test_sqlite_set_password_rejects_invalid_passwords_and_keeps_the_old_one(sqlite, bad):
    u = sqlite.create_user("anna", "old-pass")
    with pytest.raises(auth.AuthError):
        sqlite.set_password(u["id"], bad)
    assert sqlite.verify_user("anna", "old-pass")


def test_sqlite_delete_user_removes_user_and_language_rows(sqlite, tmp_path):
    u = sqlite.create_user("anna", "pw-1234")
    keep = sqlite.create_user("bob", "pw-1234")
    sqlite.set_user_languages(u["id"], ["en", "ur"])
    sqlite.set_user_languages(keep["id"], ["de"])
    assert sqlite.delete_user(u["id"]) is True
    assert sqlite.get_user_by_id(u["id"]) is None
    rows = sqlite3.connect(tmp_path / "users.db").execute("select user_id from user_languages").fetchall()
    assert rows == [(keep["id"],)]
    assert sqlite.get_user_by_id(keep["id"])["languages"] == ["de"]


def test_sqlite_delete_user_unknown_returns_false(sqlite):
    assert sqlite.delete_user(999) is False


# ------------------------------------------------------------ Supabase auth db

def test_supabase_create_user_sends_is_admin_flag(supa):
    supa.session.post.return_value = R(True, 201, [{"id": 7, "username": "boss", "is_admin": True}])
    u = supa.create_user("boss", "pw-1234", is_admin=True)
    assert supa.session.post.call_args[1]["json"]["is_admin"] is True
    assert u["is_admin"] is True


def test_supabase_set_password_patches_a_bcrypt_hash_for_that_user(supa):
    supa.session.patch.return_value = R(True, 200, [{"id": 7}])
    assert supa.set_password(7, "new-pass") is True
    kw = supa.session.patch.call_args[1]
    assert kw["params"]["id"] == "eq.7"
    assert bcrypt.checkpw(b"new-pass", kw["json"]["password_hash"].encode())
    assert "return=representation" in kw["headers"]["Prefer"]


def test_supabase_set_password_unknown_user_returns_false(supa):
    supa.session.patch.return_value = R(True, 200, [])
    assert supa.set_password(7, "new-pass") is False


def test_supabase_set_password_validates_before_any_network_call(supa):
    with pytest.raises(auth.AuthError):
        supa.set_password(7, "abc")
    supa.session.patch.assert_not_called()


def test_supabase_delete_user_deletes_by_id_and_reports_found(supa):
    supa.session.delete.return_value = R(True, 200, [{"id": 7}])
    assert supa.delete_user(7) is True
    kw = supa.session.delete.call_args[1]
    assert kw["params"]["id"] == "eq.7"
    assert "return=representation" in kw["headers"]["Prefer"]


def test_supabase_delete_user_unknown_returns_false(supa):
    supa.session.delete.return_value = R(True, 200, [])
    assert supa.delete_user(7) is False


@pytest.mark.parametrize("call,verb", [(lambda d: d.set_password(7, "new-pass"), "patch"),
                                       (lambda d: d.delete_user(7), "delete")])
@pytest.mark.parametrize("fail", ["network", "http500"])
def test_supabase_write_failures_raise_storage_unavailable_never_a_silent_false(supa, call, verb, fail):
    m = getattr(supa.session, verb)
    if fail == "network":
        m.side_effect = requests.ConnectionError("down")
    else:
        m.return_value = R(False, 500)
    with pytest.raises(labels.StorageUnavailable):
        call(supa)


# ------------------------------------------------------------ label stores

IDS = {"i1", "i2", "i3"}


def test_sqlite_label_store_delete_user_counts_removed_labels_and_keeps_others(tmp_path):
    s = labels.SQLiteLabelStore(tmp_path / "l.db", set(IDS), 3)
    s.record(1, "a", "i1", "faithful", "", 1.0)
    s.record(1, "a", "i2", "faithful", "", 1.0)
    s.record(2, "b", "i1", "hallucination", "", 1.0)
    assert s.delete_user(1) == 2
    assert s.get_labels(1) == {}
    assert list(s.get_labels(2)) == ["i1"]
    assert s.delete_user(1) == 0


class Sess:
    def __init__(self, getBody=None, delBody=None):
        self.calls, self.getBody, self.delBody = [], getBody or [], delBody if delBody is not None else []

    def request(self, method, url, timeout=None, **kw):
        self.calls.append((method, url, kw))
        if method == "DELETE":
            if isinstance(self.delBody, Exception):
                raise self.delBody
            return R(True, 200, self.delBody)
        if method == "GET":
            return R(True, 200, self.getBody)
        return R(False, 500)  # every POST fails -> label goes to the pending file


def supaStore(tmp_path, sess):
    return labels.SupabaseLabelStore("https://mock.supabase.co", "k", set(IDS), 3, data_dir=tmp_path,
                                     session=sess, sleep=lambda s: None, retry_interval=None)


def test_supabase_label_store_delete_user_deletes_by_user_id_and_counts_rows(tmp_path):
    sess = Sess(delBody=[{"id": 1}, {"id": 2}, {"id": 3}])
    n = supaStore(tmp_path, sess).delete_user(5)
    assert n == 3
    method, url, kw = next(c for c in sess.calls if c[0] == "DELETE")
    assert url.endswith("/rest/v1/labels") and kw["params"]["user_id"] == "eq.5"
    assert "return=representation" in kw["headers"]["Prefer"]


def test_supabase_label_store_delete_user_failure_raises_storage_unavailable(tmp_path):
    store = supaStore(tmp_path, Sess(delBody=requests.ConnectionError("down")))
    with pytest.raises(labels.StorageUnavailable):
        store.delete_user(5)


def test_supabase_label_store_delete_user_drops_only_that_users_pending_lines_and_cache(tmp_path):
    store = supaStore(tmp_path, Sess())
    store.record(1, "a", "i1", "faithful", "", 1.0)   # POST fails -> pending
    store.record(2, "b", "i2", "hallucination", "", 1.0)
    assert store.pending_count(1) == 1 and store.pending_count(2) == 1
    store.get_labels(1)  # fills the cache for user 1
    store.delete_user(1)
    assert store.pending_count(1) == 0 and store.pending_count(2) == 1
    lines = [json.loads(x) for x in (tmp_path / "pending_labels.jsonl").read_text("utf-8").splitlines() if x.strip()]
    assert [(l["user_id"], l["item_id"]) for l in lines] == [(2, "i2")]
    assert 1 not in store._cache


# ------------------------------------------------------------ consent basics

def test_consent_version_is_v1_prefix_plus_12_hex_of_the_sha256_of_consent_html():
    import app
    data = (IF / "static" / "consent.html").read_bytes()
    assert app.CONSENT_VERSION == "v1-" + hashlib.sha256(data).hexdigest()[:12]


def test_consent_version_changes_when_the_consent_file_bytes_change(tmp_path):
    for name in ("app.py", "auth.py", "labels.py"):
        shutil.copy(IF / name, tmp_path / name)
    shutil.copytree(IF / "static", tmp_path / "static")

    def version():
        r = subprocess.run([sys.executable, "-c", "import app; print(app.CONSENT_VERSION)"], cwd=str(tmp_path),
                           capture_output=True, text=True, encoding="utf-8")
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    before = version()
    with open(tmp_path / "static" / "consent.html", "ab") as f:
        f.write(b"\n<!-- reworded -->\n")
    assert version() != before


def test_sqlite_migration_adds_consent_columns_to_an_old_users_table(tmp_path):
    p = tmp_path / "users.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL COLLATE NOCASE,"
              " password_hash TEXT NOT NULL, created_at TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0)")
    c.execute("INSERT INTO users (username, password_hash, created_at) VALUES ('old', 'x', '2026-01-01')")
    c.commit()
    c.close()
    db = auth.SQLiteAuthDB(p)
    cols = {r[1] for r in sqlite3.connect(p).execute("PRAGMA table_info(users)")}
    assert {"consent_version", "consented_at"} <= cols
    assert db.get_user_by_id(1)["username"] == "old"
    auth.SQLiteAuthDB(p)  # second start must not fail on the existing columns
