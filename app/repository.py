"""All SQL. Values are always parameters; identifiers always go through sql.Identifier."""
from __future__ import annotations

import uuid
from typing import Any, Iterator

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

CLEAN_SCHEMA = "clean"
SQL_TYPES = {"text": "text", "integer": "bigint", "decimal": "numeric", "date": "date", "boolean": "boolean"}
RAW_FETCH_SIZE = 10_000


def lock_dataset(conn: psycopg.Connection, tenant: str, dataset: str) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", (tenant, dataset))


def lock_version_build(conn: psycopg.Connection, tenant: str, dataset: str, version: int) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s), %s)", (f"build:{tenant}:{dataset}", version))


def dataset_exists(conn: psycopg.Connection, tenant: str, dataset: str) -> bool:
    return conn.execute(
        "SELECT EXISTS (SELECT 1 FROM raw_records WHERE tenant_id = %s AND dataset = %s)", (tenant, dataset)
    ).fetchone()[0]


def raw_stats(conn: psycopg.Connection, tenant: str, dataset: str) -> tuple[int, int | None]:
    return conn.execute(
        "SELECT count(*), max(id) FROM raw_records WHERE tenant_id = %s AND dataset = %s", (tenant, dataset)
    ).fetchone()


def iter_raw_rows(conn: psycopg.Connection, tenant: str, dataset: str) -> Iterator[tuple[str, int, dict]]:
    """Server-side cursor over raw rows in source order. Call inside a transaction."""
    with conn.cursor(name=f"raw_{uuid.uuid4().hex}") as cur:
        cur.itersize = RAW_FETCH_SIZE
        cur.execute(
            "SELECT source_file, source_row, row_data FROM raw_records "
            "WHERE tenant_id = %s AND dataset = %s ORDER BY source_file, source_row, id",
            (tenant, dataset),
        )
        yield from cur


def latest_version(conn: psycopg.Connection, tenant: str, dataset: str) -> tuple[int, list[dict]] | None:
    return conn.execute(
        "SELECT version, columns FROM schema_versions WHERE tenant_id = %s AND dataset = %s "
        "ORDER BY version DESC LIMIT 1",
        (tenant, dataset),
    ).fetchone()


def get_version(conn: psycopg.Connection, tenant: str, dataset: str, version: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT version, change_type, columns, created_at FROM schema_versions "
        "WHERE tenant_id = %s AND dataset = %s AND version = %s",
        (tenant, dataset, version),
    ).fetchone()
    if row is None:
        return None
    return {"version": row[0], "change_type": row[1], "columns": row[2], "created_at": row[3]}


def list_versions(conn: psycopg.Connection, tenant: str, dataset: str) -> list[tuple[int, str, Any]]:
    return conn.execute(
        "SELECT version, change_type, created_at FROM schema_versions "
        "WHERE tenant_id = %s AND dataset = %s ORDER BY version",
        (tenant, dataset),
    ).fetchall()


def insert_version(conn: psycopg.Connection, tenant: str, dataset: str, version: int,
                   change_type: str, columns: list[dict]) -> None:
    conn.execute(
        "INSERT INTO schema_versions (tenant_id, dataset, version, change_type, columns) "
        "VALUES (%s, %s, %s, %s, %s)",
        (tenant, dataset, version, change_type, Jsonb(columns)),
    )


def insert_suggestion(conn: psycopg.Connection, suggestion_id: str, tenant: str, dataset: str,
                      columns: list[dict], result: dict) -> None:
    conn.execute(
        "INSERT INTO suggestions (suggestion_id, tenant_id, dataset, columns, result) VALUES (%s, %s, %s, %s, %s)",
        (suggestion_id, tenant, dataset, Jsonb(columns), Jsonb(result)),
    )


def get_suggestion(conn: psycopg.Connection, tenant: str, suggestion_id: str,
                   for_update: bool = False) -> tuple[str, list[dict], dict] | None:
    try:
        uuid.UUID(suggestion_id)
    except ValueError:
        return None
    query = "SELECT dataset, columns, result FROM suggestions WHERE tenant_id = %s AND suggestion_id = %s"
    return conn.execute(query + (" FOR UPDATE" if for_update else ""), (tenant, suggestion_id)).fetchone()


def update_suggestion(conn: psycopg.Connection, tenant: str, suggestion_id: str, columns: list[dict],
                      result: dict, approved_by: str | None) -> None:
    conn.execute(
        "UPDATE suggestions SET columns = %s, result = %s, approved_by = %s, updated_at = now() "
        "WHERE tenant_id = %s AND suggestion_id = %s",
        (Jsonb(columns), Jsonb(result), approved_by, tenant, suggestion_id),
    )


def create_job(conn: psycopg.Connection, tenant: str, dataset: str, version: int) -> str:
    job_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO build_jobs (job_id, tenant_id, dataset, version, status) VALUES (%s, %s, %s, %s, 'queued')",
        (job_id, tenant, dataset, version),
    )
    return job_id


def get_job(conn: psycopg.Connection, tenant: str, job_id: str) -> dict[str, Any] | None:
    try:
        uuid.UUID(job_id)
    except ValueError:
        return None
    row = conn.execute(
        "SELECT job_id::text, dataset, version, status, rows_received, rows_loaded, rows_rejected, error "
        "FROM build_jobs WHERE tenant_id = %s AND job_id = %s",
        (tenant, job_id),
    ).fetchone()
    if row is None:
        return None
    keys = ("job_id", "dataset", "version", "status", "rows_received", "rows_loaded", "rows_rejected", "error")
    return dict(zip(keys, row))


def mark_job(conn: psycopg.Connection, job_id: str, status: str, *, counts: tuple[int, int, int] | None = None,
             error: str | None = None) -> None:
    received, loaded, rejected = counts or (None, None, None)
    conn.execute(
        "UPDATE build_jobs SET status = %s, rows_received = coalesce(%s, rows_received), "
        "rows_loaded = coalesce(%s, rows_loaded), rows_rejected = coalesce(%s, rows_rejected), error = %s, "
        "started_at = CASE WHEN %s = 'running' THEN now() ELSE started_at END, "
        "finished_at = CASE WHEN %s IN ('succeeded', 'failed') THEN now() ELSE finished_at END "
        "WHERE job_id = %s",
        (status, received, loaded, rejected, error, status, status, job_id),
    )


def clean_table_ident(table_name: str) -> sql.Composed:
    return sql.Identifier(CLEAN_SCHEMA, table_name)


def create_clean_table(conn: psycopg.Connection, table_name: str, columns: list[dict]) -> None:
    fields = [sql.SQL("source_file text NOT NULL"), sql.SQL("source_row integer NOT NULL")]
    fields += [sql.SQL("{} {}").format(sql.Identifier(c["meaning"]), sql.SQL(SQL_TYPES[c["type"]]))
               for c in columns]
    conn.execute(sql.SQL("CREATE TABLE {} ({})").format(clean_table_ident(table_name), sql.SQL(", ").join(fields)))


def copy_clean_rows(conn: psycopg.Connection, table_name: str, columns: list[dict]) -> psycopg.Copy:
    names = [sql.Identifier("source_file"), sql.Identifier("source_row")]
    names += [sql.Identifier(c["meaning"]) for c in columns]
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(clean_table_ident(table_name), sql.SQL(", ").join(names))
    return conn.cursor().copy(statement)


def copy_rejected_values(conn: psycopg.Connection) -> psycopg.Copy:
    return conn.cursor().copy(
        "COPY rejected_values (build_job_id, source_file, source_row, column_name, value, reason) FROM STDIN"
    )


def finish_clean_table(conn: psycopg.Connection, table_name: str) -> None:
    ident = clean_table_ident(table_name)
    conn.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY (source_file, source_row)").format(ident))
    conn.execute(sql.SQL("ANALYZE {}").format(ident))


def drop_clean_table(conn: psycopg.Connection, table_name: str) -> None:
    conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(clean_table_ident(table_name)))


def get_clean_table(conn: psycopg.Connection, tenant: str, dataset: str, version: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT table_name, build_job_id::text, raw_rows, raw_max_id FROM clean_tables "
        "WHERE tenant_id = %s AND dataset = %s AND version = %s",
        (tenant, dataset, version),
    ).fetchone()
    if row is None:
        return None
    return {"table_name": row[0], "build_job_id": row[1], "raw_rows": row[2], "raw_max_id": row[3]}


def swap_clean_table(conn: psycopg.Connection, tenant: str, dataset: str, version: int, table_name: str,
                     job_id: str, raw_rows: int, raw_max_id: int | None) -> dict[str, Any] | None:
    """Point the version at its new table and return the previous entry."""
    previous = get_clean_table(conn, tenant, dataset, version)
    conn.execute(
        """
        INSERT INTO clean_tables (tenant_id, dataset, version, table_name, build_job_id, raw_rows, raw_max_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (tenant_id, dataset, version) DO UPDATE SET
            table_name = EXCLUDED.table_name, build_job_id = EXCLUDED.build_job_id,
            raw_rows = EXCLUDED.raw_rows, raw_max_id = EXCLUDED.raw_max_id, built_at = now()
        """,
        (tenant, dataset, version, table_name, job_id, raw_rows, raw_max_id),
    )
    return previous


def delete_rejected_values(conn: psycopg.Connection, job_id: str) -> None:
    conn.execute("DELETE FROM rejected_values WHERE build_job_id = %s", (job_id,))


def latest_built_version(conn: psycopg.Connection, tenant: str, dataset: str) -> int | None:
    row = conn.execute(
        "SELECT max(version) FROM clean_tables WHERE tenant_id = %s AND dataset = %s", (tenant, dataset)
    ).fetchone()
    return row[0]


def read_clean_page(conn: psycopg.Connection, table_name: str, columns: list[dict],
                    after: tuple[str, int] | None, limit: int) -> list[tuple]:
    fields = sql.SQL(", ").join(
        [sql.Identifier("source_file"), sql.Identifier("source_row")] + [sql.Identifier(c["meaning"]) for c in columns]
    )
    where = sql.SQL("WHERE (source_file, source_row) > (%s, %s) ") if after else sql.SQL("")
    query = sql.SQL("SELECT {} FROM {} {}ORDER BY source_file, source_row LIMIT %s").format(
        fields, clean_table_ident(table_name), where)
    return conn.execute(query, (*after, limit) if after else (limit,)).fetchall()


def read_rejected_page(conn: psycopg.Connection, job_id: str, after: tuple[str, int, int] | None,
                       limit: int) -> list[tuple]:
    query = sql.SQL("SELECT source_file, source_row, id, column_name, value, reason "
                    "FROM rejected_values WHERE build_job_id = %s ")
    if after:
        query += sql.SQL("AND (source_file, source_row, id) > (%s, %s, %s) ")
    query += sql.SQL("ORDER BY source_file, source_row, id LIMIT %s")
    return conn.execute(query, (job_id, *after, limit) if after else (job_id, limit)).fetchall()


def join_stats(conn: psycopg.Connection, left: tuple[str, str], right: tuple[str, str]) -> tuple:
    """Each side is (table_name, meaning). Empty values are NULL and never match."""
    query = sql.SQL("""
        WITH l AS (SELECT {lc} AS v FROM {lt}),
             r AS (SELECT {rc} AS v FROM {rt}),
             r_counts AS (SELECT v, count(*) AS n FROM r WHERE v IS NOT NULL GROUP BY v)
        SELECT
            (SELECT count(*) FROM l),
            (SELECT count(*) FROM r),
            (SELECT count(*) FROM l WHERE v IS NOT NULL),
            (SELECT count(DISTINCT v) FROM l WHERE v IS NOT NULL),
            (SELECT count(*) FROM r WHERE v IS NOT NULL),
            (SELECT count(*) FROM r_counts),
            (SELECT count(*) FROM l JOIN r_counts USING (v)),
            EXISTS (SELECT 1 FROM l JOIN r_counts USING (v) WHERE r_counts.n > 1)
    """).format(lc=sql.Identifier(left[1]), lt=clean_table_ident(left[0]),
                rc=sql.Identifier(right[1]), rt=clean_table_ident(right[0]))
    return conn.execute(query).fetchone()


def get_active(conn: psycopg.Connection, tenant: str, dataset: str, for_update: bool = False) -> tuple | None:
    query = "SELECT version, previous_version FROM active_versions WHERE tenant_id = %s AND dataset = %s"
    return conn.execute(query + (" FOR UPDATE" if for_update else ""), (tenant, dataset)).fetchone()


def set_active(conn: psycopg.Connection, tenant: str, dataset: str, version: int, previous: int | None) -> None:
    conn.execute(
        """
        INSERT INTO active_versions (tenant_id, dataset, version, previous_version) VALUES (%s, %s, %s, %s)
        ON CONFLICT (tenant_id, dataset) DO UPDATE SET
            version = EXCLUDED.version, previous_version = EXCLUDED.previous_version, updated_at = now()
        """,
        (tenant, dataset, version, previous),
    )


def rows_lost(conn: psycopg.Connection, old_table: str, new_table: str) -> int:
    return conn.execute(sql.SQL(
        "SELECT count(*) FROM {} o WHERE NOT EXISTS "
        "(SELECT 1 FROM {} n WHERE n.source_file = o.source_file AND n.source_row = o.source_row)"
    ).format(clean_table_ident(old_table), clean_table_ident(new_table))).fetchone()[0]


def paired_totals(conn: psycopg.Connection, old_table: str, new_table: str, meaning: str) -> tuple:
    """Sums over rows loaded by both tables, and how many of those rows differ (78 equals 78.0)."""
    col = sql.Identifier(meaning)
    return conn.execute(sql.SQL(
        "SELECT coalesce(sum(o.{c}), 0)::numeric, coalesce(sum(n.{c}), 0)::numeric, "
        "count(*) FILTER (WHERE o.{c}::numeric IS DISTINCT FROM n.{c}::numeric) "
        "FROM {o} o JOIN {n} n USING (source_file, source_row)"
    ).format(c=col, o=clean_table_ident(old_table), n=clean_table_ident(new_table))).fetchone()
