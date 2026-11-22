import hashlib
import json
import socket
import threading

import pytest

import app
from conftest import (CLASSES, IF, FakeClock, getJson, login, makeRows, postJson, request, startServer, stopServer,
                      writeSheet)

pytestmark = pytest.mark.integration

STATIC = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/logic.js": ("logic.js", "text/javascript"),
    "/guideline.html": ("guideline.html", "text/html"),
}
NOT_FOUND = ["/../app.py", "/%2e%2e/app.py", "/..%5capp.py", "/static/app.js", "/static/../app.py", "/app.py",
             "/labels.jsonl", "/session.json", "/dev_en.csv", "/export/dev_en.csv", "/nope", "/nope?x=1",
             "/api/nope", "//etc/passwd", "/app.js/", "/index.html", "/tests/conftest.py", "/pytest.ini"]


def labelPost(item="T-0000", label="faithful", comment="", delta=1):
    return {"item_id": item, "label": label, "comment": comment, "delta": delta}


def annotate(srv, who="A1"):
    """The annotator is the logged-in user; the `server` fixture already logged in A1."""
    assert postJson(srv, "/api/annotator", {})[1]["annotator_id"] == who


@pytest.mark.parametrize("path", STATIC)
def test_static_file_is_served_with_bytes_content_type_and_no_store(server, path):
    name, ctype = STATIC[path]
    status, headers, body = request(server, "GET", path)
    assert status == 200
    assert headers["content-type"].lower().replace(" ", "") == f"{ctype};charset=utf-8"
    assert headers["cache-control"] == "no-store"
    assert body == (IF / "static" / name).read_bytes()


@pytest.mark.parametrize("path,name", [("/?x=1", "index.html"), ("/app.js?v=2", "app.js")])
def test_query_string_on_whitelisted_path_is_ignored(server, path, name):
    status, _, body = request(server, "GET", path)
    assert status == 200 and body == (IF / "static" / name).read_bytes()


@pytest.mark.parametrize("path", NOT_FOUND)
def test_every_non_whitelisted_or_traversal_path_is_404(server, path):
    status, headers, body = request(server, "GET", path)
    assert status == 404
    assert headers["cache-control"] == "no-store"
    assert b"def makeServer" not in body and b"item_id" not in body


def test_guideline_mentions_the_three_labels_and_the_unsupported_rule(server):
    _, _, body = request(server, "GET", "/guideline.html")
    text = body.decode("utf-8").lower()
    assert "uncertain" in text and "opinion" in text and "unsupported" in text


def test_app_js_never_uses_innerHTML():
    assert "innerHTML" not in (IF / "static" / "app.js").read_text(encoding="utf-8")


def test_api_state_has_the_documented_shape(server, dataDir):
    status, state = getJson(server, "/api/state")
    assert status == 200
    assert set(state) == {"items", "labels", "progress", "annotator_id", "input_sha256", "classes", "user", "pending"}
    assert state["items"] == [{**r, "language": "en_dev", "orig_language": r["language"]} for r in makeRowsWithHtml()]
    assert state["labels"] == {} and state["annotator_id"] == "A1" and state["user"]["username"] == "A1"
    assert state["progress"] == {"done": 0, "total": 25}
    assert state["classes"] == CLASSES
    assert state["input_sha256"] == hashlib.sha256((dataDir / "dev_en.csv").read_bytes()).hexdigest()
    _, headers, _ = request(server, "GET", "/api/state")
    assert headers["content-type"].startswith("application/json") and headers["cache-control"] == "no-store"


def makeRowsWithHtml():
    rows = makeRows(25)
    rows[3]["knowledge"] = "<b>x</b><script>alert(1)</script> & \"q\""
    return rows


def test_html_in_item_text_is_returned_verbatim_in_json(server):
    _, state = getJson(server, "/api/state")
    assert state["items"][3]["knowledge"] == "<b>x</b><script>alert(1)</script> & \"q\""


def test_api_state_without_a_token_gets_401(server):
    status, _, _ = request(server, "GET", "/api/state", headers={"Authorization": "Bearer nonsense"})
    assert status == 401


def test_label_without_a_token_gets_401_and_records_nothing(server):
    server.test_token = None
    status, body = postJson(server, "/api/label", labelPost())
    assert status == 401 and "error" in body
    login(server, "A1")
    assert getJson(server, "/api/state")[1]["labels"] == {}


def test_annotator_endpoint_returns_the_logged_in_username_and_state_shows_it(server):
    assert postJson(server, "/api/annotator", {}) == (200, {"annotator_id": "A1"})
    assert getJson(server, "/api/state")[1]["annotator_id"] == "A1"


@pytest.mark.parametrize("name", ["bad id", "", "x" * 33, 5, None])
def test_signup_with_an_invalid_username_gets_400(server, name):
    status, resp = postJson(server, "/api/auth/signup", {"username": name, "password": "pass1234"})
    assert status == 400 and "error" in resp


def test_annotator_id_in_the_body_cannot_override_the_logged_in_user_even_after_labelling(server):
    assert postJson(server, "/api/label", labelPost())[0] == 200
    assert postJson(server, "/api/annotator", {"annotator_id": "B2"}) == (200, {"annotator_id": "A1"})
    assert getJson(server, "/api/state")[1]["annotator_id"] == "A1"


def test_valid_label_post_returns_record_and_progress_and_updates_state(server):
    annotate(server)
    status, body = postJson(server, "/api/label", labelPost("T-0002", "uncertain", "hm, \"ok\" اردو", 2.5))
    assert status == 200
    assert body["progress"] == {"done": 1, "total": 25}
    assert body["record"]["item_id"] == "T-0002" and body["record"]["label"] == "uncertain"
    assert body["record"]["time_spent"] == 2.5
    st = getJson(server, "/api/state")[1]
    assert st["labels"]["T-0002"] == {"label": "uncertain", "comment": "hm, \"ok\" اردو",
                                      "time_spent": 2.5, "timestamp": body["record"]["timestamp"]}


@pytest.mark.parametrize("raw", [
    "{not json", "", "[1, 2]", "5", '"x"', "null",
    {"label": "faithful", "comment": "", "delta": 1},
    {"item_id": "T-0000", "comment": "", "delta": 1},
    {"item_id": "T-0000", "label": "faithful", "delta": 1},
    {"item_id": "T-0000", "label": "faithful", "comment": ""},
    labelPost(label="maybe"), labelPost(item="NOPE"), labelPost(delta=-1), labelPost(delta=99999),
    labelPost(delta="x"), labelPost(delta=True), labelPost(comment=None), labelPost(comment="x" * 2001),
])
def test_invalid_label_post_gets_400_and_records_nothing(server, raw):
    annotate(server)
    status, body = postJson(server, "/api/label", raw)
    assert status == 400 and "error" in body
    assert getJson(server, "/api/state")[1]["labels"] == {}


def test_body_over_one_mebibyte_gets_413(server):
    status, _, _ = request(server, "POST", "/api/label", b"{}",
                           {"Content-Type": "application/json", "Content-Length": str(2 * 1024 * 1024)})
    assert status == 413


def test_unknown_post_path_is_404(server):
    assert request(server, "POST", "/api/nope", b"{}", {"Content-Type": "application/json"})[0] == 404


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_other_methods_get_405_or_501(server, method):
    assert request(server, method, "/api/state")[0] in (405, 501)


def test_export_is_409_with_missing_count_until_all_labelled_then_200(server, dataDir):
    for i in range(3):
        postJson(server, "/api/label", labelPost(f"T-{i:04d}", "faithful", "", 1))
    status, body = postJson(server, "/api/export", {})
    assert status == 409 and body["missing"] == 22 and "error" in body
    assert not (dataDir / "export" / "A1_labels.csv").exists()
    for i in range(3, 25):
        assert postJson(server, "/api/label", labelPost(f"T-{i:04d}", CLASSES[i % 3], "", 1))[0] == 200
    status, body = postJson(server, "/api/export", {})
    out = dataDir / "export" / "A1_labels.csv"
    assert status == 200 and body["rows"] == 25 and body["partial"] is False
    assert body["filename"] == "A1_labels.csv" and out.exists()
    import csv as _csv, io as _io
    rows = list(_csv.DictReader(_io.StringIO(body["csv"], newline="")))
    assert [r["item_id"] for r in rows] == [f"T-{i:04d}" for i in range(25)]
    assert {r["annotator_id"] for r in rows} == {"A1"}
    assert out.read_bytes() == body["csv"].encode("utf-8")  # no \r\r\n from text-mode newline translation


def test_partial_export_with_allow_partial_returns_only_labelled_rows(server):
    for i in range(3):
        postJson(server, "/api/label", labelPost(f"T-{i:04d}", "faithful", "", 1))
    status, body = postJson(server, "/api/export", {"allow_partial": True})
    assert status == 200 and body["rows"] == 3 and body["partial"] is True


def test_resume_after_restart_keeps_labels_and_annotator(dataDir):
    srv = startServer(dataDir, FakeClock())
    try:
        login(srv, "A1")
        for i in range(3):
            postJson(srv, "/api/label", labelPost(f"T-{i:04d}", "hallucination", f"c{i}", 1))
    finally:
        stopServer(srv)
    srv2 = startServer(dataDir, FakeClock())
    try:
        login(srv2, "A1")
        st = getJson(srv2, "/api/state")[1]
        assert st["annotator_id"] == "A1" and st["progress"] == {"done": 3, "total": 25}
        assert st["labels"]["T-0001"]["comment"] == "c1"
    finally:
        stopServer(srv2)


def test_twenty_concurrent_label_posts_all_land_in_state(server):
    results = []

    def post(i):
        results.append(postJson(server, "/api/label", labelPost(f"T-{i:04d}", CLASSES[i % 3], f"c{i}", 1))[0])

    threads = [threading.Thread(target=post, args=(i,)) for i in range(20)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert results == [200] * 20
    st = getJson(server, "/api/state")[1]
    assert st["progress"]["done"] == 20 and len(st["labels"]) == 20
    assert sorted(st["labels"]) == [f"T-{i:04d}" for i in range(20)]
    assert all(st["labels"][f"T-{i:04d}"]["comment"] == f"c{i}" for i in range(20))


def test_main_returns_2_and_prints_error_when_sheet_is_missing(tmp_path, capsys):
    assert app.main(["--data", str(tmp_path), "--no-browser"]) == 2
    assert "ERROR:" in capsys.readouterr().err


def test_main_returns_2_for_a_sheet_with_a_stray_label_column(tmp_path, capsys):
    writeSheet(tmp_path / "dev_en.csv", makeRows(2), ["item_id", "language", "knowledge", "history", "reply", "label"])
    assert app.main(["--data", str(tmp_path), "--no-browser"]) == 2
    err = capsys.readouterr().err
    assert "ERROR:" in err and "label" in err


def test_makeServer_falls_back_to_a_free_port_when_requested_port_is_busy(dataDir):
    occupier = socket.socket()
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: stop SO_REUSEADDR from allowing a second bind
        occupier.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    occupier.bind(("127.0.0.1", 0))
    occupier.listen()
    busy = occupier.getsockname()[1]
    try:
        srv = startServer(dataDir, port=busy)
        try:
            login(srv)
            assert srv.server_address[1] not in (0, busy)
            assert getJson(srv, "/api/state")[0] == 200
        finally:
            stopServer(srv)
    finally:
        occupier.close()


# ---- v2 UI redesign ----
V1_IDS = ["annotator-screen", "annotator-input", "annotator-submit", "item-screen", "item-pos", "item-id", "knowledge",
          "history", "reply", "current-label", "comment", "save-status", "progress-text", "progress-bar", "grid",
          "guideline-panel", "export-btn", "export-status", "main", "toast", "guide", "guide-back"]


def staticText(name):
    return (IF / "static" / name).read_text(encoding="utf-8")


def guideSection():
    import re
    m = re.search(r'<section id="guide"[^>]*>(.*?)</section>', staticText("guideline.html"), re.S)
    assert m, "guideline.html has no <section id=\"guide\">"
    return m.group(1).lower()


def test_guideline_has_one_guide_section_holding_the_rules_and_the_table():
    sec = guideSection()
    for word in ("uncertain", "opinion", "unsupported", "<table"):
        assert word in sec


@pytest.mark.parametrize("ident", V1_IDS)
def test_index_html_has_every_contract_id(ident):
    assert f'id="{ident}"' in staticText("index.html")


def test_index_html_has_the_three_label_buttons():
    t = staticText("index.html")
    assert "label-btn" in t
    for lab in CLASSES:
        assert f'data-label="{lab}"' in t


def test_guide_aside_and_back_button_are_inside_the_guideline_panel():
    t = staticText("index.html")
    start = t.index('id="guideline-panel"')
    assert start < t.index('id="guide"') < t.index('id="guide-back"')


def test_guideline_panel_starts_visible_and_there_is_no_iframe():
    import re
    t = staticText("index.html")
    assert "<iframe" not in t.lower()
    tag = re.search(r'<[^>]*id="guideline-panel"[^>]*>', t).group(0)
    assert "hidden" not in tag


@pytest.mark.parametrize("name", ["index.html", "style.css", "app.js", "logic.js"])
def test_static_files_load_nothing_from_the_network(name):
    t = staticText(name).replace("http://www.w3.org/2000/svg", "")  # SVG namespace id, not a network load
    # the full-guide PDF is a click-to-open link (new tab), not something the page loads
    t = t.replace("https://drive.google.com/file/d/1hQ-PhWt5R2YBbBmjlh5sdpDfMxYGt1ob/view?usp=sharing", "")
    for bad in ("http://", "https://", "//cdn"):
        assert bad not in t, f"{name} contains {bad}"


# ---- v3: performance, tokens, contrast ----
import re as _re


def cssText():
    return _re.sub(r"/\*.*?\*/", "", staticText("style.css"), flags=_re.S)


def cssBlock(text, start):
    """Return the body between the '{' at/after start and its matching '}' (handles nesting)."""
    i = text.index("{", start)
    depth, j = 0, i
    while True:
        depth += text[j] == "{"
        depth -= text[j] == "}"
        if depth == 0:
            return text[i + 1:j], j
        j += 1


def rootTokens():
    m = _re.search(r":root\s*\{", cssText())
    assert m, "style.css has no :root rule"
    body, _ = cssBlock(cssText(), m.start())
    return dict(_re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body))


def luminance(hexColour):
    h = hexColour.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    chans = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in chans]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_contrast_helper_self_check():
    assert contrast("#000", "#fff") == pytest.approx(21.0)
    assert contrast("#777", "#fff") == pytest.approx(4.48, abs=0.01)


def test_backdrop_filter_only_in_one_annotator_rule():
    text, hits = cssText(), []
    for m in _re.finditer(r"([^{}]+)\{([^{}]*)\}", text):
        if "backdrop-filter" in m.group(2):  # also matches -webkit-backdrop-filter
            hits.append(m.group(1).strip())
    assert all("annotator" in sel for sel in hits), hits
    assert len(hits) <= 1, hits


def test_every_keyframes_block_only_changes_transform_and_opacity():
    text = cssText()
    found = 0
    for m in _re.finditer(r"@(?:-webkit-)?keyframes\s+[\w-]+", text):
        body, _ = cssBlock(text, m.end())
        found += 1
        props = set()
        for _sel, decls in _re.findall(r"([^{}]+)\{([^{}]*)\}", body):
            props |= {p.strip().lower() for p in _re.findall(r"([\w-]+)\s*:", decls)}
        assert props <= {"transform", "opacity"}, f"{m.group(0)} animates {props - {'transform', 'opacity'}}"


@pytest.mark.parametrize("tok", ["--bg", "--surface", "--surface-2", "--text", "--text-muted", "--accent",
                                 "--c-faithful", "--c-halluc", "--c-uncertain"])
def test_root_colour_tokens_are_hex(tok):
    assert tok in rootTokens(), f"{tok} missing from :root"
    assert _re.fullmatch(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})", rootTokens()[tok].strip()), rootTokens()[tok]


@pytest.mark.parametrize("fg,bg,minimum", [("--text", "--surface", 7), ("--text-muted", "--surface", 4.5),
                                           ("--text", "--surface-2", 7), ("--text", "--bg", 7)])
def test_wcag_contrast(fg, bg, minimum):
    t = rootTokens()
    ratio = contrast(t[fg], t[bg])
    assert ratio >= minimum, f"{fg} on {bg} = {ratio:.2f} < {minimum}"


@pytest.mark.parametrize("tok,val", [("--s1", 4), ("--s2", 8), ("--s3", 16), ("--s4", 24), ("--s5", 32), ("--s6", 48)])
def test_spacing_tokens(tok, val):
    assert rootTokens().get(tok, "").strip() == f"{val}px"


@pytest.mark.parametrize("tok,val", [("--r-card", "16px"), ("--r-pill", "999px")])
def test_radius_tokens(tok, val):
    assert rootTokens().get(tok, "").strip() == val


@pytest.mark.parametrize("tok,val", [("--t-sm", 0.8), ("--t-base", 1.0), ("--t-md", 1.25), ("--t-lg", 1.563),
                                     ("--t-xl", 1.953)])
def test_type_tokens(tok, val):
    raw = rootTokens().get(tok, "").strip()
    m = _re.fullmatch(r"(\d*\.?\d+)rem", raw)
    assert m, f"{tok} = {raw!r}, want a rem value"
    assert float(m.group(1)) == pytest.approx(val, abs=1e-6)


def test_index_html_has_guide_back():
    assert 'id="guide-back"' in staticText("index.html")
