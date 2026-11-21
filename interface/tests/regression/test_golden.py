import hashlib
import json
import os
import shutil

import pytest

import app
from conftest import IF, FakeClock

pytestmark = pytest.mark.regression

TESTS = IF / "tests"
GOLDEN = TESTS / "golden.json"
HEADER = b"item_id,language,knowledge,history,reply,annotator_id,label,comment,time_spent,timestamp\r\n"

# (item_id, label, comment, delta); the clock ticks 10 s per record(), starting 2023-11-14T22:13:20Z.
SCRIPT = [
    ("TR-0001", "faithful", "", 3.2),
    ("TR-0002", "hallucination", 'says "unsure", then guesses', 12.5),
    ("TR-0003", "uncertain", "needs a second look,\nsee knowledge: café ☕ — اردو", 7.04),
    ("TR-0004", "faithful", "", 45.7),
    ("TR-0005", "hallucination", "", 1.0),
    ("TR-0006", "faithful", "", 2.5),
    ("TR-0007", "faithful", "اچھا", 8.3),
    ("TR-0008", "hallucination", "emoji \U0001F600", 3600),
    ("TR-0009", "uncertain", "", 0),
    ("TR-0010", "faithful", " =SUM(A1) ", 0.1),
    ("TR-0002", "faithful", "changed, again", 4.0),  # relabel: last wins, time 12.5 + 4.0
]

ROW1 = ('TR-0001,en,"Paris, the capital, is large","Hi, how are you?\nFine, thanks.\nTell me, please",'
        '"It is big, yes.",A1,faithful,,3.2,2023-11-14T22:13:20+00:00\r\n').encode("utf-8")
ROW3 = ('TR-0003,en,"line one\nline two\n\nline four",Any news?,Nothing at all.,A1,uncertain,'
        '"needs a second look,\nsee knowledge: café ☕ — اردو",7.0,2023-11-14T22:13:40+00:00\r\n').encode("utf-8")


def runScript(tmp):
    d = tmp / "data"
    d.mkdir()
    shutil.copyfile(TESTS / "fixtures" / "tricky.csv", d / "dev_en.csv")
    items, sha = app.loadSheet(d / "dev_en.csv")
    clock = FakeClock()
    store = app.LabelStore(d, items, sha, clock)
    store.setAnnotator("A1")
    for rec in SCRIPT:
        store.record(*rec)
    app.exportLabels(d, items, store, sha, clock)
    return (d / "export" / "dev_en.csv").read_bytes()


def test_export_header_line_is_exact(tmp_path):
    assert runScript(tmp_path).startswith(HEADER)


def test_export_contains_the_two_hand_written_rows_exactly(tmp_path):
    data = runScript(tmp_path)
    assert ROW1 in data
    assert ROW3 in data
    assert data.index(ROW1) < data.index(ROW3)


def test_relabelled_row_has_latest_label_and_accumulated_time(tmp_path):
    data = runScript(tmp_path).decode("utf-8")
    assert 'TR-0002,en,"He said ""hello"" and then ""bye""."' in data
    assert ',faithful,"changed, again",16.5,2023-11-14T22:15:00+00:00\r\n' in data


def test_two_identical_runs_give_identical_bytes(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert runScript(tmp_path / "a") == runScript(tmp_path / "b")


def test_export_bytes_match_the_golden_sha256(tmp_path):
    sha = hashlib.sha256(runScript(tmp_path)).hexdigest()
    if os.environ.get("DEVLABEL_UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(json.dumps({"export_sha256": sha}, indent=2) + "\n", encoding="utf-8")
        return
    if not GOLDEN.exists():
        pytest.fail("golden missing; regenerate with DEVLABEL_UPDATE_GOLDEN=1 after manual review")
    assert sha == json.loads(GOLDEN.read_text(encoding="utf-8"))["export_sha256"]
