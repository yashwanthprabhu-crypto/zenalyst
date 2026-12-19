# ADR 0001: Checking, versioning and building clean tables

**Context.** Raw rows arrive as JSONB in `raw_records`. AI-suggested designs must be checked, saved as
immutable versions, and turned into typed tables that dashboards trust. Names come from client files and
are hostile. Stack: Python, FastAPI, one PostgreSQL 16, nothing else.

## Decisions

1. **Pure rules, one casting function.** `domain.cast_value` is used by both the checks and the builds,
   so a value that passed a check can't fail the build for another reason. The rules are unit-tested
   without a database.
2. **One real typed table per built version, named by us.** A build creates `clean.b_<job uuid>` with SQL
   types from the design. Columns are named by `meaning` (a fixed list) and always quoted with
   `sql.Identifier`. Source column names are only JSON keys or bound parameters, so
   `marks; DROP TABLE raw_records` is just a string. The `clean_tables` registry maps
   (tenant, dataset, version) to a table, so versions sit side by side.
3. **Build to the side, swap in one transaction.** `COPY` into the new table. Then, in the same
   transaction: add the key, repoint the registry, drop the old table. Readers see the previous build
   until commit; a failed build leaves nothing. A reader that hits a just-dropped table looks the name
   up again and retries.
4. **Cast in Python, load with `COPY`.** Casting in SQL would duplicate the rules in PL/pgSQL. Python
   plus `COPY` builds 250k rows in about 6 s.
5. **Versions are immutable in the database.** A trigger rejects UPDATE/DELETE on `schema_versions`.
   Numbers are assigned under a per-dataset advisory lock, in the transaction that saves the suggestion.
6. **Tenant isolation in one dependency.** `current_tenant` applies to the whole router: 401 for an
   unknown key, 404 (never 403) for another group's path. Every query filters by the authenticated id.
7. **Builds run in-process** (`BackgroundTasks`, with state in `build_jobs`). *Production:* separate
   workers claiming jobs with `SELECT … FOR UPDATE SKIP LOCKED`, so builds survive restarts and scale
   apart from the API.
8. **Activation flips a one-row pointer.** `active_versions` is the stable place readers resolve. The
   target is built first if it's missing or stale. Activation is refused if a row the active version
   loads would be dropped, or if any shared numeric column changes value on any row both versions load
   (so every student's total stays the same; `78` equals `78.0`). Row cursors carry their version, so
   paging never mixes versions.

## Rejected

- **One shared JSONB `clean_rows` table:** untyped, joins compare text, and rebuilds churn one hot table.
- **Readable table names** (`tenant__dataset__v2`): can pass the 63-byte limit and put client text into DDL.
- **A view as the current pointer:** swapping it needs DROP/CREATE, whose locks stall readers.
- **Alembic:** numbered SQL files and a small runner (advisory lock, one transaction per file) are enough here.

## At 50 groups and 10× the data

Builds stream, so memory stays flat apart from the rejected-values buffer. 2.5M rows take about a minute.
Next steps: outside workers (decision 7), partitioning `raw_records` by tenant, and computing the check
aggregates in SQL. Clean tables are already per tenant, so moving a large group to its own schema only
changes the registry.
