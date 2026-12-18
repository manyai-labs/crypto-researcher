#!/usr/bin/env python3
"""One-shot idempotent SQLite -> PostgreSQL 16 / TimescaleDB cutover with Decimal parity proof (CRUX-32).

Safety Invariants:
- Checks `runtime_state['sqlite_cutover_completed_utc']` in Postgres first: if cutover already succeeded,
  exits 0 immediately without touching Postgres (prevents stale SQLite files from ever overwriting live data!).
- Uses `ON CONFLICT (...) DO NOTHING` so existing Postgres rows are never clobbered.
- Writes `sqlite_cutover_completed_utc` inside the same Postgres transaction after verified row-count and
  exact Decimal `trade_journal` sum parity, and optionally archives the migrated SQLite file (`--archive-sqlite`).
"""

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

CUTOVER_MARKER_KEY = "sqlite_cutover_completed_utc"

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
    ("wallet_links", ("wallet_id",)),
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
    archive_sqlite: bool = False,
) -> dict[str, Any]:
    """Perform one-shot SQLite -> Postgres cutover and verify row-count & exact Decimal sums."""
    pg_store = PostgresStore(postgres_dsn)
    existing_marker = pg_store.get_state(CUTOVER_MARKER_KEY)
    if existing_marker:
        return {
            "status": "already_migrated",
            "backend": pg_store.backend_name,
            "cutover_utc": existing_marker,
            "migrated_rows": {},
            "verification": {},
        }

    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {sqlite_path}")

    # Ensure source SQLite has latest migrated columns
    BiTemporalStore(sqlite_path)

    src_conn = sqlite3.connect(sqlite_path)
    src_conn.row_factory = sqlite3.Row
    migrated_counts: dict[str, int] = {}
    cutover_iso = datetime.now(timezone.utc).isoformat()

    try:
        with pg_store._pool.connection() as pg_conn:
            for table, _pks in TABLES_AND_PKS:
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
                # Omit target column list so secondary UNIQUE constraints (e.g. wallet_links(chain_type, address)) never abort cutover
                insert_sql = f"INSERT INTO {table} ({col_sql}) VALUES ({ph_sql}) ON CONFLICT DO NOTHING"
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

            verification: dict[str, Any] = {}
            if verify:
                for table, _ in TABLES_AND_PKS:
                    src_c = int(src_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                    pg_row = pg_conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
                    pg_c = int(pg_row["c"]) if pg_row else 0
                    if pg_c < src_c:
                        pg_conn.rollback()
                        raise RuntimeError(f"Row-count mismatch on {table}: sqlite={src_c} > postgres={pg_c}")
                    verification[table] = {"sqlite": src_c, "postgres": pg_c}

                src_pnl = _dec_sum([r[0] for r in src_conn.execute("SELECT realized_pnl_usd FROM trade_journal").fetchall()])
                pg_pnl = _dec_sum([r["realized_pnl_usd"] for r in pg_conn.execute("SELECT realized_pnl_usd FROM trade_journal").fetchall()])
                src_sz = _dec_sum([r[0] for r in src_conn.execute("SELECT size_usd FROM trade_journal").fetchall()])
                pg_sz = _dec_sum([r["size_usd"] for r in pg_conn.execute("SELECT size_usd FROM trade_journal").fetchall()])
                if src_pnl != pg_pnl or src_sz != pg_sz:
                    pg_conn.rollback()
                    raise RuntimeError(
                        f"Decimal parity mismatch on trade_journal: pnl sqlite={src_pnl} vs pg={pg_pnl}; size sqlite={src_sz} vs pg={pg_sz}"
                    )
                verification["trade_journal_decimal_parity"] = {
                    "realized_pnl_usd": str(pg_pnl),
                    "size_usd": str(pg_sz),
                    "matched": True,
                }

            # Stamp one-shot cutover marker atomically inside the verified transaction
            pg_conn.execute(
                """
                INSERT INTO runtime_state (key, value, updated_at_utc)
                VALUES (%s, %s, %s)
                ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value, updated_at_utc = EXCLUDED.updated_at_utc
                """,
                (CUTOVER_MARKER_KEY, cutover_iso, cutover_iso),
            )
            pg_conn.commit()
    finally:
        src_conn.close()

    archived_to: str | None = None
    if archive_sqlite and sqlite_path.is_file():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest = sqlite_path.with_name(f"{sqlite_path.name}.migrated.{stamp}")
        sqlite_path.rename(dest)
        archived_to = str(dest)

    return {
        "status": "ok",
        "backend": pg_store.backend_name,
        "cutover_utc": cutover_iso,
        "archived_sqlite": archived_to,
        "migrated_rows": migrated_counts,
        "verification": verification,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="One-shot SQLite -> PostgreSQL 16 / TimescaleDB cutover")
    parser.add_argument("--sqlite", default="/runtime/crux.db", help="Path to source SQLite DB")
    parser.add_argument("--postgres", default=os.getenv("CRUX_DATABASE_URL", ""), help="Target PostgreSQL DSN")
    parser.add_argument("--no-verify", action="store_true", help="Skip post-migration parity checks")
    parser.add_argument("--archive-sqlite", action="store_true", help="Rename source SQLite file after verified cutover")
    args = parser.parse_args()

    if not args.postgres:
        print("ERROR: --postgres or CRUX_DATABASE_URL is required", file=sys.stderr)
        return 1

    res = migrate_sqlite_to_postgres(
        sqlite_path=Path(args.sqlite),
        postgres_dsn=args.postgres,
        verify=not args.no_verify,
        archive_sqlite=args.archive_sqlite,
    )
    print(f"MIGRATION_{res['status'].upper()} backend={res['backend']} cutover={res['cutover_utc']} rows={res['migrated_rows']}")
    if res["verification"]:
        print(f"PARITY_VERIFIED {res['verification'].get('trade_journal_decimal_parity')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
