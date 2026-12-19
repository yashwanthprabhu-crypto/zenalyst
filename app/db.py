"""Connection pool. Connections autocommit; transactions are explicit `conn.transaction()` blocks."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg_pool import ConnectionPool

from app.config import get_settings

_pool: ConnectionPool | None = None
_lock = threading.Lock()


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        with _lock:
            if _pool is None:
                settings = get_settings()
                _pool = ConnectionPool(
                    settings.database_url,
                    min_size=1,
                    max_size=settings.pool_max_size,
                    kwargs={"autocommit": True},
                    open=True,
                    timeout=10,
                )
    return _pool


@contextmanager
def connection() -> Iterator[psycopg.Connection]:
    with pool().connection() as conn:
        yield conn


def close_pool() -> None:
    global _pool
    with _lock:
        if _pool is not None:
            _pool.close()
            _pool = None
