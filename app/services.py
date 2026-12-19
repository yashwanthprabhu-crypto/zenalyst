"""Use cases, composed from the rules and the repository."""
from __future__ import annotations

import logging
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import psycopg

from app import repository as repo
from app.builder import run_build
from app.checks import decide, failing_data_checks, run_checks
from app.db import connection
from app.domain import MEANINGS, InvalidInput, classify_change, validate_columns
from app.errors import ApiProblem, not_found

logger = logging.getLogger("schoolsync.services")
READ_RETRIES = 3


def _require_dataset(conn: psycopg.Connection, tenant: str, dataset: str) -> None:
    if not repo.dataset_exists(conn, tenant, dataset):
        raise not_found(f"Dataset {dataset!r} has no raw rows for this school group.")


def _require_version(conn: psycopg.Connection, tenant: str, dataset: str, version: int) -> dict[str, Any]:
    saved = repo.get_version(conn, tenant, dataset, version)
    if saved is None:
        raise not_found(f"Version {version} of {dataset!r} was not found.")
    return saved


def _result(suggestion_id: str, dataset: str, decision: str, version: int | None,
            change_type: str | None, checks: list[dict]) -> dict[str, Any]:
    return {"suggestion_id": suggestion_id, "dataset": dataset, "decision": decision, "version": version,
            "change_type": change_type, "checks": checks}


def _check(conn: psycopg.Connection, tenant: str, dataset: str, columns: list[dict]) -> list[dict]:
    with conn.transaction():
        return run_checks(repo.iter_raw_rows(conn, tenant, dataset), columns)


def _save_version(conn: psycopg.Connection, tenant: str, dataset: str,
                  columns: list[dict]) -> tuple[int, str | None]:
    """Save the next version, or return the latest if the design is unchanged. Hold the dataset lock."""
    latest = repo.latest_version(conn, tenant, dataset)
    change_type, _ = classify_change(latest[1] if latest else None, columns)
    if change_type is None:
        return latest[0], None
    version = latest[0] + 1 if latest else 1
    repo.insert_version(conn, tenant, dataset, version, change_type, columns)
    return version, change_type


def submit_suggestion(tenant: str, body: dict[str, Any]) -> dict[str, Any]:
    if body.get("tenant_id") is not None and body["tenant_id"] != tenant:
        raise ApiProblem(422, "invalid_suggestion", "tenant_id in the body does not match the school group in the path.")
    try:
        dataset, columns = validate_columns(body.get("dataset"), body.get("columns"))
    except InvalidInput as exc:
        raise ApiProblem(422, "invalid_suggestion", str(exc)) from exc

    suggestion_id = str(uuid.uuid4())
    with connection() as conn:
        _require_dataset(conn, tenant, dataset)
        checks = _check(conn, tenant, dataset, columns)
        with conn.transaction():
            repo.lock_dataset(conn, tenant, dataset)
            latest = repo.latest_version(conn, tenant, dataset)
            change_type, needs_person = classify_change(latest[1] if latest else None, columns)
            decision = decide(checks, needs_person)
            version = None
            if decision == "approved":
                version, change_type = _save_version(conn, tenant, dataset, columns)
            result = _result(suggestion_id, dataset, decision, version, change_type, checks)
            repo.insert_suggestion(conn, suggestion_id, tenant, dataset, columns, result)
    logger.info("suggestion checked", extra={"fields": {
        "suggestion_id": suggestion_id, "dataset": dataset, "decision": decision, "version": version}})
    return result


def get_suggestion(tenant: str, suggestion_id: str) -> dict[str, Any]:
    with connection() as conn:
        row = repo.get_suggestion(conn, tenant, suggestion_id)
    if row is None:
        raise not_found(f"Suggestion {suggestion_id} was not found.")
    return row[2]


OVERRIDABLE = {"meaning", "type", "format", "can_be_empty", "part_of_id", "empty_values"}


def _merge_overrides(columns: list[dict], overrides: Any) -> list[dict]:
    if overrides is None:
        return columns
    if not isinstance(overrides, list):
        raise InvalidInput("columns must be an array of column changes")
    merged = {c["source_name"]: dict(c) for c in columns}
    for index, override in enumerate(overrides):
        if not isinstance(override, dict) or not isinstance(override.get("source_name"), str):
            raise InvalidInput(f"columns[{index}] must be an object with a source_name")
        target = merged.get(override["source_name"])
        if target is None:
            raise InvalidInput(f"columns[{index}]: {override['source_name']!r} is not a column of this suggestion")
        target.update({k: v for k, v in override.items() if k in OVERRIDABLE})
    return list(merged.values())


def approve_suggestion(tenant: str, suggestion_id: str, body: dict[str, Any]) -> dict[str, Any]:
    approved_by = body.get("approved_by")
    if approved_by is not None and not isinstance(approved_by, str):
        raise ApiProblem(422, "invalid_approval", "approved_by must be a string.")
    with connection() as conn:
        row = repo.get_suggestion(conn, tenant, suggestion_id)
        if row is None:
            raise not_found(f"Suggestion {suggestion_id} was not found.")
        dataset, original, previous = row
        if previous["decision"] == "approved":
            raise ApiProblem(409, "already_approved", "This suggestion is already approved; nothing to do.")
        if previous["decision"] == "rejected":
            raise ApiProblem(409, "rejected_suggestion",
                             "A rejected suggestion names a column that isn't in the data. Submit a corrected suggestion.")
        try:
            _, columns = validate_columns(dataset, _merge_overrides(original, body.get("columns")))
        except InvalidInput as exc:
            raise ApiProblem(422, "invalid_approval", str(exc)) from exc

        checks = _check(conn, tenant, dataset, columns)
        failing = failing_data_checks(checks)
        if failing:
            latest = repo.latest_version(conn, tenant, dataset)
            change_type, _ = classify_change(latest[1] if latest else None, columns)
            names = ", ".join(f"{c['check']}" + (f" on {c['column']}" if c["column"] else "") for c in failing)
            raise ApiProblem(409, "checks_failed", f"Data checks still fail after your changes: {names}.",
                             _result(suggestion_id, dataset, "needs_review", None, change_type, checks))

        with conn.transaction():
            current = repo.get_suggestion(conn, tenant, suggestion_id, for_update=True)
            if current[2]["decision"] == "approved":
                raise ApiProblem(409, "already_approved", "This suggestion is already approved; nothing to do.")
            repo.lock_dataset(conn, tenant, dataset)
            version, change_type = _save_version(conn, tenant, dataset, columns)
            result = _result(suggestion_id, dataset, "approved", version, change_type, checks)
            repo.update_suggestion(conn, tenant, suggestion_id, columns, result, approved_by)
    logger.info("suggestion approved", extra={"fields": {
        "suggestion_id": suggestion_id, "dataset": dataset, "version": version, "approved_by": approved_by}})
    return result


def list_versions(tenant: str, dataset: str) -> dict[str, Any]:
    with connection() as conn:
        _require_dataset(conn, tenant, dataset)
        rows = repo.list_versions(conn, tenant, dataset)
    return {"dataset": dataset, "versions": [
        {"version": v, "change_type": c, "created_at": created.isoformat()} for v, c, created in rows]}


def get_version(tenant: str, dataset: str, version: int) -> dict[str, Any]:
    with connection() as conn:
        _require_dataset(conn, tenant, dataset)
        saved = _require_version(conn, tenant, dataset, version)
    return {"dataset": dataset, "version": version, "change_type": saved["change_type"],
            "columns": saved["columns"], "created_at": saved["created_at"].isoformat()}


def queue_build(tenant: str, dataset: str, version: int) -> str:
    with connection() as conn:
        _require_dataset(conn, tenant, dataset)
        _require_version(conn, tenant, dataset, version)
        return repo.create_job(conn, tenant, dataset, version)


def get_job(tenant: str, job_id: str) -> dict[str, Any]:
    with connection() as conn:
        job = repo.get_job(conn, tenant, job_id)
    if job is None:
        raise not_found(f"Build job {job_id} was not found.")
    return job


def _resolve_built(conn: psycopg.Connection, tenant: str, dataset: str,
                   requested: int | None) -> tuple[int, list[dict], dict[str, Any]]:
    """Requested version, else the active one, else the highest built."""
    version = requested
    if version is None:
        active = repo.get_active(conn, tenant, dataset)
        version = active[0] if active else repo.latest_built_version(conn, tenant, dataset)
        if version is None:
            raise ApiProblem(409, "not_built", f"{dataset!r} has no completed build yet. Start one with POST builds.")
    saved = _require_version(conn, tenant, dataset, version)
    table = repo.get_clean_table(conn, tenant, dataset, version)
    if table is None:
        raise ApiProblem(409, "not_built",
                         f"Version {version} of {dataset!r} has no completed build. Start one with POST builds.")
    return version, saved["columns"], table


def _with_retry(read):
    """A rebuild may drop the table a reader just looked up; look it up again."""
    for attempt in range(READ_RETRIES):
        try:
            return read()
        except psycopg.errors.UndefinedTable:
            if attempt == READ_RETRIES - 1:
                raise


def _json_value(value: Any) -> Any:
    """FastAPI would send Decimal as a string; the contract wants numbers."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (date,)):
        return value.isoformat()
    return value


def read_rows(tenant: str, dataset: str, version: int | None, limit: int,
              cursor: tuple[int, str, int] | None) -> dict[str, Any]:
    if cursor is not None:
        if version is not None and version != cursor[0]:
            raise ApiProblem(422, "invalid_cursor", "This cursor belongs to another version; drop it or the version.")
        version = cursor[0]  # every page of one listing comes from the same version

    def read() -> dict[str, Any]:
        with connection() as conn:
            _require_dataset(conn, tenant, dataset)
            chosen, columns, table = _resolve_built(conn, tenant, dataset, version)
            page = repo.read_clean_page(conn, table["table_name"], columns,
                                        cursor[1:] if cursor else None, limit + 1)
        more = len(page) > limit
        page = page[:limit]
        names = [c["meaning"] for c in columns]
        rows = [{"source_file": r[0], "source_row": r[1], **{n: _json_value(v) for n, v in zip(names, r[2:])}}
                for r in page]
        next_cursor = [chosen, page[-1][0], page[-1][1]] if more else None
        return {"dataset": dataset, "version": chosen, "rows": rows, "next_cursor": next_cursor}

    return _with_retry(read)


def read_rejected(tenant: str, dataset: str, version: int, limit: int,
                  cursor: tuple[str, int, int] | None) -> dict[str, Any]:
    with connection() as conn:
        _require_dataset(conn, tenant, dataset)
        _, _, table = _resolve_built(conn, tenant, dataset, version)
        page = repo.read_rejected_page(conn, table["build_job_id"], cursor, limit + 1)
    more = len(page) > limit
    page = page[:limit]
    items = [{"source_file": f, "source_row": r, "column": c, "value": v, "reason": reason}
             for f, r, _, c, v, reason in page]
    next_cursor = list(page[-1][:3]) if more else None
    return {"dataset": dataset, "version": version, "items": items, "next_cursor": next_cursor}


def check_join(tenant: str, left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    def read() -> dict[str, Any]:
        with connection() as conn:
            sides = []
            for name, side in (("left", left), ("right", right)):
                dataset, meaning = side["dataset"], side["column"]
                _require_dataset(conn, tenant, dataset)
                version, columns, table = _resolve_built(conn, tenant, dataset, side.get("version"))
                column = next((c for c in columns if c["meaning"] == meaning), None)
                if column is None or meaning not in MEANINGS:
                    raise ApiProblem(422, "unknown_column",
                                     f"{name}: version {version} of {dataset!r} has no column with meaning {meaning!r}.")
                sides.append((table["table_name"], meaning, column["type"]))
            if sides[0][2] != sides[1][2]:
                raise ApiProblem(422, "type_mismatch",
                                 f"Can't join {sides[0][2]} to {sides[1][2]}: the two columns must have the same type.")
            return repo.join_stats(conn, sides[0][:2], sides[1][:2])

    left_rows, right_rows, left_filled, left_distinct, right_filled, right_distinct, matched, double = \
        _with_retry(read)
    left_unique, right_unique = left_filled == left_distinct, right_filled == right_distinct
    match_rate = matched / left_filled if left_filled else 0.0
    kind = {(True, True): "one_to_one", (False, True): "many_to_one",
            (True, False): "one_to_many", (False, False): "many_to_many"}[(left_unique, right_unique)]
    return {
        "left_rows": left_rows, "right_rows": right_rows, "left_unique": left_unique, "right_unique": right_unique,
        "match_rate": match_rate, "kind": kind, "double_counts": bool(double),
        "decision": "safe" if not double and match_rate >= 0.95 else "unsafe",
    }


def _build_now(tenant: str, dataset: str, version: int) -> None:
    with connection() as conn:
        job_id = repo.create_job(conn, tenant, dataset, version)
    run_build(job_id, tenant, dataset, version)
    with connection() as conn:
        job = repo.get_job(conn, tenant, job_id)
    if job["status"] != "succeeded":
        raise ApiProblem(409, "build_failed", f"Version {version} could not be built: {job['error']}")


def _is_current(conn: psycopg.Connection, tenant: str, dataset: str, version: int) -> bool:
    table = repo.get_clean_table(conn, tenant, dataset, version)
    if table is None:
        return False
    return (table["raw_rows"], table["raw_max_id"]) == tuple(repo.raw_stats(conn, tenant, dataset))


def activate(tenant: str, dataset: str, version: int) -> dict[str, Any]:
    with connection() as conn:
        _require_dataset(conn, tenant, dataset)
        _require_version(conn, tenant, dataset, version)
        active = repo.get_active(conn, tenant, dataset)
        if active and active[0] == version:
            return {"dataset": dataset, "active_version": version}
        current = _is_current(conn, tenant, dataset, version)

    if not current:
        _build_now(tenant, dataset, version)

    with connection() as conn:
        with conn.transaction():
            repo.lock_dataset(conn, tenant, dataset)
            active = repo.get_active(conn, tenant, dataset, for_update=True)
            if active and active[0] == version:
                return {"dataset": dataset, "active_version": version}
            new_table = repo.get_clean_table(conn, tenant, dataset, version)
            if active is not None:
                old_table = repo.get_clean_table(conn, tenant, dataset, active[0])
                if old_table is not None:
                    _verify_no_loss(conn, tenant, dataset, active[0], old_table, version, new_table)
            repo.set_active(conn, tenant, dataset, version, active[0] if active else None)
    logger.info("version activated", extra={"fields": {"dataset": dataset, "version": version}})
    return {"dataset": dataset, "active_version": version}


def _verify_no_loss(conn: psycopg.Connection, tenant: str, dataset: str, old_version: int,
                    old_table: dict, new_version: int, new_table: dict) -> None:
    lost = repo.rows_lost(conn, old_table["table_name"], new_table["table_name"])
    if lost:
        raise ApiProblem(409, "would_lose_rows",
                         f"Version {new_version} does not load {lost} row(s) that active version {old_version} loads. "
                         f"See GET rejected?version={new_version}.")
    old_cols = {c["meaning"]: c for c in _require_version(conn, tenant, dataset, old_version)["columns"]}
    new_cols = {c["meaning"]: c for c in _require_version(conn, tenant, dataset, new_version)["columns"]}
    numeric = ("integer", "decimal")
    for meaning, old_col in old_cols.items():
        new_col = new_cols.get(meaning)
        if old_col["type"] in numeric and new_col is not None and new_col["type"] in numeric:
            old_sum, new_sum, changed = repo.paired_totals(
                conn, old_table["table_name"], new_table["table_name"], meaning)
            if Decimal(old_sum) != Decimal(new_sum) or changed:
                raise ApiProblem(409, "totals_changed",
                                 f"{meaning!r} differs in {changed} row(s) loaded by both versions "
                                 f"(total {old_sum} -> {new_sum}), so per-student totals would change.")


def rollback(tenant: str, dataset: str, version: int) -> dict[str, Any]:
    with connection() as conn:
        _require_dataset(conn, tenant, dataset)
        _require_version(conn, tenant, dataset, version)
        with conn.transaction():
            repo.lock_dataset(conn, tenant, dataset)
            active = repo.get_active(conn, tenant, dataset, for_update=True)
            if active is None or active[0] != version:
                raise ApiProblem(409, "not_active", f"Version {version} is not the active version, so it can't be rolled back.")
            previous = active[1]
            if previous is None:
                raise ApiProblem(409, "no_previous_version", "There is no earlier active version to go back to.")
            if repo.get_clean_table(conn, tenant, dataset, previous) is None:
                raise ApiProblem(409, "not_built", f"Version {previous} has no completed build to go back to.")
            repo.set_active(conn, tenant, dataset, previous, None)
    logger.info("version rolled back", extra={"fields": {"dataset": dataset, "from": version, "to": previous}})
    return {"dataset": dataset, "active_version": previous}
