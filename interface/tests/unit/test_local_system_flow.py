"""Comprehensive local end-to-end flow test.
Tests:
1. User Registration, Login & JWT verification
2. Multi-language preference selection
3. Multi-annotator label isolation (User A vs User B on same item)
4. Server restart / crash recovery simulation (zero data loss)
5. User CSV export
6. Admin security guard (403 for annotators)
7. Admin Dashboard APIs (stats, users list, toggling admin)
8. Admin master CSV export & per-user CSV export
"""
import io
import json
import pytest
from pathlib import Path

import app
from conftest import consentBody
from auth import AuthDB, JWTManager
from test_auth_api import DummySocket, call_handler


@pytest.fixture
def test_env(tmp_path):
    dataDir = tmp_path / "data"
    dataDir.mkdir()
    # Create test items in CSV
    sheet = dataDir / "dev_en.csv"
    sheet.write_text(
        "item_id,language,knowledge,history,reply\n"
        "item-1,en,fact 1,history 1,reply 1\n"
        "item-2,en,fact 2,history 2,reply 2\n"
        "item-3,es,hecho 3,historia 3,respuesta 3\n",
        encoding="utf-8",
    )
    authDb = AuthDB(dataDir / "users.db")
    jwtMgr = JWTManager(dataDir / ".jwt_secret")
    server = app.makeServer(dataDir, port=0, authDb=authDb, jwtMgr=jwtMgr)
    return {
        "dataDir": dataDir,
        "authDb": authDb,
        "jwtMgr": jwtMgr,
        "server": server,
    }


def test_full_user_and_admin_flow_with_crash_recovery(test_env):
    srv = test_env["server"]
    dataDir = test_env["dataDir"]
    authDb = test_env["authDb"]
    jwtMgr = test_env["jwtMgr"]

    # -------------------------------------------------------------------------
    # 1. Signup and Login for Annotator 1 (Alice) and Annotator 2 (Bob)
    # -------------------------------------------------------------------------
    _, _, data_a, _ = call_handler(
        srv, "POST", "/api/auth/signup", {"username": "alice", "password": "alicePassword1!", **consentBody()}
    )
    token_a = data_a["token"]
    user_a = data_a["user"]
    assert user_a["username"] == "alice"

    _, _, data_b, _ = call_handler(
        srv, "POST", "/api/auth/signup", {"username": "bob", "password": "bobPassword1!", **consentBody()}
    )
    token_b = data_b["token"]
    user_b = data_b["user"]
    assert user_b["username"] == "bob"

    # -------------------------------------------------------------------------
    # 2. Language Selection
    # -------------------------------------------------------------------------
    status, _, langs_res, _ = call_handler(
        srv,
        "POST",
        "/api/user/languages",
        {"languages": ["en", "es"]},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert status == 200
    assert set(langs_res["languages"]) == {"en", "es"}

    # -------------------------------------------------------------------------
    # 3. Multi-annotator Isolation: Alice and Bob annotate the same item differently
    # -------------------------------------------------------------------------
    # Alice labels item-1 as 'faithful'
    status_a, _, label_res_a, _ = call_handler(
        srv,
        "POST",
        "/api/label",
        {"item_id": "item-1", "label": "faithful", "comment": "Alice verified fact", "delta": 4.5},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert status_a == 200
    assert label_res_a["record"]["label"] == "faithful"
    assert label_res_a["progress"]["done"] == 1

    # Bob labels the SAME item-1 as 'hallucination'
    status_b, _, label_res_b, _ = call_handler(
        srv,
        "POST",
        "/api/label",
        {"item_id": "item-1", "label": "hallucination", "comment": "Bob spotted error", "delta": 7.0},
        headers={"Authorization": f"Bearer {token_b}"},
    )
    assert status_b == 200
    assert label_res_b["record"]["label"] == "hallucination"
    assert label_res_b["progress"]["done"] == 1

    # Alice also labels item-2
    call_handler(
        srv,
        "POST",
        "/api/label",
        {"item_id": "item-2", "label": "uncertain", "comment": "unsure", "delta": 2.0},
        headers={"Authorization": f"Bearer {token_a}"},
    )

    # Check Alice's state: item-1 is faithful, item-2 is uncertain, done=2
    _, _, state_a, _ = call_handler(
        srv, "GET", "/api/state", headers={"Authorization": f"Bearer {token_a}"}
    )
    assert state_a["labels"]["item-1"]["label"] == "faithful"
    assert state_a["labels"]["item-2"]["label"] == "uncertain"
    assert state_a["progress"]["done"] == 2

    # Check Bob's state: item-1 is hallucination, item-2 is unlabelled, done=1
    _, _, state_b, _ = call_handler(
        srv, "GET", "/api/state", headers={"Authorization": f"Bearer {token_b}"}
    )
    assert state_b["labels"]["item-1"]["label"] == "hallucination"
    assert "item-2" not in state_b["labels"]
    assert state_b["progress"]["done"] == 1

    # -------------------------------------------------------------------------
    # 4. Crash & Restart Simulation: Recreate server from scratch
    # -------------------------------------------------------------------------
    restarted_srv = app.makeServer(dataDir, port=0, authDb=authDb, jwtMgr=jwtMgr)

    # State after restart must be identical
    _, _, state_a_after, _ = call_handler(
        restarted_srv, "GET", "/api/state", headers={"Authorization": f"Bearer {token_a}"}
    )
    assert state_a_after["labels"]["item-1"]["label"] == "faithful"
    assert state_a_after["labels"]["item-2"]["label"] == "uncertain"
    assert state_a_after["progress"]["done"] == 2

    _, _, state_b_after, _ = call_handler(
        restarted_srv, "GET", "/api/state", headers={"Authorization": f"Bearer {token_b}"}
    )
    assert state_b_after["labels"]["item-1"]["label"] == "hallucination"
    assert state_b_after["progress"]["done"] == 1

    # -------------------------------------------------------------------------
    # 5. User CSV Export
    # -------------------------------------------------------------------------
    status_exp, _, exp_data, _ = call_handler(
        restarted_srv, "POST", "/api/export", {}, headers={"Authorization": f"Bearer {token_b}"}
    )
    # Bob has only 1 item labelled out of 3, so export returns 409 Incomplete
    assert status_exp == 409
    assert exp_data["missing"] == 2

    # Finish Bob's labels so he can export
    call_handler(
        restarted_srv,
        "POST",
        "/api/label",
        {"item_id": "item-2", "label": "faithful", "comment": "", "delta": 1.0},
        headers={"Authorization": f"Bearer {token_b}"},
    )
    call_handler(
        restarted_srv,
        "POST",
        "/api/label",
        {"item_id": "item-3", "label": "uncertain", "comment": "", "delta": 1.0},
        headers={"Authorization": f"Bearer {token_b}"},
    )

    status_exp_done, _, exp_res, _ = call_handler(
        restarted_srv, "POST", "/api/export", {}, headers={"Authorization": f"Bearer {token_b}"}
    )
    assert status_exp_done == 200
    assert exp_res["rows"] == 3
    assert "csv" in exp_res
    assert "item-1" in exp_res["csv"]
    assert "hallucination" in exp_res["csv"]

    # -------------------------------------------------------------------------
    # 6. Admin Security Guard: Non-admins blocked with 403
    # -------------------------------------------------------------------------
    status_admin_users, _, _, _ = call_handler(
        restarted_srv, "GET", "/api/admin/users", headers={"Authorization": f"Bearer {token_a}"}
    )
    assert status_admin_users == 403

    status_admin_stats, _, _, _ = call_handler(
        restarted_srv, "GET", "/api/admin/stats", headers={"Authorization": f"Bearer {token_a}"}
    )
    assert status_admin_stats == 403

    status_admin_export, _, _, _ = call_handler(
        restarted_srv, "GET", "/api/admin/export", headers={"Authorization": f"Bearer {token_a}"}
    )
    assert status_admin_export == 403

    # -------------------------------------------------------------------------
    # 7. Admin Dashboard: Grant admin, check stats and users
    # -------------------------------------------------------------------------
    authDb.set_admin(user_a["id"], True)

    status_admin_ok, _, admin_users, _ = call_handler(
        restarted_srv, "GET", "/api/admin/users", headers={"Authorization": f"Bearer {token_a}"}
    )
    assert status_admin_ok == 200
    usernames = {u["username"]: u for u in admin_users["users"]}
    assert "alice" in usernames
    assert "bob" in usernames
    assert usernames["bob"]["labelled"] == 3
    assert usernames["bob"]["hallucination"] == 1
    assert usernames["alice"]["labelled"] == 2

    # Stats endpoint
    status_stats, _, stats_data, _ = call_handler(
        restarted_srv, "GET", "/api/admin/stats", headers={"Authorization": f"Bearer {token_a}"}
    )
    assert status_stats == 200
    assert stats_data["total_labelled"] == 5  # 2 by Alice + 3 by Bob

    # -------------------------------------------------------------------------
    # 8. Admin Master & Single-User CSV Export
    # -------------------------------------------------------------------------
    # Export all annotators consolidated CSV
    status_master_exp, headers_master, _, body_master = call_handler(
        restarted_srv, "GET", "/api/admin/export", headers={"Authorization": f"Bearer {token_a}"}
    )
    assert status_master_exp == 200
    assert "text/csv" in headers_master["content-type"]
    assert "all_annotators_labels.csv" in headers_master["content-disposition"]
    csv_str = body_master.decode("utf-8")
    assert "alice" in csv_str
    assert "bob" in csv_str

    # Export specific annotator (Bob)
    status_user_exp, headers_user, _, body_user = call_handler(
        restarted_srv,
        "GET",
        f"/api/admin/export?user_id={user_b['id']}",
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert status_user_exp == 200
    assert "bob_labels.csv" in headers_user["content-disposition"]
    bob_csv = body_user.decode("utf-8")
    assert "bob" in bob_csv
    assert "alice" not in bob_csv
