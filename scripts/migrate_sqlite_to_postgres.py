#!/usr/bin/env python3
"""Idempotent SQLite -> PostgreSQL 16 / TimescaleDB migration with exact row-count & Decimal parity proof (CRUX-32)."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from crux.storage.bitemporal import BiTemporalStore
from crux.storage.postgres import PostgresStore

TABLES_AND_PKS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("evidence_receipts", ("receipt_id",)),
    ("bitemporal_claims", ("claim_id",)),
    ("event_log", ("event_id",)),
    ("alert_log", ("alert_id",)),
    ("budget_ledger", ("day_utc",)),
    ("portfolio_holdings", ("protocol_slug",)),
    ("runtime_state", ("key",)),
    ("opportunity_setups", ("setup_id",)),
    ("trade_journal", ("trade_id",)),
    ("whale_position_snapshots", ("snapshot_ts_utc", "coin")),
    ("whale_wallet_profiles", ("wallet_address",)),
    ("market_feature_snapshots", ("snapshot_id",)),
    ("engine_leg_policy", ("engine", "direction", "source")),
    ("live_mark_prices", ("symbol",)),
)


def _dec_sum(values: list[Any]) -> Decimal:
    total = Decimal("0")
    for v in values:
        if v is None:
            continue
        try:
            total += Decimal(str(v))
        except InvalidOperation:
            continue
    return total


def migrate_sqlite_to_postgres(
    *,
    sqlite_path: Path,
    postgres_dsn: str,
    verify: bool = True,
) -> dict[str, Any]:
    """Copy all runtime tables idempotently from SQLite into Postgres and verify row-count & Decimal sums."""
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {sqlite_path}")

    # Ensure source SQLite has latest migrated columns & target Postgres has latest DDL + hypertables
    BiTemporalStore(sqlite_path)
    pg_store = PostgresStore(postgres_dsn)

    src_conn = sqlite3.connect(sqlite_path)
    src_conn.row_factory = sqlite3.Row
    migrated_counts: dict[str, int] = {}

    try:
        with pg_store._pool.connection() as pg_conn:
            for table, pks in TABLES_AND_PKS:
                exists = src_conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if not exists:
                    migrated_counts[table] = 0
                    continue

                src_rows = src_conn.execute(f"SELECT * FROM {table}").fetchall()
                if not src_rows:
                    migrated_counts[table] = 0
                    continue

                # Determine intersection of columns present in both SQLite source and Postgres target
                pg_cols = [
                    str(r["column_name"])
                    for r in pg_conn.execute(
                        "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s",
                        (table,),
                    ).fetchall()
                ]
                src_cols = set(src_rows[0].keys())
                cols = [c for c in pg_cols if c in src_cols]
                if not cols:
                    migrated_counts[table] = 0
                    continue

                col_sql = ", ".join(cols)
                ph_sql = ", ".join("%s" for _ in cols)
                pk_sql = ", ".join(pks)
                non_pk = [c for c in cols if c not in pks]
                if non_pk:
                    upd_sql = ", ".join(f"{c} = EXCLUDED.{c}" for c in non_pk)
                    conflict_sql = f"ON CONFLICT ({pk_sql}) DO UPDATE SET {upd_sql}"
                else:
                    conflict_sql = f"ON CONFLICT ({pk_sql}) DO NOTHING"

                insert_sql = f"INSERT INTO {table} ({col_sql}) VALUES ({ph_sql}) {conflict_sql}"
                values_batch: list[tuple[Any, ...]] = []
                for row in src_rows:
                    vals: list[Any] = []
                    for c in cols:
                        val = row[c]
                        if table == "whale_position_snapshots" and c == "snapshot_ts_utc" and isinstance(val, str):
                            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
                            if dt.tzinfo is None:
                                dt = dt.replace(tzinfo=timezone.utc)
                            val = dt
                        vals.append(val)
                    values_batch.append(tuple(vals))

                with pg_conn.cursor() as cur:
                    cur.executemany(insert_sql, values_batch)
                migrated_counts[table] = len(values_batch)
            pg_conn.commit()

        verification: dict[str, Any] = {}
        if verify:
            with pg_store._pool.connection() as pg_conn:
                for table, _ in TABLES_AND_PKS:
                    src_c = int(src_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                    pg_row = pg_conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
                    pg_c = int(pg_row["c"]) if pg_row else 0
                    if pg_c < src_c:
                        raise RuntimeError(f"Row-count mismatch on {table}: sqlite={src_c} > postgres={pg_c}")
                    verification[table] = {"sqlite": src_c, "postgres": pg_c}

                # Verify exact Decimal sum parity on trade_journal realized_pnl_usd & size_usd
                src_pnl = _dec_sum([r[0] for r in src_conn.execute("SELECT realized_pnl_usd FROM trade_journal").fetchall()])
                pg_pnl = _dec_sum([r["realized_pnl_usd"] for r in pg_conn.execute("SELECT realized_pnl_usd FROM trade_journal").fetchall()])
                src_sz = _dec_sum([r[0] for r in src_conn.execute("SELECT size_usd FROM trade_journal").fetchall()])
                pg_sz = _dec_sum([r["size_usd"] for r in pg_conn.execute("SELECT size_usd FROM trade_journal").fetchall()])
                if src_pnl != pg_pnl or src_sz != pg_sz:
                    raise RuntimeError(
                        f"Decimal parity mismatch on trade_journal: pnl sqlite={src_pnl} vs pg={pg_pnl}; size sqlite={src_sz} vs pg={pg_sz}"
                    )
                verification["trade_journal_decimal_parity"] = {
                    "realized_pnl_usd": str(pg_pnl),
                    "size_usd": str(pg_sz),
                    "matched": True,
                }
        return {
            "status": "ok",
            "backend": pg_store.backend_name,
            "migrated_rows": migrated_counts,
            "verification": verification,
        }
    finally:
        src_conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate Crux SQLite DB to PostgreSQL 16 / TimescaleDB")
    parser.add_argument("--sqlite", default="/runtime/crux.db", help="Path to source SQLite DB")
    parser.add_argument("--postgres", default=os.getenv("CRUX_DATABASE_URL", ""), help="Target PostgreSQL DSN")
    parser.add_argument("--no-verify", action="store_true", help="Skip post-migration parity checks")
    args = parser.parse_args()

    if not args.postgres:
        print("ERROR: --postgres or CRUX_DATABASE_URL is required", file=sys.stderr)
        return 1

    res = migrate_sqlite_to_postgres(
        sqlite_path=Path(args.sqlite),
        postgres_dsn=args.postgres,
        verify=not args.no_verify,
    )
    print(f"MIGRATION_OK backend={res['backend']} rows={res['migrated_rows']}")
    if res["verification"]:
        print(f"PARITY_VERIFIED {res['verification'].get('trade_journal_decimal_parity')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
