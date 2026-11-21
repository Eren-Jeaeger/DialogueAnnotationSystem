import csv
import hashlib
import io
import json

import pytest

import app
from conftest import CLASSES, EXPORT_COLUMNS, HANDOFF_COLUMNS, START, makeRows, writeSheet

NOW_ISO = "2023-11-14T22:13:20+00:00"

TRICKY = [
    {"item_id": "X-1", "language": "en", "knowledge": 'He said "hi", then left', "history": "a\nb", "reply": "x,y"},
    {"item_id": "X-2", "language": "en", "knowledge": "line1\nline2\r\nline3", "history": "q", "reply": "r\r\nr2"},
    {"item_id": "X-3", "language": "en", "knowledge": "لاہور \U0001F600 é ‍", "history": "", "reply": "اردو"},
    {"item_id": "X-4", "language": "en", "knowledge": "  padded  ", "history": "  a  \n  b ", "reply": "=1+1"},
]
COMMENTS = ['c,"q"\nz', "", "اردو \U0001F600", "=1+1"]
DELTAS = [3, 0, 12.34, 0.04]


def setup(tmp_path, rows=TRICKY, annotate=True, clock=lambda: START):
    d = tmp_path / "data"
    d.mkdir(exist_ok=True)
    p = writeSheet(d / "dev_en.csv", rows)
    items, sha = app.loadSheet(p)
    store = app.LabelStore(d, items, sha, clock)
    if annotate:
        store.setAnnotator("A1")
    return d, items, sha, store


def labelAll(store, items, comments=COMMENTS, deltas=DELTAS):
    for i, it in enumerate(items):
        store.record(it["item_id"], CLASSES[i % 3], comments[i % len(comments)], deltas[i % len(deltas)])


def readExport(d):
    with open(d / "export" / "dev_en.csv", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_export_round_trips_tricky_values_through_csv(tmp_path):
    d, items, sha, store = setup(tmp_path)
    labelAll(store, items)
    app.exportLabels(d, items, store, sha, lambda: START)
    rows = readExport(d)
    assert len(rows) == 4
    for i, (r, it) in enumerate(zip(rows, items)):
        assert {c: r[c] for c in HANDOFF_COLUMNS} == it
        assert (r["annotator_id"], r["label"], r["comment"]) == ("A1", CLASSES[i % 3], COMMENTS[i])
        assert r["timestamp"] == NOW_ISO


def test_export_bytes_are_utf8_without_bom_with_crlf_rows_and_exact_header(tmp_path):
    d, items, sha, store = setup(tmp_path)
    labelAll(store, items)
    app.exportLabels(d, items, store, sha, lambda: START)
    raw = (d / "export" / "dev_en.csv").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw.startswith(",".join(EXPORT_COLUMNS).encode() + b"\r\n")
    assert raw.endswith(b"\r\n")
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=EXPORT_COLUMNS)
    w.writeheader()
    for i, it in enumerate(items):
        w.writerow({**it, "annotator_id": "A1", "label": CLASSES[i % 3], "comment": COMMENTS[i],
                    "time_spent": f"{round(DELTAS[i], 1):.1f}", "timestamp": NOW_ISO})
    assert raw == buf.getvalue().encode("utf-8")


def test_export_keeps_input_order(tmp_path):
    rows = makeRows(8)[::-1]
    d, items, sha, store = setup(tmp_path, rows)
    labelAll(store, items, [""], [1])
    app.exportLabels(d, items, store, sha)
    assert [r["item_id"] for r in readExport(d)] == [r["item_id"] for r in rows]


def test_export_time_spent_is_formatted_with_one_decimal(tmp_path):
    d, items, sha, store = setup(tmp_path, makeRows(3))
    store.record("T-0000", "faithful", "", 3)
    store.record("T-0001", "faithful", "", 0)
    store.record("T-0002", "faithful", "", 12.34)
    app.exportLabels(d, items, store, sha)
    assert [r["time_spent"] for r in readExport(d)] == ["3.0", "0.0", "12.3"]


def test_export_uses_latest_record_for_a_relabelled_item(tmp_path):
    d, items, sha, store = setup(tmp_path, makeRows(2))
    store.record("T-0000", "faithful", "old", 1)
    store.record("T-0000", "uncertain", "new", 1)
    store.record("T-0001", "faithful", "", 1)
    app.exportLabels(d, items, store, sha)
    r = readExport(d)[0]
    assert (r["label"], r["comment"], r["time_spent"]) == ("uncertain", "new", "2.0")


def test_export_incomplete_raises_with_missing_count_and_writes_nothing(tmp_path):
    d, items, sha, store = setup(tmp_path, makeRows(5))
    store.record("T-0000", "faithful", "", 1)
    store.record("T-0003", "faithful", "", 1)
    with pytest.raises(app.IncompleteError) as e:
        app.exportLabels(d, items, store, sha)
    assert e.value.missing == 3 and isinstance(e.value, app.ExportError)
    assert not (d / "export" / "dev_en.csv").exists()
    assert not list(d.rglob("*.tmp"))
    assert not (d / "export" / "manifest.json").exists()


def test_export_returns_path_sha_rows_and_writes_manifest(tmp_path):
    d, items, sha, store = setup(tmp_path)
    labelAll(store, items)
    res = app.exportLabels(d, items, store, sha, lambda: START)
    out = d / "export" / "dev_en.csv"
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    assert res == {"path": str(out), "sha256": digest, "rows": 4}
    assert json.loads((d / "export" / "manifest.json").read_text("utf-8")) == {
        "input_sha256": sha, "export_sha256": digest, "rows": 4, "annotator_id": "A1",
        "exported_at": NOW_ISO, "export_file": "dev_en.csv"}
    assert not list(d.rglob("*.tmp"))


def test_export_can_be_repeated_and_overwrites(tmp_path):
    d, items, sha, store = setup(tmp_path, makeRows(2))
    labelAll(store, items, [""], [1])
    a = app.exportLabels(d, items, store, sha)
    store.record("T-0000", "uncertain", "changed", 1)
    b = app.exportLabels(d, items, store, sha)
    assert a["sha256"] != b["sha256"]
    assert readExport(d)[0]["comment"] == "changed"


def test_export_replace_is_retried_after_permission_errors(tmp_path, monkeypatch):
    d, items, sha, store = setup(tmp_path, makeRows(3))
    labelAll(store, items, [""], [1])
    real, sleeps, fails = app.os.replace, [], []

    def flaky(src, dst):
        if len(fails) < 2:
            fails.append(1)
            raise PermissionError("locked by OneDrive")
        return real(src, dst)

    monkeypatch.setattr(app.os, "replace", flaky)
    monkeypatch.setattr(app.time, "sleep", lambda s: sleeps.append(s))
    app.exportLabels(d, items, store, sha)
    assert len(fails) == 2 and sleeps == [0.2, 0.2]
    assert len(readExport(d)) == 3


def test_export_replace_that_always_fails_raises_and_keeps_previous_export(tmp_path, monkeypatch):
    d, items, sha, store = setup(tmp_path, makeRows(3))
    labelAll(store, items, [""], [1])
    app.exportLabels(d, items, store, sha)
    before = {p.name: p.read_bytes() for p in (d / "export").glob("*") if p.suffix != ".tmp"}
    store.record("T-0000", "uncertain", "newer", 1)
    attempts, sleeps = [], []

    def locked(src, dst):
        attempts.append(1)
        raise PermissionError("locked")

    monkeypatch.setattr(app.os, "replace", locked)
    monkeypatch.setattr(app.time, "sleep", lambda s: sleeps.append(s))
    with pytest.raises(PermissionError):
        app.exportLabels(d, items, store, sha)
    assert len(attempts) == 10 and len(sleeps) == 9
    after = {p.name: p.read_bytes() for p in (d / "export").glob("*") if p.suffix != ".tmp"}
    assert after == before


def test_export_failing_validation_removes_tmp_and_replaces_nothing(tmp_path, monkeypatch):
    d, items, sha, store = setup(tmp_path, makeRows(3))
    labelAll(store, items, [""], [1])

    def reject(path, ids):
        raise app.ExportError("nope")

    monkeypatch.setattr(app, "validateExport", reject)
    with pytest.raises(app.ExportError):
        app.exportLabels(d, items, store, sha)
    assert not (d / "export" / "dev_en.csv").exists()
    assert not list(d.rglob("*.tmp"))


# ---- validateExport -------------------------------------------------------

IDS = [f"V-{i}" for i in range(3)]


def exportRows(**over):
    return [{"item_id": i, "language": "en", "knowledge": "k", "history": "h", "reply": "r",
             "annotator_id": "A1", "label": "faithful", "comment": "", "time_spent": "1.0",
             "timestamp": NOW_ISO, **over} for i in IDS]


def check(tmp_path, rows, columns=EXPORT_COLUMNS, ids=IDS):
    app.validateExport(writeSheet(tmp_path / "e.csv", rows, columns), ids)


def test_validateExport_accepts_a_valid_file(tmp_path):
    check(tmp_path, exportRows())


def test_validateExport_accepts_extra_columns(tmp_path):
    check(tmp_path, exportRows(bad_translation="1"), EXPORT_COLUMNS + ["bad_translation"])


@pytest.mark.parametrize("col", ["item_id", "language", "annotator_id", "label"])
def test_validateExport_rejects_missing_required_column(tmp_path, col):
    with pytest.raises(app.ExportError):
        check(tmp_path, exportRows(), [c for c in EXPORT_COLUMNS if c != col])


def test_validateExport_rejects_label_outside_classes(tmp_path):
    rows = exportRows()
    rows[1]["label"] = "maybe"
    with pytest.raises(app.ExportError):
        check(tmp_path, rows)


def test_validateExport_rejects_missing_item(tmp_path):
    with pytest.raises(app.ExportError):
        check(tmp_path, exportRows()[:-1])


def test_validateExport_rejects_unexpected_item(tmp_path):
    rows = exportRows()
    rows[2]["item_id"] = "V-99"
    with pytest.raises(app.ExportError):
        check(tmp_path, rows)


def test_validateExport_rejects_duplicate_item(tmp_path):
    rows = exportRows()
    rows.append(dict(rows[0]))
    with pytest.raises(app.ExportError):
        check(tmp_path, rows)


def test_validateExport_rejects_empty_annotator(tmp_path):
    with pytest.raises(app.ExportError):
        check(tmp_path, exportRows(annotator_id=""))


def test_validateExport_rejects_two_annotators(tmp_path):
    rows = exportRows()
    rows[1]["annotator_id"] = "B2"
    with pytest.raises(app.ExportError):
        check(tmp_path, rows)
