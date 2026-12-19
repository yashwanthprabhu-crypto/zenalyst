"""Builds a version's clean table to the side and swaps it in, all in one transaction."""
from __future__ import annotations

import logging
import time

import psycopg

from app import repository as repo
from app.db import connection
from app.transform import RowTransformer

logger = logging.getLogger("schoolsync.builder")


class BuildFailed(Exception):
    pass


def run_build(job_id: str, tenant: str, dataset: str, version: int) -> None:
    """Run a queued build job. Never raises: the outcome is recorded on the job."""
    started = time.perf_counter()
    try:
        with connection() as conn:
            repo.mark_job(conn, job_id, "running")
            counts = _build(conn, job_id, tenant, dataset, version)
        logger.info("build succeeded", extra={"fields": {
            "job_id": job_id, "dataset": dataset, "version": version, "rows_received": counts[0],
            "rows_loaded": counts[1], "rows_rejected": counts[2],
            "seconds": round(time.perf_counter() - started, 2)}})
    except Exception as exc:  # recorded on the job; the details go to the log, not to the client
        logger.exception("build failed", extra={"fields": {"job_id": job_id, "dataset": dataset, "version": version}})
        message = str(exc) if isinstance(exc, BuildFailed) else "The build failed unexpectedly; see the service log."
        with connection() as conn:
            repo.mark_job(conn, job_id, "failed", error=message)


def _build(conn: psycopg.Connection, job_id: str, tenant: str, dataset: str, version: int) -> tuple[int, int, int]:
    # Derived from a uuid4, never from client data.
    table_name = f"b_{job_id.replace('-', '')}"
    with conn.transaction():
        repo.lock_version_build(conn, tenant, dataset, version)
        saved = repo.get_version(conn, tenant, dataset, version)
        if saved is None:
            raise BuildFailed(f"Version {version} of {dataset} does not exist.")
        columns = saved["columns"]
        repo.create_clean_table(conn, table_name, columns)

        transformer = RowTransformer(columns)
        received = loaded = 0
        rejected_values: list[tuple] = []
        rejected_rows = 0
        # One connection can't stream a cursor and run a COPY at once, so raw rows come from a second one.
        with connection() as reader, reader.transaction():
            reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            raw_rows, raw_max_id = repo.raw_stats(reader, tenant, dataset)
            with repo.copy_clean_rows(conn, table_name, columns) as clean_copy:
                for source_file, source_row, data in repo.iter_raw_rows(reader, tenant, dataset):
                    received += 1
                    outcome = transformer.transform(data)
                    if outcome.values is not None:
                        loaded += 1
                        clean_copy.write_row((source_file, source_row, *outcome.values))
                    else:
                        rejected_rows += 1
                        rejected_values.extend(
                            (job_id, source_file, source_row, item.column, item.value, item.reason)
                            for item in outcome.rejections)
        with repo.copy_rejected_values(conn) as rejected_copy:
            for item in rejected_values:
                rejected_copy.write_row(item)
        repo.finish_clean_table(conn, table_name)
        rejected = rejected_rows
        if received != loaded + rejected:
            raise BuildFailed("Row counts do not add up; the build was rolled back.")

        previous = repo.swap_clean_table(conn, tenant, dataset, version, table_name, job_id, raw_rows, raw_max_id)
        if previous is not None:
            repo.delete_rejected_values(conn, previous["build_job_id"])
            repo.drop_clean_table(conn, previous["table_name"])
        repo.mark_job(conn, job_id, "succeeded", counts=(received, loaded, rejected))
    return received, loaded, rejected
