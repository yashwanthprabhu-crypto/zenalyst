"""Tests against a real PostgreSQL: TEST_DATABASE_URL, which is wiped and migrated at the start.

The app runs in-process (TestClient), so background builds finish before the 202 response returns.
"""
from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from psycopg.types.json import Jsonb

import app.config  # noqa: F401  (loads .env, so plain `pytest` finds TEST_DATABASE_URL too)

TEST_URL = os.environ.get("TEST_DATABASE_URL", "")
KEYS = {"green_valley": "gv_live_7f3a9c51e2", "sunrise": "sr_live_2b81d4a6f0"}


@pytest.fixture(scope="session")
def db_url():
    if not TEST_URL:
        pytest.skip("Set TEST_DATABASE_URL to run the database tests")
    if TEST_URL == os.environ.get("DATABASE_URL"):
        pytest.exit("TEST_DATABASE_URL must not be DATABASE_URL: the tests wipe it.")
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS clean CASCADE")
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    from app.migrate import migrate
    migrate(TEST_URL, verbose=False)
    return TEST_URL


@pytest.fixture(scope="session")
def client(db_url):
    from fastapi.testclient import TestClient

    from app import db
    from app.main import app

    os.environ["DATABASE_URL"] = db_url  # the app reads it when its pool is first used
    db.close_pool()
    with TestClient(app) as test_client:
        yield test_client
    db.close_pool()


@pytest.fixture
def conn(db_url):
    with psycopg.connect(db_url, autocommit=True) as connection:
        yield connection


class Api:
    def __init__(self, client, tenant):
        self.client, self.tenant = client, tenant
        self.headers = {"X-Api-Key": KEYS[tenant]}

    def url(self, path):
        return f"/v1/tenants/{self.tenant}{path}"

    def get(self, path, **kw):
        return self.client.get(self.url(path), headers=self.headers, **kw)

    def post(self, path, json=None):
        return self.client.post(self.url(path), headers=self.headers, json=json)

    def suggest(self, dataset, columns, status=201):
        r = self.post("/suggestions", {"dataset": dataset, "columns": columns})
        assert r.status_code == status, r.text
        return r.json()

    def build(self, dataset, version):
        r = self.post(f"/datasets/{dataset}/builds", {"version": version})
        assert r.status_code == 202, r.text
        job = self.get(f"/jobs/{r.json()['job_id']}").json()
        assert job["status"] == "succeeded", job
        return job


@pytest.fixture
def gv(client):
    return Api(client, "green_valley")


@pytest.fixture
def sr(client):
    return Api(client, "sunrise")


@pytest.fixture
def make_dataset(db_url):
    def make(tenant, rows, name=None, file="f.csv"):
        """Insert raw rows; pass name (and another file) to add rows to an existing dataset."""
        name = name or f"it_{uuid.uuid4().hex[:10]}"
        with psycopg.connect(db_url, autocommit=True) as c, c.cursor() as cur:
            cur.executemany(
                "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data) "
                "VALUES (%s, %s, %s, %s, %s)",
                [(tenant, name, file, i, Jsonb(r)) for i, r in enumerate(rows, 1)])
        return name
    return make


def col(source, meaning, typ="text", empty=False, pid=False, **extra):
    return {"source_name": source, "meaning": meaning, "type": typ, "can_be_empty": empty, "part_of_id": pid, **extra}
