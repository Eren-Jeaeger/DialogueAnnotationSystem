"""v10 integration tests: admin user management API (contract_v10.md Part 1).

Seams: POST /api/admin/users/create|password|languages|delete and the hardened POST /api/admin/set_admin, all behind
the existing admin guard (401 no token, 403 non-admin). Local SQLite server from conftest; no Supabase.
"""
import json

import pytest

import app
from conftest import PASSWORD, getJson, login, postJson, request

pytestmark = pytest.mark.integration

CREATE, PASSWORD_EP, LANGS, DELETE = ("/api/admin/users/" + n for n in ("create", "password", "languages", "delete"))


def asToken(srv, token):
    srv.test_token = token


def mkAdmin(srv, name="ADM"):
    user = login(srv, name)
    srv.authDb.set_admin(user["id"], True)
    return user, srv.test_token


def mkUser(srv, name):
    """Sign up `name` (with consent) and return (user, token); leaves srv.test_token on that user."""
    user = login(srv, name)
    return user, srv.test_token


def label(srv, item="T-0000"):
    return postJson(srv, "/api/label", {"item_id": item, "label": "faithful", "comment": "", "delta": 1})


@pytest.fixture
def admin(server):
    user, token = mkAdmin(server)
    return user, token


def usersList(srv):
    st, body = getJson(srv, "/api/admin/users")
    assert st == 200, body
    return {u["username"]: u for u in body["users"]}


# ---------------------------------------------------------------- guard

@pytest.mark.parametrize("path,body", [(CREATE, {"username": "x1", "password": "pw-1234"}),
                                       (PASSWORD_EP, {"user_id": 1, "password": "pw-1234"}),
                                       (LANGS, {"user_id": 1, "languages": ["en"]}),
                                       (DELETE, {"user_id": 1})])
def test_new_admin_endpoints_answer_401_without_a_token_and_403_for_non_admins(server, path, body):
    # `server` is logged in as plain annotator A1
    st, resp = postJson(server, path, body)
    assert st == 403 and "error" in resp
    server.test_token = None
    st, resp = postJson(server, path, body)
    assert st == 401


# ---------------------------------------------------------------- create

def test_create_user_returns_the_user_with_id_admin_flag_and_languages(server, admin):
    st, body = postJson(server, CREATE, {"username": "newbie", "password": "pw-1234", "languages": ["en_dev", "ur"]})
    assert st == 200, body
    u = body["user"]
    assert u["username"] == "newbie" and u["is_admin"] is False and u["languages"] == ["en_dev", "ur"]
    assert isinstance(u["id"], int)
    assert usersList(server)["newbie"]["languages"] == ["en_dev", "ur"]


def test_create_user_can_make_an_admin_and_languages_are_optional(server, admin):
    st, body = postJson(server, CREATE, {"username": "boss2", "password": "pw-1234", "is_admin": True})
    assert st == 200 and body["user"]["is_admin"] is True and body["user"]["languages"] == []
    assert usersList(server)["boss2"]["is_admin"] is True


def test_created_user_can_log_in_with_the_given_password(server, admin):
    postJson(server, CREATE, {"username": "newbie", "password": "pw-1234"})
    server.test_token = None
    st, body = postJson(server, "/api/auth/login", {"username": "newbie", "password": "pw-1234"})
    assert st == 200 and body["user"]["username"] == "newbie"


def test_create_duplicate_username_is_409_case_insensitively(server, admin):
    assert postJson(server, CREATE, {"username": "Dup", "password": "pw-1234"})[0] == 200
    st, body = postJson(server, CREATE, {"username": "dup", "password": "pw-1234"})
    assert st == 409 and "error" in body


@pytest.mark.parametrize("body", [{"username": "bad id", "password": "pw-1234"},
                                  {"username": "", "password": "pw-1234"},
                                  {"username": "okname", "password": "abc"},
                                  {"username": "okname"},
                                  {"password": "pw-1234"},
                                  {"username": "okname", "password": "pw-1234", "is_admin": "yes"},
                                  {"username": "okname", "password": "pw-1234", "languages": "en"}])
def test_create_with_invalid_input_is_400_and_creates_nobody(server, admin, body):
    before = set(usersList(server))
    st, resp = postJson(server, CREATE, body)
    assert st == 400 and "error" in resp
    assert set(usersList(server)) == before


def test_create_with_a_non_json_body_is_400(server, admin):
    assert postJson(server, CREATE, "not json")[0] == 400


# ---------------------------------------------------------------- password

def test_password_reset_old_fails_at_login_new_works(server, admin):
    user, _ = mkUser(server, "victim")
    asToken(server, admin[1])
    st, body = postJson(server, PASSWORD_EP, {"user_id": user["id"], "password": "brand-new1"})
    assert (st, body) == (200, {"ok": True})
    server.test_token = None
    assert postJson(server, "/api/auth/login", {"username": "victim", "password": PASSWORD})[0] == 401
    st, body = postJson(server, "/api/auth/login", {"username": "victim", "password": "brand-new1"})
    assert st == 200 and body["user"]["id"] == user["id"]


def test_password_reset_invalid_password_is_400_and_keeps_the_old_one(server, admin):
    user, _ = mkUser(server, "victim")
    asToken(server, admin[1])
    for bad in ("abc", "x" * 129, "", None):
        st, body = postJson(server, PASSWORD_EP, {"user_id": user["id"], "password": bad})
        assert st == 400 and "error" in body
    server.test_token = None
    assert postJson(server, "/api/auth/login", {"username": "victim", "password": PASSWORD})[0] == 200


def test_password_reset_unknown_user_is_404_and_bad_user_id_is_400(server, admin):
    assert postJson(server, PASSWORD_EP, {"user_id": 99999, "password": "brand-new1"})[0] == 404
    for bad in ("1", None, 1.5, True):
        assert postJson(server, PASSWORD_EP, {"user_id": bad, "password": "brand-new1"})[0] == 400


# ---------------------------------------------------------------- languages

def test_languages_update_returns_normalised_list_and_shows_in_admin_users(server, admin):
    user, _ = mkUser(server, "victim")
    asToken(server, admin[1])
    st, body = postJson(server, LANGS, {"user_id": user["id"], "languages": [" UR ", "en_dev", "ur", 5]})
    assert st == 200 and body == {"languages": ["ur", "en_dev"]}
    assert sorted(usersList(server)["victim"]["languages"]) == ["en_dev", "ur"]


def test_languages_update_replaces_the_previous_selection(server, admin):
    user, _ = mkUser(server, "victim")
    asToken(server, admin[1])
    postJson(server, LANGS, {"user_id": user["id"], "languages": ["en_dev", "ur"]})
    postJson(server, LANGS, {"user_id": user["id"], "languages": ["de"]})
    assert usersList(server)["victim"]["languages"] == ["de"]


def test_languages_bad_input_is_400_and_unknown_user_is_404(server, admin):
    user, _ = mkUser(server, "victim")
    asToken(server, admin[1])
    for bad in ([], "en", None, [""]):
        assert postJson(server, LANGS, {"user_id": user["id"], "languages": bad})[0] == 400
    assert postJson(server, LANGS, {"user_id": "x", "languages": ["en"]})[0] == 400
    assert postJson(server, LANGS, {"user_id": 99999, "languages": ["en"]})[0] == 404


# ---------------------------------------------------------------- delete

def test_delete_removes_user_labels_stats_and_returns_the_label_count(server, admin):
    user, tok = mkUser(server, "victim")
    assert label(server, "T-0000")[0] == 200 and label(server, "T-0001")[0] == 200
    asToken(server, admin[1])
    assert usersList(server)["victim"]["labelled"] == 2
    st, body = postJson(server, DELETE, {"user_id": user["id"]})
    assert (st, body) == (200, {"ok": True, "deleted_labels": 2})
    assert "victim" not in usersList(server)
    st, stats = getJson(server, "/api/admin/stats")
    assert st == 200 and stats["total_labelled"] == 0 and stats["annotators"] == 0
    st, headers, csvBody = request(server, "GET", "/api/admin/export")
    assert st == 200 and b"victim" not in csvBody
    assert server.labelStore.get_labels(user["id"]) == {}


def test_deleted_users_old_token_gets_401_everywhere(server, admin):
    user, tok = mkUser(server, "victim")
    asToken(server, admin[1])
    assert postJson(server, DELETE, {"user_id": user["id"]})[0] == 200
    asToken(server, tok)
    assert getJson(server, "/api/auth/me")[0] == 401
    assert getJson(server, "/api/state")[0] == 401
    assert label(server)[0] == 401
    assert postJson(server, "/api/export", {})[0] == 401


def test_deleted_username_can_be_registered_again_with_a_clean_slate(server, admin):
    user, _ = mkUser(server, "victim")
    label(server)
    asToken(server, admin[1])
    postJson(server, DELETE, {"user_id": user["id"]})
    mkUser(server, "victim")
    assert getJson(server, "/api/state")[1]["labels"] == {}


def test_delete_self_is_400(server, admin):
    st, body = postJson(server, DELETE, {"user_id": admin[0]["id"]})
    assert st == 400 and "yourself" in body["error"]
    assert "ADM" in usersList(server)


def test_delete_unknown_user_is_404_and_bad_user_id_is_400(server, admin):
    assert postJson(server, DELETE, {"user_id": 99999})[0] == 404
    for bad in ("1", None, 1.5, True):
        assert postJson(server, DELETE, {"user_id": bad})[0] == 400


def test_delete_removes_labels_before_the_user_record(server, admin):
    user, _ = mkUser(server, "victim")
    label(server)
    asToken(server, admin[1])
    order = []
    realL, realU = server.labelStore.delete_user, server.authDb.delete_user
    server.labelStore.delete_user = lambda uid: (order.append("labels"), realL(uid))[1]
    server.authDb.delete_user = lambda uid: (order.append("user"), realU(uid))[1]
    assert postJson(server, DELETE, {"user_id": user["id"]})[0] == 200
    assert order == ["labels", "user"]


def test_storage_failure_during_delete_answers_503(server, admin):
    import labels
    user, _ = mkUser(server, "victim")
    asToken(server, admin[1])

    def boom(uid):
        raise labels.StorageUnavailable("down")
    server.labelStore.delete_user = boom
    st, body = postJson(server, DELETE, {"user_id": user["id"]})
    assert st == 503 and body == app.STORAGE_DOWN
    assert "victim" in usersList(server)


# ---------------------------------------------------------------- set_admin guards

def test_admin_cannot_remove_their_own_admin_flag(server, admin):
    other, _ = mkUser(server, "second")
    asToken(server, admin[1])
    server.authDb.set_admin(other["id"], True)  # two admins, so only the self rule can refuse
    st, body = postJson(server, "/api/admin/set_admin", {"user_id": admin[0]["id"], "is_admin": False})
    assert st == 400 and "error" in body
    assert usersList(server)["ADM"]["is_admin"] is True


def test_demoting_another_admin_is_still_allowed_and_promoting_works(server, admin):
    other, _ = mkUser(server, "second")
    asToken(server, admin[1])
    assert postJson(server, "/api/admin/set_admin", {"user_id": other["id"], "is_admin": True})[0] == 200
    st, body = postJson(server, "/api/admin/set_admin", {"user_id": other["id"], "is_admin": False})
    assert st == 200 and body["is_admin"] is False


def test_set_admin_that_would_leave_zero_admins_is_400(server, admin):
    # the only admin is the caller; demoting self is refused either way, and nobody else is admin
    st, body = postJson(server, "/api/admin/set_admin", {"user_id": admin[0]["id"], "is_admin": False})
    assert st == 400
    assert sum(u["is_admin"] for u in usersList(server).values()) == 1


def test_set_admin_still_404_for_unknown_user(server, admin):
    assert postJson(server, "/api/admin/set_admin", {"user_id": 99999, "is_admin": True})[0] == 404
