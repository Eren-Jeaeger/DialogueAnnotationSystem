import json

import pytest

import app
from conftest import CLASSES, makeRows

SHA = "a" * 64
OTHER = "b" * 64
NOW = 1_700_000_000
NOW_ISO = "2023-11-14T22:13:20+00:00"


def make(tmp_path, n=5, sha=SHA, clock=lambda: NOW):
    items = makeRows(n)
    return app.LabelStore(tmp_path, items, sha, clock), items


def line(itemId="T-0000", label="faithful", sha=SHA, **over):
    r = {"item_id": itemId, "label": label, "comment": "", "time_spent": 1.0,
         "timestamp": NOW_ISO, "annotator_id": "A1", "input_sha256": sha, **over}
    return json.dumps(r, ensure_ascii=False) + "\n"


def readLines(tmp_path):
    return (tmp_path / "labels.jsonl").read_bytes().decode("utf-8").split("\n")[:-1]


def test_fresh_store_is_empty_with_no_annotator(tmp_path):
    s, _ = make(tmp_path)
    assert s.annotator is None and s.labels == {}
    assert s.progress() == {"done": 0, "total": 5}


def test_record_appends_one_complete_json_line_visible_on_disk(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    comment = "café, \"x\"\nnew اردو"
    s.record("T-0001", "hallucination", comment, 2.0)
    raw = (tmp_path / "labels.jsonl").read_bytes()
    assert raw.endswith(b"\n") and raw.count(b"\n") == 1
    rec = json.loads(raw.decode("utf-8"))
    assert rec == {"item_id": "T-0001", "label": "hallucination", "comment": comment,
                   "time_spent": 2.0, "timestamp": NOW_ISO, "annotator_id": "A1", "input_sha256": SHA}
    assert "café" in raw.decode("utf-8")  # ensure_ascii=False


def test_record_fsyncs_every_append(tmp_path, monkeypatch):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    calls = []
    real = app.os.fsync
    monkeypatch.setattr(app.os, "fsync", lambda fd: (calls.append(fd), real(fd))[1])
    s.record("T-0000", "faithful", "", 1)
    assert len(calls) >= 1


def test_record_returns_the_record_and_updates_labels_and_progress(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    rec = s.record("T-0002", "uncertain", "hm", 1.5)
    assert rec["item_id"] == "T-0002" and rec["label"] == "uncertain"
    assert s.labels["T-0002"]["label"] == "uncertain"
    assert s.progress() == {"done": 1, "total": 5}


def test_relabel_last_record_wins_but_both_lines_stay_on_disk(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    s.record("T-0000", "faithful", "first", 1)
    s.record("T-0000", "hallucination", "second", 1)
    assert s.labels["T-0000"]["label"] == "hallucination" and s.labels["T-0000"]["comment"] == "second"
    assert s.progress()["done"] == 1
    assert len(readLines(tmp_path)) == 2
    assert app.LabelStore(tmp_path, makeRows(5), SHA).labels["T-0000"]["comment"] == "second"


def test_time_spent_accumulates_per_item_and_rounds_to_one_decimal(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    assert s.record("T-0000", "faithful", "", 7.04)["time_spent"] == 7.0
    assert s.record("T-0000", "faithful", "", 1.26)["time_spent"] == 8.3
    assert s.record("T-0000", "faithful", "", 0)["time_spent"] == 8.3
    assert s.record("T-0001", "faithful", "", 0.1)["time_spent"] == 0.1
    assert s.record("T-0001", "faithful", "", 0.2)["time_spent"] == 0.3  # float noise rounded away


def test_time_spent_accumulation_survives_restart(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    s.record("T-0000", "faithful", "", 4)
    s2, _ = make(tmp_path)
    assert s2.record("T-0000", "faithful", "", 1)["time_spent"] == 5.0


def test_timestamp_comes_from_the_injected_clock_in_utc_iso_seconds(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    assert s.record("T-0000", "faithful", "", 0)["timestamp"] == "2023-11-14T22:13:20+00:00"


@pytest.mark.parametrize("delta", [0, 3600, 0.0, 12.5])
def test_record_accepts_delta_within_bounds(tmp_path, delta):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    s.record("T-0000", "faithful", "", delta)


@pytest.mark.parametrize("delta", [-0.1, -5, 3600.1, 99999, True, False, float("nan"), float("inf"), "5", None])
def test_record_rejects_invalid_delta_and_writes_nothing(tmp_path, delta):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    with pytest.raises(app.StoreError):
        s.record("T-0000", "faithful", "", delta)
    assert not (tmp_path / "labels.jsonl").exists() or readLines(tmp_path) == []
    assert s.labels == {}


@pytest.mark.parametrize("label", ["maybe", "", "Faithful", None, 1])
def test_record_rejects_invalid_label(tmp_path, label):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    with pytest.raises(app.StoreError):
        s.record("T-0000", label, "", 1)


@pytest.mark.parametrize("itemId", ["T-9999", "", "t-0000"])
def test_record_rejects_unknown_item_id(tmp_path, itemId):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    with pytest.raises(app.StoreError):
        s.record(itemId, "faithful", "", 1)


def test_record_comment_limit_is_2000_characters(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    s.record("T-0000", "faithful", "x" * app.MAX_COMMENT, 1)
    with pytest.raises(app.StoreError):
        s.record("T-0001", "faithful", "x" * (app.MAX_COMMENT + 1), 1)


@pytest.mark.parametrize("comment", [None, 5, ["a"], b"x"])
def test_record_rejects_non_string_comment(tmp_path, comment):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    with pytest.raises(app.StoreError):
        s.record("T-0000", "faithful", comment, 1)


def test_record_without_annotator_is_an_error(tmp_path):
    s, _ = make(tmp_path)
    with pytest.raises(app.StoreError):
        s.record("T-0000", "faithful", "", 1)


@pytest.mark.parametrize("good", ["A1", "a_b-C", "x", "9" * 32])
def test_setAnnotator_accepts_valid_ids_and_persists_session_json(tmp_path, good):
    s, _ = make(tmp_path)
    s.setAnnotator(good)
    assert s.annotator == good
    assert json.loads((tmp_path / "session.json").read_text("utf-8")) == {"annotator_id": good, "input_sha256": SHA}


@pytest.mark.parametrize("bad", ["", "a b", "9" * 33, "é", "a/b", "A1\n", "a.b", " A1"])
def test_setAnnotator_rejects_invalid_ids(tmp_path, bad):
    s, _ = make(tmp_path)
    with pytest.raises(app.StoreError):
        s.setAnnotator(bad)
    assert s.annotator is None


def test_setAnnotator_may_change_while_no_labels_exist(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    s.setAnnotator("B2")
    assert s.annotator == "B2"


def test_setAnnotator_same_id_after_labels_is_a_noop(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    s.record("T-0000", "faithful", "", 1)
    s.setAnnotator("A1")
    assert s.annotator == "A1"


def test_setAnnotator_different_id_after_labels_is_an_error(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    s.record("T-0000", "faithful", "", 1)
    with pytest.raises(app.StoreError):
        s.setAnnotator("B2")
    assert s.annotator == "A1"


def test_setAnnotator_different_id_after_resume_with_labels_is_an_error(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    s.record("T-0000", "faithful", "", 1)
    s2, _ = make(tmp_path)
    with pytest.raises(app.StoreError):
        s2.setAnnotator("B2")


def test_resume_new_store_sees_labels_and_annotator(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    s.record("T-0000", "faithful", "a", 1)
    s.record("T-0003", "uncertain", "b", 2)
    s2, _ = make(tmp_path)
    assert s2.annotator == "A1"
    assert {k: v["label"] for k, v in s2.labels.items()} == {"T-0000": "faithful", "T-0003": "uncertain"}
    assert s2.progress() == {"done": 2, "total": 5}


def test_load_rejects_labels_recorded_against_a_different_input_hash(tmp_path):
    (tmp_path / "labels.jsonl").write_text(line(sha=OTHER), encoding="utf-8")
    with pytest.raises(app.StoreError):
        make(tmp_path)


def test_load_rejects_session_json_with_a_different_input_hash(tmp_path):
    (tmp_path / "session.json").write_text(json.dumps({"annotator_id": "A1", "input_sha256": OTHER}), encoding="utf-8")
    with pytest.raises(app.StoreError):
        make(tmp_path)


def test_load_rejects_unknown_item_id_in_file(tmp_path):
    (tmp_path / "labels.jsonl").write_text(line("T-9999"), encoding="utf-8")
    with pytest.raises(app.StoreError):
        make(tmp_path)


def test_load_rejects_invalid_label_in_file(tmp_path):
    (tmp_path / "labels.jsonl").write_text(line(label="maybe"), encoding="utf-8")
    with pytest.raises(app.StoreError):
        make(tmp_path)


def test_load_rejects_corrupt_line_in_the_middle(tmp_path):
    (tmp_path / "labels.jsonl").write_text(line("T-0000") + "{garbage\n" + line("T-0001"), encoding="utf-8")
    with pytest.raises(app.StoreError):
        make(tmp_path)


@pytest.mark.parametrize("tail", [
    '{"item_id": "T-00',                        # cut mid-write, no newline
    "{not json}\n",                             # invalid JSON final line
    line("T-0001").rstrip("\n"),                # complete JSON but never terminated: still torn
])
def test_torn_final_line_is_truncated_and_next_append_gives_a_clean_file(tmp_path, tail):
    good = line("T-0000", comment="kept")
    (tmp_path / "labels.jsonl").write_bytes((good + tail).encode("utf-8"))
    s, _ = make(tmp_path)
    assert list(s.labels) == ["T-0000"]
    s.setAnnotator("A1")
    s.record("T-0002", "uncertain", "after crash", 1)
    raw = (tmp_path / "labels.jsonl").read_bytes()
    assert raw.startswith(good.encode("utf-8")) and raw.endswith(b"\n")
    recs = [json.loads(l) for l in raw.decode("utf-8").split("\n")[:-1]]
    assert [r["item_id"] for r in recs] == ["T-0000", "T-0002"]


def test_all_label_classes_are_accepted(tmp_path):
    s, _ = make(tmp_path)
    s.setAnnotator("A1")
    for i, c in enumerate(CLASSES):
        s.record(f"T-000{i}", c, "", 0)
    assert s.progress()["done"] == 3
