"""Small expiring cache in Postgres for responses of rate-limited APIs."""

from typing import Any

from psycopg.types.json import Jsonb

from signalzero import db


def get(key: str) -> Any | None:
    row = db.fetch_one("SELECT value FROM signalzero.http_cache WHERE key = %s AND expires_at > now()", (key,))
    return row["value"] if row else None


def put(key: str, value: Any, ttl_seconds: int) -> None:
    db.execute(
        "INSERT INTO signalzero.http_cache (key, value, expires_at) "
        "VALUES (%s, %s, now() + make_interval(secs => %s)) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, expires_at = EXCLUDED.expires_at",
        (key, Jsonb(value), ttl_seconds),
    )


def purge_expired() -> int:
    return db.execute("DELETE FROM signalzero.http_cache WHERE expires_at <= now()")
