"""Postgres access: a lazily opened connection pool, migrations, and the job lock."""

import json
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import psycopg
from loguru import logger
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from signalzero.config import get_bootstrap

SCHEMA = "signalzero"
SEARCH_PATH = "signalzero,public,extensions"
MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
_MIGRATION_LOCK_ID = 7_320_001
JOB_LOCK_ID = 7_320_002

_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


class DatabaseNotConfigured(RuntimeError):
    pass


def _conninfo(url: str | None = None) -> str:
    url = url or get_bootstrap().database_url
    if not url:
        raise DatabaseNotConfigured("DATABASE_URL is not set")
    return url


def connect(url: str | None = None, **kwargs: Any) -> psycopg.Connection:
    """A standalone connection with the signalzero search path."""
    return psycopg.connect(_conninfo(url), options=f"-c search_path={SEARCH_PATH}", row_factory=dict_row, **kwargs)


def get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                cfg = get_bootstrap()
                _pool = ConnectionPool(
                    _conninfo(),
                    min_size=1,
                    max_size=max(2, cfg.db_pool_size),
                    kwargs={"options": f"-c search_path={SEARCH_PATH}", "row_factory": dict_row},
                    name="signalzero",
                    open=True,
                    timeout=30,
                )
    return _pool


def close_pool() -> None:
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


@contextmanager
def conn() -> Iterator[psycopg.Connection]:
    """A pooled connection; commits on success, rolls back on error."""
    with get_pool().connection() as c:
        yield c


def fetch_all(sql: str, params: Any = None) -> list[dict]:
    with conn() as c:
        return c.execute(sql, params).fetchall()


def fetch_one(sql: str, params: Any = None) -> dict | None:
    with conn() as c:
        return c.execute(sql, params).fetchone()


def execute(sql: str, params: Any = None) -> int:
    with conn() as c:
        return c.execute(sql, params).rowcount


def vector_literal(values: list[float]) -> str:
    """pgvector text format; avoids a client-side type adapter."""
    return "[" + ",".join(f"{v:.7g}" for v in values) + "]"


def parse_vector(text: str | None) -> list[float] | None:
    """Reads pgvector text output, and also the JSON arrays 1.x stored."""
    if not text:
        return None
    values = json.loads(text) if isinstance(text, str) else text
    return [float(x) for x in values] if values else None


# ── Migrations ────────────────────────────────────────────────────────────────


def _migration_files() -> list[Path]:
    return sorted(p for p in MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))


def migrate(url: str | None = None) -> list[str]:
    """Applies pending migrations in order under an advisory lock.

    Raises on any failure: starting against an outdated schema is worse than not
    starting at all.
    """
    applied: list[str] = []
    with connect(url, autocommit=True) as c:
        c.execute("SELECT pg_advisory_lock(%s)", (_MIGRATION_LOCK_ID,))
        try:
            c.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
            c.execute(
                f"CREATE TABLE IF NOT EXISTS {SCHEMA}.schema_migrations ("
                " version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            done = {r["version"] for r in c.execute(f"SELECT version FROM {SCHEMA}.schema_migrations")}
            for path in _migration_files():
                version = path.stem
                if version in done:
                    continue
                logger.info(f"Applying migration {version}")
                with c.transaction():
                    c.execute(path.read_text(encoding="utf-8"))
                    c.execute(f"INSERT INTO {SCHEMA}.schema_migrations (version) VALUES (%s)", (version,))
                applied.append(version)
        finally:
            c.execute("SELECT pg_advisory_unlock(%s)", (_MIGRATION_LOCK_ID,))
    if applied:
        logger.success(f"Applied migrations: {', '.join(applied)}")
    return applied


def schema_version() -> str | None:
    try:
        row = fetch_one(f"SELECT max(version) AS v FROM {SCHEMA}.schema_migrations")
        return row["v"] if row else None
    except psycopg.Error:
        return None


def health() -> dict[str, Any]:
    """Database connectivity and pgvector presence."""
    try:
        with conn() as c:
            c.execute("SELECT 1")
            row = c.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'").fetchone()
        return {"ok": True, "pgvector": row["extversion"] if row else None, "schema": schema_version()}
    except Exception as e:  # noqa: BLE001 - health reports any failure
        return {"ok": False, "error": type(e).__name__}


# ── Job lock ──────────────────────────────────────────────────────────────────


@contextmanager
def job_lock(blocking: bool = False) -> Iterator[bool]:
    """Holds a session-level advisory lock so only one job runs at a time,
    whether it was started by the worker or the CLI. Yields whether it was acquired."""
    with connect(autocommit=True) as c:
        if blocking:
            c.execute("SELECT pg_advisory_lock(%s)", (JOB_LOCK_ID,))
            got = True
        else:
            got = c.execute("SELECT pg_try_advisory_lock(%s) AS ok", (JOB_LOCK_ID,)).fetchone()["ok"]
        try:
            yield got
        finally:
            if got:
                c.execute("SELECT pg_advisory_unlock(%s)", (JOB_LOCK_ID,))
