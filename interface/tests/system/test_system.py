import csv
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import IF, repoPath

pytestmark = pytest.mark.system

DRIVE = IF / "tests" / "system" / "drive.mjs"
REAL_DATA = IF.parent / "data"
CLASSES = ["faithful", "hallucination", "uncertain"]
COMMENT = 'Looks fine, "mostly" \u2014 \u0627\u0631\u062f\u0648 \U0001F600'  # keep in sync with drive.mjs
XSS = "<b>x</b><script>alert(1)</script>"
BROWSERS = [os.environ.get("DEVLABEL_BROWSER"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]


def require(ok, reason):
    if not ok:
        (pytest.fail if os.environ.get("DEVLABEL_SYSTEM") == "1" else pytest.skip)(reason)


@pytest.fixture(scope="module")
def env():
    node = shutil.which("node")
    browser = next((b for b in BROWSERS if b and Path(b).exists()), None)
    repo = repoPath()
    require(node, "node not found on PATH")
    require(browser, "neither Chrome nor Edge found")
    require((repo / "src" / "handoff.py").exists(), f"repo not found at {repo} (set DEVLABEL_REPO)")
    sys.path.append(str(repo))
    from src.handoff import exportHandoff, importLabels
    return {"node": node, "browser": browser, "exportHandoff": exportHandoff, "importLabels": importLabels}


class ServerProc:
    def __init__(self, dataDir):
        self.proc = subprocess.Popen(
            [sys.executable, "app.py", "--data", str(dataDir), "--port", "0", "--no-browser"], cwd=str(IF),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"})
        self.lines, self.url = queue.Queue(), None
        threading.Thread(target=lambda: [self.lines.put(l) for l in self.proc.stdout], daemon=True).start()
        seen, deadline = [], time.time() + 30
        while time.time() < deadline and not self.url:
            try:
                l = self.lines.get(timeout=0.5)
            except queue.Empty:
                if self.proc.poll() is not None:
                    break
                continue
            seen.append(l)
            m = re.search(r"DevSetLabel running at (http://127\.0\.0\.1:\d+/)", l)
            self.url = m and m.group(1)
        if not self.url:
            self.kill()
            pytest.fail("server never printed 'DevSetLabel running at'; output:\n" + "".join(seen))

    def kill(self):
        self.proc.kill()  # abrupt, simulates a crash
        self.proc.wait(timeout=15)


def drive(env, url, phase, out, total, xssId=None):
    cmd = [env["node"], str(DRIVE), "--url", url, "--phase", str(phase), "--out", str(out), "--total", str(total)]
    if xssId:
        cmd += ["--xss-id", xssId]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                       env={**os.environ, "DEVLABEL_BROWSER": env["browser"]})
    assert r.returncode == 0, f"drive.mjs phase {phase} failed:\n{r.stdout}\n{r.stderr}"


def runTwoPhases(env, dataDir, out, total, xssId=None):
    s = ServerProc(dataDir)
    try:
        drive(env, s.url, 1, out, total, xssId)
    finally:
        s.kill()
    s = ServerProc(dataDir)
    try:
        drive(env, s.url, 2, out, total)
    finally:
        s.kill()
    for name in ["screenshot.png", "id-360.png", "id-wide.png", "item-wide.png", "item-360.png", "item-768.png", "item-1366x768.png"]:
        print("screenshot:", out / name)
        assert (out / name).stat().st_size > 1000, name


def verifyExport(env, dataDir, tmp_path, total):
    with open(dataDir / "dev_en.csv", encoding="utf-8", newline="") as f:
        sheet = list(csv.DictReader(f))
    ids = [r["item_id"] for r in sheet]
    exp = dataDir / "export" / "dev_en.csv"
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    shutil.copyfile(exp, inbox / "dev_en.csv")
    rows = env["importLabels"](inbox, {"dev_en": set(ids)}, CLASSES, {"dev_en": 1})
    assert len(rows) == total
    assert {r["annotator_id"] for r in rows} == {"A1"}
    assert [r["item_id"] for r in rows] == ids
    assert rows[0]["comment"] == COMMENT and rows[0]["label"] == "faithful"
    man = json.loads((dataDir / "export" / "manifest.json").read_text("utf-8"))
    assert man["export_sha256"] == hashlib.sha256(exp.read_bytes()).hexdigest()
    assert man["input_sha256"] == hashlib.sha256((dataDir / "dev_en.csv").read_bytes()).hexdigest()
    assert man["rows"] == total and man["annotator_id"] == "A1" and man["export_file"] == "dev_en.csv"


def synthetic(n=200):
    rows = []
    for i in range(1, n + 1):
        k = f"Fact {i}: item number {i}, with a comma and \"quotes\"."
        if i == 42:
            k = XSS
        elif i % 7 == 0:
            k = f"Unicode {i}: \u00dcn\u00efc\u00f6d\u00e9 \u2014 \u0644\u0627\u06c1\u0648\u0631 \U0001F600"
        hist = [f"Question {i}?"] if i % 4 == 0 else [f"Hello {i}", f"Hi, how can I help?", f"Tell me about {i}"]
        rows.append({"item_id": f"FD-EN-{i:04d}", "language": "en", "knowledge": k, "history": hist,
                     "reply": f"Reply {i}, with detail."})
    return rows


def test_full_flow_on_synthetic_fixture_survives_crash_and_imports_into_pipeline(env, tmp_path):
    d = tmp_path / "data"
    env["exportHandoff"]({"dev_en": synthetic()}, d, 7)
    runTwoPhases(env, d, tmp_path / "out", 200, xssId="FD-EN-0042")
    verifyExport(env, d, tmp_path, 200)


def test_full_flow_on_the_real_data_leaves_the_data_folder_untouched(env, tmp_path):
    require((REAL_DATA / "dev_en.csv").exists(), f"real data missing at {REAL_DATA}")
    snap = lambda: {p.relative_to(REAL_DATA).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in REAL_DATA.rglob("*") if p.is_file()}
    before = snap()
    d = tmp_path / "data"
    d.mkdir()
    shutil.copyfile(REAL_DATA / "dev_en.csv", d / "dev_en.csv")
    runTwoPhases(env, d, tmp_path / "out", 200)
    verifyExport(env, d, tmp_path, 200)
    assert snap() == before
