import time
import pytest
from pathlib import Path

from auth import AuthDB, AuthError, UserExistsError, InvalidCredentialsError, JWTManager, get_available_languages


@pytest.fixture
def auth_db(tmp_path):
    return AuthDB(tmp_path / "test_users.db")


@pytest.fixture
def jwt_mgr(tmp_path):
    return JWTManager(tmp_path / "secret.key")


def test_create_user_hashes_password_and_saves(auth_db):
    user = auth_db.create_user("alice", "pass1234")
    assert user["id"] is not None
    assert user["username"] == "alice"
    assert user["languages"] == []

    # Password should be verified with bcrypt
    verified = auth_db.verify_user("alice", "pass1234")
    assert verified["id"] == user["id"]
    assert verified["username"] == "alice"


def test_verify_user_fails_with_wrong_password(auth_db):
    auth_db.create_user("bob", "secret_pwd")
    with pytest.raises(InvalidCredentialsError):
        auth_db.verify_user("bob", "wrong_password")


def test_verify_user_fails_with_unknown_user(auth_db):
    with pytest.raises(InvalidCredentialsError):
        auth_db.verify_user("charlie", "any_password")


def test_duplicate_user_rejected(auth_db):
    auth_db.create_user("dave", "password123")
    with pytest.raises(UserExistsError):
        auth_db.create_user("dave", "password456")


def test_username_validation(auth_db):
    with pytest.raises(AuthError):
        auth_db.create_user("bad user with space", "password123")
    with pytest.raises(AuthError):
        auth_db.create_user("", "password123")


def test_password_length_validation(auth_db):
    with pytest.raises(AuthError):
        auth_db.create_user("eve", "123")  # too short


def test_set_and_get_user_languages(auth_db):
    user = auth_db.create_user("frank", "mypassword")
    assert auth_db.get_user_languages(user["id"]) == []

    # Select multiple languages
    langs = auth_db.set_user_languages(user["id"], ["en", "es", "fr"])
    assert set(langs) == {"en", "es", "fr"}
    assert set(auth_db.get_user_languages(user["id"])) == {"en", "es", "fr"}

    # Update languages
    langs2 = auth_db.set_user_languages(user["id"], ["de", "zh"])
    assert set(langs2) == {"de", "zh"}
    assert set(auth_db.get_user_languages(user["id"])) == {"de", "zh"}


def test_empty_language_selection_rejected(auth_db):
    user = auth_db.create_user("grace", "mypassword")
    with pytest.raises(AuthError):
        auth_db.set_user_languages(user["id"], [])


def test_jwt_create_and_decode(jwt_mgr):
    token = jwt_mgr.create_token(42, "heidi", expires_hours=1)
    payload = jwt_mgr.decode_token(token)
    assert payload is not None
    assert payload["user_id"] == 42
    assert payload["username"] == "heidi"


def test_jwt_tampered_token_returns_none(jwt_mgr):
    token = jwt_mgr.create_token(1, "ivan")
    tampered = token[:-4] + "xxxx"
    assert jwt_mgr.decode_token(tampered) is None


def test_jwt_expired_token_returns_none(tmp_path):
    jwt_mgr = JWTManager(tmp_path / "secret2.key")
    token = jwt_mgr.create_token(1, "judy", expires_hours=-1)
    assert jwt_mgr.decode_token(token) is None


def test_get_available_languages_includes_dataset_languages():
    items = [{"language": "en"}, {"language": "sw"}, {"language": "es"}]
    available = get_available_languages(items)
    codes = {l["code"] for l in available}
    assert "en" in codes
    assert "es" in codes
    assert "sw" in codes
