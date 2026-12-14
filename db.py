"""
One connection pool for the whole process.

Before this, every request opened its own connection (seven separate
psycopg.connect call sites). With more than one worker that exhausts
PostgreSQL's connection limit under even light load.

Usage is a drop-in replacement for the old pattern:

    with get_conn() as conn:
        with conn.cursor() as cur:
            ...

Like psycopg.connect's context manager, leaving the block commits on success
and rolls back if an exception escaped.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg_pool import ConnectionPool

import config

logger = logging.getLogger("arpa.db")

_pool: ConnectionPool | None = None


def open_pool() -> ConnectionPool:
    """Create the pool. Called once, from the app's startup hook."""
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            conninfo=config.DATABASE_URL,
            min_size=config.DB_POOL_MIN,
            max_size=config.DB_POOL_MAX,
            # Fail a request rather than queue behind a dead database.
            timeout=10.0,
            max_idle=300.0,
            open=False,
            name="arpa",
        )
        _pool.open(wait=True, timeout=30.0)
        logger.info(
            "database pool open (min=%s max=%s)", config.DB_POOL_MIN, config.DB_POOL_MAX
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None
        logger.info("database pool closed")


@contextmanager
def get_conn() -> Iterator[psycopg.Connection]:
    """A pooled connection. Falls back to a direct connection when the pool is
    not open, so scripts and tests that import app.py keep working unchanged."""
    if _pool is None:
        # Scripts (scripts/test_clinical_rules.py, smoke tests) import the app
        # and call route functions directly, without FastAPI's startup hook.
        with psycopg.connect(config.DATABASE_URL) as conn:
            yield conn
        return
    with _pool.connection() as conn:
        yield conn


def healthy() -> tuple[bool, str]:
    """Cheap liveness probe for /health. Never raises."""
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        return True, "ok"
    except Exception as exc:  # noqa: BLE001 - the probe reports, never crashes
        logger.warning("database health check failed: %s", exc)
        return False, f"{type(exc).__name__}"
