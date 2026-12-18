"""Storage factory automatically selecting PostgreSQL 16 / TimescaleDB or local SQLite WAL (CRUX-32)."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import TypeAlias

from .bitemporal import BiTemporalStore
from .postgres import PostgresStore

CruxStore: TypeAlias = BiTemporalStore | PostgresStore

_PG_STORE_CACHE_LOCK = threading.Lock()
_PG_STORE_CACHE: dict[str, PostgresStore] = {}


def is_postgres_dsn(dsn: str | None) -> bool:
    if not dsn:
        return False
    low = dsn.strip().lower()
    return low.startswith("postgresql://") or low.startswith("postgres://")


def get_store(
    db_path: Path | str = Path(".crux-runtime/crux.db"),
    *,
    database_url: str | None = None,
) -> CruxStore:
    """Return a pooled `PostgresStore` when `CRUX_DATABASE_URL` is set, else `BiTemporalStore(db_path)`."""
    dsn = (database_url if database_url is not None else os.getenv("CRUX_DATABASE_URL", "")).strip()
    if is_postgres_dsn(dsn):
        with _PG_STORE_CACHE_LOCK:
            cached = _PG_STORE_CACHE.get(dsn)
            if cached is None:
                cached = PostgresStore(dsn)
                _PG_STORE_CACHE[dsn] = cached
            return cached
    return BiTemporalStore(db_path)


def clear_postgres_store_cache() -> None:
    with _PG_STORE_CACHE_LOCK:
        _PG_STORE_CACHE.clear()
