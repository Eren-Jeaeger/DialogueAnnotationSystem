"""v9 unit tests: Supabase language list (A) and never-silently-lost labels (C).

Seams chosen (the code agent must match):
  A  auth.get_available_languages(items=None, auth_db=None) -> list of {"code","name"}.
     For a SupabaseAuthDB it calls auth_db.session.get(url, ..., timeout=<=5); url or params contain
     "languages" and select "code,name,native_name"; the response is used via .ok / .json().
  C  labels.SupabaseLabelStore(url, key, item_ids, total, data_dir=Path, session=None, sleep=time.sleep,
                               retry_interval=30)
       - session: injected requests-like object (uses session.request(method, url, timeout=..., **kw)).
       - sleep: called between attempts; retry_interval=None disables the 30 s background thread.
       - pending file: <data_dir>/pending_labels.jsonl, one JSON payload per line (the POSTed payload).
       - constructor resends pending lines synchronously; flush_pending() resends oldest first.
       - record(...) waits for the write attempt and returns the usual dict plus "synced": bool, "pending": int.
       - pending_count(user_id) -> int.
       - read failures (network error or non-ok) raise labels.StorageUnavailable from get_labels,
         progress, all_stats and export_all.
     SQLiteLabelStore.record returns the dict with synced True / pending 0 too.
"""
import json
from unittest.mock import MagicMock

import pytest

import auth
import labels

IDS = {"i1", "i2", "i3"}


@pytest.fixture(autouse=True)
def noRealSupabase(monkeypatch):
    # auth.py loads interface/.env at import; never let a real key reach these tests.
    monkeypatch.setenv("SUPABASE_URL", "off")
    monkeypatch.setenv("SUPABASE_KEY", "off")


# ---------------------------------------------------------------- A: languages

def _langDb(payload=None, exc=None, ok=True, status=200, badJson=False):
    db = auth.SupabaseAuthDB("https://mock-proj.supabase.co", "mock-anon-key")
    db.session = MagicMock()
    if exc is not None:
        db.session.get.side_effect = exc
        return db
    r = MagicMock()
    r.ok, r.status_code = ok, status
    if badJson:
        r.json.side_effect = ValueError("not json")
    else:
        r.json.return_value = payload
    db.session.get.return_value = r
    return db


ROWS = [
    {"code": "hr", "name": "Croatian", "native_name": "Hrvatski"},
    {"code": " UR ", "name": "Urdu", "native_name": "اردو"},
    {"code": "xx", "name": "Zulu", "native_name": ""},
    {"code": "de", "name": "German", "native_name": "German"},
    {"code": "aa", "name": "Afar", "native_name": None},
    {"name": "NoCode", "native_name": "x"},
    {"code": "zz", "native_name": "no name"},
    "garbage",
    {"code": "en", "name": "English", "native_name": "English"},
]


def test_supabase_language_list_is_used_with_known_codes_first_then_others_by_name():
    out = auth.get_available_languages(None, _langDb(ROWS))
    assert [l["code"] for l in out] == ["en", "ur", "de", "hr", "aa", "xx"]


def test_language_display_name_adds_native_name_only_when_it_differs():
    names = {l["code"]: l["name"] for l in auth.get_available_languages(None, _langDb(ROWS))}
    assert names["ur"] == "Urdu (اردو)"
    assert names["hr"] == "Croatian (Hrvatski)"
    assert names["de"] == "German"
    assert names["en"] == "English"
    assert names["xx"] == "Zulu"
    assert names["aa"] == "Afar"


def test_language_request_is_the_languages_table_with_short_timeout():
    db = _langDb(ROWS)
    auth.get_available_languages(None, db)
    args, kw = db.session.get.call_args
    assert "/rest/v1/languages" in args[0]
    assert "code,name,native_name" in args[0] + str(kw.get("params", ""))
    assert 0 < kw["timeout"] <= 5


def test_items_with_unlisted_language_are_still_appended():
    items = [{"language": "en_dev"}, {"language": "en_pilot"}]
    codes = [l["code"] for l in auth.get_available_languages(items, _langDb(ROWS))]
    assert "en_dev" in codes and "en_pilot" in codes


@pytest.mark.parametrize("kind", ["http500", "timeout", "badjson", "empty", "allbad"])
def test_language_list_falls_back_to_defaults_and_logs_once(kind, capsys):
    db = {
        "http500": lambda: _langDb([], ok=False, status=500),
        "timeout": lambda: _langDb(exc=TimeoutError("slow")),
        "badjson": lambda: _langDb(badJson=True),
        "empty": lambda: _langDb([]),
        "allbad": lambda: _langDb(["x", {"code": ""}]),
    }[kind]()
    out = auth.get_available_languages(None, db)
    assert out == auth.DEFAULT_LANGUAGES
    err = capsys.readouterr().err
    if kind in ("http500", "timeout", "badjson"):  # real failures must be audible, once
        assert len(err.strip().splitlines()) == 1


def test_sqlite_mode_uses_defaults_with_both_english_sheets_after_en():
    assert auth.get_available_languages(None, None) == auth.DEFAULT_LANGUAGES
    codes = [l["code"] for l in auth.DEFAULT_LANGUAGES]
    assert codes[:3] == ["en", "en_dev", "en_pilot"]
    assert codes[3:] == ["ur", "fi", "pl", "de", "es", "nl", "ar", "hi", "bn", "ne", "hr"]
    names = {l["code"]: l["name"] for l in auth.DEFAULT_LANGUAGES}
    assert names["en_dev"] == "English (dev)" and names["en_pilot"] == "English (pilot)"


# ---------------------------------------------------------------- C: label store

class Resp:
    def __init__(self, ok=True, status=None, body=None):
        self.ok = ok
        self.status_code = status or (200 if ok else 500)
        self.text = "boom"
        self._body = [] if body is None else body

    def json(self):
        return self._body


class Sess:
    """Scripted session: POST outcomes popped from `script` (Resp or Exception), then always OK.
    GETs return `getResp` (default: empty list)."""
    def __init__(self, script=(), getResp=None):
        self.script, self.posts = list(script), []
        self.getResp = getResp

    def request(self, method, url, timeout=None, **kw):
        if method == "GET":
            r = self.getResp if self.getResp is not None else Resp()
            if isinstance(r, Exception):
                raise r
            return r
        self.posts.append(kw["json"])
        out = self.script.pop(0) if self.script else Resp()
        if isinstance(out, Exception):
            raise out
        return out

    def postsFor(self, item):
        return [p for p in self.posts if p["item_id"] == item]


FAIL = Resp(ok=False, status=500)


def mk(tmp_path, sess, sleeps=None):
    return labels.SupabaseLabelStore("https://mock.supabase.co", "k", set(IDS), 3, data_dir=tmp_path,
                                     session=sess, sleep=(sleeps if sleeps is not None else []).append,
                                     retry_interval=None)


def rec(store, item="i1", label="faithful", uid=1):
    return store.record(uid, "u1", item, label, "", 1.0)


def pendingLines(tmp_path):
    p = tmp_path / "pending_labels.jsonl"
    return [json.loads(x) for x in p.read_text("utf-8").splitlines() if x.strip()] if p.exists() else []


def test_write_retried_then_succeeds_is_synced_and_nothing_pending(tmp_path):
    sess, sleeps = Sess([ConnectionError("x"), FAIL]), []
    r = rec(mk(tmp_path, sess, sleeps))
    assert r["synced"] is True and r["pending"] == 0
    assert len(sess.postsFor("i1")) == 3
    assert sleeps and all(0 < s <= 2 for s in sleeps) and sleeps == sorted(sleeps)
    assert pendingLines(tmp_path) == []


def test_three_failures_go_to_the_fsynced_pending_file(tmp_path, monkeypatch):
    calls = []
    real = labels.os.fsync
    monkeypatch.setattr(labels.os, "fsync", lambda fd: (calls.append(fd), real(fd))[1])
    sess = Sess([FAIL, ConnectionError("x"), FAIL])
    store = mk(tmp_path, sess)
    r = rec(store)
    assert r["synced"] is False and r["pending"] == 1
    assert store.pending_count(1) == 1
    assert len(sess.postsFor("i1")) >= 3
    lines = pendingLines(tmp_path)
    assert [(l["item_id"], l["label"], l["user_id"]) for l in lines] == [("i1", "faithful", 1)]
    assert calls, "pending line must be fsynced"


def test_non_2xx_counts_as_failure(tmp_path):
    r = rec(mk(tmp_path, Sess([Resp(False, 401), Resp(False, 409), Resp(False, 503)])))
    assert r["synced"] is False and r["pending"] == 1


def test_later_success_flushes_pending_and_empties_the_file(tmp_path):
    sess = Sess([FAIL, FAIL, FAIL])
    store = mk(tmp_path, sess)
    rec(store, "i1")
    rec(store, "i2", "hallucination")  # succeeds; pending i1 is resent around it
    store.flush_pending()
    assert store.pending_count(1) == 0
    assert pendingLines(tmp_path) == []
    assert sess.postsFor("i1")[-1]["label"] == "faithful"
    assert sess.postsFor("i2")


def test_pending_are_resent_oldest_first(tmp_path):
    sess = Sess([FAIL] * 6)
    store = mk(tmp_path, sess)
    rec(store, "i1")
    rec(store, "i2")
    assert store.pending_count(1) == 2
    sess.posts.clear()
    store.flush_pending()
    assert [p["item_id"] for p in sess.posts] == ["i1", "i2"]
    assert pendingLines(tmp_path) == []


def test_newer_label_supersedes_an_older_pending_one(tmp_path):
    sess = Sess([FAIL, FAIL, FAIL])
    store = mk(tmp_path, sess)
    rec(store, "i1", "faithful")
    r = rec(store, "i1", "hallucination")
    assert r["synced"] is True and r["pending"] == 0
    assert pendingLines(tmp_path) == []
    assert sess.postsFor("i1")[-1]["label"] == "hallucination"
    store.flush_pending()
    assert sess.postsFor("i1")[-1]["label"] == "hallucination"


def test_pending_lines_are_resent_on_startup(tmp_path):
    line = {"user_id": 1, "item_id": "i2", "label": "uncertain", "comment": "", "time_spent": 2.0,
            "timestamp": "2026-01-01T00:00:00+00:00", "annotator_id": "u1"}
    (tmp_path / "pending_labels.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    sess = Sess()
    store = mk(tmp_path, sess)
    assert [p["item_id"] for p in sess.posts] == ["i2"]
    assert pendingLines(tmp_path) == [] and store.pending_count(1) == 0


@pytest.mark.parametrize("getResp", [ConnectionError("down"), Resp(ok=False, status=500)])
def test_read_failures_raise_instead_of_looking_empty(tmp_path, getResp):
    store = mk(tmp_path, Sess(getResp=getResp))
    for call in (lambda: store.get_labels(7), lambda: store.progress(7),
                 store.all_stats, store.export_all):
        with pytest.raises(labels.StorageUnavailable):
            call()


def test_sqlite_store_reports_synced_and_nothing_pending(tmp_path):
    s = labels.SQLiteLabelStore(tmp_path / "l.db", set(IDS), 3)
    r = s.record(1, "u1", "i1", "faithful", "", 1.0)
    assert r["synced"] is True and r["pending"] == 0


def test_supabase_fetch_rows_paginates_past_page_size(tmp_path, monkeypatch):
    monkeypatch.setattr(labels, "SUPABASE_PAGE_SIZE", 2)
    pages = [
        [
            {"annotator_id": "a1", "item_id": "i1", "label": "faithful", "comment": "", "time_spent": 1.0, "timestamp": "t1"},
            {"annotator_id": "a1", "item_id": "i2", "label": "uncertain", "comment": "", "time_spent": 1.0, "timestamp": "t2"},
        ],
        [
            {"annotator_id": "a2", "item_id": "i1", "label": "hallucination", "comment": "", "time_spent": 2.0, "timestamp": "t3"},
            {"annotator_id": "a2", "item_id": "i2", "label": "faithful", "comment": "", "time_spent": 2.0, "timestamp": "t4"},
        ],
        [
            {"annotator_id": "a3", "item_id": "i3", "label": "faithful", "comment": "", "time_spent": 1.5, "timestamp": "t5"},
        ],
    ]
    seen_offsets = []

    class PagedSess:
        def request(self, method, url, timeout=None, **kw):
            if method == "GET":
                off = int(kw["params"]["offset"])
                seen_offsets.append(off)
                idx = off // 2
                return Resp(True, 200, pages[idx] if idx < len(pages) else [])
            return Resp()

    store = labels.SupabaseLabelStore(
        "https://mock.supabase.co", "k", set(IDS), 3,
        data_dir=tmp_path, session=PagedSess(), sleep=lambda s: None, retry_interval=None,
    )
    rows = store.export_all()
    assert len(rows) == 5
    assert seen_offsets == [0, 2, 4]
    stats = store.all_stats()
    assert stats["a1"]["total"] == 2 and stats["a2"]["total"] == 2 and stats["a3"]["total"] == 1


def test_supabase_fetch_rows_handles_exact_multiple_of_page_size(tmp_path, monkeypatch):
    monkeypatch.setattr(labels, "SUPABASE_PAGE_SIZE", 2)
    pages = [
        [{"item_id": "i1", "label": "faithful", "comment": "", "time_spent": 1.0, "timestamp": "t1"},
         {"item_id": "i2", "label": "faithful", "comment": "", "time_spent": 1.0, "timestamp": "t2"}],
        [],
    ]

    class ExactSess:
        def request(self, method, url, timeout=None, **kw):
            off = int(kw["params"]["offset"])
            return Resp(True, 200, pages[off // 2])

    store = labels.SupabaseLabelStore(
        "https://mock.supabase.co", "k", set(IDS), 3,
        data_dir=tmp_path, session=ExactSess(), sleep=lambda s: None, retry_interval=None,
    )
    assert len(store.get_labels(1)) == 2


def test_supabase_list_all_users_paginates(monkeypatch):
    monkeypatch.setattr(auth, "SUPABASE_PAGE_SIZE", 2)
    db = auth.SupabaseAuthDB("https://mock-proj.supabase.co", "mock-anon-key")
    db.session = MagicMock()

    user_pages = [
        [{"id": 1, "username": "u1", "is_admin": False}, {"id": 2, "username": "u2", "is_admin": False}],
        [{"id": 3, "username": "u3", "is_admin": True}],
    ]

    def fake_get(url, params=None, timeout=None):
        r = MagicMock()
        r.ok, r.status_code = True, 200
        if "user_languages" in url:
            r.json.return_value = [{"language_code": "ur"}]
        else:
            off = int((params or {}).get("offset", "0"))
            r.json.return_value = user_pages[off // 2]
        return r

    db.session.get.side_effect = fake_get
    users = db.list_all_users()
    assert [u["username"] for u in users] == ["u1", "u2", "u3"]
