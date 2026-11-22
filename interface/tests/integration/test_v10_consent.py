"""v10 integration tests: required consent (contract_v10.md Part 2).

Seams: GET /consent.html (static, in STATIC); app.CONSENT_VERSION; POST /api/auth/signup needs
{"consent": true, "consent_version": CURRENT} else 400 {"error": "consent required"}; users.consent_version and
users.consented_at columns in users.db; /api/auth/me and /api/state user objects carry consent_version;
POST /api/auth/consent {"consent": true, "consent_version": CURRENT} -> 200; /api/label and /api/export answer
403 {"error": "consent required"} until then; admin users list carries consent info.
"""
import re
import sqlite3
from datetime import datetime
from html import unescape

import pytest

import app
from conftest import IF, PASSWORD, consentBody, getJson, postJson, request

pytestmark = pytest.mark.integration

CHECKBOX = "I have read this and agree to take part, including the public release of my anonymised labels as described above."


def signup(srv, name, **extra):
    srv.test_token = None
    return postJson(srv, "/api/auth/signup", {"username": name, "password": PASSWORD, **extra})


def adminCreate(srv, name):
    """Admin-created accounts carry no consent. Leaves srv.test_token on the admin."""
    assert signup(srv, "ADM", **consentBody())[0] in (200,)
    srv.authDb.set_admin(srv.authDb.verify_user("ADM", PASSWORD)["id"], True)
    st, body = postJson(srv, "/api/auth/login", {"username": "ADM", "password": PASSWORD})
    srv.test_token = body["token"]
    st, body = postJson(srv, "/api/admin/users/create", {"username": name, "password": PASSWORD, "languages": ["en_dev"]})
    assert st == 200, body
    return body["user"]


def loginAs(srv, name):
    st, body = postJson(srv, "/api/auth/login", {"username": name, "password": PASSWORD})
    assert st == 200, body
    srv.test_token = body["token"]
    return body["user"]


def labelBody():
    return {"item_id": "T-0000", "label": "faithful", "comment": "", "delta": 1}


# ---------------------------------------------------------------- static text

PARAGRAPHS = [
    ("Consent to take part", None),
    ("What this is", "You are helping a research project that studies how well automatic tools detect wrong statements (\"hallucinations\") in chatbot replies. You will read short conversations and label the chatbot's last reply."),
    ("What we collect", "Your username (please do not use your real name), the languages you choose, your labels, optional comments, and the time spent on each item. Nothing else about you."),
    ("How it is used", "The labels are used to measure the automatic tools and are reported in a research paper. They may be released publicly together with the project code under an open licence, linked only to an anonymous annotator ID, never to your name."),
    ("Taking part is voluntary", "You can stop at any time. To withdraw your labels before publication, contact the project team. After public release, copies others have made cannot be recalled."),
    ("Content note", "Some replies contain incorrect or odd statements; that is expected."),
]


def plainText(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def test_consent_html_is_served_with_the_approved_text_checkbox_label_and_no_draft_notice(server):
    st, headers, body = request(server, "GET", "/consent.html")
    assert st == 200 and headers["content-type"].lower().startswith("text/html")
    text = body.decode("utf-8")
    assert 'id="consent"' in text
    assert "consent-draft" not in text and "DRAFT" not in text
    flat = plainText(text)
    last = -1
    for head, para in PARAGRAPHS:
        assert head in flat, head
        assert flat.index(head) > last, f"{head} out of order"
        last = flat.index(head)
        if para:
            assert para in flat, para
    assert CHECKBOX in flat


def test_consent_version_has_the_v1_prefix_and_12_hex_chars():
    assert re.fullmatch(r"v1-[0-9a-f]{12}", app.CONSENT_VERSION)


def test_consent_html_is_in_the_static_map():
    assert app.STATIC["/consent.html"][0] == "consent.html"
    assert (IF / "static" / "consent.html").exists()


# ---------------------------------------------------------------- signup

@pytest.mark.parametrize("extra", [
    {},
    {"consent": False, "consent_version": "CURRENT"},
    {"consent": True},
    {"consent": True, "consent_version": "v1-000000000000"},
    {"consent": "yes", "consent_version": "CURRENT"},
    {"consent_version": "CURRENT"},
])
def test_signup_without_valid_consent_is_400_consent_required_and_creates_no_user(server, extra):
    extra = {k: (app.CONSENT_VERSION if v == "CURRENT" else v) for k, v in extra.items()}
    st, body = signup(server, "newbie", **extra)
    assert st == 400 and body == {"error": "consent required"}
    assert [u["username"] for u in server.authDb.list_all_users()] == ["A1"]


def test_signup_with_current_consent_stores_version_and_utc_timestamp(server, dataDir):
    st, body = signup(server, "newbie", **consentBody())
    assert st == 200 and body["user"]["username"] == "newbie"
    server.test_token = body["token"]
    st, me = getJson(server, "/api/auth/me")
    assert me["user"]["consent_version"] == app.CONSENT_VERSION
    row = sqlite3.connect(dataDir / "users.db").execute(
        "select consent_version, consented_at from users where username='newbie'").fetchone()
    assert row[0] == app.CONSENT_VERSION
    ts = datetime.fromisoformat(row[1].replace("Z", "+00:00"))
    assert ts.tzinfo is not None and ts.utcoffset().total_seconds() == 0


def test_state_user_object_includes_consent_version(server):
    assert getJson(server, "/api/state")[1]["user"]["consent_version"] == app.CONSENT_VERSION


# ---------------------------------------------------------------- admin-created users

def test_admin_created_user_has_no_consent_and_label_and_export_are_403(server):
    adminCreate(server, "invited")
    loginAs(server, "invited")
    assert getJson(server, "/api/auth/me")[1]["user"].get("consent_version") in (None, "")
    st, body = postJson(server, "/api/label", labelBody())
    assert (st, body) == (403, {"error": "consent required"})
    st, body = postJson(server, "/api/export", {})
    assert (st, body) == (403, {"error": "consent required"})
    assert server.labelStore.get_labels(server.authDb.verify_user("invited", PASSWORD)["id"]) == {}


def test_posting_consent_unlocks_label_and_export(server):
    adminCreate(server, "invited")
    loginAs(server, "invited")
    st, body = postJson(server, "/api/auth/consent", {"consent": True, "consent_version": app.CONSENT_VERSION})
    assert st == 200, body
    assert getJson(server, "/api/auth/me")[1]["user"]["consent_version"] == app.CONSENT_VERSION
    assert postJson(server, "/api/label", labelBody())[0] == 200
    assert postJson(server, "/api/export", {"allow_partial": True})[0] != 403


@pytest.mark.parametrize("body", [{}, {"consent": False, "consent_version": "x"}, {"consent": True},
                                  {"consent": True, "consent_version": "v1-000000000000"}])
def test_consent_endpoint_rejects_missing_false_or_stale_consent(server, body):
    adminCreate(server, "invited")
    loginAs(server, "invited")
    st, resp = postJson(server, "/api/auth/consent", body)
    assert st == 400 and resp == {"error": "consent required"}
    assert postJson(server, "/api/label", labelBody())[0] == 403


def test_consent_endpoint_needs_a_token(server):
    server.test_token = None
    assert postJson(server, "/api/auth/consent", consentBody())[0] == 401


def test_a_stale_consent_version_in_the_db_locks_the_user_again(server, dataDir):
    c = sqlite3.connect(dataDir / "users.db")
    c.execute("update users set consent_version='v1-oldoldoldold'")
    c.commit()
    c.close()
    assert postJson(server, "/api/label", labelBody())[0] == 403
    assert postJson(server, "/api/auth/consent", consentBody())[0] == 200
    assert postJson(server, "/api/label", labelBody())[0] == 200


# ---------------------------------------------------------------- admin page data

def test_admin_users_list_shows_consent_date_or_nothing_for_each_user(server):
    adminCreate(server, "invited")
    st, body = getJson(server, "/api/admin/users")
    users = {u["username"]: u for u in body["users"]}
    assert users["ADM"].get("consent_version") == app.CONSENT_VERSION and users["ADM"].get("consented_at")
    assert not users["invited"].get("consent_version") and not users["invited"].get("consented_at")


def test_admin_page_has_a_consent_column(server):
    js = (IF / "static" / "admin.js").read_text("utf-8")
    html = (IF / "static" / "admin.html").read_text("utf-8")
    assert re.search(r"consent", html + js, re.I) and "missing" in js
