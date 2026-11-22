"""Shared test helpers. Never imports app at module level (so missing app fails per test file)."""
import csv
import http.client
import json
import os
import sys
import threading
from pathlib import Path

import pytest

# Never reach the real Supabase from tests: auth.py runs load_dotenv(interface/.env) at import, and
# python-dotenv does not override variables that already exist, so pin them empty before anything imports it.
# Child processes inherit these (system test server, --make-admin). "off", not "": on Windows an empty
# value deletes the variable for children, which then reload .env. The app only uses a URL starting with http.
os.environ["SUPABASE_URL"] = "off"
os.environ["SUPABASE_KEY"] = "off"

IF = Path(__file__).resolve().parent.parent
if str(IF) not in sys.path:
    sys.path.insert(0, str(IF))

HANDOFF_COLUMNS = ["item_id", "language", "knowledge", "history", "reply"]
EXPORT_COLUMNS = HANDOFF_COLUMNS + ["annotator_id", "label", "comment", "time_spent", "timestamp"]
CLASSES = ["faithful", "hallucination", "uncertain"]
START = 1_700_000_000  # 2023-11-14T22:13:20+00:00


def repoPath():
    env = os.environ.get("DEVLABEL_REPO")
    return Path(env) if env else IF.parent.parent / "Code" / "detector-robustness"


def writeSheet(path, rows, columns=HANDOFF_COLUMNS, bom=False):
    """Write a sheet exactly like src.handoff.exportHandoff (DictWriter, utf-8, newline='')."""
    with open(path, "w", encoding="utf-8-sig" if bom else "utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return Path(path)


def makeRows(n, prefix="T-"):
    return [{"item_id": f"{prefix}{i:04d}", "language": "en", "knowledge": f"fact {i}, ok",
             "history": f"q{i}\na{i}\nq{i}b", "reply": f"reply {i}"} for i in range(n)]


class FakeClock:
    """Starts at START and advances `step` seconds per call."""
    def __init__(self, start=START, step=10):
        self.t, self.step = start, step

    def __call__(self):
        v = self.t
        self.t += self.step
        return v


def startServer(dataDir, clock=None, port=0):
    import app
    srv = app.makeServer(dataDir, port, clock) if clock else app.makeServer(dataDir, port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def stopServer(srv):
    srv.shutdown()
    srv.server_close()


def request(srv, method, path, body=None, headers=None):
    """Raw HTTP so odd paths are sent untouched. -> (status, lowercase-header dict, body bytes)."""
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=15)
    headers = dict(headers or {})
    token = getattr(srv, "test_token", None)  # set by login(); the API needs a Bearer token
    if token and "Authorization" not in headers:
        headers["Authorization"] = f"Bearer {token}"
    try:
        conn.request(method, path, body=body, headers=headers)
        r = conn.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        conn.close()


def getJson(srv, path):
    status, _, body = request(srv, "GET", path)
    return status, json.loads(body)


def postJson(srv, path, obj):
    """obj is dumped as JSON unless it is str/bytes (sent raw, for bad-JSON cases)."""
    raw = obj if isinstance(obj, bytes) else obj.encode() if isinstance(obj, str) else json.dumps(obj).encode()
    status, _, body = request(srv, "POST", path, raw, {"Content-Type": "application/json"})
    return status, json.loads(body)


PASSWORD = "pass1234"


def consentBody():
    """Signup fields for required consent (v10). The version is app.CONSENT_VERSION (computed from static/consent.html);
    the getattr fallback only matters before that constant exists."""
    import app
    return {"consent": True, "consent_version": getattr(app, "CONSENT_VERSION", "v1-missing")}


def login(srv, who="A1"):
    """Register `who` (or log in if it exists) and remember the JWT on srv for request()."""
    srv.test_token = None
    status, body = postJson(srv, "/api/auth/signup", {"username": who, "password": PASSWORD, **consentBody()})
    if status == 409:
        status, body = postJson(srv, "/api/auth/login", {"username": who, "password": PASSWORD, **consentBody()})
    assert status == 200, body
    srv.test_token = body["token"]
    return body["user"]


@pytest.fixture
def dataDir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    rows = makeRows(25)
    rows[3]["knowledge"] = "<b>x</b><script>alert(1)</script> & \"q\""
    writeSheet(d / "dev_en.csv", rows)
    return d


@pytest.fixture
def server(dataDir):
    srv = startServer(dataDir, FakeClock())
    login(srv, "A1")
    yield srv
    stopServer(srv)
