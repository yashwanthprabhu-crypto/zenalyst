from datetime import date
from decimal import Decimal

import pytest

from app.domain import (
    CannotConvert, InvalidInput, cast_value, classify_change, has_leading_zero, is_ambiguous_date, is_empty,
    validate_columns,
)


def col(source="A", meaning="other", typ="text", empty=False, pid=False, **extra):
    return {"source_name": source, "meaning": meaning, "type": typ, "can_be_empty": empty, "part_of_id": pid, **extra}


@pytest.mark.parametrize("value, expected", [("0078", 78), ("-12", -12), (" +5 ", 5)])
def test_integer_casts(value, expected):
    assert cast_value(value, {"type": "integer"}) == expected


@pytest.mark.parametrize("value", ["7.0", "1,000", "AB", "", "12a", "99999999999999999999"])
def test_integer_rejects(value):
    with pytest.raises(CannotConvert):
        cast_value(value, {"type": "integer"})


@pytest.mark.parametrize("value, expected", [("78.5", Decimal("78.5")), (".5", Decimal("0.5")), ("100", 100)])
def test_decimal_casts(value, expected):
    assert cast_value(value, {"type": "decimal"}) == expected


@pytest.mark.parametrize("value", ["1,000", "1e5", "NaN", "Infinity", "78.5.1", "."])
def test_decimal_rejects(value):
    with pytest.raises(CannotConvert):
        cast_value(value, {"type": "decimal"})


@pytest.mark.parametrize("value, expected", [(" YES ", True), ("t", True), ("1", True), ("N", False), ("false", False)])
def test_boolean_casts(value, expected):
    assert cast_value(value, {"type": "boolean"}) is expected


def test_boolean_rejects_other_words():
    with pytest.raises(CannotConvert):
        cast_value("maybe", {"type": "boolean"})


@pytest.mark.parametrize("fmt, value, expected", [
    ("DD/MM/YYYY", "05/07/2026", date(2026, 7, 5)),
    ("MM/DD/YYYY", "07/05/2026", date(2026, 7, 5)),
    ("DD-MM-YYYY", "15-06-2026", date(2026, 6, 15)),
    ("YYYY-MM-DD", "2026-07-05", date(2026, 7, 5)),
    ("DD-Mon-YYYY", "05-Jul-2026", date(2026, 7, 5)),
])
def test_date_casts_with_its_format(fmt, value, expected):
    assert cast_value(value, {"type": "date", "format": fmt}) == expected


@pytest.mark.parametrize("value", ["5/7/2026", "31/02/2026", "2026-07-05", "05-07-2026", "13/13/2026"])
def test_date_rejects_wrong_shape_or_impossible_day(value):
    with pytest.raises(CannotConvert):
        cast_value(value, {"type": "date", "format": "DD/MM/YYYY"})


def test_text_is_trimmed_and_keeps_leading_zeros():
    assert cast_value("  000123 ", {"type": "text"}) == "000123"


def test_empty_means_missing_blank_or_an_empty_marker():
    column = {"empty_values": ["AB"]}
    assert is_empty(None, column) and is_empty("   ", column) and is_empty(" AB ", column)
    assert not is_empty("ab", column) and not is_empty("0", column)


@pytest.mark.parametrize("value, expected", [("000123", True), ("07.5", True), ("-01", True),
                                             ("0", False), ("0.5", False), ("123", False)])
def test_leading_zero(value, expected):
    assert has_leading_zero(value) is expected


def test_date_is_ambiguous_only_when_swapping_day_and_month_is_valid():
    column = {"type": "date", "format": "DD/MM/YYYY"}
    assert is_ambiguous_date("05/07/2026", column)
    assert not is_ambiguous_date("25/07/2026", column)
    assert not is_ambiguous_date("2026-07-05", {"type": "date", "format": "YYYY-MM-DD"})


def test_validation_normalises_and_ignores_unknown_fields():
    _, cols = validate_columns("marks", [col("Marks", "marks", "integer", empty_values=[" AB ", "AB"], extra=1)])
    assert cols == [{"source_name": "Marks", "meaning": "marks", "type": "integer", "can_be_empty": False,
                     "part_of_id": False, "empty_values": ["AB"]}]


@pytest.mark.parametrize("dataset, columns", [
    ("students", [col(typ="number")]),                                     # unknown type
    ("students", [col(meaning="nickname")]),                               # unknown meaning
    ("students", [col(typ="date")]),                                       # date without a format
    ("students", [col(typ="date", format="DD.MM.YYYY")]),                  # unsupported format
    ("students", [col("A", "student_id"), col("A", "class")]),             # repeated source_name
    ("students", [col("A", "class"), col("B", "class")]),                  # repeated meaning
    ("students", [{**col(), "can_be_empty": "no"}]),                       # wrong field type
    ("students", [{"meaning": "other", "type": "text", "can_be_empty": True, "part_of_id": False}]),  # missing
    ("students", []),
    ("Students; DROP", [col()]),                                           # unsafe dataset name
    ("students", [col(confidence=2)]),
])
def test_invalid_suggestions_are_refused(dataset, columns):
    with pytest.raises(InvalidInput):
        validate_columns(dataset, columns)


BASE = [col("Code", "student_id", pid=True), col("Marks", "marks", "integer", empty=True)]


def test_identical_design_is_no_change_even_if_confidence_differs():
    assert classify_change(BASE, [{**c, "confidence": 0.1} for c in BASE]) == (None, False)


def test_first_version():
    assert classify_change(None, BASE) == ("first_version", False)


def test_column_added():
    assert classify_change(BASE, BASE + [col("House", "house", empty=True)]) == ("column_added", False)


def test_adding_an_id_column_changes_the_id_and_needs_a_person():
    assert classify_change(BASE, BASE + [col("Exam", "exam", pid=True)]) == ("column_added", True)


def test_type_widened_integer_to_decimal():
    widened = [BASE[0], {**BASE[1], "type": "decimal"}]
    assert classify_change(BASE, widened) == ("type_widened", False)


def test_narrowing_or_other_field_changes_are_other():
    assert classify_change([BASE[0], {**BASE[1], "type": "decimal"}], BASE) == ("other", True)
    assert classify_change(BASE, [BASE[0], {**BASE[1], "empty_values": ["AB"]}]) == ("other", True)


def test_removing_an_optional_column_is_fine_but_a_required_one_needs_a_person():
    assert classify_change(BASE, [BASE[0]]) == ("column_removed", False)
    required = [BASE[0], {**BASE[1], "can_be_empty": False}]
    assert classify_change(required, [BASE[0]]) == ("column_removed", True)


def test_renaming_a_column_keeps_the_id():
    renamed = [{**BASE[0], "source_name": "Student Code"}, BASE[1]]
    assert classify_change(BASE, renamed) == ("column_renamed", False)


def test_changing_which_columns_make_the_id_needs_a_person():
    assert classify_change(BASE, [BASE[0], {**BASE[1], "part_of_id": True}]) == ("other", True)
