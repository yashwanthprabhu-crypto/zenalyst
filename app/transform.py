"""Turns one raw row into typed values or a list of rejections."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.domain import CannotConvert, cast_value, is_empty

CANNOT_CONVERT = "cannot_convert"
EMPTY_NOT_ALLOWED = "empty_not_allowed"
DUPLICATE_ID = "duplicate_id"


@dataclass(frozen=True)
class Rejection:
    column: str | None
    value: str | None
    reason: str


@dataclass
class Outcome:
    values: tuple[Any, ...] | None
    rejections: list[Rejection] = field(default_factory=list)


class RowTransformer:
    """Remembers IDs, so feed rows in source order."""

    def __init__(self, columns: list[dict[str, Any]]):
        self.columns = columns
        self.id_positions = [i for i, c in enumerate(columns) if c["part_of_id"]]
        self._seen_ids: set[tuple[str, ...]] = set()

    def transform(self, data: dict[str, Any]) -> Outcome:
        values: list[Any] = []
        rejections: list[Rejection] = []
        for column in self.columns:
            raw = data.get(column["source_name"])
            if is_empty(raw, column):
                values.append(None)
                if not column["can_be_empty"] or column["part_of_id"]:
                    rejections.append(Rejection(column["source_name"], None if raw is None else str(raw),
                                                EMPTY_NOT_ALLOWED))
                continue
            try:
                values.append(cast_value(raw, column))
            except CannotConvert:
                values.append(None)
                rejections.append(Rejection(column["source_name"], str(raw), CANNOT_CONVERT))
        if rejections:
            rejections.sort(key=lambda r: r.column or "")
            return Outcome(None, rejections)
        if self.id_positions:
            key = tuple(str(data.get(self.columns[i]["source_name"])).strip() for i in self.id_positions)
            if key in self._seen_ids:
                return Outcome(None, [Rejection(None, None, DUPLICATE_ID)])
            self._seen_ids.add(key)
        return Outcome(tuple(values))
