# SchoolSync: schema registry and clean-table service

Schools send their data in their own shapes, and an AI model guesses what each column means. This service
is the safety layer: it **checks** each guess against the real rows, **saves** approved designs as
immutable versions, **builds** typed clean tables from them, and says whether two tables can be
**joined** without double-counting. The API contract is [`openapi.yaml`](openapi.yaml); design choices
are in [`docs/adr/0001-architecture.md`](docs/adr/0001-architecture.md).

## Run it

You need Python 3.11+, PostgreSQL 16 and `make`. No Docker.

```sh
cp .env.example .env          # then edit DATABASE_URL / TEST_DATABASE_URL if yours differ
createdb schoolsync           # and createdb schoolsync_test for the database tests
make setup migrate seed run   # the API is now on http://localhost:8000
```

In a second terminal, with the service running:

```sh
make test                     # unit tests, database tests, then the public tests against the service
```

| Target | What it does |
| --- | --- |
| `make setup` | creates `.venv` and installs `requirements.txt` |
| `make migrate` | applies the SQL files in `app/migrations` that haven't run yet (safe to repeat) |
| `make seed` / `make seed-term2` | loads the term 1 / term 2 raw rows with `seed/load_seed.py` |
| `make run` | starts the API with JSON logs on stdout |
| `make test-unit` | the rules as plain functions; no database needed |
| `make test-db` | the whole service in-process against `TEST_DATABASE_URL` (**wiped first**) |
| `make test-public` | the provided tests against `BASE_URL` (term 2 tests run after `make seed-term2`) |

Without `make` (e.g. plain Windows): run the commands from the [Makefile](Makefile) directly, such as
`.venv\Scripts\python -m app.migrate`. `.env` is read by the app, the migrator and the tests;
`seed/load_seed.py` reads only the process environment, so set `DATABASE_URL` in your shell for it.

### Settings

| Variable | Used by | Default |
| --- | --- | --- |
| `DATABASE_URL` | service, migrations, seed, public tests | required |
| `TEST_DATABASE_URL` | `make test-db`; must be a different, throwaway database | tests skip if unset |
| `BASE_URL` | public tests | `http://localhost:8000` |
| `TENANTS_FILE` | API key → school group map | `seed/tenants.json` |
| `DB_POOL_MAX_SIZE`, `LOG_LEVEL` | service | `10`, `INFO` |

## Try it

```sh
KEY='X-Api-Key: gv_live_7f3a9c51e2'; API=http://localhost:8000/v1/tenants/green_valley
curl -s -H "$KEY" -H 'Content-Type: application/json' -d @suggestions/term_1/green_valley_attendance.json $API/suggestions
curl -s -H "$KEY" -H 'Content-Type: application/json' -d '{"version": 1}' $API/datasets/attendance/builds
curl -s -H "$KEY" "$API/jobs/<job_id>"
curl -s -H "$KEY" "$API/datasets/attendance/rows?limit=3"
```

## How the code is laid out

```
app/
  api.py          HTTP: routes, request parsing, cursors. No SQL, no rules.
  tenancy.py      the one place that maps X-Api-Key to a school group (401 / 404)
  services.py     one function per use case: suggest, approve, build, read, join, activate, rollback
  domain.py       rules: validating a design, empty values, casting, change types      (pure)
  checks.py       rules 1-6: checking a suggestion against rows                         (pure)
  transform.py    rules 11-12: one raw row -> typed values or rejections                (pure)
  repository.py   every SQL statement; identifiers via psycopg.sql.Identifier, values as parameters
  builder.py      the build job: stream, COPY into a new table on the side, swap
  db.py, config.py, errors.py, logs.py   pool, settings, problem+json, JSON logs with request id + tenant
  migrations/     numbered SQL files, applied by app/migrate.py
tests/
  unit/           every rule, including the cases that must fail (no database)
  integration/    the service against real PostgreSQL: flows, hostile names, isolation, swaps, activation
  public/         provided; unchanged
```

**A request's path:** `api.py` parses it → `tenancy.current_tenant` authenticates it (applied to the whole
router, so no route can skip it) → `services.py` runs the use case, calling the pure rules and
`repository.py` → errors become `application/problem+json` in `errors.py`.

**Checking a suggestion** streams the dataset's raw rows once (server-side cursor, in source order) through
`checks.run_checks`, then decides under a per-dataset advisory lock: `rejected` if a column is in no row,
`needs_review` if any check fails or the change from the latest version needs a person, else `approved`,
in which case the version is saved in the same transaction as the suggestion. The same design twice
returns the existing version.

**Building** creates `clean.b_<job id>`, a real typed table (`bigint`, `numeric`, `date`, `boolean`,
`text`; columns named by `meaning`), streams the raw rows through `transform.RowTransformer`, and loads
them with `COPY`. Rejected values are copied to `rejected_values`. In the same transaction it adds the
primary key, repoints `clean_tables` at the new table, and drops the previous build. Readers see the old
build until the commit, and a failed build leaves nothing behind. Green Valley's 250,000 attendance rows
build in about 6 seconds on a laptop.

**Versions** can't be changed: a database trigger rejects any `UPDATE`/`DELETE` on `schema_versions`.

## Logs and errors

Every log line is one JSON object with `request_id` and `tenant`. Every response carries an
`X-Request-Id` header, and an incoming one is kept if it looks sane. Errors are RFC 9457 problems whose
`type` ends in a short code (`not_built`, `checks_failed`, `would_lose_rows`, ...) and whose `detail` says
what to do next. Stack traces go to the log, never to the response.
