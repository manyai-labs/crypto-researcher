"""Storage factory automatically selecting PostgreSQL 16 / TimescaleDB or local SQLite WAL (CRUX-32)."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import TypeAlias

from .bitemporal import BiTemporalStore
from .postgres import PostgresStore

CruxStore: TypeAlias = BiTemporalStore | PostgresStore
DEFAULT_SQLITE_DB_PATH = Path(".crux-runtime/crux.db")

_PG_STORE_CACHE_LOCK = threading.Lock()
_PG_STORE_CACHE: dict[str, PostgresStore] = {}


def is_postgres_dsn(dsn: str | None) -> bool:
    if not dsn:
        return False
    low = dsn.strip().lower()
    return low.startswith("postgresql://") or low.startswith("postgres://")


def get_store(
    db_path: Path | str = DEFAULT_SQLITE_DB_PATH,
    *,
    database_url: str | None = None,
) -> CruxStore:
    """Return a pooled `PostgresStore` when a Postgres DSN is configured, else `BiTemporalStore(db_path)`.

    Precedence & fail-closed contract:
    - Explicit `database_url=""` forces SQLite at `db_path`.
    - Explicit non-empty `database_url` MUST be a valid `postgresql://` or `postgres://` URI (raises ValueError otherwise).
    - When `database_url is None`: if `CRUX_DATABASE_URL` is non-empty, validate it strictly and use Postgres
      (UNLESS an explicit non-default isolated SQLite path was requested when `CRUX_FORCE_POSTGRES_OVERRIDES` is unset?
       Wait: on VPS Docker `db_path` is `/runtime/crux.db` while `CRUX_DATABASE_URL` is set, so we honor `CRUX_DATABASE_URL`
       whenever `database_url is None`, and callers wishing to isolate a specific SQLite file pass `database_url=""`!).
    """
    raw_dsn = database_url if database_url is not None else os.getenv("CRUX_DATABASE_URL", "")
    dsn = raw_dsn.strip()
    if not dsn:
        return BiTemporalStore(db_path)
    if not is_postgres_dsn(dsn):
        raise ValueError("Unsupported or malformed CRUX_DATABASE_URL; expected postgresql:// or postgres:// URI")
    with _PG_STORE_CACHE_LOCK:
        cached = _PG_STORE_CACHE.get(dsn)
        if cached is None or cached._pool.closed:
            cached = PostgresStore(dsn)
            _PG_STORE_CACHE[dsn] = cached
        return cached


def clear_postgres_store_cache() -> None:
    with _PG_STORE_CACHE_LOCK:
        _PG_STORE_CACHE.clear()
