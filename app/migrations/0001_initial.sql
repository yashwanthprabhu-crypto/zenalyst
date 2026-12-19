-- raw_records is owned by seed/load_seed.py; created here too so migrate works on an empty database.
CREATE TABLE IF NOT EXISTS raw_records (
    id           BIGSERIAL PRIMARY KEY,
    tenant_id    TEXT        NOT NULL,
    dataset      TEXT        NOT NULL,
    source_file  TEXT        NOT NULL,
    source_row   INTEGER     NOT NULL,
    row_data     JSONB       NOT NULL,
    received_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS raw_records_tenant_dataset_idx
    ON raw_records (tenant_id, dataset, source_file, source_row);

CREATE TABLE schema_versions (
    tenant_id    TEXT        NOT NULL,
    dataset      TEXT        NOT NULL,
    version      INTEGER     NOT NULL CHECK (version >= 1),
    change_type  TEXT        NOT NULL CHECK (change_type IN
                     ('first_version', 'column_added', 'column_removed', 'column_renamed', 'type_widened', 'other')),
    columns      JSONB       NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, dataset, version)
);

CREATE FUNCTION schema_versions_are_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'schema_versions rows are immutable; save a new version instead';
END
$$;
CREATE TRIGGER schema_versions_immutable
    BEFORE UPDATE OR DELETE ON schema_versions
    FOR EACH ROW EXECUTE FUNCTION schema_versions_are_immutable();

CREATE TABLE suggestions (
    suggestion_id UUID        PRIMARY KEY,
    tenant_id     TEXT        NOT NULL,
    dataset       TEXT        NOT NULL,
    columns       JSONB       NOT NULL,
    result        JSONB       NOT NULL,
    approved_by   TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE build_jobs (
    job_id        UUID        PRIMARY KEY,
    tenant_id     TEXT        NOT NULL,
    dataset       TEXT        NOT NULL,
    version       INTEGER     NOT NULL,
    status        TEXT        NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    rows_received BIGINT,
    rows_loaded   BIGINT,
    rows_rejected BIGINT,
    error         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at    TIMESTAMPTZ,
    finished_at   TIMESTAMPTZ,
    FOREIGN KEY (tenant_id, dataset, version) REFERENCES schema_versions (tenant_id, dataset, version)
);
CREATE INDEX build_jobs_version_idx ON build_jobs (tenant_id, dataset, version);

CREATE SCHEMA IF NOT EXISTS clean;

CREATE TABLE clean_tables (
    tenant_id     TEXT        NOT NULL,
    dataset       TEXT        NOT NULL,
    version       INTEGER     NOT NULL,
    table_name    TEXT        NOT NULL UNIQUE,
    build_job_id  UUID        NOT NULL REFERENCES build_jobs (job_id),
    raw_rows      BIGINT      NOT NULL,
    raw_max_id    BIGINT,
    built_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, dataset, version),
    FOREIGN KEY (tenant_id, dataset, version) REFERENCES schema_versions (tenant_id, dataset, version)
);

CREATE TABLE rejected_values (
    id            BIGSERIAL   PRIMARY KEY,
    build_job_id  UUID        NOT NULL REFERENCES build_jobs (job_id),
    source_file   TEXT        NOT NULL,
    source_row    INTEGER     NOT NULL,
    column_name   TEXT,
    value         TEXT,
    reason        TEXT        NOT NULL CHECK (reason IN ('cannot_convert', 'empty_not_allowed', 'duplicate_id'))
);
CREATE INDEX rejected_values_page_idx ON rejected_values (build_job_id, source_file, source_row, id);

CREATE TABLE active_versions (
    tenant_id        TEXT        NOT NULL,
    dataset          TEXT        NOT NULL,
    version          INTEGER     NOT NULL,
    previous_version INTEGER,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, dataset),
    FOREIGN KEY (tenant_id, dataset, version) REFERENCES schema_versions (tenant_id, dataset, version)
);
