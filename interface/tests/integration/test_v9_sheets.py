"""v9 integration tests: dev + pilot sheets (B), synced/pending/503 over HTTP (C).

Seams: makeServer(dataDir, ...) reads data/dev_en.csv (required) and data/pilot_en.csv (optional);
items get language "en_dev"/"en_pilot" plus orig_language "en"; SheetError names a duplicate id;
GET /api/admin/export?sheet=dev_en|pilot_en; POST /api/label (top-level synced/pending) and
GET /api/state (top-level pending); labels.StorageUnavailable from the store -> HTTP 503
{"error": "storage unavailable, try again"}. The SupabaseLabelStore seams are described in
tests/unit/test_v9_supabase.py. Storage for server tests is always local SQLite or a scripted session.
"""
import csv
import io
import json
import sys

import pytest

import app
import labels
from conftest import (CLASSES, FakeClock, getJson, login, makeRows, postJson, repoPath, request,
                      startServer, stopServer, writeSheet)


@pytest.fixture(autouse=True)
def noRealSupabase(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "off")
    monkeypatch.setenv("SUPABASE_KEY", "off")


@pytest.fixture
def twoSheets(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    writeSheet(d / "dev_en.csv", makeRows(4, "D-"))
    writeSheet(d / "pilot_en.csv", makeRows(3, "P-"))
    return d


@pytest.fixture
def srv2(twoSheets):
    s = startServer(twoSheets, FakeClock())
    yield s
    stopServer(s)


def label(srv, who, item, lab="faithful"):
    login(srv, who)
    st, body = postJson(srv, "/api/label", {"item_id": item, "label": lab, "comment": "c", "delta": 1.5})
    assert st == 200, body
    return body


# ---------------------------------------------------------------- B: two sheets

def test_both_sheets_are_served_with_en_dev_and_en_pilot_languages(srv2):
    login(srv2, "A1")
    st, state = getJson(srv2, "/api/state")
    assert st == 200
    lang = {i["item_id"]: i["language"] for i in state["items"]}
    assert {k: v for k, v in lang.items() if k.startswith("D-")} == {f"D-000{n}": "en_dev" for n in range(4)}
    assert {k: v for k, v in lang.items() if k.startswith("P-")} == {f"P-000{n}": "en_pilot" for n in range(3)}
    assert all(i["orig_language"] == "en" for i in state["items"])
    assert state["progress"]["total"] == 7


def test_pilot_sheet_is_optional(tmp_path, capsys):
    d = tmp_path / "data"
    d.mkdir()
    writeSheet(d / "dev_en.csv", makeRows(3, "D-"))
    s = startServer(d, FakeClock())
    try:
        login(s, "A1")
        _, state = getJson(s, "/api/state")
        assert {i["language"] for i in state["items"]} == {"en_dev"}
    finally:
        stopServer(s)
    assert "pilot_en.csv not found, serving dev only" in capsys.readouterr().out


def test_item_id_shared_by_both_sheets_is_a_startup_error_naming_it(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    writeSheet(d / "dev_en.csv", makeRows(3, "D-"))
    writeSheet(d / "pilot_en.csv", makeRows(2, "D-"))  # D-0000 and D-0001 collide
    with pytest.raises(app.SheetError, match="D-0000"):
        app.makeServer(d, 0)


def test_languages_endpoint_lists_both_english_sheets(srv2):
    st, body = getJson(srv2, "/api/languages")
    codes = [l["code"] for l in body["available"]]
    assert codes[:3] == ["en", "en_dev", "en_pilot"]


def test_languages_endpoint_uses_supabase_list_when_auth_is_supabase(twoSheets):
    from unittest.mock import MagicMock
    import auth
    db = auth.SupabaseAuthDB("https://mock.supabase.co", "k")
    db.session = MagicMock()
    r = MagicMock()
    r.ok, r.status_code = True, 200
    r.json.return_value = [{"code": "ur", "name": "Urdu", "native_name": "اردو"}]
    db.session.get.return_value = r
    store = labels.SQLiteLabelStore(twoSheets / "labels.db", set(), 0)
    s = app.makeServer(twoSheets, 0, authDb=db, labelStore=store)
    import threading
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        st, body = getJson(s, "/api/languages")
        assert [l["code"] for l in body["available"]][0] == "ur"
        assert body["available"][0]["name"] == "Urdu (اردو)"
    finally:
        stopServer(s)


def test_picker_filters_to_one_english_sheet():
    import subprocess, textwrap
    js = textwrap.dedent("""
        const L = require("../../static/logic.js");
        const items = [{item_id:"D1",language:"en_dev"},{item_id:"P1",language:"en_pilot"},{item_id:"D2",language:"en_dev"}];
        const pick = (l) => L.filterItemsByActiveLanguage(items, l, []).map(i => i.item_id).join();
        if (pick("en_dev") !== "D1,D2" || pick("en_pilot") !== "P1") { console.error("bad filter"); process.exit(1); }
    """)
    here = __import__("pathlib").Path(__file__).resolve().parent
    r = subprocess.run(["node", "-e", js], cwd=here, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def adminExport(srv, sheet=None):
    login(srv, "ADM")
    srv.authDb.set_admin(srv.authDb.verify_user("ADM", "pass1234")["id"], True)
    path = "/api/admin/export" + (f"?sheet={sheet}" if sheet else "")
    return request(srv, "GET", path)


@pytest.fixture
def labelled(srv2):
    for who in ("A1", "B2"):
        for i in range(4):
            label(srv2, who, f"D-000{i}", "faithful" if who == "A1" else "hallucination")
        for i in range(3):
            label(srv2, who, f"P-000{i}", "uncertain")
    return srv2


@pytest.mark.parametrize("sheet,prefix,n", [("dev_en", "D-", 4), ("pilot_en", "P-", 3)])
def test_admin_sheet_export_has_only_that_sheet_all_annotators_original_language(labelled, sheet, prefix, n):
    st, headers, body = adminExport(labelled, sheet)
    assert st == 200
    assert f'filename="{sheet}.csv"' in headers["content-disposition"]
    assert b"\r\r\n" not in body
    rows = list(csv.DictReader(io.StringIO(body.decode("utf-8"), newline="")))
    assert list(rows[0].keys()) == ["item_id", "language", "knowledge", "history", "reply", "annotator_id",
                                    "label", "comment", "time_spent", "timestamp"]
    assert len(rows) == 2 * n
    assert {r["item_id"][:2] for r in rows} == {prefix}
    assert {r["annotator_id"] for r in rows} == {"A1", "B2"}
    assert {r["language"] for r in rows} == {"en"}
    assert all(r["history"].count("\n") == 2 for r in rows)  # embedded newlines survive


def test_admin_export_without_sheet_still_returns_everything(labelled):
    st, headers, body = adminExport(labelled)
    assert st == 200
    rows = list(csv.DictReader(io.StringIO(body.decode("utf-8"), newline="")))
    assert len(rows) == 14


def importWith(tmp_path, srv, minAnn=2):
    repo = repoPath()
    if not (repo / "src" / "handoff.py").exists():
        pytest.skip(f"pipeline repo not found at {repo}")
    sys.path.insert(0, str(repo))
    try:
        from src.handoff import importLabels
    finally:
        sys.path.remove(str(repo))
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    expected, mins = {}, {}
    for sheet, prefix, n in (("dev_en", "D-", 4), ("pilot_en", "P-", 3)):
        _, _, body = adminExport(srv, sheet)
        (inbox / f"{sheet}.csv").write_bytes(body)
        expected[sheet] = {f"{prefix}{i:04d}" for i in range(n)}
        mins[sheet] = minAnn
    return importLabels(inbox, expected, CLASSES, mins)


def test_sheet_exports_import_with_the_pipeline_for_dev_and_pilot(labelled, tmp_path):
    out = importWith(tmp_path, labelled)
    assert len(out) == 14
    assert {r["sheet"] for r in out} == {"dev_en", "pilot_en"}
    assert {r["language"] for r in out} == {"en"}


def test_per_user_export_still_works_and_writes_original_language(labelled):
    login(labelled, "A1")
    st, body = postJson(labelled, "/api/export", {})
    assert st == 200, body
    rows = list(csv.DictReader(io.StringIO(body["csv"], newline="")))
    assert len(rows) == 7 and {r["language"] for r in rows} == {"en"}
    assert "\r\r\n" not in body["csv"]


# ---------------------------------------------------------------- C: over HTTP

class _Resp:
    def __init__(self, ok=True, status=None):
        self.ok, self.status_code, self.text = ok, status or (200 if ok else 500), "boom"

    def json(self):
        return []


class _Sess:
    def __init__(self, failPosts):
        self.fail = failPosts

    def request(self, method, url, timeout=None, **kw):
        if method == "POST" and self.fail:
            return _Resp(False)
        return _Resp()


def supabaseServer(twoSheets, sess):
    store = labels.SupabaseLabelStore("https://mock.supabase.co", "k", {f"D-000{i}" for i in range(4)} |
                                      {f"P-000{i}" for i in range(3)}, 7, data_dir=twoSheets,
                                      session=sess, sleep=lambda s: None, retry_interval=None)
    import threading
    s = app.makeServer(twoSheets, 0, labelStore=store)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def test_label_response_and_state_report_unsynced_then_synced(twoSheets):
    sess = _Sess(failPosts=True)
    s = supabaseServer(twoSheets, sess)
    try:
        login(s, "A1")
        st, body = postJson(s, "/api/label", {"item_id": "D-0000", "label": "faithful", "comment": "", "delta": 1})
        assert st == 200 and body["synced"] is False and body["pending"] == 1
        assert getJson(s, "/api/state")[1]["pending"] == 1
        sess.fail = False
        s.labelStore.flush_pending()
        st, body = postJson(s, "/api/label", {"item_id": "D-0001", "label": "faithful", "comment": "", "delta": 1})
        assert body["synced"] is True and body["pending"] == 0
        assert getJson(s, "/api/state")[1]["pending"] == 0
    finally:
        stopServer(s)


def test_sqlite_mode_label_is_synced_with_nothing_pending(srv2):
    login(srv2, "A1")
    st, body = postJson(srv2, "/api/label", {"item_id": "D-0000", "label": "faithful", "comment": "", "delta": 1})
    assert body["synced"] is True and body["pending"] == 0
    assert getJson(srv2, "/api/state")[1]["pending"] == 0


def test_storage_read_failure_becomes_503_not_an_empty_workspace(twoSheets):
    class Down:
        total = 7

        def get_labels(self, uid):
            raise labels.StorageUnavailable("down")

        progress = export_user = get_labels

    s = app.makeServer(twoSheets, 0, labelStore=Down())
    import threading
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        login(s, "A1")
        st, _, body = request(s, "GET", "/api/state")
        assert st == 503
        assert json.loads(body) == {"error": "storage unavailable, try again"}
    finally:
        stopServer(s)


def test_ui_shows_unsynced_warning_and_handles_503():
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent.parent / "static" / "app.js").read_text("utf-8")
    logic = (Path(__file__).resolve().parent.parent.parent / "static" / "logic.js").read_text("utf-8")
    assert "Not saved to server yet, retrying" in logic and "L.saveStatus(" in js
    assert "synced" in js and "pending" in js
    assert "15000" in js  # re-poll state every 15 s while pending
    assert "storage unavailable" in js or "503" in js


def test_export_counts_missing_only_in_the_users_own_languages(srv2):
    login(srv2, "A1")
    assert postJson(srv2, "/api/user/languages", {"languages": ["en_dev"]})[0] == 200
    for n in range(4):
        label(srv2, "A1", f"D-000{n}")
    st, body = postJson(srv2, "/api/export", {})
    assert st == 200 and body["partial"] is False and body["rows"] == 4
    rows = list(csv.DictReader(io.StringIO(body["csv"], newline="")))
    assert sorted(r["item_id"] for r in rows) == [f"D-000{n}" for n in range(4)]


def test_export_with_no_languages_chosen_still_counts_every_item(srv2):
    login(srv2, "A2")
    label(srv2, "A2", "D-0000")
    st, body = postJson(srv2, "/api/export", {})
    assert st == 409 and body["missing"] == 6


# ---------------------------------------------------------------- v9 UI files
from conftest import IF as _IF  # noqa: E402

DRIVE = "https://drive.google.com/file/d/1hQ-PhWt5R2YBbBmjlh5sdpDfMxYGt1ob/view?usp=sharing"


def _static(name):
    return (_IF / "static" / name).read_text("utf-8")


def test_topbar_has_a_guide_pdf_link_right_after_the_guideline_button():
    import re
    top = re.search(r'<header id="topbar".*?</header>', _static("index.html"), re.S).group(0)
    assert top.index('id="guideline-toggle"') < top.index('id="guide-pdf"')
    tag = re.search(r'<a\b[^>]*id="guide-pdf"[^>]*>', top).group(0)
    assert f'href="{DRIVE}"' in tag and 'target="_blank"' in tag and 'rel="noopener noreferrer"' in tag


def test_source_text_in_the_fit_layout_is_at_least_0_95rem():
    import re
    m = re.search(r"#main \.source \.text \{[^}]*font-size:\s*([\d.]+)rem", _static("style.css"))
    assert m and float(m.group(1)) >= 0.95, m and m.group(1)


def test_save_status_has_a_readable_warning_style():
    import re
    assert re.search(r"#save-status\.warn \{[^}]*color:\s*var\(--c-uncertain-fg\)", _static("style.css"))


def test_admin_page_offers_pipeline_ready_dev_and_pilot_exports():
    html, js = _static("admin.html"), _static("admin.js")
    assert 'id="export-dev-btn"' in html and 'id="export-pilot-btn"' in html
    assert "/api/admin/export?sheet=" in js and '"dev_en"' in js and '"pilot_en"' in js


def test_state_load_failure_shows_the_server_message_instead_of_an_empty_workspace():
    js = _static("app.js")
    assert "r.status === 503" in js


def test_plain_english_export_covers_both_english_sheets(srv2):
    login(srv2, "E1")
    assert postJson(srv2, "/api/user/languages", {"languages": ["en"]})[0] == 200
    label(srv2, "E1", "D-0000")
    st, body = postJson(srv2, "/api/export", {})
    assert st == 409 and body["missing"] == 6 and body["total"] == 7


def test_languages_with_no_items_fall_back_to_every_item_like_the_screen(srv2):
    login(srv2, "U1")
    assert postJson(srv2, "/api/user/languages", {"languages": ["ur"]})[0] == 200
    label(srv2, "U1", "D-0000")
    st, body = postJson(srv2, "/api/export", {})
    assert st == 409 and body["total"] == 7


def test_practice_must_be_completed_before_gold_and_sheet_exports_stay_separate(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    p_rows = [{**r, "item_id": f"FD-UR-PRACTICE-{i}", "language": "ur"} for i, r in enumerate(makeRows(2, "PU-"))]
    g_rows = [{**r, "item_id": f"FD-UR-{i}", "language": "ur"} for i, r in enumerate(makeRows(3, "GU-"))]
    writeSheet(d / "practice_ur.csv", p_rows)
    writeSheet(d / "gold_ur.csv", g_rows)
    srv = startServer(d, FakeClock())
    try:
        login(srv, "U1")
        st, state = getJson(srv, "/api/state")
        assert st == 200
        assert [i["item_id"] for i in state["items"][:2]] == ["FD-UR-PRACTICE-0", "FD-UR-PRACTICE-1"]
        assert state["items"][0]["is_practice"] is True
        assert state["items"][2]["is_practice"] is False

        # Trying to label a gold item before finishing practice returns 403
        st_block, body_block = postJson(srv, "/api/label", {
            "item_id": "FD-UR-0", "label": "faithful", "comment": "", "delta": 1.0,
        })
        assert st_block == 403
        assert body_block["practice_remaining"] == 2

        # Finish all practice items first
        for pid in ("FD-UR-PRACTICE-0", "FD-UR-PRACTICE-1"):
            st_p, _ = postJson(srv, "/api/label", {
                "item_id": pid, "label": "faithful", "comment": "", "delta": 1.0,
            })
            assert st_p == 200

        # Now gold items are unlocked
        st_ok, _ = postJson(srv, "/api/label", {
            "item_id": "FD-UR-0", "label": "hallucination", "comment": "", "delta": 1.0,
        })
        assert st_ok == 200

        # Admin per-sheet exports keep practice_ur and gold_ur clean and separate
        st_p_exp, _, p_csv = adminExport(srv, "practice_ur")
        st_g_exp, _, g_csv = adminExport(srv, "gold_ur")
        assert st_p_exp == 200 and st_g_exp == 200
        p_exp = list(csv.DictReader(io.StringIO(p_csv.decode("utf-8"), newline="")))
        g_exp = list(csv.DictReader(io.StringIO(g_csv.decode("utf-8"), newline="")))
        assert [r["item_id"] for r in p_exp] == ["FD-UR-PRACTICE-0", "FD-UR-PRACTICE-1"]
        assert [r["item_id"] for r in g_exp] == ["FD-UR-0"]
    finally:
        stopServer(srv)


def test_real_data_folder_has_24_sheets_with_unique_language_and_practice_ids():
    real_data = _IF.parent / "data"
    items, _, _ = app.loadSheets(real_data)
    assert len(items) == 2640  # 12 * (20 practice + 200 gold)
    ids = [i["item_id"] for i in items]
    assert len(ids) == len(set(ids))
    practice = [i for i in items if i["is_practice"]]
    gold = [i for i in items if not i["is_practice"]]
    assert len(practice) == 240 and len(gold) == 2400
    assert all("PRACTICE" in i["item_id"] and f"-{i['language'].upper()}-" in i["item_id"] for i in practice)
    assert all("PRACTICE" not in i["item_id"] and f"-{i['language'].upper()}-" in i["item_id"] for i in gold)
