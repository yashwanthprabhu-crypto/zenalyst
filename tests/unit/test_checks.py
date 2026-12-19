"""Rules 1-6 as plain functions: rows in, check results out. No database."""
from app.checks import decide, failing_data_checks, run_checks


def col(source, meaning, typ="text", empty=False, pid=False, **extra):
    return {"source_name": source, "meaning": meaning, "type": typ, "can_be_empty": empty, "part_of_id": pid,
            "empty_values": [], **extra}


def rows(values, file="t.csv"):
    return [(file, i, data) for i, data in enumerate(values, 1)]


def get(checks, name, column=None):
    return next(c for c in checks if c["check"] == name and c["column"] == column)


def test_cast_failures_up_to_one_in_a_thousand_pass():
    data = rows([{"Code": f"S{i}", "Marks": "x" if i == 1 else str(i)} for i in range(1, 1001)])
    cast = get(run_checks(data, [col("Code", "student_id", pid=True), col("Marks", "marks", "integer")]),
               "type_cast", "Marks")
    assert (cast["checked"], cast["failed"], cast["failure_rate"], cast["passed"]) == (1000, 1, 0.001, True)
    assert cast["sample_rows"] == [{"source_file": "t.csv", "source_row": 1}]


def test_two_failures_in_a_thousand_is_just_over_the_limit():
    data = rows([{"Marks": "x" if i <= 2 else "5"} for i in range(1, 1001)])
    cast = get(run_checks(data, [col("Marks", "marks", "integer")]), "type_cast", "Marks")
    assert (cast["failed"], cast["failure_rate"], cast["passed"]) == (2, 0.002, False)


def test_rate_is_over_non_empty_values_only():
    # 1 failure among 1,000 non-empty values passes, even with many empty rows alongside.
    data = rows([{"Marks": "x"}] + [{"Marks": "5"}] * 999 + [{"Marks": ""}] * 500)
    cast = get(run_checks(data, [col("Marks", "marks", "integer", empty=True)]), "type_cast", "Marks")
    assert (cast["checked"], cast["failed"], cast["passed"]) == (1000, 1, True)


def test_cast_failures_over_the_limit_fail_and_are_all_counted():
    data = rows([{"Marks": "AB" if i % 100 == 0 else "50"} for i in range(1, 1001)])
    cast = get(run_checks(data, [col("Marks", "marks", "integer")]), "type_cast", "Marks")
    assert not cast["passed"] and cast["failed"] == 10 and len(cast["sample_rows"]) == 10


def test_empty_values_are_not_cast():
    data = rows([{"Marks": "AB"}, {"Marks": ""}, {"Marks": "70"}])
    cast = get(run_checks(data, [col("Marks", "marks", "integer", empty=True, empty_values=["AB"])]),
               "type_cast", "Marks")
    assert (cast["checked"], cast["failed"]) == (1, 0)


def test_leading_zeros_on_a_number_column_fail():
    data = rows([{"Roll": "000123"}, {"Roll": "0"}, {"Roll": "124"}])
    zeros = get(run_checks(data, [col("Roll", "student_id", "integer", pid=True)]), "leading_zeros", "Roll")
    assert (zeros["checked"], zeros["failed"], zeros["passed"]) == (3, 1, False)


def test_text_columns_have_no_cast_or_zero_checks():
    checks = run_checks(rows([{"Roll": "000123"}]), [col("Roll", "student_id", pid=True)])
    assert {c["check"] for c in checks} == {"column_exists", "not_empty", "id_present", "id_not_empty", "id_unique"}


def test_dates_that_all_could_be_either_way_are_ambiguous():
    data = rows([{"D": "05/07/2026"}, {"D": "01/12/2026"}, {"D": "bad"}])
    checks = run_checks(data, [col("D", "exam_date", "date", format="DD/MM/YYYY")])
    ambiguous = get(checks, "date_ambiguous", "D")
    assert (ambiguous["checked"], ambiguous["failed"], ambiguous["passed"]) == (2, 2, False)


def test_one_unambiguous_date_settles_the_order():
    data = rows([{"D": "05/07/2026"}, {"D": "25/07/2026"}])
    assert get(run_checks(data, [col("D", "date", "date", format="DD/MM/YYYY")]), "date_ambiguous", "D")["passed"]


def test_iso_dates_are_never_ambiguous():
    checks = run_checks(rows([{"D": "2026-07-05"}]), [col("D", "date", "date", format="YYYY-MM-DD")])
    assert not any(c["check"] == "date_ambiguous" for c in checks)


def test_required_column_with_empty_values_fails():
    data = rows([{"Name": "A"}, {"Name": "  "}, {}])
    check = get(run_checks(data, [col("Name", "student_name")]), "not_empty", "Name")
    assert (check["checked"], check["failed"], check["passed"]) == (3, 2, False)


def test_repeated_id_is_reported_on_the_later_row():
    data = [("a.csv", 1, {"Code": "A"}), ("a.csv", 2, {"Code": " A "}), ("a.csv", 3, {"Code": "C"})]
    unique = get(run_checks(data, [col("Code", "student_id", pid=True)]), "id_unique")
    assert (unique["checked"], unique["failed"], unique["passed"]) == (3, 1, False)
    assert unique["sample_rows"] == [{"source_file": "a.csv", "source_row": 2}]


def test_composite_id_is_unique_together():
    data = rows([{"R": "1", "S": "Maths"}, {"R": "1", "S": "Science"}])
    checks = run_checks(data, [col("R", "student_id", pid=True), col("S", "subject", pid=True)])
    assert get(checks, "id_unique")["passed"]


def test_empty_id_is_counted_once_and_left_out_of_uniqueness():
    data = rows([{"Code": ""}, {"Code": ""}, {"Code": "A"}])
    checks = run_checks(data, [col("Code", "student_id", empty=True, pid=True)])
    assert get(checks, "id_not_empty")["failed"] == 2
    assert get(checks, "id_unique")["checked"] == 1


def test_no_id_column_fails_id_present_and_skips_id_checks():
    checks = run_checks(rows([{"A": "x"}]), [col("A", "other")])
    assert not get(checks, "id_present")["passed"]
    assert not any(c["check"] in ("id_unique", "id_not_empty") for c in checks)


def test_missing_column_fails_column_exists_with_sample_rows():
    checks = run_checks(rows([{"Code": "A"}, {"Code": "B"}]),
                        [col("Code", "student_id", pid=True), col("Absent", "remarks", empty=True)])
    absent = get(checks, "column_exists", "Absent")
    assert (absent["checked"], absent["failed"], absent["passed"]) == (1, 1, False)
    assert len(absent["sample_rows"]) == 2
    assert get(checks, "column_exists", "Code")["sample_rows"] == []


def test_checks_come_in_column_order_then_table_checks():
    checks = run_checks(rows([{"A": "1", "B": "x"}]), [col("A", "marks", "integer", pid=True), col("B", "remarks")])
    assert [(c["check"], c["column"]) for c in checks] == [
        ("column_exists", "A"), ("type_cast", "A"), ("leading_zeros", "A"), ("not_empty", "A"),
        ("column_exists", "B"), ("not_empty", "B"),
        ("id_present", None), ("id_not_empty", None), ("id_unique", None)]


def test_decisions():
    passing = run_checks(rows([{"A": "1"}]), [col("A", "student_id", pid=True)])
    assert decide(passing, change_needs_person=False) == "approved"
    assert decide(passing, change_needs_person=True) == "needs_review"
    missing = run_checks(rows([{"A": "1"}]), [col("A", "student_id", pid=True), col("Z", "remarks", empty=True)])
    assert decide(missing, change_needs_person=False) == "rejected"


def test_judgement_checks_are_not_data_checks():
    checks = run_checks(rows([{"R": "0001"}]), [col("R", "student_id", "integer", pid=True)])
    assert decide(checks, False) == "needs_review"
    assert failing_data_checks(checks) == []  # leading zeros can be accepted by a person
