# SchoolSync schema registry and clean-table service

## What this does

This PR implements every endpoint in `openapi.yaml`, including the bonus activate and rollback endpoints:

- **Suggestions** are checked against the raw rows: casting, leading zeros, ambiguous dates, empty values
  and ID uniqueness. Each check reports its counts and up to 10 sample rows. The result is `approved`
  (saved as a version at once), `needs_review` or `rejected`.
- **Approve** merges a person's column changes and runs the checks again. If any data check still fails
  it returns 409 with the new result, and nothing is saved.
- **Versions** are numbered per dataset and can't be changed (a database trigger enforces it). The same
  design twice gives the same version, and each version has a change type.
- **Builds** return 202 and write a real typed table on the side with `COPY`, then swap it in within one
  transaction. Rows received always equals rows loaded plus rows rejected, rebuilding never duplicates
  rows, and old versions stay readable.
- **Joins** report match rate, kind and double-counting, all computed from the clean data.
- **Activate and rollback (bonus)** use one pointer per dataset. Activation is refused when rows would
  be lost or totals would change, and readers never see a mix of versions.

Read [ADR 0001](adr/0001-architecture.md) for the reasoning behind the design.

## How to test

```sh
cp .env.example .env && createdb schoolsync && createdb schoolsync_test
make setup migrate seed run        # terminal 1
make test                          # terminal 2: unit, database, then public tests
make seed-term2 && make test-public
```

Results on my laptop (PostgreSQL 16.2, Windows 11):

- Unit tests: 99 passed.
- Database tests: 18 passed.
- Public tests, term 1: 20 passed. Term 2: 10 passed.
- Green Valley attendance (250,000 rows): build job about 6 s; the test's measurement, including the HTTP
  round trips, is about 11 s.
- Activate and rollback under 6 concurrent readers: 411 reads, 0 errors, every response from a single version.

## Assumptions

- **Unknown fields in a suggestion are ignored, not 422.** The contract lists every 422 case, and unknown
  fields aren't one of them.
- **`format` on a non-date column is dropped.** It has no meaning there.
- **`empty_values` are trimmed and de-duplicated before saving.** Values are compared after trimming, so
  `["AB"]` and `[" AB "]` count as the same design.
- **Integers wider than 64 bits count as `cannot_convert`.** Clean tables store integers as `bigint`.
- **Approving a `rejected` suggestion returns 409.** A missing column can't be fixed by an override; it
  needs a new suggestion.
- **Rename and the "required column removed" rule.** A rename (one column out and one in, with the same
  meaning and type) is not treated as removing a required column, and it keeps the ID unchanged.
- **Rollback remembers one step.** It goes back to the version active before the current one; after a
  rollback there is no further "previous".
- **Activation rebuilds only if needed.** It rebuilds the target when its build is missing or stale, judged
  by the raw row count and the largest raw row id.

## What I'd do next

- Move builds to worker processes that claim jobs from `build_jobs` with `FOR UPDATE SKIP LOCKED`. Today,
  a restart in the middle of a build leaves the job marked `running`.
- Run the per-column check counts in SQL for very large datasets, and sample before the full check.
- Partition `raw_records` by tenant.
- Add a read-only SQL view per active dataset for BI tools.

## Unsure about

- **`date_ambiguous` for `YYYY-MM-DD`.** The contract only covers the four day/month formats, so I don't
  check ISO dates for ambiguity, which matches the contract.
- **Leading-zero samples.** For the GV students suggestion, `leading_zeros.failed` is 2001: every roll
  number has leading zeros. I report all of them, as the contract says.

## Notes on openapi.yaml

- `POST /builds` returns 404 for an unknown version, but gives no 409 for "a build of this version is
  already running". I serialise builds per version instead; a 409 or returning the running job would be
  clearer.
- `GET /rejected` requires `version` while `GET /rows` doesn't. Making them consistent would help clients.
- The `Approval` body is marked `required` while all of its fields are optional. I also accept an empty
  body.
- There is no way to list suggestions or jobs, so finding past `needs_review` items depends on keeping
  their ids.
