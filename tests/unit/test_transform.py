"""Rules 11-12 for a single row at a time: every row is loaded or rejected with reasons. No database."""
from datetime import date
from decimal import Decimal

from app.transform import RowTransformer


def col(source, meaning, typ="text", empty=False, pid=False, **extra):
    return {"source_name": source, "meaning": meaning, "type": typ, "can_be_empty": empty, "part_of_id": pid,
            "empty_values": [], **extra}


COLUMNS = [
    col("Roll_No", "student_id", pid=True),
    col("Date", "date", "date", pid=True, format="DD/MM/YYYY"),
    col("Marks", "marks", "decimal", empty=True, empty_values=["AB"]),
    col("Present", "attendance_status", "boolean", empty=True),
]


def test_good_row_is_typed():
    out = RowTransformer(COLUMNS).transform({"Roll_No": "000123", "Date": "05/07/2026", "Marks": "78.5", "Present": "Y"})
    assert out.values == ("000123", date(2026, 7, 5), Decimal("78.5"), True) and out.rejections == []


def test_empty_markers_and_missing_optional_values_become_null():
    out = RowTransformer(COLUMNS).transform({"Roll_No": "1", "Date": "05/07/2026", "Marks": "AB"})
    assert out.values == ("1", date(2026, 7, 5), None, None)


def test_every_bad_value_in_a_row_is_recorded_in_column_order():
    out = RowTransformer(COLUMNS).transform({"Roll_No": " ", "Date": "31/02/2026", "Marks": "x"})
    assert out.values is None
    assert [(r.column, r.value, r.reason) for r in out.rejections] == [
        ("Date", "31/02/2026", "cannot_convert"),
        ("Marks", "x", "cannot_convert"),
        ("Roll_No", " ", "empty_not_allowed"),
    ]


def test_missing_required_value_is_recorded_with_null_value():
    out = RowTransformer(COLUMNS).transform({"Date": "05/07/2026"})
    assert [(r.column, r.value, r.reason) for r in out.rejections] == [("Roll_No", None, "empty_not_allowed")]


def test_later_duplicate_id_is_rejected_once_without_a_column():
    t = RowTransformer(COLUMNS)
    assert t.transform({"Roll_No": "1", "Date": "05/07/2026"}).values is not None
    dup = t.transform({"Roll_No": " 1 ", "Date": "05/07/2026"})
    assert dup.values is None and [(r.column, r.reason) for r in dup.rejections] == [(None, "duplicate_id")]
    assert t.transform({"Roll_No": "1", "Date": "06/07/2026"}).values is not None


def test_a_rejected_row_does_not_claim_its_id():
    t = RowTransformer(COLUMNS)
    assert t.transform({"Roll_No": "1", "Date": "05/07/2026", "Marks": "bad"}).values is None
    assert t.transform({"Roll_No": "1", "Date": "05/07/2026", "Marks": "1"}).values is not None
