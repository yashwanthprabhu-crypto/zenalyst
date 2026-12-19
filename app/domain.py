"""Rules shared by checks and builds: design validation, empty values, casting, change types."""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

TYPES = ("text", "integer", "decimal", "date", "boolean")
MEANINGS = frozenset({
    "student_id", "student_name", "class", "section", "date_of_birth", "admission_date",
    "house", "class_teacher", "room", "class_strength", "date", "attendance_status",
    "subject", "exam", "exam_date", "marks", "max_marks", "remarks", "other",
})
DATE_FORMATS = {
    "DD/MM/YYYY": (re.compile(r"\d{2}/\d{2}/\d{4}"), "%d/%m/%Y"),
    "MM/DD/YYYY": (re.compile(r"\d{2}/\d{2}/\d{4}"), "%m/%d/%Y"),
    "DD-MM-YYYY": (re.compile(r"\d{2}-\d{2}-\d{4}"), "%d-%m-%Y"),
    "MM-DD-YYYY": (re.compile(r"\d{2}-\d{2}-\d{4}"), "%m-%d-%Y"),
    "YYYY-MM-DD": (re.compile(r"\d{4}-\d{2}-\d{2}"), "%Y-%m-%d"),
    "DD-Mon-YYYY": (re.compile(r"\d{2}-[A-Za-z]{3}-\d{4}"), "%d-%b-%Y"),
}
SWAPPED_FORMAT = {
    "DD/MM/YYYY": "MM/DD/YYYY", "MM/DD/YYYY": "DD/MM/YYYY",
    "DD-MM-YYYY": "MM-DD-YYYY", "MM-DD-YYYY": "DD-MM-YYYY",
}
DATA_CHECKS = frozenset({"column_exists", "type_cast", "not_empty", "id_unique", "id_not_empty", "id_present"})
DATASET_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")
INTEGER_RE = re.compile(r"[+-]?\d+")
DECIMAL_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
LEADING_ZERO_RE = re.compile(r"[+-]?0\d")
BOOLEAN_VALUES = {
    "y": True, "yes": True, "true": True, "t": True, "1": True,
    "n": False, "no": False, "false": False, "f": False, "0": False,
}
# Clean tables store integers as BIGINT.
INT_MIN, INT_MAX = -(2**63), 2**63 - 1
DESIGN_FIELDS = ("source_name", "meaning", "type", "format", "can_be_empty", "part_of_id", "empty_values")


class InvalidInput(ValueError):
    pass


class CannotConvert(ValueError):
    pass


def validate_columns(dataset: Any, columns: Any) -> tuple[str, list[dict[str, Any]]]:
    if not isinstance(dataset, str) or not DATASET_RE.fullmatch(dataset):
        raise InvalidInput("dataset must be lowercase letters, digits and underscores, starting with a letter "
                           "(at most 63 characters)")
    if not isinstance(columns, list) or not columns:
        raise InvalidInput("columns must be a non-empty array")
    result: list[dict[str, Any]] = []
    names: set[str] = set()
    meanings: set[str] = set()
    for index, raw in enumerate(columns):
        where = f"columns[{index}]"
        if not isinstance(raw, dict):
            raise InvalidInput(f"{where} must be an object")
        source, meaning, typ = raw.get("source_name"), raw.get("meaning"), raw.get("type")
        if not isinstance(source, str) or not source or len(source) > 200:
            raise InvalidInput(f"{where}.source_name must be a string of 1 to 200 characters")
        where = f"column {source!r}"
        if meaning not in MEANINGS:
            raise InvalidInput(f"{where}: meaning {meaning!r} is not one of {sorted(MEANINGS)}")
        if typ not in TYPES:
            raise InvalidInput(f"{where}: type {typ!r} is not one of {list(TYPES)}")
        for flag in ("can_be_empty", "part_of_id"):
            if not isinstance(raw.get(flag), bool):
                raise InvalidInput(f"{where}: {flag} is required and must be true or false")
        fmt = raw.get("format")
        if typ == "date":
            if fmt not in DATE_FORMATS:
                raise InvalidInput(f"{where}: a date column needs a format, one of {list(DATE_FORMATS)}")
        elif fmt is not None and not isinstance(fmt, str):
            raise InvalidInput(f"{where}: format must be a string")
        empty_values = raw.get("empty_values", [])
        if empty_values is None:
            empty_values = []
        if not isinstance(empty_values, list) or not all(isinstance(v, str) for v in empty_values):
            raise InvalidInput(f"{where}: empty_values must be an array of strings")
        confidence = raw.get("confidence")
        if confidence is not None and (
            isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1
        ):
            raise InvalidInput(f"{where}: confidence must be a number from 0 to 1")
        if source in names:
            raise InvalidInput(f"two columns share the source_name {source!r}")
        if meaning in meanings:
            raise InvalidInput(f"two columns share the meaning {meaning!r}")
        names.add(source)
        meanings.add(meaning)
        column: dict[str, Any] = {
            "source_name": source,
            "meaning": meaning,
            "type": typ,
            "can_be_empty": raw["can_be_empty"],
            "part_of_id": raw["part_of_id"],
            "empty_values": sorted({v.strip() for v in empty_values}),
        }
        if typ == "date":
            column["format"] = fmt
        if confidence is not None:
            column["confidence"] = confidence
        result.append(column)
    return dataset, result


def design_of(columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: col.get(key, [] if key == "empty_values" else None) for key in DESIGN_FIELDS} for col in columns]


def is_empty(value: Any, column: dict[str, Any]) -> bool:
    if value is None:
        return True
    text = str(value).strip()
    return not text or text in column.get("empty_values", ())


def _parse_date(text: str, fmt_name: str) -> date:
    pattern, fmt = DATE_FORMATS[fmt_name]
    if not pattern.fullmatch(text):
        raise CannotConvert(text)
    try:
        return datetime.strptime(text, fmt).date()
    except ValueError as exc:  # e.g. 31/02/2026
        raise CannotConvert(text) from exc


def cast_value(value: Any, column: dict[str, Any]) -> Any:
    """Convert a non-empty raw value to its column type, or raise CannotConvert."""
    text = str(value).strip()
    typ = column["type"]
    if typ == "text":
        return text
    if typ == "integer":
        if not INTEGER_RE.fullmatch(text):
            raise CannotConvert(text)
        number = int(text)
        if not INT_MIN <= number <= INT_MAX:
            raise CannotConvert(text)
        return number
    if typ == "decimal":
        if not DECIMAL_RE.fullmatch(text):
            raise CannotConvert(text)
        try:
            return Decimal(text)
        except InvalidOperation as exc:  # pragma: no cover - the regex already rules this out
            raise CannotConvert(text) from exc
    if typ == "boolean":
        result = BOOLEAN_VALUES.get(text.casefold())
        if result is None:
            raise CannotConvert(text)
        return result
    if typ == "date":
        fmt = column.get("format")
        if fmt not in DATE_FORMATS:
            raise CannotConvert(text)
        return _parse_date(text, fmt)
    raise CannotConvert(text)


def converts(value: Any, column: dict[str, Any]) -> bool:
    try:
        cast_value(value, column)
    except CannotConvert:
        return False
    return True


def has_leading_zero(value: Any) -> bool:
    return LEADING_ZERO_RE.match(str(value).strip()) is not None


def is_ambiguous_date(value: Any, column: dict[str, Any]) -> bool:
    other = SWAPPED_FORMAT.get(column.get("format"))
    if other is None:
        return False
    try:
        _parse_date(str(value).strip(), other)
    except CannotConvert:
        return False
    return True


def classify_change(previous: list[dict[str, Any]] | None, current: list[dict[str, Any]]) -> tuple[str | None, bool]:
    """Returns (change_type, needs_person); change_type is None when the designs are identical."""
    if previous is None:
        return "first_version", False
    old = {c["source_name"]: c for c in design_of(previous)}
    new = {c["source_name"]: c for c in design_of(current)}
    if old == new:
        return None, False
    removed = [old[name] for name in old if name not in new]
    added = [new[name] for name in new if name not in old]
    changed = [name for name in old.keys() & new.keys() if old[name] != new[name]]
    renamed_to: dict[str, str] = {}

    if added and not removed and not changed:
        kind = "column_added"
    elif removed and not added and not changed:
        kind = "column_removed"
    elif (len(removed) == len(added) == 1 and not changed
          and (removed[0]["meaning"], removed[0]["type"]) == (added[0]["meaning"], added[0]["type"])):
        kind = "column_renamed"
        renamed_to[removed[0]["source_name"]] = added[0]["source_name"]
    elif not removed and not added and all(
        old[name]["type"] == "integer" and new[name]["type"] == "decimal"
        and {**old[name], "type": "decimal"} == new[name]
        for name in changed
    ):
        kind = "type_widened"
    else:
        kind = "other"

    old_id = {renamed_to.get(c["source_name"], c["source_name"]) for c in old.values() if c["part_of_id"]}
    new_id = {c["source_name"] for c in new.values() if c["part_of_id"]}
    required_removed = any(not c["can_be_empty"] for c in removed) and kind != "column_renamed"
    needs_person = kind == "other" or required_removed or old_id != new_id
    return kind, needs_person
