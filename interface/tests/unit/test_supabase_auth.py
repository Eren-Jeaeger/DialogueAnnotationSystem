import bcrypt
import pytest
from unittest.mock import MagicMock

from auth import (
    SupabaseAuthDB,
    UserExistsError,
    InvalidCredentialsError,
    AuthError,
    get_auth_db,
    SQLiteAuthDB,
)


@pytest.fixture
def mock_supabase():
    db = SupabaseAuthDB("https://mock-proj.supabase.co", "mock-anon-key")
    db.session = MagicMock()
    return db


def test_supabase_create_user_success(mock_supabase):
    # Mock post response
    mock_resp = MagicMock()
    mock_resp.ok = True
    mock_resp.status_code = 201
    mock_resp.json.return_value = [{"id": 101, "username": "supauser"}]
    mock_supabase.session.post.return_value = mock_resp

    user = mock_supabase.create_user("supauser", "mypassword123")
    assert user["id"] == 101
    assert user["username"] == "supauser"

    # Verify post was called with bcrypt hash, not plaintext password
    call_kwargs = mock_supabase.session.post.call_args[1]
    posted_json = call_kwargs["json"]
    assert posted_json["username"] == "supauser"
    assert posted_json["password_hash"] != "mypassword123"
    assert bcrypt.checkpw(b"mypassword123", posted_json["password_hash"].encode("utf-8"))


def test_supabase_create_user_duplicate_error(mock_supabase):
    mock_resp = MagicMock()
    mock_resp.ok = False
    mock_resp.status_code = 409
    mock_resp.text = '{"code": "23505", "message": "duplicate key value"}'
    mock_supabase.session.post.return_value = mock_resp

    with pytest.raises(UserExistsError):
        mock_supabase.create_user("supauser", "password123")


def test_supabase_verify_user_success_and_failure(mock_supabase):
    pwd = "mysecretpassword"
    pw_hash = bcrypt.hashpw(pwd.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    # Mock user query
    user_resp = MagicMock()
    user_resp.ok = True
    user_resp.json.return_value = [{"id": 42, "username": "validuser", "password_hash": pw_hash}]

    # Mock languages query
    langs_resp = MagicMock()
    langs_resp.ok = True
    langs_resp.json.return_value = [{"language_code": "en"}, {"language_code": "es"}]

    def mock_get(url, **kwargs):
        if "user_languages" in url:
            return langs_resp
        return user_resp

    mock_supabase.session.get.side_effect = mock_get

    # Correct password succeeds
    user = mock_supabase.verify_user("validuser", pwd)
    assert user["id"] == 42
    assert user["username"] == "validuser"
    assert set(user["languages"]) == {"en", "es"}

    # Wrong password fails
    with pytest.raises(InvalidCredentialsError):
        mock_supabase.verify_user("validuser", "wrongpassword")


def test_supabase_set_and_get_languages(mock_supabase):
    # Mock user lookup
    user_resp = MagicMock()
    user_resp.ok = True
    user_resp.json.return_value = [{"id": 5, "username": "polyglot"}]

    # Mock delete and insert
    del_resp = MagicMock()
    del_resp.ok = True
    ins_resp = MagicMock()
    ins_resp.ok = True

    # Mock languages get
    langs_resp = MagicMock()
    langs_resp.ok = True
    langs_resp.json.return_value = [{"language_code": "en"}, {"language_code": "fr"}, {"language_code": "zh"}]

    mock_supabase.session.get.side_effect = lambda url, **kw: user_resp if "users" in url else langs_resp
    mock_supabase.session.delete.return_value = del_resp
    mock_supabase.session.post.return_value = ins_resp

    langs = mock_supabase.set_user_languages(5, ["en", "fr", "zh"])
    assert set(langs) == {"en", "fr", "zh"}

    # Verify insertion body contains multiple languages
    ins_call_kwargs = mock_supabase.session.post.call_args[1]
    entries = ins_call_kwargs["json"]
    assert len(entries) == 3
    assert {e["language_code"] for e in entries} == {"en", "fr", "zh"}


def test_get_auth_db_auto_detection(tmp_path, monkeypatch):
    # Without env vars -> SQLiteAuthDB
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    db = get_auth_db(tmp_path / "test.db")
    assert isinstance(db, SQLiteAuthDB)

    # With env vars -> SupabaseAuthDB
    monkeypatch.setenv("SUPABASE_URL", "https://xyz.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "sb-key-123")
    db2 = get_auth_db(tmp_path / "test.db")
    assert isinstance(db2, SupabaseAuthDB)
    assert db2.url == "https://xyz.supabase.co"
    assert db2.key == "sb-key-123"


def test_sqlite_ping(tmp_path):
    db = SQLiteAuthDB(tmp_path / "test.db")
    assert db.ping() is True


def test_supabase_ping_success_and_fallback(mock_supabase):
    # Success on first attempt (/languages)
    mock_resp1 = MagicMock()
    mock_resp1.ok = True
    mock_supabase.session.get.return_value = mock_resp1
    assert mock_supabase.ping() is True

    # Failure on first, success on fallback (/users)
    mock_resp_fail = MagicMock()
    mock_resp_fail.ok = False
    mock_resp_ok = MagicMock()
    mock_resp_ok.ok = True
    mock_supabase.session.get.side_effect = [mock_resp_fail, mock_resp_ok]
    assert mock_supabase.ping() is True

    # Both fail
    mock_supabase.session.get.side_effect = [mock_resp_fail, mock_resp_fail]
    assert mock_supabase.ping() is False


def test_database_keepalive(mock_supabase):
    from auth import DatabaseKeepAlive
    mock_resp = MagicMock()
    mock_resp.ok = True
    mock_supabase.session.get.return_value = mock_resp

    alive = DatabaseKeepAlive(mock_supabase, interval_seconds=1)
    assert alive.ping_now() is True

    # Start and quickly stop thread
    alive.start()
    assert alive._thread.is_alive()
    alive.stop()
    assert not alive._thread.is_alive()
