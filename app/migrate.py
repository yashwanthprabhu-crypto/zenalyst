"""Apply app/migrations/*.sql in order, each once, each in its own transaction."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import psycopg

from app import config  # noqa: F401  (loads .env)

MIGRATIONS = Path(__file__).resolve().parent / "migrations"
LOCK_ID = 7_310_455_001


def migrate(url: str, verbose: bool = True) -> list[str]:
    applied_now: list[str] = []
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            done = {row[0] for row in conn.execute("SELECT name FROM schema_migrations")}
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name in done:
                    continue
                with conn.transaction():
                    conn.execute(path.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
                applied_now.append(path.name)
                if verbose:
                    print(f"applied {path.name}")
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
    if verbose:
        print("Database is up to date." if not applied_now else f"{len(applied_now)} migration(s) applied.")
    return applied_now


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="migrate TEST_DATABASE_URL instead")
    args = parser.parse_args()
    name = "TEST_DATABASE_URL" if args.test else "DATABASE_URL"
    url = os.environ.get(name)
    if not url:
        sys.exit(f"Set {name} (see .env.example) before running migrations.")
    migrate(url)


if __name__ == "__main__":
    main()
