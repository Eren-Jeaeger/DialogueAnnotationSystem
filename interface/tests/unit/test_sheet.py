import hashlib

import pytest

import app
from conftest import HANDOFF_COLUMNS, makeRows, writeSheet


def test_loadSheet_keeps_file_order_and_exact_columns(tmp_path):
    rows = makeRows(6)[::-1]
    items, _ = app.loadSheet(writeSheet(tmp_path / "s.csv", rows))
    assert [i["item_id"] for i in items] == [r["item_id"] for r in rows]
    assert all(list(i) == HANDOFF_COLUMNS for i in items)


def test_loadSheet_values_are_verbatim_strings(tmp_path):
    rows = makeRows(1)
    rows[0].update(knowledge='  pad, "q"\nline2\r\nline3  ', reply="=1+1", history="", language="en")
    rows.append({**makeRows(2)[1], "knowledge": "لاہور \U0001F600 é"})
    items, _ = app.loadSheet(writeSheet(tmp_path / "s.csv", rows))
    assert items == rows


def test_loadSheet_sha256_equals_hashlib_of_file_bytes(tmp_path):
    p = writeSheet(tmp_path / "s.csv", makeRows(3))
    assert app.loadSheet(p)[1] == hashlib.sha256(p.read_bytes()).hexdigest()


def test_loadSheet_tolerates_bom_and_hashes_the_raw_bytes(tmp_path):
    p = writeSheet(tmp_path / "s.csv", makeRows(2), bom=True)
    assert p.read_bytes().startswith(b"\xef\xbb\xbf")
    items, sha = app.loadSheet(p)
    assert list(items[0]) == HANDOFF_COLUMNS
    assert sha == hashlib.sha256(p.read_bytes()).hexdigest()


def test_loadSheet_rejects_extra_label_column_naming_it(tmp_path):
    p = writeSheet(tmp_path / "s.csv", makeRows(2), HANDOFF_COLUMNS + ["label"])
    with pytest.raises(app.SheetError, match="label"):
        app.loadSheet(p)


def test_loadSheet_rejects_missing_column_naming_it(tmp_path):
    p = writeSheet(tmp_path / "s.csv", makeRows(2), [c for c in HANDOFF_COLUMNS if c != "reply"])
    with pytest.raises(app.SheetError, match="reply"):
        app.loadSheet(p)


def test_loadSheet_rejects_reordered_columns(tmp_path):
    cols = ["item_id", "language", "history", "knowledge", "reply"]
    with pytest.raises(app.SheetError):
        app.loadSheet(writeSheet(tmp_path / "s.csv", makeRows(2), cols))


@pytest.mark.parametrize("blank", ["", "   "])
def test_loadSheet_rejects_blank_item_id(tmp_path, blank):
    rows = makeRows(3)
    rows[1]["item_id"] = blank
    with pytest.raises(app.SheetError):
        app.loadSheet(writeSheet(tmp_path / "s.csv", rows))


def test_loadSheet_rejects_duplicate_item_id_naming_it(tmp_path):
    rows = makeRows(3)
    rows[2]["item_id"] = rows[0]["item_id"]
    with pytest.raises(app.SheetError, match=rows[0]["item_id"]):
        app.loadSheet(writeSheet(tmp_path / "s.csv", rows))


def test_loadSheet_rejects_header_only_sheet(tmp_path):
    with pytest.raises(app.SheetError):
        app.loadSheet(writeSheet(tmp_path / "s.csv", []))


def test_loadSheet_rejects_zero_byte_file(tmp_path):
    p = tmp_path / "s.csv"
    p.write_bytes(b"")
    with pytest.raises(app.SheetError):
        app.loadSheet(p)


def test_loadSheet_rejects_missing_file(tmp_path):
    with pytest.raises(app.SheetError):
        app.loadSheet(tmp_path / "nope.csv")
