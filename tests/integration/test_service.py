"""End-to-end behaviour against a real PostgreSQL (TEST_DATABASE_URL)."""
import psycopg
import pytest

from .conftest import col

HOSTILE = 'marks; DROP TABLE raw_records; --'


def raw_count(conn):
    return conn.execute("SELECT count(*) FROM raw_records").fetchone()[0]


def test_wrong_suggestion_needs_review_and_approval_saves_version(gv, make_dataset):
    ds = make_dataset("green_valley", [{"Roll": f"{i:06d}", "Sub": s, "M": "AB" if i == 2 else str(i)}
                                       for i in range(1, 5) for s in ("Maths", "Art")])
    res = gv.suggest(ds, [col("Roll", "student_id", "integer", pid=True), col("Sub", "subject"),
                          col("M", "marks", "integer", empty=True)])
    assert res["decision"] == "needs_review" and res["version"] is None
    assert {(c["check"], c["column"]) for c in res["checks"] if not c["passed"]} == {
        ("leading_zeros", "Roll"), ("type_cast", "M"), ("id_unique", None)}

    still_bad = gv.post(f"/suggestions/{res['suggestion_id']}/approve",
                        {"columns": [{"source_name": "Roll", "type": "text"}]})
    assert still_bad.status_code == 409 and still_bad.json()["result"]["decision"] == "needs_review"
    assert gv.get(f"/datasets/{ds}/versions").json()["versions"] == []  # nothing saved

    ok = gv.post(f"/suggestions/{res['suggestion_id']}/approve", {"approved_by": "head", "columns": [
        {"source_name": "Roll", "type": "text"}, {"source_name": "Sub", "part_of_id": True},
        {"source_name": "M", "empty_values": ["AB"]}]})
    assert ok.status_code == 200 and ok.json()["decision"] == "approved" and ok.json()["version"] == 1
    assert gv.get(f"/suggestions/{res['suggestion_id']}").json()["decision"] == "approved"
    again = gv.post(f"/suggestions/{res['suggestion_id']}/approve", {})
    assert again.status_code == 409


def test_missing_column_is_rejected_and_cannot_be_approved(gv, make_dataset):
    ds = make_dataset("green_valley", [{"A": "1"}])
    res = gv.suggest(ds, [col("A", "student_id", pid=True), col("Nope", "remarks", empty=True)])
    assert res["decision"] == "rejected"
    assert gv.post(f"/suggestions/{res['suggestion_id']}/approve", {}).status_code == 409


def test_versions_are_immutable_in_the_database(gv, make_dataset, conn):
    ds = make_dataset("green_valley", [{"A": "1"}])
    gv.suggest(ds, [col("A", "student_id", pid=True)])
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute("UPDATE schema_versions SET change_type = 'other' WHERE dataset = %s", (ds,))


def test_removing_required_column_needs_a_person_then_saves_column_removed(gv, make_dataset):
    ds = make_dataset("green_valley", [{"A": "1", "B": "x"}])
    gv.suggest(ds, [col("A", "student_id", pid=True), col("B", "remarks")])
    res = gv.suggest(ds, [col("A", "student_id", pid=True)])
    assert (res["decision"], res["change_type"]) == ("needs_review", "column_removed")
    done = gv.post(f"/suggestions/{res['suggestion_id']}/approve", {}).json()
    assert (done["decision"], done["version"], done["change_type"]) == ("approved", 2, "column_removed")
    detail = gv.get(f"/datasets/{ds}/versions/2").json()
    assert [c["source_name"] for c in detail["columns"]] == ["A"]


def test_hostile_column_names_do_no_harm(gv, make_dataset, conn):
    before = raw_count(conn)
    ds = make_dataset("green_valley", [{"Code": "A", HOSTILE: "5", 'x"); DROP SCHEMA clean; --': "y"}])
    res = gv.suggest(ds, [col("Code", "student_id", pid=True), col(HOSTILE, "marks", "integer"),
                          col('x"); DROP SCHEMA clean; --', "remarks")])
    assert res["decision"] == "approved"
    gv.build(ds, res["version"])
    row = gv.get(f"/datasets/{ds}/rows").json()["rows"][0]
    assert row["marks"] == 5 and row["remarks"] == "y"
    assert raw_count(conn) == before + 1
    assert conn.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name = 'clean'").fetchone()


def test_hostile_dataset_and_ids_in_paths_are_just_not_found(gv, conn):
    before = raw_count(conn)
    for path in ("/datasets/x'; DROP TABLE raw_records; --/versions",
                 "/suggestions/1' OR '1'='1", "/jobs/1;DELETE FROM build_jobs"):
        assert gv.get(path).status_code == 404
    r = gv.post("/suggestions", {"dataset": "x; DROP TABLE raw_records", "columns": [col("A", "other")]})
    assert r.status_code == 422
    assert raw_count(conn) == before


def test_another_group_sees_nothing(gv, sr, make_dataset):
    ds = make_dataset("sunrise", [{"A": "1"}])
    res = sr.suggest(ds, [col("A", "student_id", pid=True)])
    job = sr.post(f"/datasets/{ds}/builds", {"version": 1}).json()["job_id"]
    # Green Valley's key on Green Valley's paths, asking for Sunrise's resources: all 404.
    assert gv.get(f"/datasets/{ds}/versions").status_code == 404
    assert gv.get(f"/datasets/{ds}/rows").status_code == 404
    assert gv.get(f"/suggestions/{res['suggestion_id']}").status_code == 404
    assert gv.get(f"/jobs/{job}").status_code == 404
    assert gv.post(f"/datasets/{ds}/builds", {"version": 1}).status_code == 404
    # Green Valley's key on Sunrise's paths: 404 too, never 403.
    r = gv.client.get(f"/v1/tenants/sunrise/datasets/{ds}/versions", headers=gv.headers)
    assert r.status_code == 404


def test_same_dataset_name_in_two_groups_stays_separate(gv, sr, make_dataset):
    name = make_dataset("green_valley", [{"A": "gv"}])
    make_dataset("sunrise", [{"A": "sr"}, {"A": "sr2"}], name=name)
    for api, expected in ((gv, ["gv"]), (sr, ["sr", "sr2"])):
        v = api.suggest(name, [col("A", "student_id", pid=True)])["version"]
        api.build(name, v)
        assert [r["student_id"] for r in api.get(f"/datasets/{name}/rows").json()["rows"]] == expected


def test_build_counts_types_rejections_and_rebuild(gv, make_dataset, conn):
    ds = make_dataset("green_valley", [{"Id": "1", "D": "05/07/2026", "M": "78.5", "P": "Y"}]
                      + [{"Id": str(i), "D": "18/07/2026", "M": "1", "P": "Y"} for i in range(3, 1999)])
    v = gv.suggest(ds, [col("Id", "student_id", pid=True), col("D", "date", "date", format="DD/MM/YYYY"),
                        col("M", "marks", "decimal", empty=True), col("P", "attendance_status", "boolean")])
    assert v["decision"] == "approved", v
    # A later file brings bad rows: the saved version still builds, rejecting them with reasons.
    make_dataset("green_valley", [
        {"Id": "2", "D": "31/02/2026", "M": "x", "P": "N"},   # two bad values
        {"Id": "1", "D": "06/07/2026", "M": "70", "P": "N"},   # repeats f.csv row 1's ID
        {"Id": "", "D": "07/07/2026", "M": "", "P": "Y"},     # empty id
    ], name=ds, file="g.csv")
    first = gv.build(ds, 1)
    second = gv.build(ds, 1)
    assert (second["rows_received"], second["rows_loaded"], second["rows_rejected"]) == (2000, 1997, 3)
    assert first["rows_loaded"] == second["rows_loaded"]

    page = gv.get(f"/datasets/{ds}/rows", params={"limit": 1}).json()
    assert page["rows"][0] == {"source_file": "f.csv", "source_row": 1, "student_id": "1",
                               "date": "2026-07-05", "marks": 78.5, "attendance_status": True}
    rejected = gv.get(f"/datasets/{ds}/rejected", params={"version": 1}).json()["items"]
    assert [(i["source_file"], i["source_row"], i["column"], i["value"], i["reason"]) for i in rejected] == [
        ("g.csv", 1, "D", "31/02/2026", "cannot_convert"), ("g.csv", 1, "M", "x", "cannot_convert"),
        ("g.csv", 2, None, None, "duplicate_id"), ("g.csv", 3, "Id", "", "empty_not_allowed")]
    paged, cursor = [], None
    while True:
        params = {"version": 1, "limit": 1} | ({"cursor": cursor} if cursor else {})
        body = gv.get(f"/datasets/{ds}/rejected", params=params).json()
        paged += body["items"]
        if not (cursor := body["next_cursor"]):
            break
    assert paged == rejected
    # The rebuild swapped tables: only one clean table and one set of rejected values remain.
    assert conn.execute("SELECT count(*) FROM clean_tables WHERE dataset = %s", (ds,)).fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'clean'").fetchone()[0] == \
        conn.execute("SELECT count(*) FROM clean_tables").fetchone()[0]


def test_paging_covers_every_row_once(gv, make_dataset):
    ds = make_dataset("green_valley", [{"A": str(i)} for i in range(1, 251)])
    gv.suggest(ds, [col("A", "student_id", pid=True)])
    gv.build(ds, 1)
    seen, cursor = [], None
    while True:
        params = {"limit": 100} | ({"cursor": cursor} if cursor else {})
        body = gv.get(f"/datasets/{ds}/rows", params=params).json()
        seen += [r["source_row"] for r in body["rows"]]
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert seen == list(range(1, 251))


def test_old_version_stays_readable_after_new_one_is_built(gv, make_dataset):
    ds = make_dataset("green_valley", [{"A": "1", "M": "5"}])
    gv.suggest(ds, [col("A", "student_id", pid=True), col("M", "marks", "integer")])
    gv.build(ds, 1)
    v2 = gv.suggest(ds, [col("A", "student_id", pid=True), col("M", "marks", "decimal")])
    assert v2["change_type"] == "type_widened"
    gv.build(ds, 2)
    assert gv.get(f"/datasets/{ds}/rows", params={"version": 1}).json()["version"] == 1
    assert gv.get(f"/datasets/{ds}/rows").json()["version"] == 2  # default: highest built


def test_unbuilt_and_unknown_versions(gv, make_dataset):
    ds = make_dataset("green_valley", [{"A": "1"}])
    gv.suggest(ds, [col("A", "student_id", pid=True)])
    assert gv.get(f"/datasets/{ds}/rows").json()["type"].endswith("not_built")
    assert gv.get(f"/datasets/{ds}/rows", params={"version": 9}).status_code == 404
    assert gv.post(f"/datasets/{ds}/builds", {"version": 9}).status_code == 404


def test_join_detects_double_counting(gv, make_dataset):
    marks = make_dataset("green_valley", [{"S": s, "Sub": sub} for s in ("1", "2") for sub in ("a", "b")])
    # The student list's ID is (student, section), so student 2 appears twice: the "one" side repeats.
    students = make_dataset("green_valley", [{"S": "1", "X": "A"}, {"S": "2", "X": "A"}, {"S": "2", "X": "B"}])
    gv.suggest(marks, [col("S", "student_id", pid=True), col("Sub", "subject", pid=True)])
    gv.suggest(students, [col("S", "student_id", pid=True), col("X", "section", pid=True)])
    gv.build(marks, 1), gv.build(students, 1)
    body = gv.post("/joins/check", {"left": {"dataset": marks, "column": "student_id"},
                                    "right": {"dataset": students, "column": "student_id"}}).json()
    assert body["kind"] == "many_to_many" and body["double_counts"] is True and body["decision"] == "unsafe"
    assert body["match_rate"] == 1.0


def test_join_match_rate_ignores_empty_left_values_and_needs_95_percent(gv, make_dataset):
    # 20 marks rows: 19 students known, 1 unknown; plus 5 rows with no student at all (left out).
    left = make_dataset("green_valley", [{"K": str(i), "S": str(i) if i <= 19 else "999"} for i in range(1, 21)]
                        + [{"K": f"e{i}", "S": ""} for i in range(5)])
    right = make_dataset("green_valley", [{"S": str(i)} for i in range(1, 20)])
    gv.suggest(left, [col("K", "exam", pid=True), col("S", "student_id", empty=True)])
    gv.suggest(right, [col("S", "student_id", pid=True)])
    gv.build(left, 1), gv.build(right, 1)
    body = gv.post("/joins/check", {"left": {"dataset": left, "column": "student_id"},
                                    "right": {"dataset": right, "column": "student_id"}}).json()
    assert body["left_rows"] == 25 and body["match_rate"] == 0.95
    assert (body["kind"], body["double_counts"], body["decision"]) == ("one_to_one", False, "safe")


def test_join_errors(gv, make_dataset):
    a = make_dataset("green_valley", [{"S": "1", "N": "2"}])
    gv.suggest(a, [col("S", "student_id", pid=True), col("N", "marks", "integer")])
    gv.build(a, 1)
    side = {"dataset": a, "column": "student_id"}
    assert gv.post("/joins/check", {"left": side, "right": {"dataset": a, "column": "marks"}}).status_code == 422
    assert gv.post("/joins/check", {"left": side, "right": {"dataset": a, "column": "house"}}).status_code == 422


def test_activate_checks_totals_and_rolls_back(gv, make_dataset):
    ds = make_dataset("green_valley", [{"A": str(i), "M": str(i)} for i in range(1, 11)])
    gv.suggest(ds, [col("A", "student_id", pid=True), col("M", "marks", "integer")])
    gv.suggest(ds, [col("A", "student_id", pid=True), col("M", "marks", "decimal")])
    assert gv.post(f"/datasets/{ds}/versions/1/activate").json()["active_version"] == 1
    assert gv.post(f"/datasets/{ds}/versions/2/activate").json()["active_version"] == 2
    assert gv.get(f"/datasets/{ds}/rows").json()["version"] == 2
    assert gv.post(f"/datasets/{ds}/versions/2/activate").status_code == 200  # no-op
    assert gv.post(f"/datasets/{ds}/versions/2/rollback").json()["active_version"] == 1
    assert gv.get(f"/datasets/{ds}/rows").json()["version"] == 1
    assert gv.post(f"/datasets/{ds}/versions/2/rollback").status_code == 409  # not active


def test_activation_refused_when_per_row_values_change_even_if_the_grand_total_does_not(gv, make_dataset):
    ds = make_dataset("green_valley", [{"A": "1", "M": "10", "N": "20"}, {"A": "2", "M": "20", "N": "10"}])
    gv.suggest(ds, [col("A", "student_id", pid=True), col("M", "marks", "integer")])
    v2 = gv.suggest(ds, [col("A", "student_id", pid=True), col("N", "marks", "integer")])
    assert (v2["decision"], v2["change_type"]) == ("approved", "column_renamed")
    gv.post(f"/datasets/{ds}/versions/1/activate")
    r = gv.post(f"/datasets/{ds}/versions/2/activate")
    assert r.status_code == 409 and r.json()["type"].endswith("totals_changed")
    assert "2 row(s)" in r.json()["detail"]
    assert gv.get(f"/datasets/{ds}/rows").json()["version"] == 1


def test_activation_refused_when_rows_would_be_lost(gv, make_dataset):
    ds = make_dataset("green_valley", [{"A": "1", "M": "5"}])
    gv.suggest(ds, [col("A", "student_id", pid=True), col("M", "marks", "decimal")])
    res = gv.suggest(ds, [col("A", "student_id", pid=True), col("M", "marks", "integer")])  # narrowing: review
    assert res["decision"] == "needs_review"
    assert gv.post(f"/suggestions/{res['suggestion_id']}/approve", {}).status_code == 200
    make_dataset("green_valley", [{"A": "2", "M": "5.5"}], name=ds, file="g.csv")  # v2 can't load this
    gv.post(f"/datasets/{ds}/versions/1/activate")
    r = gv.post(f"/datasets/{ds}/versions/2/activate")
    assert r.status_code == 409 and r.json()["type"].endswith("would_lose_rows")
    assert gv.get(f"/datasets/{ds}/rows").json()["version"] == 1
