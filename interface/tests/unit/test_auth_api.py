import io
import json
import pytest
from pathlib import Path
from unittest.mock import MagicMock

import app
from conftest import consentBody
from auth import AuthDB, JWTManager


class DummySocket:
    def __init__(self, data=b""):
        self.rfile = io.BytesIO(data)
        self.wfile = io.BytesIO()

    def makefile(self, mode, *args, **kwargs):
        if "b" in mode:
            if "r" in mode:
                return self.rfile
            return self.wfile
        raise ValueError("non-binary makefile")

    def sendall(self, data):
        self.wfile.write(data)

    def close(self):
        pass


def call_handler(server, method, path, body=None, headers=None):
    """Invoke Handler directly using in-memory streams without opening network sockets."""
    raw_body = b""
    if body is not None:
        raw_body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")

    req_headers = {
        "Host": "127.0.0.1",
        "Content-Length": str(len(raw_body)),
        "Content-Type": "application/json",
    }
    if headers:
        req_headers.update(headers)

    header_text = f"{method} {path} HTTP/1.1\r\n"
    for k, v in req_headers.items():
        header_text += f"{k}: {v}\r\n"
    header_text += "\r\n"

    sock = DummySocket(header_text.encode("utf-8") + raw_body)

    # Initialize handler
    handler = app.Handler(sock, ("127.0.0.1", 12345), server)
    out = sock.wfile.getvalue()

    # Parse HTTP response
    header_part, _, body_part = out.partition(b"\r\n\r\n")
    lines = header_part.decode("utf-8").split("\r\n")
    status_line = lines[0]
    status = int(status_line.split(" ")[1])

    resp_headers = {}
    for h in lines[1:]:
        if ":" in h:
            k, v = h.split(":", 1)
            resp_headers[k.strip().lower()] = v.strip()

    resp_json = None
    if "application/json" in resp_headers.get("content-type", "") and body_part:
        resp_json = json.loads(body_part.decode("utf-8"))

    return status, resp_headers, resp_json, body_part


@pytest.fixture
def mock_server(tmp_path):
    dataDir = tmp_path / "data"
    dataDir.mkdir()
    sheet = dataDir / "dev_en.csv"
    sheet.write_text("item_id,language,knowledge,history,reply\nT-1,en,fact,hist,resp\n", encoding="utf-8")

    server = app.makeServer(
        dataDir,
        port=0,
        authDb=AuthDB(dataDir / "users.db"),
        jwtMgr=JWTManager(dataDir / ".jwt_secret"),
    )
    return server


def test_api_ping_endpoint(mock_server):
    status, _, data, _ = call_handler(mock_server, "GET", "/api/ping")
    assert status == 200
    assert data["ok"] is True
    assert data["status"] == "pong"
    assert data["backend"] == "sqlite"
    assert "timestamp" in data


def test_api_languages_endpoint(mock_server):
    status, _, data, _ = call_handler(mock_server, "GET", "/api/languages")
    assert status == 200
    assert "available" in data
    codes = [l["code"] for l in data["available"]]
    assert codes[:14] == ["en", "en_dev", "en_pilot", "ur", "fi", "pl", "de", "es", "nl", "ar", "hi", "bn", "ne", "hr"]
    assert not {"fr", "zh", "ja", "ru", "pt", "it"} & set(codes)


def test_project_language_list_is_english_dev_pilot_then_the_twelve_in_order_with_native_names():
    from auth import get_available_languages
    langs = get_available_languages()
    assert [(l["code"], l["name"]) for l in langs] == [
        ("en", "English"), ("en_dev", "English (dev)"), ("en_pilot", "English (pilot)"), ("ur", "Urdu (اردو)"), ("fi", "Finnish (Suomi)"), ("pl", "Polish (Polski)"),
        ("de", "German (Deutsch)"), ("es", "Spanish (Español)"), ("nl", "Dutch (Nederlands)"), ("ar", "Arabic (العربية)"),
        ("hi", "Hindi (हिन्दी)"), ("bn", "Bengali (বাংলা)"), ("ne", "Nepali (नेपाली)"), ("hr", "Croatian (Hrvatski)")]


def test_api_signup_and_login_flow(mock_server):
    # 1. Signup
    status, _, data, _ = call_handler(
        mock_server,
        "POST",
        "/api/auth/signup",
        {"username": "testuser", "password": "securepassword123", **consentBody()},
    )
    assert status == 200
    assert "token" in data
    assert data["user"]["username"] == "testuser"
    token = data["token"]

    # 2. Duplicate signup fails
    status, _, err, _ = call_handler(
        mock_server,
        "POST",
        "/api/auth/signup",
        {"username": "testuser", "password": "anotherpassword", **consentBody()},
    )
    assert status == 409
    assert "already registered" in err["error"]

    # 3. Login with wrong password fails
    status, _, err, _ = call_handler(
        mock_server,
        "POST",
        "/api/auth/login",
        {"username": "testuser", "password": "wrongpassword"},
    )
    assert status == 401

    # 4. Login with correct password succeeds
    status, _, login_data, _ = call_handler(
        mock_server,
        "POST",
        "/api/auth/login",
        {"username": "testuser", "password": "securepassword123"},
    )
    assert status == 200
    assert "token" in login_data
    assert login_data["user"]["username"] == "testuser"


def test_api_auth_me_endpoint(mock_server):
    # Unauthenticated returns 401
    status, _, _, _ = call_handler(mock_server, "GET", "/api/auth/me")
    assert status == 401

    # Signup
    _, _, data, _ = call_handler(
        mock_server,
        "POST",
        "/api/auth/signup",
        {"username": "user2", "password": "password456", **consentBody()},
    )
    token = data["token"]

    # Authenticated returns user
    status, _, me_data, _ = call_handler(
        mock_server,
        "GET",
        "/api/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert status == 200
    assert me_data["user"]["username"] == "user2"


def test_api_user_languages_selection(mock_server):
    # Signup
    _, _, data, _ = call_handler(
        mock_server,
        "POST",
        "/api/auth/signup",
        {"username": "multilang_user", "password": "password789", **consentBody()},
    )
    token = data["token"]

    # Select multiple languages (order: user logins, selects languages)
    status, _, lang_data, _ = call_handler(
        mock_server,
        "POST",
        "/api/user/languages",
        {"languages": ["en", "es", "de"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert status == 200
    assert set(lang_data["languages"]) == {"en", "es", "de"}

    # Verify /api/auth/me returns the selected languages
    status, _, me_data, _ = call_handler(
        mock_server,
        "GET",
        "/api/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert status == 200
    assert set(me_data["user"]["languages"]) == {"en", "es", "de"}
