"""Checks a suggested design against raw rows, which must arrive in source_file, source_row order."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from app.domain import DATA_CHECKS, SWAPPED_FORMAT, converts, has_leading_zero, is_ambiguous_date, is_empty

MAX_CAST_FAILURE_RATE = 0.001
SAMPLE_LIMIT = 10

RawRow = tuple[str, int, dict[str, Any]]


@dataclass
class Check:
    check: str
    column: str | None
    checked: int = 0
    failed: int = 0
    sample_rows: list[dict[str, Any]] = field(default_factory=list)
    passed: bool = True

    def count(self, failed: bool, source_file: str, source_row: int) -> None:
        self.checked += 1
        if failed:
            self.fail(source_file, source_row)

    def fail(self, source_file: str, source_row: int) -> None:
        self.failed += 1
        if len(self.sample_rows) < SAMPLE_LIMIT:
            self.sample_rows.append({"source_file": source_file, "source_row": source_row})

    @property
    def failure_rate(self) -> float:
        return self.failed / self.checked if self.checked else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "check": self.check, "column": self.column, "passed": self.passed, "checked": self.checked,
            "failed": self.failed, "failure_rate": self.failure_rate, "sample_rows": self.sample_rows,
        }


@dataclass
class _ColumnChecks:
    column: dict[str, Any]
    exists: Check
    type_cast: Check | None = None
    leading_zeros: Check | None = None
    date_ambiguous: Check | None = None
    not_empty: Check | None = None
    seen: bool = False


def run_checks(rows: Iterable[RawRow], columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Run every check for a validated design. Column checks come in column order, then table checks."""
    ordered: list[Check] = []

    def new(name: str, column: str | None) -> Check:
        result = Check(name, column)
        ordered.append(result)
        return result

    per_column: list[_ColumnChecks] = []
    for column in columns:
        name, typ = column["source_name"], column["type"]
        group = _ColumnChecks(column, exists=new("column_exists", name))
        if typ != "text":
            group.type_cast = new("type_cast", name)
        if typ in ("integer", "decimal"):
            group.leading_zeros = new("leading_zeros", name)
        if typ == "date" and column.get("format") in SWAPPED_FORMAT:
            group.date_ambiguous = new("date_ambiguous", name)
        if not column["can_be_empty"]:
            group.not_empty = new("not_empty", name)
        per_column.append(group)

    id_columns = [c for c in columns if c["part_of_id"]]
    id_present = new("id_present", None)
    id_present.checked, id_present.failed = 1, 0 if id_columns else 1
    id_not_empty = new("id_not_empty", None) if id_columns else None
    id_unique = new("id_unique", None) if id_columns else None
    seen_ids: set[tuple[str, ...]] = set()

    for source_file, source_row, data in rows:
        for group in per_column:
            column = group.column
            value = data.get(column["source_name"])
            if not group.seen:
                if column["source_name"] in data:
                    group.seen = True
                    group.exists.sample_rows.clear()
                elif len(group.exists.sample_rows) < SAMPLE_LIMIT:
                    group.exists.sample_rows.append({"source_file": source_file, "source_row": source_row})
            empty = is_empty(value, column)
            if group.not_empty:
                group.not_empty.count(empty, source_file, source_row)
            if empty:
                continue
            ok = True
            if group.type_cast:
                ok = converts(value, column)
                group.type_cast.count(not ok, source_file, source_row)
            if group.leading_zeros:
                group.leading_zeros.count(has_leading_zero(value), source_file, source_row)
            if group.date_ambiguous and ok:
                group.date_ambiguous.count(is_ambiguous_date(value, column), source_file, source_row)

        if id_columns:
            values = [data.get(c["source_name"]) for c in id_columns]
            if any(is_empty(v, c) for v, c in zip(values, id_columns)):
                id_not_empty.count(True, source_file, source_row)
                continue
            id_not_empty.count(False, source_file, source_row)
            key = tuple(str(v).strip() for v in values)
            id_unique.count(key in seen_ids, source_file, source_row)
            seen_ids.add(key)

    for group in per_column:
        group.exists.checked = 1
        group.exists.failed = 0 if group.seen else 1

    for result in ordered:
        if result.check == "type_cast":
            result.passed = result.failure_rate <= MAX_CAST_FAILURE_RATE
        elif result.check == "date_ambiguous":
            result.passed = not (result.checked > 0 and result.failed == result.checked)
        else:
            result.passed = result.failed == 0
    return [result.as_dict() for result in ordered]


def decide(checks: list[dict[str, Any]], change_needs_person: bool) -> str:
    """approved / needs_review / rejected, from the checks and the change against the latest version."""
    if any(c["check"] == "column_exists" and not c["passed"] for c in checks):
        return "rejected"
    if change_needs_person or any(not c["passed"] for c in checks):
        return "needs_review"
    return "approved"


def failing_data_checks(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Checks a person can't accept on approval."""
    return [c for c in checks if c["check"] in DATA_CHECKS and not c["passed"]]
