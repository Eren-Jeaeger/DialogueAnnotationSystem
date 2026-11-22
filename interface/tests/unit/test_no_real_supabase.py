"""Tests must never reach the real Supabase, even when interface/.env holds real keys.

auth.py calls load_dotenv at import; python-dotenv never overrides a variable that already
exists, so conftest pins SUPABASE_URL/SUPABASE_KEY to "off" before anything imports auth.
Not "": on Windows an empty value deletes the variable for child processes, which then reload .env.
"""
import os
import subprocess
import sys

from conftest import IF


def test_test_process_sees_empty_supabase_settings():
    assert os.environ.get("SUPABASE_URL") == "off" and os.environ.get("SUPABASE_KEY") == "off"


def test_backends_are_local_sqlite_in_tests(tmp_path):
    import auth
    import labels
    assert isinstance(auth.get_auth_db(tmp_path / "u.db"), auth.SQLiteAuthDB)
    assert isinstance(labels.get_label_store(set(), 0, tmp_path), labels.SQLiteLabelStore)


def test_a_child_process_inheriting_the_test_env_stays_off_supabase():
    # what --make-admin and every other plain subprocess.run in the tests do (no env= argument)
    code = "import auth, labels, pathlib, tempfile; d = pathlib.Path(tempfile.mkdtemp()); "            "print(type(auth.get_auth_db(d / 'u.db')).__name__, type(labels.get_label_store(set(), 0, d)).__name__)"
    out = subprocess.run([sys.executable, "-c", code], cwd=str(IF), capture_output=True, text=True, check=True).stdout.split()
    assert out == ["SQLiteAuthDB", "SQLiteLabelStore"]


def test_make_admin_succeeds_on_a_cp1252_windows_console(tmp_path):
    from conftest import makeRows, writeSheet
    import auth
    writeSheet(tmp_path / "dev_en.csv", makeRows(2))
    auth.SQLiteAuthDB(tmp_path / "users.db").create_user("user1", "pw-12345")
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    r = subprocess.run([sys.executable, "app.py", "--data", str(tmp_path), "--make-admin", "user1"],
                       cwd=str(IF), env=env, capture_output=True, text=True, encoding="cp1252", errors="replace")
    assert r.returncode == 0, r.stderr
    assert auth.SQLiteAuthDB(tmp_path / "users.db").get_user_by_id(1)["is_admin"] is True
