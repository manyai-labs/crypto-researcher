"""PostgreSQL 16 + TimescaleDB pooled storage backend with full BiTemporalStore parity (CRUX-32).

Design invariants:
- 100% Decimal financial/scoring values stored as exact TEXT strings (zero floating-point drift).
- Native `psycopg_pool.ConnectionPool` connection pooling (zero per-request DDL or connect overhead).
- Row-level locking (`SELECT ... FOR UPDATE`) for concurrent journal TP1/close & LLM budget reservations.
- TimescaleDB hypertables automatically enabled on `whale_position_snapshots` and `live_price_ticks`
  whenever the `timescaledb` extension is available (falls back seamlessly to indexed Postgres tables).
"""

from __future__ import annotations

import atexit
import hashlib
import json
import secrets
import threading
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any, LiteralString, cast

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from ..schemas.claims import BiTemporalClaim
from ..schemas.identity import to_checksum_address
from ..schemas.opportunity import OpportunitySetup
from ..schemas.receipts import EvidenceReceipt
from .bitemporal import WatchdogTelemetry, compute_trade_pnl_decimal

_PG_POOL_LOCK = threading.Lock()
_PG_POOLS: dict[str, ConnectionPool[psycopg.Connection[DictRow]]] = {}
_PG_SCHEMA_INIT_DONE: dict[str, bool] = {}
_PG_DDL_ADVISORY_LOCK_KEY = 7102938411
_PG_PRUNE_ADVISORY_LOCK_KEY = 7102938412

POSTGRES_DDL_STATEMENTS: tuple[LiteralString, ...] = (
    """
    CREATE TABLE IF NOT EXISTS evidence_receipts (
        receipt_id TEXT PRIMARY KEY,
        protocol_slug TEXT NOT NULL,
        chain_id TEXT NOT NULL,
        token_address TEXT NOT NULL,
        verifier_name TEXT NOT NULL,
        status TEXT NOT NULL,
        observed_at_utc TEXT NOT NULL,
        raw_payload_sha256 TEXT NOT NULL,
        metrics_json TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_receipts_obs ON evidence_receipts(observed_at_utc DESC)",
    """
    CREATE TABLE IF NOT EXISTS bitemporal_claims (
        claim_id TEXT PRIMARY KEY,
        protocol_slug TEXT NOT NULL,
        claim_key TEXT NOT NULL,
        claim_value TEXT NOT NULL,
        receipt_ids_json TEXT NOT NULL,
        valid_from_utc TEXT NOT NULL,
        valid_to_utc TEXT,
        ingested_at_utc TEXT NOT NULL,
        superseded_by TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_claims_active ON bitemporal_claims(protocol_slug, claim_key, valid_to_utc)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_claims_active_key ON bitemporal_claims(protocol_slug, claim_key) WHERE valid_to_utc IS NULL",
    """
    CREATE TABLE IF NOT EXISTS event_log (
        event_id TEXT PRIMARY KEY,
        protocol_slug TEXT NOT NULL,
        domain TEXT NOT NULL,
        severity TEXT NOT NULL,
        materiality_z DOUBLE PRECISION NOT NULL,
        disposition TEXT NOT NULL,
        suppression_reason TEXT,
        receipt_id TEXT,
        observed_at_utc TEXT NOT NULL,
        payload_json TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_events_time ON event_log(protocol_slug, domain, observed_at_utc DESC)",
    "CREATE INDEX IF NOT EXISTS idx_events_obs ON event_log(observed_at_utc DESC)",
    """
    CREATE TABLE IF NOT EXISTS alert_log (
        alert_id TEXT PRIMARY KEY,
        protocol_slug TEXT NOT NULL,
        domain TEXT NOT NULL,
        channel TEXT NOT NULL,
        brief_text TEXT NOT NULL,
        receipt_ids_json TEXT NOT NULL,
        emitted_at_utc TEXT NOT NULL,
        false_positive INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_alerts_emitted ON alert_log(domain, emitted_at_utc DESC)",
    """
    CREATE TABLE IF NOT EXISTS budget_ledger (
        day_utc TEXT PRIMARY KEY,
        prompt_tokens INTEGER NOT NULL DEFAULT 0,
        completion_tokens INTEGER NOT NULL DEFAULT 0,
        estimated_cost_usd NUMERIC(18, 6) NOT NULL DEFAULT 0.000000,
        reserved_cost_usd NUMERIC(18, 6) NOT NULL DEFAULT 0.000000,
        calls_count INTEGER NOT NULL DEFAULT 0,
        hard_cap_usd NUMERIC(18, 6) NOT NULL DEFAULT 10.000000
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS portfolio_holdings (
        protocol_slug TEXT PRIMARY KEY,
        status TEXT NOT NULL DEFAULT 'holding',
        notes TEXT NOT NULL DEFAULT '',
        updated_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runtime_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS opportunity_setups (
        setup_id TEXT PRIMARY KEY,
        asset_symbol TEXT NOT NULL,
        protocol_slug TEXT,
        display_name TEXT NOT NULL,
        linkage_status TEXT NOT NULL,
        direction TEXT NOT NULL,
        primary_engine TEXT NOT NULL,
        engines_fired_json TEXT NOT NULL,
        score TEXT NOT NULL,
        sub_scores_json TEXT NOT NULL,
        horizon TEXT NOT NULL,
        reference_price_usd TEXT,
        btc_benchmark_price_usd TEXT,
        day_volume_usd TEXT,
        depth_2pct_usd TEXT,
        why_now TEXT NOT NULL,
        invalidation_json TEXT NOT NULL,
        bear_risk TEXT,
        bear_gate_d2_passed INTEGER NOT NULL DEFAULT 0,
        cex_flow_shadow_note TEXT,
        unlock_warning TEXT,
        unlock_days_away INTEGER,
        unlock_pct_supply TEXT,
        receipt_ids_json TEXT NOT NULL,
        metrics_json TEXT NOT NULL,
        venue_links_json TEXT NOT NULL,
        traps_detected_json TEXT NOT NULL,
        locked_in_ledger INTEGER NOT NULL DEFAULT 0,
        ledger_commit_hash TEXT,
        created_at_utc TEXT NOT NULL,
        resolve_at_utc TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'OPEN',
        resolved_at_utc TEXT,
        exit_price_usd TEXT,
        btc_exit_price_usd TEXT,
        raw_return_pct TEXT,
        excess_vs_btc_pct TEXT,
        outcome INTEGER,
        resolution_receipt_id TEXT,
        exec_return_pct TEXT,
        exec_outcome INTEGER,
        exit_reason TEXT,
        fee_bps TEXT,
        funding_pct TEXT,
        btc_regime TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_opp_status_created ON opportunity_setups(status, created_at_utc DESC)",
    "CREATE INDEX IF NOT EXISTS idx_opp_symbol_dir ON opportunity_setups(asset_symbol, direction, horizon, created_at_utc DESC)",
    """
    CREATE TABLE IF NOT EXISTS trade_journal (
        trade_id TEXT PRIMARY KEY,
        setup_id TEXT,
        asset_symbol TEXT NOT NULL,
        protocol_slug TEXT,
        display_name TEXT NOT NULL,
        direction TEXT NOT NULL,
        entry_price_usd TEXT NOT NULL,
        invalidation_price_usd TEXT,
        initial_stop_price_usd TEXT,
        target_price_usd TEXT,
        tp1_price_usd TEXT,
        tp1_hit_at_utc TEXT,
        tp1_realized_usd TEXT,
        peak_favorable_price_usd TEXT,
        stop_ratchet_stage TEXT,
        size_usd TEXT,
        remaining_size_usd TEXT,
        trade_mode TEXT NOT NULL DEFAULT 'manual',
        primary_engine TEXT,
        notes TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'OPEN',
        opened_at_utc TEXT NOT NULL,
        closed_at_utc TEXT,
        exit_price_usd TEXT,
        realized_pnl_pct TEXT,
        realized_pnl_usd TEXT,
        fee_usd TEXT,
        funding_usd TEXT,
        exit_reason TEXT,
        stop_alert_sent_at_utc TEXT,
        target_alert_sent_at_utc TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_journal_status_opened ON trade_journal(status, opened_at_utc DESC)",
    "CREATE INDEX IF NOT EXISTS idx_journal_setup ON trade_journal(setup_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_journal_paper_setup_id ON trade_journal(setup_id) WHERE setup_id IS NOT NULL AND trade_mode = 'paper_auto'",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_journal_open_paper_sym_dir ON trade_journal(UPPER(asset_symbol), direction) WHERE status = 'OPEN' AND trade_mode = 'paper_auto'",
    """
    CREATE TABLE IF NOT EXISTS whale_position_snapshots (
        snapshot_ts_utc TIMESTAMPTZ NOT NULL,
        coin TEXT NOT NULL,
        directional_long_usd TEXT NOT NULL,
        directional_short_usd TEXT NOT NULL,
        directional_net_usd TEXT NOT NULL,
        directional_gross_usd TEXT NOT NULL,
        directional_skew_pct TEXT NOT NULL,
        directional_long_cnt INTEGER NOT NULL DEFAULT 0,
        directional_short_cnt INTEGER NOT NULL DEFAULT 0,
        excluded_mm_cnt INTEGER NOT NULL DEFAULT 0,
        excluded_mm_notional_usd TEXT NOT NULL DEFAULT '0',
        traders_polled INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (snapshot_ts_utc, coin)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_whale_snap_coin_ts ON whale_position_snapshots(coin, snapshot_ts_utc DESC)",
    """
    CREATE TABLE IF NOT EXISTS whale_wallet_profiles (
        wallet_address TEXT PRIMARY KEY,
        archetype TEXT NOT NULL,
        gross_notional_usd TEXT NOT NULL,
        net_notional_usd TEXT NOT NULL,
        symmetry_ratio TEXT NOT NULL,
        coins_count INTEGER NOT NULL DEFAULT 0,
        updated_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS market_feature_snapshots (
        snapshot_id TEXT PRIMARY KEY,
        captured_at_utc TEXT NOT NULL,
        asset_symbol TEXT NOT NULL,
        protocol_slug TEXT,
        direction TEXT NOT NULL,
        primary_engine TEXT NOT NULL,
        score TEXT NOT NULL,
        btc_regime TEXT NOT NULL DEFAULT 'CHOP_NEUTRAL',
        reference_price_usd TEXT,
        features_json TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_feature_snap_sym_ts ON market_feature_snapshots(asset_symbol, captured_at_utc DESC)",
    "CREATE INDEX IF NOT EXISTS idx_feature_snap_ts ON market_feature_snapshots(captured_at_utc DESC)",
    """
    CREATE TABLE IF NOT EXISTS engine_leg_policy (
        engine TEXT NOT NULL,
        direction TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'ledger',
        mode TEXT NOT NULL DEFAULT 'LIVE',
        resolved_n INTEGER NOT NULL DEFAULT 0,
        avg_exec_return_pct TEXT,
        win_rate_pct TEXT,
        reason TEXT NOT NULL DEFAULT '',
        qualifying_window_start_utc TEXT,
        updated_at_utc TEXT NOT NULL,
        PRIMARY KEY (engine, direction, source)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS live_mark_prices (
        symbol TEXT PRIMARY KEY,
        price_usd TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'hl_ws',
        updated_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS live_price_ticks (
        ts_utc TIMESTAMPTZ NOT NULL,
        symbol TEXT NOT NULL,
        price_usd TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'hl_ws',
        PRIMARY KEY (ts_utc, symbol)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wallet_links (
        wallet_id TEXT PRIMARY KEY,
        label TEXT NOT NULL,
        chain_type TEXT NOT NULL,
        address TEXT NOT NULL,
        created_at_utc TEXT NOT NULL,
        last_synced_utc TEXT,
        last_snapshot_json TEXT,
        UNIQUE(chain_type, address)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_wallet_links_chain ON wallet_links(chain_type, created_at_utc DESC)",
    "CREATE INDEX IF NOT EXISTS idx_live_ticks_sym_ts ON live_price_ticks(symbol, ts_utc DESC)",
    """
    CREATE TABLE IF NOT EXISTS hl_funding_history (
        ts_utc TIMESTAMPTZ NOT NULL,
        coin TEXT NOT NULL,
        funding_1h_rate TEXT NOT NULL,
        mark_price_usd TEXT,
        source TEXT NOT NULL DEFAULT 'settled',
        PRIMARY KEY (ts_utc, coin)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_hl_funding_coin_ts ON hl_funding_history(coin, ts_utc DESC)",
    """
    CREATE TABLE IF NOT EXISTS strategy_cohorts (
        cohort_id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        paper_ref TEXT,
        paradigm TEXT NOT NULL,
        strategy_key TEXT NOT NULL,
        parent_cohort_id TEXT,
        config_json TEXT NOT NULL,
        config_sha256 TEXT NOT NULL,
        starting_equity_usd TEXT NOT NULL DEFAULT '10000.00',
        status TEXT NOT NULL DEFAULT 'SHADOW_ACTIVE',
        trial_number INTEGER NOT NULL DEFAULT 0,
        registered_at_utc TEXT NOT NULL,
        paused_at_utc TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS arena_trades (
        trade_id TEXT PRIMARY KEY,
        cohort_id TEXT NOT NULL REFERENCES strategy_cohorts(cohort_id) ON DELETE RESTRICT,
        setup_id TEXT,
        asset_symbol TEXT NOT NULL,
        protocol_slug TEXT,
        display_name TEXT NOT NULL,
        direction TEXT NOT NULL,
        entry_price_usd TEXT NOT NULL,
        invalidation_price_usd TEXT,
        initial_stop_price_usd TEXT,
        tp1_price_usd TEXT,
        target_price_usd TEXT,
        peak_favorable_price_usd TEXT,
        stop_ratchet_stage TEXT NOT NULL DEFAULT 'INITIAL',
        size_usd TEXT NOT NULL,
        remaining_size_usd TEXT NOT NULL,
        primary_engine TEXT,
        btc_regime_at_entry TEXT,
        decision_meta_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'OPEN',
        opened_at_utc TEXT NOT NULL,
        closed_at_utc TEXT,
        exit_price_usd TEXT,
        tp1_hit_at_utc TEXT,
        tp1_realized_usd TEXT,
        fee_usd TEXT,
        funding_usd TEXT,
        realized_pnl_pct TEXT,
        realized_pnl_usd TEXT,
        exit_reason TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_arena_trades_cohort_status ON arena_trades(cohort_id, status, opened_at_utc DESC)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_arena_trades_open_unique ON arena_trades(cohort_id, UPPER(asset_symbol), direction) WHERE status = 'OPEN'",
    """
    CREATE TABLE IF NOT EXISTS arena_daily_nav (
        cohort_id TEXT NOT NULL REFERENCES strategy_cohorts(cohort_id) ON DELETE RESTRICT,
        day_utc TEXT NOT NULL,
        equity_usd TEXT NOT NULL,
        daily_return_pct TEXT NOT NULL,
        realized_pnl_usd TEXT NOT NULL,
        unrealized_pnl_usd TEXT NOT NULL,
        cumulative_fees_usd TEXT NOT NULL DEFAULT '0.00',
        cumulative_funding_usd TEXT NOT NULL DEFAULT '0.00',
        ce_risk_haircut_usd TEXT,
        btc_daily_return_pct TEXT,
        btc_regime TEXT NOT NULL DEFAULT 'CHOP_NEUTRAL',
        open_positions INTEGER NOT NULL DEFAULT 0,
        updated_at_utc TEXT NOT NULL,
        PRIMARY KEY (cohort_id, day_utc)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_arena_nav_day ON arena_daily_nav(day_utc ASC)",
)


def _get_or_create_pool(
    dsn: str, *, min_size: int = 1, max_size: int = 10
) -> ConnectionPool[psycopg.Connection[DictRow]]:
    with _PG_POOL_LOCK:
        pool = _PG_POOLS.get(dsn)
        if pool is None or pool.closed:
            pool = ConnectionPool(
                conninfo=dsn,
                connection_class=psycopg.Connection[DictRow],
                min_size=min_size,
                max_size=max_size,
                kwargs={"row_factory": dict_row, "autocommit": False},
                open=True,
            )
            _PG_POOLS[dsn] = pool
        return pool


def close_all_postgres_pools() -> None:
    with _PG_POOL_LOCK:
        for pool in list(_PG_POOLS.values()):
            try:
                pool.close(timeout=2.0)
            except Exception:
                pass
        _PG_POOLS.clear()
        _PG_SCHEMA_INIT_DONE.clear()
    try:
        from .factory import clear_postgres_store_cache

        clear_postgres_store_cache()
    except Exception:
        pass


atexit.register(close_all_postgres_pools)


class PostgresStore:
    """Pooled PostgreSQL 16 + TimescaleDB repository with full BiTemporalStore method parity."""

    def __init__(self, database_url: str, *, min_size: int = 1, max_size: int = 10) -> None:
        self.database_url = database_url.strip()
        if not self.database_url:
            raise ValueError("database_url must be non-empty")
        self._pool = _get_or_create_pool(self.database_url, min_size=min_size, max_size=max_size)
        self.timescaledb_enabled: bool = False
        with _PG_POOL_LOCK:
            if self.database_url in _PG_SCHEMA_INIT_DONE:
                self.timescaledb_enabled = _PG_SCHEMA_INIT_DONE[self.database_url]
            else:
                self._init_schema()
                _PG_SCHEMA_INIT_DONE[self.database_url] = self.timescaledb_enabled

    @property
    def backend_name(self) -> str:
        return "timescaledb" if self.timescaledb_enabled else "postgres"

    def _init_schema(self) -> None:
        with self._pool.connection() as conn:
            # Cross-process advisory lock prevents concurrent CREATE TABLE IF NOT EXISTS catalog races (#39)
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_PG_DDL_ADVISORY_LOCK_KEY,))
            for stmt in POSTGRES_DDL_STATEMENTS:
                conn.execute(stmt)
            # Safe additive column migrations for existing TimescaleDB instances
            for alter_stmt in (
                "ALTER TABLE trade_journal ADD COLUMN IF NOT EXISTS initial_stop_price_usd TEXT",
                "ALTER TABLE trade_journal ADD COLUMN IF NOT EXISTS peak_favorable_price_usd TEXT",
                "ALTER TABLE trade_journal ADD COLUMN IF NOT EXISTS stop_ratchet_stage TEXT",
                "ALTER TABLE engine_leg_policy ADD COLUMN IF NOT EXISTS qualifying_window_start_utc TEXT",
                "ALTER TABLE hl_funding_history ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'settled'",
                "UPDATE trade_journal SET initial_stop_price_usd = invalidation_price_usd WHERE initial_stop_price_usd IS NULL AND invalidation_price_usd IS NOT NULL AND tp1_hit_at_utc IS NULL",
                "UPDATE trade_journal SET peak_favorable_price_usd = entry_price_usd WHERE status = 'OPEN' AND peak_favorable_price_usd IS NULL AND entry_price_usd IS NOT NULL",
                "UPDATE trade_journal SET stop_ratchet_stage = CASE WHEN tp1_hit_at_utc IS NOT NULL THEN 'TRAILING' ELSE 'INITIAL' END WHERE status = 'OPEN' AND stop_ratchet_stage IS NULL",
            ):
                conn.execute(alter_stmt)
            conn.commit()
            # Enable TimescaleDB hypertables gracefully under advisory lock if extension is available
            try:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (_PG_DDL_ADVISORY_LOCK_KEY,))
                conn.execute("CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE")
                conn.execute(
                    "SELECT create_hypertable('whale_position_snapshots', 'snapshot_ts_utc', if_not_exists => TRUE, migrate_data => TRUE)"
                )
                conn.execute(
                    "SELECT create_hypertable('live_price_ticks', 'ts_utc', chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE, migrate_data => TRUE)"
                )
                conn.execute(
                    "SELECT create_hypertable('hl_funding_history', 'ts_utc', if_not_exists => TRUE, migrate_data => TRUE)"
                )
                # Attach 1-day chunking + native 3-day TimescaleDB chunk retention to live_price_ticks in a savepoint
                try:
                    conn.execute("SAVEPOINT sp_ts_retention")
                    conn.execute(
                        "SELECT set_chunk_time_interval('live_price_ticks', INTERVAL '1 day')"
                    )
                    conn.execute(
                        "SELECT add_retention_policy('live_price_ticks', INTERVAL '3 days', if_not_exists => TRUE)"
                    )
                    conn.execute("RELEASE SAVEPOINT sp_ts_retention")
                except Exception:
                    conn.execute("ROLLBACK TO SAVEPOINT sp_ts_retention")
                    conn.execute("RELEASE SAVEPOINT sp_ts_retention")
                conn.commit()
                self.timescaledb_enabled = True
            except Exception:
                conn.rollback()
                self.timescaledb_enabled = False

    def upsert_receipt(self, rcpt: EvidenceReceipt) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO evidence_receipts
                (receipt_id, protocol_slug, chain_id, token_address, verifier_name, status, observed_at_utc, raw_payload_sha256, metrics_json)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(receipt_id) DO UPDATE SET
                    protocol_slug = EXCLUDED.protocol_slug,
                    chain_id = EXCLUDED.chain_id,
                    token_address = EXCLUDED.token_address,
                    verifier_name = EXCLUDED.verifier_name,
                    status = EXCLUDED.status,
                    observed_at_utc = EXCLUDED.observed_at_utc,
                    raw_payload_sha256 = EXCLUDED.raw_payload_sha256,
                    metrics_json = EXCLUDED.metrics_json
                """,
                (
                    rcpt.receipt_id,
                    rcpt.canonical_asset.protocol_slug,
                    rcpt.canonical_asset.chain_id,
                    rcpt.canonical_asset.token_address,
                    rcpt.verifier_name,
                    rcpt.status.value,
                    rcpt.observed_at_utc.isoformat(),
                    rcpt.raw_payload_sha256,
                    json.dumps(rcpt.extracted_metrics, sort_keys=True),
                ),
            )
            conn.commit()

    def get_active_claim(self, protocol_slug: str, claim_key: str) -> BiTemporalClaim | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM bitemporal_claims
                WHERE protocol_slug = %s AND claim_key = %s AND valid_to_utc IS NULL
                ORDER BY ingested_at_utc DESC LIMIT 1
                """,
                (protocol_slug, claim_key),
            ).fetchone()
        return self._row_to_claim(row) if row is not None else None

    def list_active_claims(self, protocol_slug: str) -> list[BiTemporalClaim]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM bitemporal_claims
                WHERE protocol_slug = %s AND valid_to_utc IS NULL
                ORDER BY claim_key ASC
                """,
                (protocol_slug,),
            ).fetchall()
        return [self._row_to_claim(r) for r in rows]

    def list_claim_history(self, protocol_slug: str, claim_key: str) -> list[BiTemporalClaim]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM bitemporal_claims
                WHERE protocol_slug = %s AND claim_key = %s
                ORDER BY valid_from_utc ASC
                """,
                (protocol_slug, claim_key),
            ).fetchall()
        return [self._row_to_claim(r) for r in rows]

    def record_claim(self, claim: BiTemporalClaim) -> BiTemporalClaim | None:
        with self._pool.connection() as conn:
            try:
                # Serialize concurrent claim updates per (protocol_slug, claim_key) & coordinate with pruning (#31,#36,#29)
                conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (_PG_PRUNE_ADVISORY_LOCK_KEY,))
                conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))",
                    (claim.protocol_slug, claim.claim_key),
                )
                prior_row = conn.execute(
                    """
                    SELECT * FROM bitemporal_claims
                    WHERE protocol_slug = %s AND claim_key = %s AND valid_to_utc IS NULL
                    ORDER BY ingested_at_utc DESC LIMIT 1
                    """,
                    (claim.protocol_slug, claim.claim_key),
                ).fetchone()
                prior = self._row_to_claim(prior_row) if prior_row is not None else None
                if prior is not None:
                    if prior.claim_value == claim.claim_value:
                        conn.rollback()
                        return prior
                    conn.execute(
                        "UPDATE bitemporal_claims SET valid_to_utc = %s, superseded_by = %s WHERE claim_id = %s",
                        (claim.valid_from_utc.isoformat(), claim.claim_id, prior.claim_id),
                    )
                conn.execute(
                    """
                    INSERT INTO bitemporal_claims
                    (claim_id, protocol_slug, claim_key, claim_value, receipt_ids_json, valid_from_utc, valid_to_utc, ingested_at_utc, superseded_by)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        claim.claim_id,
                        claim.protocol_slug,
                        claim.claim_key,
                        claim.claim_value,
                        json.dumps(claim.receipt_ids),
                        claim.valid_from_utc.isoformat(),
                        claim.valid_to_utc.isoformat() if claim.valid_to_utc else None,
                        claim.ingested_at_utc.isoformat(),
                        claim.superseded_by,
                    ),
                )
                conn.commit()
                return prior
            except Exception:
                conn.rollback()
                raise

    def log_event(
        self,
        *,
        event_id: str,
        protocol_slug: str,
        domain: str,
        severity: str,
        materiality_z: float,
        disposition: str,
        suppression_reason: str | None,
        receipt_id: str | None,
        observed_at_utc: datetime,
        payload: dict[str, Any],
    ) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO event_log
                (event_id, protocol_slug, domain, severity, materiality_z, disposition, suppression_reason, receipt_id, observed_at_utc, payload_json)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(event_id) DO UPDATE SET
                    severity = EXCLUDED.severity,
                    materiality_z = EXCLUDED.materiality_z,
                    disposition = EXCLUDED.disposition,
                    suppression_reason = EXCLUDED.suppression_reason,
                    receipt_id = EXCLUDED.receipt_id,
                    observed_at_utc = EXCLUDED.observed_at_utc,
                    payload_json = EXCLUDED.payload_json
                """,
                (
                    event_id,
                    protocol_slug,
                    domain,
                    severity,
                    float(materiality_z),
                    disposition,
                    suppression_reason,
                    receipt_id,
                    observed_at_utc.isoformat(),
                    json.dumps(payload, sort_keys=True, default=str),
                ),
            )
            conn.commit()

    def count_recent_alerts(self, *, hours: int = 24, now: datetime | None = None) -> int:
        ref = now or datetime.now(timezone.utc)
        cutoff = (ref - timedelta(hours=hours)).isoformat()
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM alert_log WHERE emitted_at_utc >= %s",
                (cutoff,),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def record_alert(
        self,
        *,
        alert_id: str,
        protocol_slug: str,
        domain: str,
        channel: str,
        brief_text: str,
        receipt_ids: list[str],
        emitted_at_utc: datetime | None = None,
    ) -> None:
        ts = (emitted_at_utc or datetime.now(timezone.utc)).isoformat()
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO alert_log
                (alert_id, protocol_slug, domain, channel, brief_text, receipt_ids_json, emitted_at_utc, false_positive)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 0)
                ON CONFLICT(alert_id) DO UPDATE SET
                    channel = EXCLUDED.channel,
                    brief_text = EXCLUDED.brief_text,
                    receipt_ids_json = EXCLUDED.receipt_ids_json,
                    emitted_at_utc = EXCLUDED.emitted_at_utc
                """,
                (alert_id, protocol_slug, domain, channel, brief_text, json.dumps(receipt_ids), ts),
            )
            conn.commit()

    def mark_alert_false_positive(self, alert_id: str) -> None:
        with self._pool.connection() as conn:
            conn.execute("UPDATE alert_log SET false_positive = 1 WHERE alert_id = %s", (alert_id,))
            conn.commit()

    def get_telemetry(self) -> WatchdogTelemetry:
        with self._pool.connection() as conn:
            r1 = conn.execute("SELECT COUNT(*) AS c FROM event_log").fetchone()
            r2 = conn.execute("SELECT COUNT(*) AS c FROM event_log WHERE disposition = 'SUPPRESSED'").fetchone()
            r3 = conn.execute("SELECT COUNT(*) AS c FROM alert_log").fetchone()
            r4 = conn.execute("SELECT COUNT(*) AS c FROM alert_log WHERE false_positive = 1").fetchone()
        tot_ev = int(r1["c"]) if r1 else 0
        filt_ev = int(r2["c"]) if r2 else 0
        emitted = int(r3["c"]) if r3 else 0
        fp = int(r4["c"]) if r4 else 0
        filt_pct = (filt_ev / tot_ev * 100.0) if tot_ev > 0 else 0.0
        fp_pct = (fp / emitted * 100.0) if emitted > 0 else 0.0
        return WatchdogTelemetry(
            total_events=tot_ev,
            filtered_zero_llm=filt_ev,
            emitted_alerts=emitted,
            marked_false_positive=fp,
            zero_llm_filter_pct=round(filt_pct, 2),
            false_positive_pct=round(fp_pct, 2),
        )

    def list_recent_activity(self, limit: int = 25) -> list[dict[str, object]]:
        with self._pool.connection() as conn:
            ev_rows = conn.execute(
                """
                SELECT event_id, protocol_slug, domain, severity, materiality_z,
                       disposition, suppression_reason, receipt_id, observed_at_utc
                FROM event_log
                ORDER BY observed_at_utc DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
            al_rows = conn.execute(
                """
                SELECT alert_id, protocol_slug, domain, channel, brief_text, emitted_at_utc
                FROM alert_log
                ORDER BY emitted_at_utc DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        feed: list[dict[str, object]] = []
        for r in ev_rows:
            feed.append(
                {
                    "kind": "event",
                    "id": r["event_id"],
                    "protocol_slug": r["protocol_slug"],
                    "domain": r["domain"],
                    "severity": r["severity"],
                    "materiality_z": float(r["materiality_z"]),
                    "disposition": r["disposition"],
                    "detail": r["suppression_reason"] or f"z={float(r['materiality_z']):.2f}",
                    "receipt_id": r["receipt_id"],
                    "timestamp_utc": r["observed_at_utc"],
                }
            )
        for r in al_rows:
            feed.append(
                {
                    "kind": "alert",
                    "id": r["alert_id"],
                    "protocol_slug": r["protocol_slug"],
                    "domain": r["domain"],
                    "severity": "ALERT",
                    "materiality_z": 0.0,
                    "disposition": f"ALERT:{r['channel']}",
                    "detail": str(r["brief_text"])[:140],
                    "receipt_id": None,
                    "timestamp_utc": r["emitted_at_utc"],
                }
            )
        feed.sort(key=lambda item: str(item["timestamp_utc"]), reverse=True)
        return feed[:limit]

    def get_daily_budget(self, *, day_utc: str | None = None, default_cap_usd: float = 10.0) -> dict[str, object]:
        day = day_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        cap_default = Decimal(str(default_cap_usd)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
        with self._pool.connection() as conn:
            row = conn.execute("SELECT * FROM budget_ledger WHERE day_utc = %s", (day,)).fetchone()
        if row is None:
            return {
                "day_utc": day,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "estimated_cost_usd": 0.0,
                "reserved_cost_usd": 0.0,
                "calls_count": 0,
                "hard_cap_usd": float(cap_default),
                "remaining_usd": float(cap_default),
                "exceeded": False,
            }
        spent = Decimal(str(row["estimated_cost_usd"]))
        reserved = max(Decimal("0"), Decimal(str(row.get("reserved_cost_usd", "0"))))
        cap = Decimal(str(row["hard_cap_usd"]))
        effective = spent + reserved
        remaining = max(Decimal("0"), cap - effective)
        return {
            "day_utc": row["day_utc"],
            "prompt_tokens": int(row["prompt_tokens"]),
            "completion_tokens": int(row["completion_tokens"]),
            "estimated_cost_usd": float(spent.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)),
            "reserved_cost_usd": float(reserved.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)),
            "calls_count": int(row["calls_count"]),
            "hard_cap_usd": float(cap.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)),
            "remaining_usd": float(remaining.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)),
            "exceeded": effective >= cap,
        }

    def reserve_llm_budget(
        self,
        *,
        projected_cost_usd: float,
        hard_cap_usd: float = 10.0,
        day_utc: str | None = None,
    ) -> tuple[str, float]:
        day = day_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        req_cost = max(Decimal("0"), Decimal(str(projected_cost_usd)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN))
        cap_in = Decimal(str(hard_cap_usd)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
        with self._pool.connection() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO budget_ledger (day_utc, prompt_tokens, completion_tokens, estimated_cost_usd, reserved_cost_usd, calls_count, hard_cap_usd)
                    VALUES (%s, 0, 0, 0, 0, 0, %s)
                    ON CONFLICT(day_utc) DO NOTHING
                    """,
                    (day, cap_in),
                )
                row = conn.execute(
                    "SELECT * FROM budget_ledger WHERE day_utc = %s FOR UPDATE",
                    (day,),
                ).fetchone()
                assert row is not None
                spent = Decimal(str(row["estimated_cost_usd"]))
                reserved = max(Decimal("0"), Decimal(str(row["reserved_cost_usd"])))
                effective_cap = min(Decimal(str(row["hard_cap_usd"])), cap_in)
                if effective_cap <= Decimal("0") or spent + reserved >= effective_cap or (spent + reserved + req_cost) > effective_cap:
                    conn.rollback()
                    raise PermissionError(
                        f"Daily LLM budget cap reached (${spent + reserved:.4f} committed/in-flight + ${req_cost:.4f} > ${effective_cap:.2f} UTC)"
                    )
                conn.execute(
                    """
                    UPDATE budget_ledger
                    SET reserved_cost_usd = reserved_cost_usd + %s,
                        hard_cap_usd = LEAST(hard_cap_usd, %s)
                    WHERE day_utc = %s
                    """,
                    (req_cost, cap_in, day),
                )
                conn.commit()
                return day, float(req_cost)
            except Exception:
                conn.rollback()
                raise

    def reconcile_llm_budget(
        self,
        *,
        day_utc: str,
        reserved_cost_usd: float,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        actual_cost_usd: float = 0.0,
        hard_cap_usd: float = 10.0,
        count_call: bool = True,
    ) -> dict[str, object]:
        res_d = max(Decimal("0"), Decimal(str(reserved_cost_usd)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN))
        act_d = max(Decimal("0"), Decimal(str(actual_cost_usd)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN))
        cap_d = Decimal(str(hard_cap_usd)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
        with self._pool.connection() as conn:
            conn.execute(
                """
                UPDATE budget_ledger
                SET reserved_cost_usd = GREATEST(0, reserved_cost_usd - %s),
                    prompt_tokens = prompt_tokens + %s,
                    completion_tokens = completion_tokens + %s,
                    estimated_cost_usd = estimated_cost_usd + %s,
                    calls_count = calls_count + %s,
                    hard_cap_usd = LEAST(hard_cap_usd, %s)
                WHERE day_utc = %s
                """,
                (res_d, int(prompt_tokens), int(completion_tokens), act_d, 1 if count_call else 0, cap_d, day_utc),
            )
            conn.commit()
        return self.get_daily_budget(day_utc=day_utc, default_cap_usd=hard_cap_usd)

    def record_llm_spend(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        estimated_cost_usd: float,
        hard_cap_usd: float = 10.0,
        day_utc: str | None = None,
    ) -> dict[str, object]:
        day = day_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        cost_d = max(Decimal("0"), Decimal(str(estimated_cost_usd)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN))
        cap_d = Decimal(str(hard_cap_usd)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO budget_ledger (day_utc, prompt_tokens, completion_tokens, estimated_cost_usd, calls_count, hard_cap_usd)
                VALUES (%s, %s, %s, %s, 1, %s)
                ON CONFLICT(day_utc) DO UPDATE SET
                    prompt_tokens = budget_ledger.prompt_tokens + EXCLUDED.prompt_tokens,
                    completion_tokens = budget_ledger.completion_tokens + EXCLUDED.completion_tokens,
                    estimated_cost_usd = budget_ledger.estimated_cost_usd + EXCLUDED.estimated_cost_usd,
                    calls_count = budget_ledger.calls_count + 1,
                    hard_cap_usd = LEAST(budget_ledger.hard_cap_usd, EXCLUDED.hard_cap_usd)
                """,
                (day, int(prompt_tokens), int(completion_tokens), cost_d, cap_d),
            )
            conn.commit()
        return self.get_daily_budget(day_utc=day, default_cap_usd=hard_cap_usd)

    def list_portfolio(self) -> list[dict[str, str]]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT protocol_slug, status, notes, updated_at_utc
                FROM portfolio_holdings
                ORDER BY CASE status WHEN 'holding' THEN 0 ELSE 1 END, updated_at_utc DESC
                """
            ).fetchall()
        return [
            {
                "protocol_slug": str(r["protocol_slug"]),
                "status": str(r["status"]),
                "notes": str(r["notes"]),
                "updated_at_utc": str(r["updated_at_utc"]),
            }
            for r in rows
        ]

    def upsert_portfolio_item(self, *, protocol_slug: str, status: str = "holding", notes: str = "") -> dict[str, str]:
        clean_status = status if status in {"holding", "watching"} else "holding"
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO portfolio_holdings (protocol_slug, status, notes, updated_at_utc)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT(protocol_slug) DO UPDATE SET
                    status = EXCLUDED.status,
                    notes = EXCLUDED.notes,
                    updated_at_utc = EXCLUDED.updated_at_utc
                """,
                (protocol_slug, clean_status, notes[:300], now_iso),
            )
            conn.commit()
        return {"protocol_slug": protocol_slug, "status": clean_status, "notes": notes[:300], "updated_at_utc": now_iso}

    def remove_portfolio_item(self, protocol_slug: str) -> bool:
        with self._pool.connection() as conn:
            cur = conn.execute("DELETE FROM portfolio_holdings WHERE protocol_slug = %s", (protocol_slug,))
            conn.commit()
            return int(cur.rowcount or 0) > 0

    def get_state(self, key: str) -> str | None:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT value FROM runtime_state WHERE key = %s", (key,)).fetchone()
        return str(row["value"]) if row else None

    def set_state(self, key: str, value: str) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO runtime_state (key, value, updated_at_utc)
                VALUES (%s, %s, %s)
                ON CONFLICT(key) DO UPDATE SET
                    value = EXCLUDED.value,
                    updated_at_utc = EXCLUDED.updated_at_utc
                """,
                (key, value, now_iso),
            )
            conn.commit()

    def get_recent_locked_setup(
        self,
        *,
        asset_symbol: str,
        direction: str,
        horizon: str,
        within_hours: int = 24,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        ref = now or datetime.now(timezone.utc)
        cutoff = (ref - timedelta(hours=within_hours)).isoformat()
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM opportunity_setups
                WHERE asset_symbol = %s AND direction = %s AND horizon = %s
                  AND locked_in_ledger = 1 AND created_at_utc >= %s
                ORDER BY created_at_utc DESC LIMIT 1
                """,
                (asset_symbol.upper(), direction, horizon, cutoff),
            ).fetchone()
        return self._row_to_opportunity_dict(row) if row is not None else None

    def upsert_opportunity_setup(self, setup: OpportunitySetup) -> None:
        with self._pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (_PG_PRUNE_ADVISORY_LOCK_KEY,))
            conn.execute(
                """
                INSERT INTO opportunity_setups (
                    setup_id, asset_symbol, protocol_slug, display_name, linkage_status,
                    direction, primary_engine, engines_fired_json, score, sub_scores_json,
                    horizon, reference_price_usd, btc_benchmark_price_usd, day_volume_usd,
                    depth_2pct_usd, why_now, invalidation_json, bear_risk, bear_gate_d2_passed,
                    cex_flow_shadow_note, unlock_warning, unlock_days_away, unlock_pct_supply,
                    receipt_ids_json, metrics_json, venue_links_json,
                    traps_detected_json, locked_in_ledger, ledger_commit_hash, created_at_utc,
                    resolve_at_utc, status
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'OPEN'
                )
                ON CONFLICT(setup_id) DO UPDATE SET
                    primary_engine = EXCLUDED.primary_engine,
                    engines_fired_json = EXCLUDED.engines_fired_json,
                    score = EXCLUDED.score,
                    sub_scores_json = EXCLUDED.sub_scores_json,
                    why_now = EXCLUDED.why_now,
                    invalidation_json = CASE WHEN opportunity_setups.locked_in_ledger = 1 THEN opportunity_setups.invalidation_json ELSE EXCLUDED.invalidation_json END,
                    bear_risk = CASE WHEN EXCLUDED.bear_risk IS NOT NULL THEN EXCLUDED.bear_risk ELSE opportunity_setups.bear_risk END,
                    bear_gate_d2_passed = CASE WHEN EXCLUDED.bear_risk IS NOT NULL THEN EXCLUDED.bear_gate_d2_passed ELSE opportunity_setups.bear_gate_d2_passed END,
                    cex_flow_shadow_note = EXCLUDED.cex_flow_shadow_note,
                    unlock_warning = EXCLUDED.unlock_warning,
                    unlock_days_away = EXCLUDED.unlock_days_away,
                    unlock_pct_supply = EXCLUDED.unlock_pct_supply,
                    receipt_ids_json = EXCLUDED.receipt_ids_json,
                    metrics_json = CASE WHEN opportunity_setups.locked_in_ledger = 1 THEN opportunity_setups.metrics_json ELSE EXCLUDED.metrics_json END,
                    venue_links_json = EXCLUDED.venue_links_json,
                    traps_detected_json = EXCLUDED.traps_detected_json,
                    locked_in_ledger = GREATEST(opportunity_setups.locked_in_ledger, EXCLUDED.locked_in_ledger),
                    ledger_commit_hash = COALESCE(opportunity_setups.ledger_commit_hash, EXCLUDED.ledger_commit_hash)
                """,
                (
                    setup.setup_id,
                    setup.asset_symbol.upper(),
                    setup.protocol_slug,
                    setup.display_name,
                    setup.linkage_status.value,
                    setup.direction.value,
                    setup.primary_engine.value,
                    json.dumps([e.value for e in setup.engines_fired]),
                    str(setup.score),
                    setup.sub_scores.model_dump_json(),
                    setup.horizon.value,
                    str(setup.reference_price_usd) if setup.reference_price_usd is not None else None,
                    str(setup.btc_benchmark_price_usd) if setup.btc_benchmark_price_usd is not None else None,
                    str(setup.day_volume_usd) if setup.day_volume_usd is not None else None,
                    str(setup.depth_2pct_usd) if setup.depth_2pct_usd is not None else None,
                    setup.why_now,
                    setup.invalidation.model_dump_json(),
                    setup.bear_risk,
                    1 if setup.bear_gate_d2_passed else 0,
                    setup.cex_flow_shadow_note,
                    setup.unlock_warning,
                    setup.unlock_days_away,
                    str(setup.unlock_pct_supply) if setup.unlock_pct_supply is not None else None,
                    json.dumps(setup.receipt_ids),
                    json.dumps(setup.metrics, sort_keys=True),
                    json.dumps(setup.venue_links, sort_keys=True),
                    json.dumps(setup.traps_detected),
                    1 if setup.locked_in_ledger else 0,
                    setup.ledger_commit_hash,
                    setup.created_at_utc.isoformat(),
                    setup.resolve_at_utc.isoformat(),
                ),
            )
            conn.commit()

    def get_opportunity_setup_by_id(self, setup_id: str) -> dict[str, Any] | None:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT * FROM opportunity_setups WHERE setup_id = %s", (setup_id,)).fetchone()
        return self._row_to_opportunity_dict(row) if row is not None else None

    def open_journal_trade(
        self,
        *,
        asset_symbol: str,
        direction: str,
        entry_price_usd: Decimal,
        display_name: str | None = None,
        setup_id: str | None = None,
        protocol_slug: str | None = None,
        invalidation_price_usd: Decimal | None = None,
        target_price_usd: Decimal | None = None,
        tp1_price_usd: Decimal | None = None,
        size_usd: Decimal | None = None,
        trade_mode: str = "manual",
        primary_engine: str | None = None,
        notes: str = "",
        opened_at_utc: datetime | None = None,
    ) -> dict[str, Any]:
        if entry_price_usd <= Decimal("0"):
            raise ValueError("entry_price_usd must be > 0")
        now = opened_at_utc or datetime.now(timezone.utc)
        norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
        norm_mode = "paper_auto" if trade_mode.strip().lower() == "paper_auto" else "manual"
        sym = asset_symbol.strip().upper()
        tid = f"TRD-{now.strftime('%Y%m%d')}-{secrets.token_hex(4)}"
        size_str = str(size_usd) if size_usd is not None and size_usd > Decimal("0") else None
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO trade_journal (
                    trade_id, setup_id, asset_symbol, protocol_slug, display_name,
                    direction, entry_price_usd, invalidation_price_usd, initial_stop_price_usd,
                    target_price_usd, tp1_price_usd, peak_favorable_price_usd, stop_ratchet_stage,
                    size_usd, remaining_size_usd, trade_mode, primary_engine,
                    notes, status, opened_at_utc
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'INITIAL', %s, %s, %s, %s, %s, 'OPEN', %s)
                """,
                (
                    tid,
                    setup_id,
                    sym,
                    protocol_slug,
                    (display_name or sym).strip(),
                    norm_dir,
                    str(entry_price_usd),
                    str(invalidation_price_usd) if invalidation_price_usd is not None else None,
                    str(invalidation_price_usd) if invalidation_price_usd is not None else None,
                    str(target_price_usd) if target_price_usd is not None else None,
                    str(tp1_price_usd) if tp1_price_usd is not None else None,
                    str(entry_price_usd),
                    size_str,
                    size_str,
                    norm_mode,
                    primary_engine,
                    notes.strip()[:500],
                    now.isoformat(),
                ),
            )
            row = conn.execute("SELECT * FROM trade_journal WHERE trade_id = %s", (tid,)).fetchone()
            conn.commit()
        assert row is not None
        return self._row_to_journal_dict(row)

    def record_journal_tp1_partial(
        self,
        trade_id: str,
        *,
        tp1_fill_price_usd: Decimal,
        partial_fraction: Decimal = Decimal("0.5"),
        fee_usd: Decimal = Decimal("0.00"),
        hit_at_utc: datetime | None = None,
    ) -> tuple[dict[str, Any], bool]:
        ts = (hit_at_utc or datetime.now(timezone.utc)).isoformat()
        with self._pool.connection() as conn:
            try:
                row = conn.execute(
                    "SELECT * FROM trade_journal WHERE trade_id = %s FOR UPDATE",
                    (trade_id,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    raise KeyError(f"Trade '{trade_id}' not found")
                trade = self._row_to_journal_dict(row)
                if trade["status"] != "OPEN" or trade.get("tp1_hit_at_utc"):
                    conn.rollback()
                    return trade, False

                entry_px = Decimal(str(trade["entry_price_usd"]))
                norm_dir = "SHORT" if "SHORT" in str(trade["direction"]).upper() else "LONG"
                base_size_raw = trade.get("remaining_size_usd") or trade.get("size_usd")
                total_size = Decimal(str(base_size_raw)) if base_size_raw else Decimal("0")
                booked_size = (total_size * partial_fraction).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                rem_size = max(Decimal("0.00"), (total_size - booked_size).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))
                _, partial_pnl_usd = compute_trade_pnl_decimal(
                    direction=str(trade["direction"]),
                    entry_price_usd=entry_px,
                    exit_or_mark_price_usd=tp1_fill_price_usd,
                    size_usd=booked_size if booked_size > Decimal("0") else None,
                )
                net_partial = ((partial_pnl_usd or Decimal("0.00")) - fee_usd).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                be_stop = (
                    entry_px * Decimal("0.9975") if norm_dir == "SHORT" else entry_px * Decimal("1.0025")
                ).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_EVEN)
                cur_stop_raw = trade.get("invalidation_price_usd")
                if cur_stop_raw:
                    try:
                        cur_stop = Decimal(str(cur_stop_raw))
                        if (norm_dir == "LONG" and cur_stop > be_stop) or (norm_dir == "SHORT" and Decimal("0") < cur_stop < be_stop):
                            be_stop = cur_stop
                    except InvalidOperation:
                        pass
                cur_peak_raw = trade.get("peak_favorable_price_usd")
                peak_px = tp1_fill_price_usd
                if cur_peak_raw:
                    try:
                        cur_peak = Decimal(str(cur_peak_raw))
                        if (norm_dir == "LONG" and cur_peak > peak_px) or (norm_dir == "SHORT" and Decimal("0") < cur_peak < peak_px):
                            peak_px = cur_peak
                    except InvalidOperation:
                        pass
                init_stop = trade.get("initial_stop_price_usd") or trade.get("invalidation_price_usd")
                be_stop_str = format(be_stop, "f")
                if "." in be_stop_str:
                    be_stop_str = be_stop_str.rstrip("0").rstrip(".")
                be_stop_str = be_stop_str or "0"
                prev_notes = str(trade.get("notes") or "").strip()
                tp1_note = f"TP1 50% booked @ ${tp1_fill_price_usd} (+${net_partial}); Stop->BE+Trail"
                merged_notes = f"{prev_notes} | {tp1_note}"[:500] if prev_notes else tp1_note
                cur = conn.execute(
                    """
                    UPDATE trade_journal
                    SET tp1_hit_at_utc = %s,
                        tp1_realized_usd = %s,
                        remaining_size_usd = %s,
                        invalidation_price_usd = %s,
                        initial_stop_price_usd = %s,
                        peak_favorable_price_usd = %s,
                        stop_ratchet_stage = 'TRAILING',
                        fee_usd = %s,
                        notes = %s
                    WHERE trade_id = %s AND status = 'OPEN' AND tp1_hit_at_utc IS NULL
                    """,
                    (
                        ts,
                        str(net_partial),
                        str(rem_size) if total_size > Decimal("0") else None,
                        be_stop_str,
                        str(init_stop) if init_stop is not None else None,
                        str(peak_px),
                        str(fee_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)),
                        merged_notes,
                        trade_id,
                    ),
                )
                updated_row = conn.execute("SELECT * FROM trade_journal WHERE trade_id = %s", (trade_id,)).fetchone()
                conn.commit()
                assert updated_row is not None
                return self._row_to_journal_dict(updated_row), (cur.rowcount == 1)
            except Exception:
                conn.rollback()
                raise

    def update_journal_trailing_state(
        self,
        trade_id: str,
        *,
        peak_favorable_price_usd: Decimal | None = None,
        new_stop_price_usd: Decimal | None = None,
        stop_ratchet_stage: str | None = None,
        note_append: str | None = None,
    ) -> tuple[dict[str, Any], bool, bool]:
        """Atomically tighten stop & advance peak MFE on an OPEN trade (monotonic: never loosens stop).

        Returns `(updated_trade, changed, stage_upgraded)` so concurrent callers know strictly whether
        this transaction committed a stage transition.
        """
        stage_rank = {"INITIAL": 0, "BREAKEVEN": 1, "TRAILING": 2}
        with self._pool.connection() as conn:
            try:
                row = conn.execute(
                    "SELECT * FROM trade_journal WHERE trade_id = %s FOR UPDATE",
                    (trade_id,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    raise KeyError(f"Trade '{trade_id}' not found")
                trade = self._row_to_journal_dict(row)
                if trade["status"] != "OPEN":
                    conn.rollback()
                    return trade, False, False

                norm_dir = "SHORT" if "SHORT" in str(trade["direction"]).upper() else "LONG"
                cur_peak_raw = trade.get("peak_favorable_price_usd") or trade.get("entry_price_usd")
                cur_peak = Decimal(str(cur_peak_raw)) if cur_peak_raw else Decimal("0")
                next_peak = cur_peak
                changed = False
                if peak_favorable_price_usd is not None and peak_favorable_price_usd > Decimal("0"):
                    if cur_peak <= Decimal("0") or (
                        (norm_dir == "LONG" and peak_favorable_price_usd > cur_peak)
                        or (norm_dir == "SHORT" and peak_favorable_price_usd < cur_peak)
                    ):
                        next_peak = peak_favorable_price_usd
                        changed = True

                cur_stop_raw = trade.get("invalidation_price_usd")
                cur_stop = Decimal(str(cur_stop_raw)) if cur_stop_raw else None
                next_stop = cur_stop
                if new_stop_price_usd is not None and new_stop_price_usd > Decimal("0"):
                    if cur_stop is None or (
                        (norm_dir == "LONG" and new_stop_price_usd > cur_stop)
                        or (norm_dir == "SHORT" and new_stop_price_usd < cur_stop)
                    ):
                        next_stop = new_stop_price_usd
                        changed = True

                cur_stage = str(trade.get("stop_ratchet_stage") or "INITIAL").upper()
                next_stage = cur_stage
                stage_upgraded = False
                if stop_ratchet_stage:
                    cand_stage = stop_ratchet_stage.strip().upper()
                    if stage_rank.get(cand_stage, 0) > stage_rank.get(cur_stage, 0):
                        next_stage = cand_stage
                        stage_upgraded = True
                        changed = True

                if not changed:
                    conn.rollback()
                    return trade, False, False

                init_stop = trade.get("initial_stop_price_usd")
                if init_stop is None and not trade.get("tp1_hit_at_utc") and cur_stage == "INITIAL":
                    init_stop = trade.get("invalidation_price_usd")
                notes = str(trade.get("notes") or "").strip()
                if note_append and (stage_upgraded or next_stop != cur_stop):
                    clean_append = note_append.strip()
                    if clean_append and clean_append not in notes:
                        notes = f"{notes} | {clean_append}"[:500] if notes else clean_append[:500]

                conn.execute(
                    """
                    UPDATE trade_journal
                    SET peak_favorable_price_usd = %s,
                        invalidation_price_usd = %s,
                        initial_stop_price_usd = %s,
                        stop_ratchet_stage = %s,
                        notes = %s
                    WHERE trade_id = %s AND status = 'OPEN'
                    """,
                    (
                        str(next_peak) if next_peak > Decimal("0") else None,
                        str(next_stop) if next_stop is not None else None,
                        str(init_stop) if init_stop is not None else None,
                        next_stage,
                        notes,
                        trade_id,
                    ),
                )
                updated_row = conn.execute("SELECT * FROM trade_journal WHERE trade_id = %s", (trade_id,)).fetchone()
                conn.commit()
                assert updated_row is not None
                return self._row_to_journal_dict(updated_row), True, stage_upgraded
            except Exception:
                conn.rollback()
                raise

    def backfill_open_journal_protection(
        self,
        trade_id: str,
        *,
        initial_stop_price_usd: Decimal | None = None,
        tp1_price_usd: Decimal | None = None,
        target_price_usd: Decimal | None = None,
        peak_favorable_price_usd: Decimal | None = None,
        stop_ratchet_stage: str | None = None,
    ) -> dict[str, Any]:
        """Idempotently populate missing TP1 / initial_stop / active stop / peak fields on legacy OPEN trades."""
        with self._pool.connection() as conn:
            try:
                row = conn.execute(
                    "SELECT * FROM trade_journal WHERE trade_id = %s FOR UPDATE",
                    (trade_id,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    raise KeyError(f"Trade '{trade_id}' not found")
                trade = self._row_to_journal_dict(row)
                if trade["status"] != "OPEN":
                    conn.rollback()
                    return trade

                init_stop = trade.get("initial_stop_price_usd")
                if init_stop is None:
                    if initial_stop_price_usd is not None:
                        init_stop = str(initial_stop_price_usd)
                    elif not trade.get("tp1_hit_at_utc"):
                        init_stop = trade.get("invalidation_price_usd")
                active_stop = trade.get("invalidation_price_usd") or (
                    str(initial_stop_price_usd) if initial_stop_price_usd is not None else None
                )
                tp1 = trade.get("tp1_price_usd") or (str(tp1_price_usd) if tp1_price_usd is not None else None)
                tgt = trade.get("target_price_usd") or (str(target_price_usd) if target_price_usd is not None else None)
                norm_dir = "SHORT" if "SHORT" in str(trade["direction"]).upper() else "LONG"
                cur_peak_raw = trade.get("peak_favorable_price_usd") or trade.get("entry_price_usd")
                cur_peak = Decimal(str(cur_peak_raw)) if cur_peak_raw else Decimal("0")
                next_peak = cur_peak
                if peak_favorable_price_usd is not None and peak_favorable_price_usd > Decimal("0"):
                    if cur_peak <= Decimal("0") or (
                        (norm_dir == "LONG" and peak_favorable_price_usd > cur_peak)
                        or (norm_dir == "SHORT" and peak_favorable_price_usd < cur_peak)
                    ):
                        next_peak = peak_favorable_price_usd
                stage = trade.get("stop_ratchet_stage") or stop_ratchet_stage or "INITIAL"

                conn.execute(
                    """
                    UPDATE trade_journal
                    SET invalidation_price_usd = %s,
                        initial_stop_price_usd = %s,
                        tp1_price_usd = %s,
                        target_price_usd = %s,
                        peak_favorable_price_usd = %s,
                        stop_ratchet_stage = %s
                    WHERE trade_id = %s AND status = 'OPEN'
                    """,
                    (
                        str(active_stop) if active_stop is not None else None,
                        str(init_stop) if init_stop is not None else None,
                        str(tp1) if tp1 is not None else None,
                        str(tgt) if tgt is not None else None,
                        str(next_peak) if next_peak > Decimal("0") else None,
                        str(stage),
                        trade_id,
                    ),
                )
                updated_row = conn.execute("SELECT * FROM trade_journal WHERE trade_id = %s", (trade_id,)).fetchone()
                conn.commit()
                assert updated_row is not None
                return self._row_to_journal_dict(updated_row)
            except Exception:
                conn.rollback()
                raise

    def has_recent_stop_loss_for_symbol(
        self,
        asset_symbol: str,
        *,
        direction: str,
        within_hours: int = 48,
        now: datetime | None = None,
    ) -> bool:
        """Return True if a realized-loss stop exit closed on (symbol, direction) within `[now - within_hours, now]`."""
        if within_hours <= 0:
            return False
        sym = asset_symbol.strip().upper()
        norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
        ref_now = now or datetime.now(timezone.utc)
        cutoff = ref_now - timedelta(hours=within_hours)
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT closed_at_utc, exit_reason, realized_pnl_pct, realized_pnl_usd, notes
                FROM trade_journal
                WHERE status = 'CLOSED'
                  AND trade_mode = 'paper_auto'
                  AND UPPER(asset_symbol) = %s
                  AND direction = %s
                  AND closed_at_utc IS NOT NULL
                ORDER BY closed_at_utc DESC
                """,
                (sym, norm_dir),
            ).fetchall()
        for r in rows:
            try:
                closed_dt = datetime.fromisoformat(str(r["closed_at_utc"]))
                if closed_dt.tzinfo is None:
                    closed_dt = closed_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if closed_dt < cutoff or closed_dt > ref_now:
                continue
            reason = str(r["exit_reason"] or "").upper()
            notes_up = str(r["notes"] or "").upper()
            is_stop_exit = reason in {"STOP_HIT", "BREAKEVEN_STOP", "TP1_THEN_BREAKEVEN", "TRAILING_STOP_PROFIT"} or (
                not reason and "STOP HIT" in notes_up
            )
            if not is_stop_exit:
                continue
            pnl_usd: Decimal | None = None
            if r["realized_pnl_usd"] is not None:
                try:
                    pnl_usd = Decimal(str(r["realized_pnl_usd"]))
                except InvalidOperation:
                    pnl_usd = None
            try:
                pnl_pct = Decimal(str(r["realized_pnl_pct"])) if r["realized_pnl_pct"] is not None else Decimal("0")
            except InvalidOperation:
                pnl_pct = Decimal("0")
            realized_loss = (pnl_usd < Decimal("0")) if pnl_usd is not None else (pnl_pct < Decimal("0"))
            if realized_loss:
                return True
        return False

    def has_journal_trade_for_setup(self, setup_id: str) -> bool:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT 1 FROM trade_journal WHERE setup_id = %s LIMIT 1", (setup_id,)).fetchone()
        return row is not None

    def has_open_journal_trade_for_symbol(self, asset_symbol: str, *, direction: str | None = None) -> bool:
        sym = asset_symbol.strip().upper()
        with self._pool.connection() as conn:
            if direction:
                norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
                row = conn.execute(
                    "SELECT 1 FROM trade_journal WHERE status = 'OPEN' AND UPPER(asset_symbol) = %s AND direction = %s LIMIT 1",
                    (sym, norm_dir),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM trade_journal WHERE status = 'OPEN' AND UPPER(asset_symbol) = %s LIMIT 1",
                    (sym,),
                ).fetchone()
        return row is not None

    def mark_journal_alert_sent(self, trade_id: str, *, kind: str, sent_at_utc: datetime | None = None) -> None:
        if kind == "stop":
            col = "stop_alert_sent_at_utc"
        elif kind == "target":
            col = "target_alert_sent_at_utc"
        else:
            raise ValueError(f"Unsupported journal alert kind: {kind!r}")
        ts = (sent_at_utc or datetime.now(timezone.utc)).isoformat()
        with self._pool.connection() as conn:
            conn.execute(cast(LiteralString, f"UPDATE trade_journal SET {col} = %s WHERE trade_id = %s"), (ts, trade_id))
            conn.commit()

    def get_journal_trade(self, trade_id: str) -> dict[str, Any] | None:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT * FROM trade_journal WHERE trade_id = %s", (trade_id,)).fetchone()
        return self._row_to_journal_dict(row) if row is not None else None

    def list_journal_trades(self, *, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._pool.connection() as conn:
            if status:
                if limit > 0:
                    rows = conn.execute(
                        "SELECT * FROM trade_journal WHERE status = %s ORDER BY opened_at_utc DESC LIMIT %s",
                        (status.upper(), limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM trade_journal WHERE status = %s ORDER BY opened_at_utc DESC",
                        (status.upper(),),
                    ).fetchall()
            elif limit > 0:
                rows = conn.execute(
                    "SELECT * FROM trade_journal ORDER BY CASE WHEN status = 'OPEN' THEN 0 ELSE 1 END, opened_at_utc DESC LIMIT %s",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM trade_journal ORDER BY CASE WHEN status = 'OPEN' THEN 0 ELSE 1 END, opened_at_utc DESC"
                ).fetchall()
        return [self._row_to_journal_dict(r) for r in rows]

    def close_journal_trade_with_status(
        self,
        trade_id: str,
        *,
        exit_price_usd: Decimal,
        notes: str | None = None,
        closed_at_utc: datetime | None = None,
        fee_usd: Decimal | None = None,
        funding_usd: Decimal | None = None,
        exit_reason: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        if exit_price_usd <= Decimal("0"):
            raise ValueError("exit_price_usd must be > 0")
        now = closed_at_utc or datetime.now(timezone.utc)
        with self._pool.connection() as conn:
            try:
                row = conn.execute(
                    "SELECT * FROM trade_journal WHERE trade_id = %s FOR UPDATE",
                    (trade_id,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    raise KeyError(f"Trade '{trade_id}' not found")
                trade = self._row_to_journal_dict(row)
                if trade["status"] == "CLOSED":
                    conn.rollback()
                    return trade, False

                entry_px = Decimal(str(trade["entry_price_usd"]))
                orig_size: Decimal | None = None
                if trade.get("size_usd"):
                    try:
                        orig_size = Decimal(str(trade["size_usd"]))
                    except InvalidOperation:
                        orig_size = None
                rem_size = orig_size
                if trade.get("remaining_size_usd"):
                    try:
                        rem_size = Decimal(str(trade["remaining_size_usd"]))
                    except InvalidOperation:
                        rem_size = orig_size

                pnl_pct, rem_pnl_usd = compute_trade_pnl_decimal(
                    direction=str(trade["direction"]),
                    entry_price_usd=entry_px,
                    exit_or_mark_price_usd=exit_price_usd,
                    size_usd=rem_size,
                )
                prior_tp1_usd = Decimal(str(trade["tp1_realized_usd"])) if trade.get("tp1_realized_usd") else Decimal("0.00")
                prior_fee_usd = Decimal(str(trade["fee_usd"])) if trade.get("fee_usd") else Decimal("0.00")
                added_fee_usd = fee_usd if fee_usd is not None else Decimal("0.00")
                total_fee_usd = (prior_fee_usd + added_fee_usd).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                fund_usd = (funding_usd if funding_usd is not None else Decimal("0.00")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_EVEN
                )
                pnl_usd: Decimal | None = None
                if rem_pnl_usd is not None:
                    pnl_usd = (prior_tp1_usd + rem_pnl_usd - added_fee_usd + fund_usd).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_EVEN
                    )
                    if orig_size is not None and orig_size > Decimal("0") and (
                        trade.get("tp1_hit_at_utc") or added_fee_usd != Decimal("0") or fund_usd != Decimal("0")
                    ):
                        pnl_pct = ((pnl_usd / orig_size) * Decimal("100")).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_EVEN
                        )

                final_notes = notes.strip()[:500] if notes is not None else str(trade.get("notes") or "")
                cur = conn.execute(
                    """
                    UPDATE trade_journal
                    SET status = 'CLOSED',
                        closed_at_utc = %s,
                        exit_price_usd = %s,
                        realized_pnl_pct = %s,
                        realized_pnl_usd = %s,
                        remaining_size_usd = '0.00',
                        fee_usd = %s,
                        funding_usd = %s,
                        exit_reason = %s,
                        notes = %s
                    WHERE trade_id = %s AND status = 'OPEN'
                    """,
                    (
                        now.isoformat(),
                        str(exit_price_usd),
                        str(pnl_pct),
                        str(pnl_usd) if pnl_usd is not None else None,
                        str(total_fee_usd) if (fee_usd is not None or trade.get("fee_usd")) else None,
                        str(fund_usd) if funding_usd is not None else None,
                        exit_reason,
                        final_notes,
                        trade_id,
                    ),
                )
                closed_row = conn.execute("SELECT * FROM trade_journal WHERE trade_id = %s", (trade_id,)).fetchone()
                conn.commit()
                if closed_row is None:
                    raise KeyError(f"Trade '{trade_id}' not found")
                return self._row_to_journal_dict(closed_row), (cur.rowcount == 1)
            except Exception:
                conn.rollback()
                raise

    def close_journal_trade(
        self,
        trade_id: str,
        *,
        exit_price_usd: Decimal,
        notes: str | None = None,
        closed_at_utc: datetime | None = None,
        fee_usd: Decimal | None = None,
        funding_usd: Decimal | None = None,
        exit_reason: str | None = None,
    ) -> dict[str, Any]:
        row, _ = self.close_journal_trade_with_status(
            trade_id,
            exit_price_usd=exit_price_usd,
            notes=notes,
            closed_at_utc=closed_at_utc,
            fee_usd=fee_usd,
            funding_usd=funding_usd,
            exit_reason=exit_reason,
        )
        return row

    def delete_journal_trade(self, trade_id: str) -> bool:
        with self._pool.connection() as conn:
            cur = conn.execute("DELETE FROM trade_journal WHERE trade_id = %s", (trade_id,))
            conn.commit()
            return int(cur.rowcount or 0) > 0

    def list_opportunity_setups(
        self,
        *,
        status: str | None = None,
        min_score: Decimal | None = None,
        engine: str | None = None,
        horizon: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = %s")
            params.append(status)
        if engine:
            clauses.append("primary_engine = %s")
            params.append(engine)
        if horizon:
            clauses.append("horizon = %s")
            params.append(horizon)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._pool.connection() as conn:
            rows = conn.execute(
                cast(
                    LiteralString,
                    f"""
                SELECT * FROM opportunity_setups
                {where_sql}
                ORDER BY locked_in_ledger DESC, CAST(score AS DOUBLE PRECISION) DESC, created_at_utc DESC
                """,
                ),
                tuple(params),
            ).fetchall()
        raw_list = [self._row_to_opportunity_dict(r) for r in rows]
        deduped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for item in raw_list:
            key = (
                str(item["asset_symbol"]).upper(),
                str(item["direction"]),
                str(item["horizon"]),
                str(item["status"]),
            )
            existing = deduped.get(key)
            if existing is None or (bool(item["locked_in_ledger"]), str(item["created_at_utc"])) > (
                bool(existing["locked_in_ledger"]),
                str(existing["created_at_utc"]),
            ):
                deduped[key] = item
        out = list(deduped.values())
        if min_score is not None:
            out = [item for item in out if Decimal(str(item["score"])) >= min_score]
        out.sort(
            key=lambda item: (Decimal(str(item["score"])), bool(item["locked_in_ledger"]), str(item["created_at_utc"])),
            reverse=True,
        )
        return out[:limit] if limit > 0 else out

    def list_due_locked_opportunities(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        ref_iso = (now or datetime.now(timezone.utc)).isoformat()
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM opportunity_setups
                WHERE status = 'OPEN' AND locked_in_ledger = 1 AND resolve_at_utc <= %s
                ORDER BY resolve_at_utc ASC
                """,
                (ref_iso,),
            ).fetchall()
        return [self._row_to_opportunity_dict(r) for r in rows]

    def mark_opportunity_stale(self, *, setup_id: str, resolved_at_utc: datetime) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                "UPDATE opportunity_setups SET status = 'STALE', resolved_at_utc = %s WHERE setup_id = %s",
                (resolved_at_utc.isoformat(), setup_id),
            )
            conn.commit()

    def mark_opportunity_resolved(
        self,
        *,
        setup_id: str,
        resolved_at_utc: datetime,
        exit_price_usd: Decimal,
        btc_exit_price_usd: Decimal,
        raw_return_pct: Decimal,
        excess_vs_btc_pct: Decimal,
        outcome: int,
        resolution_receipt_id: str,
        exec_return_pct: Decimal | None = None,
        exec_outcome: int | None = None,
        exit_reason: str | None = None,
        fee_bps: Decimal | None = None,
        funding_pct: Decimal | None = None,
    ) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                """
                UPDATE opportunity_setups
                SET status = 'RESOLVED',
                    resolved_at_utc = %s,
                    exit_price_usd = %s,
                    btc_exit_price_usd = %s,
                    raw_return_pct = %s,
                    excess_vs_btc_pct = %s,
                    outcome = %s,
                    resolution_receipt_id = %s,
                    exec_return_pct = %s,
                    exec_outcome = %s,
                    exit_reason = %s,
                    fee_bps = %s,
                    funding_pct = %s
                WHERE setup_id = %s
                """,
                (
                    resolved_at_utc.isoformat(),
                    str(exit_price_usd),
                    str(btc_exit_price_usd),
                    str(raw_return_pct),
                    str(excess_vs_btc_pct),
                    int(outcome),
                    resolution_receipt_id,
                    str(exec_return_pct) if exec_return_pct is not None else None,
                    int(exec_outcome) if exec_outcome is not None else None,
                    exit_reason,
                    str(fee_bps) if fee_bps is not None else None,
                    str(funding_pct) if funding_pct is not None else None,
                    setup_id,
                ),
            )
            conn.commit()

    def count_opportunity_alerts_today(self, *, day_utc: str | None = None, include_dry_run: bool = False) -> int:
        day = day_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        allowed = (
            ("telegram", "discord", "telegram,discord", "dry_run")
            if include_dry_run
            else ("telegram", "discord", "telegram,discord")
        )
        ph = ",".join("%s" for _ in allowed)
        with self._pool.connection() as conn:
            row = conn.execute(
                cast(
                    LiteralString,
                    f"""
                SELECT COUNT(*) AS cnt FROM alert_log
                WHERE domain = 'opportunity_alert'
                  AND emitted_at_utc LIKE %s
                  AND channel IN ({ph})
                """,
                ),
                (f"{day}%", *allowed),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def has_recent_token_opportunity_alert(
        self,
        asset_symbol: str,
        *,
        hours: int = 24,
        now: datetime | None = None,
        include_dry_run: bool = False,
    ) -> bool:
        ref = now or datetime.now(timezone.utc)
        cutoff = (ref - timedelta(hours=hours)).isoformat()
        allowed = (
            ("telegram", "discord", "telegram,discord", "snooze", "dry_run")
            if include_dry_run
            else ("telegram", "discord", "telegram,discord", "snooze")
        )
        ph = ",".join("%s" for _ in allowed)
        with self._pool.connection() as conn:
            row = conn.execute(
                cast(
                    LiteralString,
                    f"""
                SELECT COUNT(*) AS cnt FROM alert_log
                WHERE domain = 'opportunity_alert'
                  AND UPPER(protocol_slug) = UPPER(%s)
                  AND emitted_at_utc >= %s
                  AND channel IN ({ph})
                """,
                ),
                (asset_symbol.strip(), cutoff, *allowed),
            ).fetchone()
        return (int(row["cnt"]) if row else 0) > 0

    def get_receipt_by_id(self, receipt_id: str) -> dict[str, Any] | None:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT * FROM evidence_receipts WHERE receipt_id = %s", (receipt_id,)).fetchone()
        if row is None:
            return None
        return {
            "receipt_id": str(row["receipt_id"]),
            "protocol_slug": str(row["protocol_slug"]),
            "chain_id": str(row["chain_id"]),
            "token_address": str(row["token_address"]),
            "verifier_name": str(row["verifier_name"]),
            "status": str(row["status"]),
            "observed_at_utc": str(row["observed_at_utc"]),
            "raw_payload_sha256": str(row["raw_payload_sha256"]),
            "extracted_metrics": json.loads(row["metrics_json"]),
        }

    def save_whale_position_snapshots(
        self,
        rows: list[dict[str, Any]],
        *,
        snapshot_ts_utc: datetime | None = None,
        traders_polled: int = 0,
    ) -> int:
        if not rows:
            return 0
        ts = snapshot_ts_utc or datetime.now(timezone.utc)
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO whale_position_snapshots (
                        snapshot_ts_utc, coin, directional_long_usd, directional_short_usd,
                        directional_net_usd, directional_gross_usd, directional_skew_pct,
                        directional_long_cnt, directional_short_cnt, excluded_mm_cnt,
                        excluded_mm_notional_usd, traders_polled
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT(snapshot_ts_utc, coin) DO UPDATE SET
                        directional_long_usd = EXCLUDED.directional_long_usd,
                        directional_short_usd = EXCLUDED.directional_short_usd,
                        directional_net_usd = EXCLUDED.directional_net_usd,
                        directional_gross_usd = EXCLUDED.directional_gross_usd,
                        directional_skew_pct = EXCLUDED.directional_skew_pct,
                        directional_long_cnt = EXCLUDED.directional_long_cnt,
                        directional_short_cnt = EXCLUDED.directional_short_cnt,
                        excluded_mm_cnt = EXCLUDED.excluded_mm_cnt,
                        excluded_mm_notional_usd = EXCLUDED.excluded_mm_notional_usd,
                        traders_polled = EXCLUDED.traders_polled
                    """,
                    [
                        (
                            ts,
                            str(r["coin"]).upper(),
                            str(r["directional_long_usd"]),
                            str(r["directional_short_usd"]),
                            str(r["directional_net_usd"]),
                            str(r["directional_gross_usd"]),
                            str(r["directional_skew_pct"]),
                            int(r.get("directional_long_cnt", 0)),
                            int(r.get("directional_short_cnt", 0)),
                            int(r.get("excluded_mm_cnt", 0)),
                            str(r.get("excluded_mm_notional_usd", "0")),
                            int(r.get("traders_polled", traders_polled)),
                        )
                        for r in rows
                    ],
                )
            conn.commit()
        return len(rows)

    def get_whale_position_delta(
        self,
        coin: str,
        *,
        current_net_usd: Decimal,
        lookback_hours: int = 4,
        current_traders_polled: int | None = None,
        min_coverage_ratio: Decimal = Decimal("0.80"),
        now: datetime | None = None,
    ) -> Decimal | None:
        ref = now or datetime.now(timezone.utc)
        target_dt = ref - timedelta(hours=lookback_hours)
        min_dt = ref - timedelta(hours=max(lookback_hours * 3, 72))
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                SELECT directional_net_usd, traders_polled FROM whale_position_snapshots
                WHERE coin = %s AND snapshot_ts_utc <= %s AND snapshot_ts_utc >= %s
                ORDER BY snapshot_ts_utc DESC LIMIT 1
                """,
                (coin.upper(), target_dt, min_dt),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    """
                    SELECT directional_net_usd, traders_polled FROM whale_position_snapshots
                    WHERE coin = %s AND snapshot_ts_utc >= %s AND snapshot_ts_utc < %s
                    ORDER BY snapshot_ts_utc ASC LIMIT 1
                    """,
                    (coin.upper(), min_dt, ref - timedelta(minutes=10)),
                ).fetchone()
        if row is None:
            return None
        prev_polled = int(row["traders_polled"] or 0)
        if current_traders_polled is not None and current_traders_polled > 0 and prev_polled > 0:
            cur_d = Decimal(current_traders_polled)
            prev_d = Decimal(prev_polled)
            if cur_d < (prev_d * min_coverage_ratio) or prev_d < (cur_d * min_coverage_ratio):
                return None
        try:
            prev_net = Decimal(str(row["directional_net_usd"]))
            return (current_net_usd - prev_net).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        except InvalidOperation:
            return None

    def upsert_whale_wallet_profiles(
        self,
        profiles: list[dict[str, Any]],
        *,
        updated_at_utc: datetime | None = None,
    ) -> int:
        if not profiles:
            return 0
        ts = (updated_at_utc or datetime.now(timezone.utc)).isoformat()
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO whale_wallet_profiles (
                        wallet_address, archetype, gross_notional_usd, net_notional_usd,
                        symmetry_ratio, coins_count, updated_at_utc
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT(wallet_address) DO UPDATE SET
                        archetype = EXCLUDED.archetype,
                        gross_notional_usd = EXCLUDED.gross_notional_usd,
                        net_notional_usd = EXCLUDED.net_notional_usd,
                        symmetry_ratio = EXCLUDED.symmetry_ratio,
                        coins_count = EXCLUDED.coins_count,
                        updated_at_utc = EXCLUDED.updated_at_utc
                    """,
                    [
                        (
                            str(p["wallet_address"]).lower(),
                            str(p["archetype"]),
                            str(p["gross_notional_usd"]),
                            str(p["net_notional_usd"]),
                            str(p["symmetry_ratio"]),
                            int(p.get("coins_count", 0)),
                            ts,
                        )
                        for p in profiles
                    ],
                )
            conn.commit()
        return len(profiles)

    def save_market_feature_snapshots(
        self,
        snapshots: list[dict[str, Any]],
        *,
        captured_at_utc: datetime | None = None,
    ) -> int:
        if not snapshots:
            return 0
        ts = (captured_at_utc or datetime.now(timezone.utc)).isoformat()
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO market_feature_snapshots (
                        snapshot_id, captured_at_utc, asset_symbol, protocol_slug, direction,
                        primary_engine, score, btc_regime, reference_price_usd, features_json
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT(snapshot_id) DO UPDATE SET
                        captured_at_utc = EXCLUDED.captured_at_utc,
                        score = EXCLUDED.score,
                        btc_regime = EXCLUDED.btc_regime,
                        reference_price_usd = EXCLUDED.reference_price_usd,
                        features_json = EXCLUDED.features_json
                    """,
                    [
                        (
                            str(s["snapshot_id"]),
                            ts,
                            str(s["asset_symbol"]).upper(),
                            s.get("protocol_slug"),
                            str(s["direction"]),
                            str(s["primary_engine"]),
                            str(s["score"]),
                            str(s.get("btc_regime") or "CHOP_NEUTRAL"),
                            str(s["reference_price_usd"]) if s.get("reference_price_usd") is not None else None,
                            json.dumps(s.get("features") or {}, sort_keys=True),
                        )
                        for s in snapshots
                    ],
                )
            conn.commit()
        return len(snapshots)

    def list_market_feature_snapshots(
        self,
        *,
        asset_symbol: str | None = None,
        since_utc: datetime | None = None,
        limit: int = 2000,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if asset_symbol:
            clauses.append("asset_symbol = %s")
            params.append(asset_symbol.upper())
        if since_utc is not None:
            clauses.append("captured_at_utc >= %s")
            params.append(since_utc.isoformat())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim_sql = f"LIMIT {int(limit)}" if limit > 0 else ""
        with self._pool.connection() as conn:
            rows = list(
                reversed(
                    conn.execute(
                        cast(LiteralString, f"SELECT * FROM market_feature_snapshots {where_sql} ORDER BY captured_at_utc DESC {lim_sql}"),
                        tuple(params),
                    ).fetchall()
                )
            )
        return [
            {
                "snapshot_id": str(r["snapshot_id"]),
                "captured_at_utc": str(r["captured_at_utc"]),
                "asset_symbol": str(r["asset_symbol"]),
                "protocol_slug": r["protocol_slug"],
                "direction": str(r["direction"]),
                "primary_engine": str(r["primary_engine"]),
                "score": str(r["score"]),
                "btc_regime": str(r["btc_regime"]),
                "reference_price_usd": r["reference_price_usd"],
                "features": json.loads(r["features_json"]),
            }
            for r in rows
        ]

    def upsert_engine_leg_policy(
        self,
        *,
        engine: str,
        direction: str,
        mode: str,
        resolved_n: int,
        avg_exec_return_pct: Decimal | None,
        win_rate_pct: Decimal | None,
        reason: str = "",
        source: str = "ledger",
        qualifying_window_start_utc: datetime | None = None,
        updated_at_utc: datetime | None = None,
    ) -> None:
        norm_dir = "SHORT" if "SHORT" in direction.upper() else ("WATCH" if "WATCH" in direction.upper() else "LONG")
        norm_mode = "SHADOW_ONLY" if mode.upper() == "SHADOW_ONLY" else "LIVE"
        raw_source = source.strip().lower()
        norm_source = raw_source if raw_source in {"paper", "arena", "ledger"} else "ledger"
        ts = (updated_at_utc or datetime.now(timezone.utc)).isoformat()
        win_start_ts = (
            qualifying_window_start_utc.astimezone(timezone.utc).isoformat()
            if qualifying_window_start_utc is not None
            else None
        )
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO engine_leg_policy (
                    engine, direction, source, mode, resolved_n, avg_exec_return_pct,
                    win_rate_pct, reason, qualifying_window_start_utc, updated_at_utc
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(engine, direction, source) DO UPDATE SET
                    mode = EXCLUDED.mode,
                    resolved_n = EXCLUDED.resolved_n,
                    avg_exec_return_pct = EXCLUDED.avg_exec_return_pct,
                    win_rate_pct = EXCLUDED.win_rate_pct,
                    reason = EXCLUDED.reason,
                    qualifying_window_start_utc = EXCLUDED.qualifying_window_start_utc,
                    updated_at_utc = EXCLUDED.updated_at_utc
                """,
                (
                    engine.strip().lower(),
                    norm_dir,
                    norm_source,
                    norm_mode,
                    int(resolved_n),
                    str(avg_exec_return_pct) if avg_exec_return_pct is not None else None,
                    str(win_rate_pct) if win_rate_pct is not None else None,
                    reason[:300],
                    win_start_ts,
                    ts,
                ),
            )
            conn.commit()

    def list_engine_leg_policies(self) -> list[dict[str, Any]]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM engine_leg_policy ORDER BY engine ASC, direction ASC, source ASC"
            ).fetchall()
        return [
            {
                "engine": str(r["engine"]),
                "direction": str(r["direction"]),
                "source": str(r.get("source") or "ledger"),
                "mode": str(r["mode"]),
                "resolved_n": int(r["resolved_n"]),
                "avg_exec_return_pct": r["avg_exec_return_pct"],
                "win_rate_pct": r["win_rate_pct"],
                "reason": str(r["reason"] or ""),
                "updated_at_utc": str(r["updated_at_utc"]),
            }
            for r in rows
        ]

    def is_engine_leg_shadow_only(self, engine: str, direction: str) -> bool:
        """Fail-closed quarantine check with Arena shadow-recovery unblocking (CRUX-40)."""
        norm_dir = "SHORT" if "SHORT" in direction.upper() else ("WATCH" if "WATCH" in direction.upper() else "LONG")
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT source, mode, resolved_n, qualifying_window_start_utc, updated_at_utc
                FROM engine_leg_policy
                WHERE engine = %s AND direction = %s
                """,
                (engine.strip().lower(), norm_dir),
            ).fetchall()
        shadow_dts: list[datetime] = []
        arena_recovery_dt: datetime | None = None
        epoch_fallback = datetime(1970, 1, 1, tzinfo=timezone.utc)

        def _parse_ts(raw_val: Any) -> datetime:
            s = str(raw_val or "").strip()
            if not s:
                return epoch_fallback
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                return epoch_fallback

        for r in rows:
            src = str(r.get("source") or "ledger").strip().lower()
            mode = str(r.get("mode") or "LIVE").strip().upper()
            updated_dt = _parse_ts(r.get("updated_at_utc"))
            res_n = int(r.get("resolved_n") or 0)
            if mode == "SHADOW_ONLY":
                shadow_dts.append(updated_dt)
            elif src == "arena" and mode == "LIVE" and res_n >= 8:
                win_start_raw = r.get("qualifying_window_start_utc")
                eff_dt = _parse_ts(win_start_raw) if win_start_raw else updated_dt
                if arena_recovery_dt is None or eff_dt > arena_recovery_dt:
                    arena_recovery_dt = eff_dt
        if not shadow_dts:
            return False
        if arena_recovery_dt is not None and all(arena_recovery_dt > st for st in shadow_dts):
            return False
        return True

    def upsert_hl_funding_history(self, rows: list[dict[str, Any]]) -> int:
        """Idempotently persist hourly Hyperliquid funding rows; never downgrades `'settled'` rows to `'estimate'`."""
        if not rows:
            return 0
        payload: list[tuple[datetime, str, str, str | None, str]] = []
        for item in rows:
            coin = str(item.get("coin") or "").strip().upper()
            raw_ts = item.get("ts_utc")
            rate_raw = item.get("funding_1h_rate")
            if not coin or raw_ts is None or rate_raw is None:
                continue
            try:
                if isinstance(raw_ts, datetime):
                    dt = raw_ts.astimezone(timezone.utc) if raw_ts.tzinfo is not None else raw_ts.replace(tzinfo=timezone.utc)
                else:
                    dt = datetime.fromisoformat(str(raw_ts).strip().replace("Z", "+00:00"))
                    dt = dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
                dt = dt.replace(minute=0, second=0, microsecond=0)
                rate = Decimal(str(rate_raw))
                if not rate.is_finite():
                    continue
            except (ValueError, InvalidOperation):
                continue
            mark_raw = item.get("mark_price_usd")
            mark_str = str(mark_raw) if mark_raw is not None and str(mark_raw).strip() else None
            raw_src = str(item.get("source") or "settled").strip().lower()
            src = "estimate" if raw_src == "estimate" else "settled"
            payload.append((dt, coin, str(rate), mark_str, src))
        if not payload:
            return 0
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO hl_funding_history (ts_utc, coin, funding_1h_rate, mark_price_usd, source)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT(ts_utc, coin) DO UPDATE SET
                        funding_1h_rate = CASE
                            WHEN hl_funding_history.source = 'settled' AND EXCLUDED.source != 'settled'
                                THEN hl_funding_history.funding_1h_rate
                            ELSE EXCLUDED.funding_1h_rate
                        END,
                        mark_price_usd = COALESCE(EXCLUDED.mark_price_usd, hl_funding_history.mark_price_usd),
                        source = CASE
                            WHEN hl_funding_history.source = 'settled' OR EXCLUDED.source = 'settled'
                                THEN 'settled'
                            ELSE EXCLUDED.source
                        END
                    """,
                    payload,
                )
            conn.commit()
        return len(payload)

    def list_hl_funding_history(
        self,
        coin: str,
        *,
        since_utc: datetime | None = None,
        until_utc: datetime | None = None,
        limit: int = 720,
        settled_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Return chronological ascending hourly HL funding history (`limit=0` returns all matching rows)."""
        sym = coin.strip().upper()
        if not sym:
            return []
        clauses = ["coin = %s"]
        params: list[Any] = [sym]
        if settled_only:
            clauses.append("source = 'settled'")
        if since_utc is not None:
            dt_s = since_utc.astimezone(timezone.utc) if since_utc.tzinfo is not None else since_utc.replace(tzinfo=timezone.utc)
            clauses.append("ts_utc >= %s")
            params.append(dt_s)
        if until_utc is not None:
            dt_u = until_utc.astimezone(timezone.utc) if until_utc.tzinfo is not None else until_utc.replace(tzinfo=timezone.utc)
            clauses.append("ts_utc <= %s")
            params.append(dt_u)
        where_sql = " AND ".join(clauses)
        with self._pool.connection() as conn:
            if int(limit) <= 0:
                rows = conn.execute(
                    cast(
                        LiteralString,
                        f"SELECT ts_utc, coin, funding_1h_rate, mark_price_usd, source FROM hl_funding_history WHERE {where_sql} ORDER BY ts_utc ASC",
                    ),
                    tuple(params),
                ).fetchall()
            else:
                lim = max(1, min(int(limit), 50000))
                rows = conn.execute(
                    cast(
                        LiteralString,
                        f"SELECT ts_utc, coin, funding_1h_rate, mark_price_usd, source FROM hl_funding_history WHERE {where_sql} ORDER BY ts_utc ASC LIMIT %s",
                    ),
                    (*params, lim),
                ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            ts_val = r["ts_utc"]
            ts_iso = ts_val.astimezone(timezone.utc).isoformat() if isinstance(ts_val, datetime) else str(ts_val)
            out.append(
                {
                    "ts_utc": ts_iso,
                    "coin": str(r["coin"]),
                    "funding_1h_rate": str(r["funding_1h_rate"]),
                    "mark_price_usd": r["mark_price_usd"],
                    "source": str(r.get("source") or "settled"),
                }
            )
        return out

    def upsert_live_mark_prices(
        self,
        marks: dict[str, Decimal],
        *,
        source: str = "hl_ws",
        updated_at_utc: datetime | None = None,
        record_ticks: bool = False,
    ) -> int:
        if not marks:
            return 0
        now_dt = (updated_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        valid_rows: list[tuple[str, str, str, str]] = []
        for sym, px in marks.items():
            if isinstance(px, Decimal) and px.is_finite() and px > Decimal("0"):
                valid_rows.append((sym.strip().upper(), str(px), source, ts_iso))
        if not valid_rows:
            return 0
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO live_mark_prices (symbol, price_usd, source, updated_at_utc)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT(symbol) DO UPDATE SET
                        price_usd = EXCLUDED.price_usd,
                        source = EXCLUDED.source,
                        updated_at_utc = EXCLUDED.updated_at_utc
                    WHERE EXCLUDED.updated_at_utc >= live_mark_prices.updated_at_utc
                    """,
                    valid_rows,
                )
                if record_ticks:
                    cur.executemany(
                        """
                        INSERT INTO live_price_ticks (ts_utc, symbol, price_usd, source)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT(ts_utc, symbol) DO NOTHING
                        """,
                        [(now_dt, sym, px_s, src) for sym, px_s, src, _ in valid_rows],
                    )
            conn.commit()
        return len(valid_rows)

    def get_live_mark_prices_with_timestamps(
        self,
        *,
        max_age_sec: int = 120,
        now: datetime | None = None,
    ) -> dict[str, tuple[Decimal, datetime]]:
        ref_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        cutoff = (ref_utc - timedelta(seconds=max(1, max_age_sec))).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT symbol, price_usd, updated_at_utc FROM live_mark_prices WHERE updated_at_utc >= %s",
                (cutoff,),
            ).fetchall()
        out: dict[str, tuple[Decimal, datetime]] = {}
        for r in rows:
            try:
                px = Decimal(str(r["price_usd"]))
                dt = datetime.fromisoformat(str(r["updated_at_utc"]).replace("Z", "+00:00"))
                dt = dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
                if px.is_finite() and px > Decimal("0"):
                    out[str(r["symbol"]).upper()] = (px, dt)
            except (InvalidOperation, ValueError):
                continue
        return out

    def get_live_mark_prices(
        self,
        *,
        max_age_sec: int = 120,
        now: datetime | None = None,
    ) -> dict[str, Decimal]:
        return {
            sym: pair[0]
            for sym, pair in self.get_live_mark_prices_with_timestamps(max_age_sec=max_age_sec, now=now).items()
        }

    def prune_old_runtime_rows(
        self,
        *,
        retention_days: int = 30,
        whale_retention_days: int = 90,
        funding_retention_days: int = 90,
        feature_retention_days: int = 180,
        ticks_retention_days: int = 3,
        now: datetime | None = None,
    ) -> dict[str, int]:
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        cutoff_iso = (ref_now - timedelta(days=max(1, retention_days))).isoformat()
        whale_cutoff_dt = ref_now - timedelta(days=max(7, whale_retention_days))
        funding_cutoff_dt = ref_now - timedelta(days=max(7, funding_retention_days))
        feature_cutoff_iso = (ref_now - timedelta(days=max(14, feature_retention_days))).isoformat()
        ticks_cutoff_dt = ref_now - timedelta(days=max(1, ticks_retention_days))

        with self._pool.connection() as conn:
            try:
                # Exclusive advisory lock coordinates with record_claim & upsert_opportunity_setup shared locks (#29)
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (_PG_PRUNE_ADVISORY_LOCK_KEY,))
                # Preserve funding history needed by any currently OPEN journal or Arena trade
                for open_tbl in ("trade_journal", "arena_trades"):
                    open_row = conn.execute(
                        cast(LiteralString, f"SELECT MIN(opened_at_utc) AS oldest_open FROM {open_tbl} WHERE status = 'OPEN'")
                    ).fetchone()
                    if open_row is not None and open_row.get("oldest_open"):
                        try:
                            oldest_dt = datetime.fromisoformat(str(open_row["oldest_open"]).replace("Z", "+00:00"))
                            oldest_dt = oldest_dt.astimezone(timezone.utc) if oldest_dt.tzinfo is not None else oldest_dt.replace(tzinfo=timezone.utc)
                            protected_floor = oldest_dt - timedelta(hours=1)
                            if protected_floor < funding_cutoff_dt:
                                funding_cutoff_dt = protected_floor
                        except ValueError:
                            pass
                referenced_rids: set[str] = set()
                for r in conn.execute("SELECT receipt_ids_json FROM opportunity_setups WHERE status = 'OPEN'").fetchall():
                    try:
                        referenced_rids.update(json.loads(r["receipt_ids_json"]) or [])
                    except Exception:
                        pass
                for r in conn.execute("SELECT receipt_ids_json FROM bitemporal_claims WHERE valid_to_utc IS NULL").fetchall():
                    try:
                        referenced_rids.update(json.loads(r["receipt_ids_json"]) or [])
                    except Exception:
                        pass
                old_rids = [
                    str(r["receipt_id"])
                    for r in conn.execute(
                        "SELECT receipt_id FROM evidence_receipts WHERE observed_at_utc < %s",
                        (cutoff_iso,),
                    ).fetchall()
                    if str(r["receipt_id"]) not in referenced_rids
                ]
                pruned_receipts = 0
                for i in range(0, len(old_rids), 400):
                    batch = old_rids[i : i + 400]
                    cur = conn.execute(
                        "DELETE FROM evidence_receipts WHERE observed_at_utc < %s AND receipt_id = ANY(%s)",
                        (cutoff_iso, batch),
                    )
                    pruned_receipts += int(cur.rowcount or 0)
                cur_ev = conn.execute("DELETE FROM event_log WHERE observed_at_utc < %s", (cutoff_iso,))
                chunks_dropped = 0
                if self.timescaledb_enabled:
                    # Drop fully expired TimescaleDB chunks first so OS disk blocks are immediately reclaimed
                    for ht_name, ht_cutoff in (
                        ("live_price_ticks", ticks_cutoff_dt),
                        ("whale_position_snapshots", whale_cutoff_dt),
                        ("hl_funding_history", funding_cutoff_dt),
                    ):
                        try:
                            conn.execute("SAVEPOINT sp_drop_chunk")
                            dropped_rows = conn.execute(
                                "SELECT drop_chunks(%s::regclass, older_than => %s)",
                                (ht_name, ht_cutoff),
                            ).fetchall()
                            chunks_dropped += len(dropped_rows)
                            conn.execute("RELEASE SAVEPOINT sp_drop_chunk")
                        except Exception:
                            conn.execute("ROLLBACK TO SAVEPOINT sp_drop_chunk")
                            conn.execute("RELEASE SAVEPOINT sp_drop_chunk")
                cur_wh = conn.execute("DELETE FROM whale_position_snapshots WHERE snapshot_ts_utc < %s", (whale_cutoff_dt,))
                cur_tk = conn.execute("DELETE FROM live_price_ticks WHERE ts_utc < %s", (ticks_cutoff_dt,))
                cur_fn = conn.execute("DELETE FROM hl_funding_history WHERE ts_utc < %s", (funding_cutoff_dt,))
                cur_ft = conn.execute("DELETE FROM market_feature_snapshots WHERE captured_at_utc < %s", (feature_cutoff_iso,))
                conn.commit()
                return {
                    "evidence_receipts_pruned": pruned_receipts,
                    "event_log_pruned": int(cur_ev.rowcount or 0),
                    "whale_snapshots_pruned": int(cur_wh.rowcount or 0),
                    "live_ticks_pruned": int(cur_tk.rowcount or 0),
                    "funding_history_pruned": int(cur_fn.rowcount or 0),
                    "feature_snapshots_pruned": int(cur_ft.rowcount or 0),
                    "chunks_dropped": chunks_dropped,
                }
            except Exception:
                conn.rollback()
                raise

    @staticmethod
    def _row_to_journal_dict(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "trade_id": str(row["trade_id"]),
            "setup_id": row["setup_id"],
            "asset_symbol": str(row["asset_symbol"]),
            "protocol_slug": row["protocol_slug"],
            "display_name": str(row["display_name"]),
            "direction": str(row["direction"]),
            "entry_price_usd": str(row["entry_price_usd"]),
            "invalidation_price_usd": row["invalidation_price_usd"],
            "initial_stop_price_usd": (
                row["initial_stop_price_usd"]
                if "initial_stop_price_usd" in row
                else row["invalidation_price_usd"]
            ),
            "target_price_usd": row.get("target_price_usd"),
            "tp1_price_usd": row.get("tp1_price_usd"),
            "tp1_hit_at_utc": row.get("tp1_hit_at_utc"),
            "tp1_realized_usd": row.get("tp1_realized_usd"),
            "peak_favorable_price_usd": row.get("peak_favorable_price_usd"),
            "stop_ratchet_stage": row.get("stop_ratchet_stage"),
            "size_usd": row["size_usd"],
            "remaining_size_usd": row.get("remaining_size_usd"),
            "trade_mode": str(row.get("trade_mode") or "manual"),
            "primary_engine": row.get("primary_engine"),
            "notes": str(row["notes"] or ""),
            "status": str(row["status"]),
            "opened_at_utc": str(row["opened_at_utc"]),
            "closed_at_utc": row["closed_at_utc"],
            "exit_price_usd": row["exit_price_usd"],
            "realized_pnl_pct": row["realized_pnl_pct"],
            "realized_pnl_usd": row["realized_pnl_usd"],
            "fee_usd": row.get("fee_usd"),
            "funding_usd": row.get("funding_usd"),
            "exit_reason": row.get("exit_reason"),
            "stop_alert_sent_at_utc": row.get("stop_alert_sent_at_utc"),
            "target_alert_sent_at_utc": row.get("target_alert_sent_at_utc"),
        }

    @staticmethod
    def _row_to_opportunity_dict(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "setup_id": str(row["setup_id"]),
            "asset_symbol": str(row["asset_symbol"]),
            "protocol_slug": row["protocol_slug"],
            "display_name": str(row["display_name"]),
            "linkage_status": str(row["linkage_status"]),
            "direction": str(row["direction"]),
            "primary_engine": str(row["primary_engine"]),
            "engines_fired": json.loads(row["engines_fired_json"]),
            "score": str(row["score"]),
            "sub_scores": json.loads(row["sub_scores_json"]),
            "horizon": str(row["horizon"]),
            "reference_price_usd": row["reference_price_usd"],
            "btc_benchmark_price_usd": row["btc_benchmark_price_usd"],
            "day_volume_usd": row["day_volume_usd"],
            "depth_2pct_usd": row["depth_2pct_usd"],
            "why_now": str(row["why_now"]),
            "invalidation": json.loads(row["invalidation_json"]),
            "bear_risk": row["bear_risk"],
            "bear_gate_d2_passed": bool(row["bear_gate_d2_passed"]),
            "cex_flow_shadow_note": row["cex_flow_shadow_note"],
            "unlock_warning": row.get("unlock_warning"),
            "unlock_days_away": row.get("unlock_days_away"),
            "unlock_pct_supply": row.get("unlock_pct_supply"),
            "receipt_ids": json.loads(row["receipt_ids_json"]),
            "metrics": json.loads(row["metrics_json"]),
            "venue_links": json.loads(row["venue_links_json"]),
            "traps_detected": json.loads(row["traps_detected_json"]),
            "locked_in_ledger": bool(row["locked_in_ledger"]),
            "ledger_commit_hash": row["ledger_commit_hash"],
            "created_at_utc": str(row["created_at_utc"]),
            "resolve_at_utc": str(row["resolve_at_utc"]),
            "status": str(row["status"]),
            "resolved_at_utc": row["resolved_at_utc"],
            "exit_price_usd": row["exit_price_usd"],
            "btc_exit_price_usd": row["btc_exit_price_usd"],
            "raw_return_pct": row["raw_return_pct"],
            "excess_vs_btc_pct": row["excess_vs_btc_pct"],
            "outcome": row["outcome"],
            "resolution_receipt_id": row["resolution_receipt_id"],
            "exec_return_pct": row.get("exec_return_pct"),
            "exec_outcome": row.get("exec_outcome"),
            "exit_reason": row.get("exit_reason"),
            "fee_bps": row.get("fee_bps"),
            "funding_pct": row.get("funding_pct"),
            "btc_regime": row.get("btc_regime"),
        }

    def list_open_unlock_setups_for_symbols(
        self,
        symbols: list[str],
        *,
        max_days_away: int = 30,
    ) -> list[dict[str, Any]]:
        """Query open setups carrying upcoming unlock cliffs strictly for held symbols (before any limit)."""
        clean_syms = sorted({s.strip().upper() for s in symbols if s and s.strip()})
        if not clean_syms:
            return []
        placeholders = ", ".join("%s" for _ in clean_syms)
        with self._pool.connection() as conn:
            rows = conn.execute(
                cast(
                    LiteralString,
                    f"""
                    SELECT * FROM opportunity_setups
                    WHERE status = 'OPEN'
                      AND UPPER(asset_symbol) IN ({placeholders})
                      AND unlock_days_away IS NOT NULL
                      AND unlock_days_away <= %s
                    ORDER BY unlock_days_away ASC, CAST(score AS DOUBLE PRECISION) DESC
                    """,
                ),
                (*clean_syms, int(max_days_away)),
            ).fetchall()
        return [self._row_to_opportunity_dict(r) for r in rows]

    # --- Read-Only Multi-Chain Wallet Links (CRUX-36) ---
    def upsert_wallet_link(
        self,
        *,
        label: str,
        chain_type: str,
        address: str,
        created_at_utc: datetime | None = None,
    ) -> dict[str, Any]:
        norm_chain = chain_type.strip().lower()
        if norm_chain not in {"hyperliquid", "evm", "solana"}:
            raise ValueError(f"Unsupported chain_type: {chain_type!r}")
        clean_addr = address.strip()
        if norm_chain in {"hyperliquid", "evm"} and clean_addr.startswith("0x") and len(clean_addr) == 42:
            clean_addr = to_checksum_address(clean_addr)
        clean_label = (label.strip() or f"{norm_chain.title()} Wallet")[:80]
        wid = "WLT-" + hashlib.sha256(f"{norm_chain}:{clean_addr}".encode("utf-8")).hexdigest()[:12]
        ts = (created_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO wallet_links (wallet_id, label, chain_type, address, created_at_utc)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT(chain_type, address) DO UPDATE SET
                    label = EXCLUDED.label
                """,
                (wid, clean_label, norm_chain, clean_addr, ts),
            )
            row = conn.execute(
                "SELECT * FROM wallet_links WHERE chain_type = %s AND address = %s",
                (norm_chain, clean_addr),
            ).fetchone()
            conn.commit()
        assert row is not None
        return self._row_to_wallet_dict(row)

    def list_wallet_links(self) -> list[dict[str, Any]]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM wallet_links ORDER BY created_at_utc ASC, wallet_id ASC"
            ).fetchall()
        return [self._row_to_wallet_dict(r) for r in rows]

    def get_wallet_link(self, wallet_id: str) -> dict[str, Any] | None:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT * FROM wallet_links WHERE wallet_id = %s", (wallet_id,)).fetchone()
        return self._row_to_wallet_dict(row) if row is not None else None

    def update_wallet_snapshot(
        self,
        wallet_id: str,
        snapshot: dict[str, Any],
        *,
        synced_at_utc: datetime | None = None,
        expected_created_at_utc: str | None = None,
    ) -> dict[str, Any]:
        ts = (synced_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        payload = json.dumps(snapshot, sort_keys=True)
        with self._pool.connection() as conn:
            if expected_created_at_utc is not None:
                cur = conn.execute(
                    "UPDATE wallet_links SET last_synced_utc = %s, last_snapshot_json = %s WHERE wallet_id = %s AND created_at_utc = %s",
                    (ts, payload, wallet_id, expected_created_at_utc),
                )
            else:
                cur = conn.execute(
                    "UPDATE wallet_links SET last_synced_utc = %s, last_snapshot_json = %s WHERE wallet_id = %s",
                    (ts, payload, wallet_id),
                )
            if cur.rowcount == 0:
                conn.rollback()
                raise KeyError(f"Wallet '{wallet_id}' not found or was replaced during sync")
            row = conn.execute("SELECT * FROM wallet_links WHERE wallet_id = %s", (wallet_id,)).fetchone()
            conn.commit()
        assert row is not None
        return self._row_to_wallet_dict(row)

    def delete_wallet_link(self, wallet_id: str) -> bool:
        with self._pool.connection() as conn:
            cur = conn.execute("DELETE FROM wallet_links WHERE wallet_id = %s", (wallet_id,))
            conn.commit()
        return cur.rowcount > 0

    # --- Paper Strategy Arena (CRUX-43: Isolated Multi-Cohort Shadow Paper Ledger) ---
    def register_strategy_cohort(
        self,
        *,
        cohort_id: str,
        display_name: str,
        paradigm: str,
        strategy_key: str,
        config: dict[str, Any],
        paper_ref: str | None = None,
        parent_cohort_id: str | None = None,
        starting_equity_usd: Decimal = Decimal("10000.00"),
        registered_at_utc: datetime | None = None,
    ) -> dict[str, Any]:
        cid = cohort_id.strip().lower()
        if not cid or len(cid) > 64:
            raise ValueError("cohort_id must be 1-64 chars")
        norm_paradigm = paradigm.strip().upper()
        if norm_paradigm == "HFT_MAKER" or norm_paradigm not in {"TAKER_SWING", "BENCHMARK"}:
            raise ValueError(
                f"Unsupported or excluded Arena paradigm: {paradigm!r} (only TAKER_SWING and BENCHMARK are allowed)"
            )
        if starting_equity_usd <= Decimal("0"):
            raise ValueError("starting_equity_usd must be > 0")
        cfg_json = json.dumps(config, sort_keys=True, separators=(",", ":"))
        cfg_sha = hashlib.sha256(cfg_json.encode("utf-8")).hexdigest()
        reg_ts = (registered_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        eq_str = str(starting_equity_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))

        with self._pool.connection() as conn:
            try:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (_PG_DDL_ADVISORY_LOCK_KEY + 7,))
                existing = conn.execute("SELECT * FROM strategy_cohorts WHERE cohort_id = %s", (cid,)).fetchone()
                if existing is not None:
                    if str(existing["config_sha256"]) != cfg_sha:
                        conn.rollback()
                        raise ValueError(
                            f"Cohort '{cid}' already registered with immutable config_sha256={existing['config_sha256']}; "
                            "register a new versioned cohort_id instead of mutating live config."
                        )
                    conn.commit()
                    return self._row_to_cohort_dict(existing)

                if norm_paradigm == "BENCHMARK":
                    trial_num = 0
                else:
                    max_row = conn.execute(
                        "SELECT COALESCE(MAX(trial_number), 0) AS mx FROM strategy_cohorts WHERE paradigm != 'BENCHMARK'"
                    ).fetchone()
                    trial_num = int(max_row["mx"] or 0) + 1 if max_row is not None else 1

                conn.execute(
                    """
                    INSERT INTO strategy_cohorts (
                        cohort_id, display_name, paper_ref, paradigm, strategy_key,
                        parent_cohort_id, config_json, config_sha256, starting_equity_usd,
                        status, trial_number, registered_at_utc
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'SHADOW_ACTIVE', %s, %s)
                    """,
                    (
                        cid,
                        display_name.strip()[:120],
                        paper_ref.strip()[:80] if paper_ref else None,
                        norm_paradigm,
                        strategy_key.strip().lower()[:64],
                        parent_cohort_id.strip().lower() if parent_cohort_id else None,
                        cfg_json,
                        cfg_sha,
                        eq_str,
                        trial_num,
                        reg_ts,
                    ),
                )
                row = conn.execute("SELECT * FROM strategy_cohorts WHERE cohort_id = %s", (cid,)).fetchone()
                conn.commit()
                assert row is not None
                return self._row_to_cohort_dict(row)
            except Exception:
                conn.rollback()
                raise

    def get_strategy_cohort(self, cohort_id: str) -> dict[str, Any] | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM strategy_cohorts WHERE cohort_id = %s",
                (cohort_id.strip().lower(),),
            ).fetchone()
        return self._row_to_cohort_dict(row) if row is not None else None

    def list_strategy_cohorts(self, *, status: str | None = None) -> list[dict[str, Any]]:
        with self._pool.connection() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM strategy_cohorts WHERE status = %s ORDER BY paradigm DESC, trial_number ASC, cohort_id ASC",
                    (status.strip().upper(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM strategy_cohorts ORDER BY paradigm DESC, trial_number ASC, cohort_id ASC"
                ).fetchall()
        return [self._row_to_cohort_dict(r) for r in rows]

    def update_strategy_cohort_status(
        self,
        cohort_id: str,
        status: str,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        norm_status = status.strip().upper()
        if norm_status not in {"SHADOW_ACTIVE", "PAUSED", "RETIRED", "PROMOTED"}:
            raise ValueError(f"Unsupported cohort status: {status!r}")
        cid = cohort_id.strip().lower()
        ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self._pool.connection() as conn:
            try:
                row = conn.execute(
                    "SELECT * FROM strategy_cohorts WHERE cohort_id = %s FOR UPDATE",
                    (cid,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    raise KeyError(f"Cohort '{cid}' not found")
                if str(row["status"]).upper() == "RETIRED" and norm_status != "RETIRED":
                    conn.rollback()
                    raise ValueError(f"Retired cohort '{cid}' cannot be reactivated; register a new trial instead.")
                paused_ts = ts if norm_status in {"PAUSED", "RETIRED"} else None
                conn.execute(
                    "UPDATE strategy_cohorts SET status = %s, paused_at_utc = %s WHERE cohort_id = %s",
                    (norm_status, paused_ts, cid),
                )
                updated = conn.execute("SELECT * FROM strategy_cohorts WHERE cohort_id = %s", (cid,)).fetchone()
                conn.commit()
                assert updated is not None
                return self._row_to_cohort_dict(updated)
            except Exception:
                conn.rollback()
                raise

    def get_arena_cumulative_trials(self) -> int:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(trial_number), 0) AS mx FROM strategy_cohorts WHERE paradigm != 'BENCHMARK'"
            ).fetchone()
        return int(row["mx"] or 0) if row is not None else 0

    def open_arena_trade(
        self,
        *,
        cohort_id: str,
        asset_symbol: str,
        direction: str,
        entry_price_usd: Decimal,
        size_usd: Decimal,
        display_name: str | None = None,
        setup_id: str | None = None,
        protocol_slug: str | None = None,
        invalidation_price_usd: Decimal | None = None,
        tp1_price_usd: Decimal | None = None,
        target_price_usd: Decimal | None = None,
        primary_engine: str | None = None,
        btc_regime_at_entry: str | None = None,
        decision_meta: dict[str, Any] | None = None,
        opened_at_utc: datetime | None = None,
    ) -> dict[str, Any]:
        if entry_price_usd <= Decimal("0") or size_usd <= Decimal("0"):
            raise ValueError("entry_price_usd and size_usd must be > 0")
        now = (opened_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        cid = cohort_id.strip().lower()
        sym = asset_symbol.strip().upper()
        norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
        tid = f"ARN-{now.strftime('%Y%m%d')}-{secrets.token_hex(4)}"
        size_str = str(size_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))
        meta_json = json.dumps(decision_meta or {}, sort_keys=True, separators=(",", ":"))
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO arena_trades (
                    trade_id, cohort_id, setup_id, asset_symbol, protocol_slug, display_name,
                    direction, entry_price_usd, invalidation_price_usd, initial_stop_price_usd,
                    tp1_price_usd, target_price_usd, peak_favorable_price_usd, stop_ratchet_stage,
                    size_usd, remaining_size_usd, primary_engine, btc_regime_at_entry,
                    decision_meta_json, status, opened_at_utc
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'INITIAL', %s, %s, %s, %s, %s, 'OPEN', %s)
                """,
                (
                    tid,
                    cid,
                    setup_id,
                    sym,
                    protocol_slug,
                    (display_name or sym).strip(),
                    norm_dir,
                    str(entry_price_usd),
                    str(invalidation_price_usd) if invalidation_price_usd is not None else None,
                    str(invalidation_price_usd) if invalidation_price_usd is not None else None,
                    str(tp1_price_usd) if tp1_price_usd is not None else None,
                    str(target_price_usd) if target_price_usd is not None else None,
                    str(entry_price_usd),
                    size_str,
                    size_str,
                    primary_engine,
                    btc_regime_at_entry,
                    meta_json,
                    now.isoformat(),
                ),
            )
            row = conn.execute("SELECT * FROM arena_trades WHERE trade_id = %s", (tid,)).fetchone()
            conn.commit()
        assert row is not None
        return self._row_to_arena_trade_dict(row)

    def get_arena_trade(self, trade_id: str) -> dict[str, Any] | None:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT * FROM arena_trades WHERE trade_id = %s", (trade_id,)).fetchone()
        return self._row_to_arena_trade_dict(row) if row is not None else None

    def list_arena_trades(
        self,
        *,
        cohort_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if cohort_id:
            clauses.append("cohort_id = %s")
            params.append(cohort_id.strip().lower())
        if status:
            clauses.append("status = %s")
            params.append(status.strip().upper())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._pool.connection() as conn:
            if int(limit) > 0:
                rows = conn.execute(
                    cast(LiteralString, f"SELECT * FROM arena_trades {where_sql} ORDER BY opened_at_utc DESC LIMIT %s"),
                    (*params, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    cast(LiteralString, f"SELECT * FROM arena_trades {where_sql} ORDER BY opened_at_utc DESC"),
                    tuple(params),
                ).fetchall()
        return [self._row_to_arena_trade_dict(r) for r in rows]

    def has_open_arena_trade(self, cohort_id: str, asset_symbol: str, *, direction: str | None = None) -> bool:
        cid = cohort_id.strip().lower()
        sym = asset_symbol.strip().upper()
        with self._pool.connection() as conn:
            if direction:
                norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
                row = conn.execute(
                    "SELECT 1 FROM arena_trades WHERE cohort_id = %s AND status = 'OPEN' AND UPPER(asset_symbol) = %s AND direction = %s LIMIT 1",
                    (cid, sym, norm_dir),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM arena_trades WHERE cohort_id = %s AND status = 'OPEN' AND UPPER(asset_symbol) = %s LIMIT 1",
                    (cid, sym),
                ).fetchone()
        return row is not None

    def has_arena_trade_for_setup(self, cohort_id: str, setup_id: str) -> bool:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM arena_trades WHERE cohort_id = %s AND setup_id = %s LIMIT 1",
                (cohort_id.strip().lower(), setup_id),
            ).fetchone()
        return row is not None

    def has_recent_arena_stop_loss(
        self,
        cohort_id: str,
        asset_symbol: str,
        *,
        direction: str,
        within_hours: int = 48,
        now: datetime | None = None,
    ) -> bool:
        if within_hours <= 0:
            return False
        cid = cohort_id.strip().lower()
        sym = asset_symbol.strip().upper()
        norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        cutoff = ref_now - timedelta(hours=within_hours)
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT closed_at_utc, exit_reason, realized_pnl_usd, realized_pnl_pct
                FROM arena_trades
                WHERE cohort_id = %s AND status = 'CLOSED'
                  AND UPPER(asset_symbol) = %s AND direction = %s
                  AND closed_at_utc IS NOT NULL
                ORDER BY closed_at_utc DESC
                """,
                (cid, sym, norm_dir),
            ).fetchall()
        for r in rows:
            try:
                closed_dt = datetime.fromisoformat(str(r["closed_at_utc"]).replace("Z", "+00:00"))
                closed_dt = closed_dt.astimezone(timezone.utc) if closed_dt.tzinfo is not None else closed_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if closed_dt < cutoff or closed_dt > ref_now:
                continue
            reason = str(r.get("exit_reason") or "").upper()
            if reason not in {"STOP_HIT", "BREAKEVEN_STOP", "TP1_THEN_BREAKEVEN", "TRAILING_STOP_PROFIT"}:
                continue
            pnl_usd = Decimal(str(r["realized_pnl_usd"])) if r.get("realized_pnl_usd") is not None else None
            pnl_pct = Decimal(str(r["realized_pnl_pct"])) if r.get("realized_pnl_pct") is not None else Decimal("0")
            if (pnl_usd < Decimal("0")) if pnl_usd is not None else (pnl_pct < Decimal("0")):
                return True
        return False

    def record_arena_tp1_partial(
        self,
        trade_id: str,
        *,
        tp1_fill_price_usd: Decimal,
        partial_fraction: Decimal = Decimal("0.5"),
        fee_usd: Decimal = Decimal("0.00"),
        hit_at_utc: datetime | None = None,
    ) -> tuple[dict[str, Any], bool]:
        ts = (hit_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self._pool.connection() as conn:
            try:
                row = conn.execute("SELECT * FROM arena_trades WHERE trade_id = %s FOR UPDATE", (trade_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    raise KeyError(f"Arena trade '{trade_id}' not found")
                trade = self._row_to_arena_trade_dict(row)
                if trade["status"] != "OPEN" or trade.get("tp1_hit_at_utc"):
                    conn.rollback()
                    return trade, False
                entry_px = Decimal(str(trade["entry_price_usd"]))
                norm_dir = "SHORT" if "SHORT" in str(trade["direction"]).upper() else "LONG"
                total_size = Decimal(str(trade["remaining_size_usd"] or trade["size_usd"]))
                booked_size = (total_size * partial_fraction).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                rem_size = max(Decimal("0.00"), (total_size - booked_size).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))
                _, gross_partial = compute_trade_pnl_decimal(
                    direction=norm_dir,
                    entry_price_usd=entry_px,
                    exit_or_mark_price_usd=tp1_fill_price_usd,
                    size_usd=booked_size if booked_size > Decimal("0") else None,
                )
                net_partial = ((gross_partial or Decimal("0.00")) - fee_usd).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                be_mult = Decimal("0.9975") if norm_dir == "SHORT" else Decimal("1.0025")
                q_prec = Decimal("0.01") if entry_px >= Decimal("100") else (Decimal("0.0001") if entry_px >= Decimal("1") else Decimal("0.000001"))
                be_stop = (entry_px * be_mult).quantize(q_prec, rounding=ROUND_HALF_EVEN)
                # Preserve an already tighter stop atomically (never loosen stop on TP1)
                cur_stop_raw = trade.get("invalidation_price_usd")
                final_stop = be_stop
                if cur_stop_raw:
                    try:
                        cur_stop = Decimal(str(cur_stop_raw))
                        if cur_stop > Decimal("0"):
                            if norm_dir == "LONG" and cur_stop > be_stop:
                                final_stop = cur_stop
                            elif norm_dir == "SHORT" and cur_stop < be_stop:
                                final_stop = cur_stop
                    except InvalidOperation:
                        pass
                be_stop_str = format(final_stop, "f")
                if "." in be_stop_str:
                    be_stop_str = be_stop_str.rstrip("0").rstrip(".")
                be_stop_str = be_stop_str or "0"
                peak_px = tp1_fill_price_usd
                if trade.get("peak_favorable_price_usd"):
                    cur_pk = Decimal(str(trade["peak_favorable_price_usd"]))
                    if (norm_dir == "LONG" and cur_pk > peak_px) or (norm_dir == "SHORT" and Decimal("0") < cur_pk < peak_px):
                        peak_px = cur_pk
                cur = conn.execute(
                    """
                    UPDATE arena_trades
                    SET tp1_hit_at_utc = %s, tp1_realized_usd = %s, remaining_size_usd = %s,
                        invalidation_price_usd = %s, peak_favorable_price_usd = %s,
                        stop_ratchet_stage = 'TRAILING', fee_usd = %s
                    WHERE trade_id = %s AND status = 'OPEN' AND tp1_hit_at_utc IS NULL
                    """,
                    (
                        ts,
                        str(net_partial),
                        str(rem_size),
                        be_stop_str,
                        str(peak_px),
                        str(fee_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)),
                        trade_id,
                    ),
                )
                updated = conn.execute("SELECT * FROM arena_trades WHERE trade_id = %s", (trade_id,)).fetchone()
                conn.commit()
                assert updated is not None
                return self._row_to_arena_trade_dict(updated), (cur.rowcount == 1)
            except Exception:
                conn.rollback()
                raise

    def update_arena_trailing_state(
        self,
        trade_id: str,
        *,
        peak_favorable_price_usd: Decimal | None = None,
        new_stop_price_usd: Decimal | None = None,
        stop_ratchet_stage: str | None = None,
    ) -> tuple[dict[str, Any], bool, bool]:
        stage_rank = {"INITIAL": 0, "BREAKEVEN": 1, "TRAILING": 2}
        with self._pool.connection() as conn:
            try:
                row = conn.execute("SELECT * FROM arena_trades WHERE trade_id = %s FOR UPDATE", (trade_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    raise KeyError(f"Arena trade '{trade_id}' not found")
                trade = self._row_to_arena_trade_dict(row)
                if trade["status"] != "OPEN":
                    conn.rollback()
                    return trade, False, False
                norm_dir = "SHORT" if "SHORT" in str(trade["direction"]).upper() else "LONG"
                cur_peak = Decimal(str(trade.get("peak_favorable_price_usd") or trade["entry_price_usd"]))
                next_peak = cur_peak
                changed = False
                if peak_favorable_price_usd is not None and peak_favorable_price_usd > Decimal("0"):
                    if (norm_dir == "LONG" and peak_favorable_price_usd > cur_peak) or (
                        norm_dir == "SHORT" and peak_favorable_price_usd < cur_peak
                    ):
                        next_peak = peak_favorable_price_usd
                        changed = True
                cur_stop = Decimal(str(trade["invalidation_price_usd"])) if trade.get("invalidation_price_usd") else None
                next_stop = cur_stop
                if new_stop_price_usd is not None and new_stop_price_usd > Decimal("0"):
                    if cur_stop is None or (
                        (norm_dir == "LONG" and new_stop_price_usd > cur_stop)
                        or (norm_dir == "SHORT" and new_stop_price_usd < cur_stop)
                    ):
                        next_stop = new_stop_price_usd
                        changed = True
                cur_stage = str(trade.get("stop_ratchet_stage") or "INITIAL").upper()
                next_stage = cur_stage
                stage_upgraded = False
                if stop_ratchet_stage:
                    cand_stage = stop_ratchet_stage.strip().upper()
                    if stage_rank.get(cand_stage, 0) > stage_rank.get(cur_stage, 0):
                        next_stage = cand_stage
                        stage_upgraded = True
                        changed = True
                if not changed:
                    conn.rollback()
                    return trade, False, False
                conn.execute(
                    """
                    UPDATE arena_trades
                    SET peak_favorable_price_usd = %s, invalidation_price_usd = %s, stop_ratchet_stage = %s
                    WHERE trade_id = %s AND status = 'OPEN'
                    """,
                    (
                        str(next_peak),
                        str(next_stop) if next_stop is not None else None,
                        next_stage,
                        trade_id,
                    ),
                )
                updated = conn.execute("SELECT * FROM arena_trades WHERE trade_id = %s", (trade_id,)).fetchone()
                conn.commit()
                assert updated is not None
                return self._row_to_arena_trade_dict(updated), True, stage_upgraded
            except Exception:
                conn.rollback()
                raise

    def close_arena_trade_with_status(
        self,
        trade_id: str,
        *,
        exit_price_usd: Decimal,
        closed_at_utc: datetime | None = None,
        fee_usd: Decimal | None = None,
        funding_usd: Decimal | None = None,
        exit_reason: str | None = None,
        funding_reconcile_pending: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        if exit_price_usd <= Decimal("0"):
            raise ValueError("exit_price_usd must be > 0")
        now = (closed_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self._pool.connection() as conn:
            try:
                row = conn.execute("SELECT * FROM arena_trades WHERE trade_id = %s FOR UPDATE", (trade_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    raise KeyError(f"Arena trade '{trade_id}' not found")
                trade = self._row_to_arena_trade_dict(row)
                if trade["status"] == "CLOSED":
                    conn.rollback()
                    return trade, False
                entry_px = Decimal(str(trade["entry_price_usd"]))
                orig_size = Decimal(str(trade["size_usd"]))
                rem_size = Decimal(str(trade["remaining_size_usd"] or trade["size_usd"]))
                pnl_pct, rem_pnl_usd = compute_trade_pnl_decimal(
                    direction=str(trade["direction"]),
                    entry_price_usd=entry_px,
                    exit_or_mark_price_usd=exit_price_usd,
                    size_usd=rem_size,
                )
                prior_tp1 = Decimal(str(trade["tp1_realized_usd"])) if trade.get("tp1_realized_usd") else Decimal("0.00")
                prior_fee = Decimal(str(trade["fee_usd"])) if trade.get("fee_usd") else Decimal("0.00")
                added_fee = fee_usd if fee_usd is not None else Decimal("0.00")
                total_fee = (prior_fee + added_fee).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                fund_usd = (funding_usd if funding_usd is not None else Decimal("0.00")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_EVEN
                )
                pnl_usd = (prior_tp1 + (rem_pnl_usd or Decimal("0.00")) - added_fee + fund_usd).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_EVEN
                )
                if orig_size > Decimal("0"):
                    pnl_pct = ((pnl_usd / orig_size) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                meta = dict(trade.get("decision_meta") or {})
                if funding_reconcile_pending:
                    meta["funding_reconcile_pending"] = True
                else:
                    meta.pop("funding_reconcile_pending", None)
                cur = conn.execute(
                    """
                    UPDATE arena_trades
                    SET status = 'CLOSED', closed_at_utc = %s, exit_price_usd = %s,
                        realized_pnl_pct = %s, realized_pnl_usd = %s, remaining_size_usd = '0.00',
                        fee_usd = %s, funding_usd = %s, exit_reason = %s, decision_meta_json = %s
                    WHERE trade_id = %s AND status = 'OPEN'
                    """,
                    (
                        now.isoformat(),
                        str(exit_price_usd),
                        str(pnl_pct),
                        str(pnl_usd),
                        str(total_fee),
                        str(fund_usd),
                        exit_reason,
                        json.dumps(meta, sort_keys=True, separators=(",", ":")),
                        trade_id,
                    ),
                )
                updated = conn.execute("SELECT * FROM arena_trades WHERE trade_id = %s", (trade_id,)).fetchone()
                conn.commit()
                assert updated is not None
                return self._row_to_arena_trade_dict(updated), (cur.rowcount == 1)
            except Exception:
                conn.rollback()
                raise

    def reconcile_arena_trade_funding(
        self,
        trade_id: str,
        *,
        funding_usd: Decimal,
    ) -> dict[str, Any]:
        """Atomically reconcile exact settled funding onto a CLOSED Arena trade after backfill."""
        with self._pool.connection() as conn:
            try:
                row = conn.execute("SELECT * FROM arena_trades WHERE trade_id = %s FOR UPDATE", (trade_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    raise KeyError(f"Arena trade '{trade_id}' not found")
                trade = self._row_to_arena_trade_dict(row)
                if trade["status"] != "CLOSED":
                    conn.rollback()
                    return trade
                old_fund = Decimal(str(trade["funding_usd"])) if trade.get("funding_usd") is not None else Decimal("0.00")
                new_fund = funding_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                delta_fund = new_fund - old_fund
                old_pnl = Decimal(str(trade["realized_pnl_usd"])) if trade.get("realized_pnl_usd") is not None else Decimal("0.00")
                new_pnl = (old_pnl + delta_fund).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                orig_size = Decimal(str(trade["size_usd"]))
                new_pct = (
                    ((new_pnl / orig_size) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                    if orig_size > Decimal("0")
                    else Decimal(str(trade.get("realized_pnl_pct") or "0.00"))
                )
                meta = dict(trade.get("decision_meta") or {})
                meta.pop("funding_reconcile_pending", None)
                meta["funding_reconciled"] = True
                conn.execute(
                    """
                    UPDATE arena_trades
                    SET funding_usd = %s, realized_pnl_usd = %s, realized_pnl_pct = %s, decision_meta_json = %s
                    WHERE trade_id = %s AND status = 'CLOSED'
                    """,
                    (
                        str(new_fund),
                        str(new_pnl),
                        str(new_pct),
                        json.dumps(meta, sort_keys=True, separators=(",", ":")),
                        trade_id,
                    ),
                )
                updated = conn.execute("SELECT * FROM arena_trades WHERE trade_id = %s", (trade_id,)).fetchone()
                conn.commit()
                assert updated is not None
                return self._row_to_arena_trade_dict(updated)
            except Exception:
                conn.rollback()
                raise

    def upsert_arena_daily_nav(
        self,
        *,
        cohort_id: str,
        day_utc: str,
        equity_usd: Decimal,
        daily_return_pct: Decimal,
        realized_pnl_usd: Decimal,
        unrealized_pnl_usd: Decimal,
        cumulative_fees_usd: Decimal = Decimal("0.00"),
        cumulative_funding_usd: Decimal = Decimal("0.00"),
        ce_risk_haircut_usd: Decimal | None = None,
        btc_daily_return_pct: Decimal | None = None,
        btc_regime: str = "CHOP_NEUTRAL",
        open_positions: int = 0,
        updated_at_utc: datetime | None = None,
    ) -> dict[str, Any]:
        cid = cohort_id.strip().lower()
        ts = (updated_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO arena_daily_nav (
                    cohort_id, day_utc, equity_usd, daily_return_pct, realized_pnl_usd,
                    unrealized_pnl_usd, cumulative_fees_usd, cumulative_funding_usd,
                    ce_risk_haircut_usd, btc_daily_return_pct, btc_regime, open_positions, updated_at_utc
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(cohort_id, day_utc) DO UPDATE SET
                    equity_usd = EXCLUDED.equity_usd,
                    daily_return_pct = EXCLUDED.daily_return_pct,
                    realized_pnl_usd = EXCLUDED.realized_pnl_usd,
                    unrealized_pnl_usd = EXCLUDED.unrealized_pnl_usd,
                    cumulative_fees_usd = EXCLUDED.cumulative_fees_usd,
                    cumulative_funding_usd = EXCLUDED.cumulative_funding_usd,
                    ce_risk_haircut_usd = EXCLUDED.ce_risk_haircut_usd,
                    btc_daily_return_pct = EXCLUDED.btc_daily_return_pct,
                    btc_regime = EXCLUDED.btc_regime,
                    open_positions = EXCLUDED.open_positions,
                    updated_at_utc = EXCLUDED.updated_at_utc
                """,
                (
                    cid,
                    day_utc.strip(),
                    str(equity_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)),
                    str(daily_return_pct.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)),
                    str(realized_pnl_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)),
                    str(unrealized_pnl_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)),
                    str(cumulative_fees_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)),
                    str(cumulative_funding_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)),
                    str(ce_risk_haircut_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))
                    if ce_risk_haircut_usd is not None
                    else None,
                    str(btc_daily_return_pct.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN))
                    if btc_daily_return_pct is not None
                    else None,
                    btc_regime.strip().upper() or "CHOP_NEUTRAL",
                    int(open_positions),
                    ts,
                ),
            )
            row = conn.execute(
                "SELECT * FROM arena_daily_nav WHERE cohort_id = %s AND day_utc = %s",
                (cid, day_utc.strip()),
            ).fetchone()
            conn.commit()
        assert row is not None
        return self._row_to_arena_nav_dict(row)

    def list_arena_daily_nav(self, *, cohort_id: str | None = None, limit: int = 365) -> list[dict[str, Any]]:
        """Return chronological ascending NAV rows; `limit > 0` selects the newest `limit` days per cohort (`limit=0` unbounded)."""
        with self._pool.connection() as conn:
            if cohort_id:
                cid = cohort_id.strip().lower()
                if int(limit) <= 0:
                    rows = conn.execute(
                        "SELECT * FROM arena_daily_nav WHERE cohort_id = %s ORDER BY day_utc ASC",
                        (cid,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT * FROM (
                            SELECT * FROM arena_daily_nav
                            WHERE cohort_id = %s
                            ORDER BY day_utc DESC
                            LIMIT %s
                        ) sub
                        ORDER BY day_utc ASC
                        """,
                        (cid, int(limit)),
                    ).fetchall()
            elif int(limit) <= 0:
                rows = conn.execute(
                    "SELECT * FROM arena_daily_nav ORDER BY day_utc ASC, cohort_id ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT cohort_id, day_utc, equity_usd, daily_return_pct, realized_pnl_usd,
                           unrealized_pnl_usd, cumulative_fees_usd, cumulative_funding_usd,
                           ce_risk_haircut_usd, btc_daily_return_pct, btc_regime, open_positions, updated_at_utc
                    FROM (
                        SELECT *, ROW_NUMBER() OVER (PARTITION BY cohort_id ORDER BY day_utc DESC) AS rn
                        FROM arena_daily_nav
                    ) ranked
                    WHERE rn <= %s
                    ORDER BY day_utc ASC, cohort_id ASC
                    """,
                    (int(limit),),
                ).fetchall()
        return [self._row_to_arena_nav_dict(r) for r in rows]

    @staticmethod
    def _row_to_cohort_dict(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "cohort_id": str(row["cohort_id"]),
            "display_name": str(row["display_name"]),
            "paper_ref": row.get("paper_ref"),
            "paradigm": str(row["paradigm"]),
            "strategy_key": str(row["strategy_key"]),
            "parent_cohort_id": row.get("parent_cohort_id"),
            "config": json.loads(str(row["config_json"])),
            "config_sha256": str(row["config_sha256"]),
            "starting_equity_usd": str(row["starting_equity_usd"]),
            "status": str(row["status"]),
            "trial_number": int(row["trial_number"]),
            "registered_at_utc": str(row["registered_at_utc"]),
            "paused_at_utc": row.get("paused_at_utc"),
        }

    @staticmethod
    def _row_to_arena_trade_dict(row: dict[str, Any]) -> dict[str, Any]:
        try:
            meta = json.loads(str(row.get("decision_meta_json") or "{}"))
        except json.JSONDecodeError:
            meta = {}
        return {
            "trade_id": str(row["trade_id"]),
            "cohort_id": str(row["cohort_id"]),
            "setup_id": row.get("setup_id"),
            "asset_symbol": str(row["asset_symbol"]),
            "protocol_slug": row.get("protocol_slug"),
            "display_name": str(row["display_name"]),
            "direction": str(row["direction"]),
            "entry_price_usd": str(row["entry_price_usd"]),
            "invalidation_price_usd": row.get("invalidation_price_usd"),
            "initial_stop_price_usd": row.get("initial_stop_price_usd"),
            "tp1_price_usd": row.get("tp1_price_usd"),
            "target_price_usd": row.get("target_price_usd"),
            "peak_favorable_price_usd": row.get("peak_favorable_price_usd"),
            "stop_ratchet_stage": str(row.get("stop_ratchet_stage") or "INITIAL"),
            "size_usd": str(row["size_usd"]),
            "remaining_size_usd": str(row["remaining_size_usd"]),
            "primary_engine": row.get("primary_engine"),
            "btc_regime_at_entry": row.get("btc_regime_at_entry"),
            "decision_meta": meta if isinstance(meta, dict) else {},
            "status": str(row["status"]),
            "opened_at_utc": str(row["opened_at_utc"]),
            "closed_at_utc": row.get("closed_at_utc"),
            "exit_price_usd": row.get("exit_price_usd"),
            "tp1_hit_at_utc": row.get("tp1_hit_at_utc"),
            "tp1_realized_usd": row.get("tp1_realized_usd"),
            "fee_usd": row.get("fee_usd"),
            "funding_usd": row.get("funding_usd"),
            "realized_pnl_pct": row.get("realized_pnl_pct"),
            "realized_pnl_usd": row.get("realized_pnl_usd"),
            "exit_reason": row.get("exit_reason"),
        }

    @staticmethod
    def _row_to_arena_nav_dict(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "cohort_id": str(row["cohort_id"]),
            "day_utc": str(row["day_utc"]),
            "equity_usd": str(row["equity_usd"]),
            "daily_return_pct": str(row["daily_return_pct"]),
            "realized_pnl_usd": str(row["realized_pnl_usd"]),
            "unrealized_pnl_usd": str(row["unrealized_pnl_usd"]),
            "cumulative_fees_usd": str(row["cumulative_fees_usd"]),
            "cumulative_funding_usd": str(row["cumulative_funding_usd"]),
            "ce_risk_haircut_usd": row.get("ce_risk_haircut_usd"),
            "btc_daily_return_pct": row.get("btc_daily_return_pct"),
            "btc_regime": str(row["btc_regime"]),
            "open_positions": int(row["open_positions"]),
            "updated_at_utc": str(row["updated_at_utc"]),
        }

    @staticmethod
    def _row_to_wallet_dict(row: dict[str, Any]) -> dict[str, Any]:
        snap: dict[str, Any] | None = None
        if row.get("last_snapshot_json"):
            try:
                parsed = json.loads(row["last_snapshot_json"])
                snap = parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                snap = None
        return {
            "wallet_id": str(row["wallet_id"]),
            "label": str(row["label"]),
            "chain_type": str(row["chain_type"]),
            "address": str(row["address"]),
            "created_at_utc": str(row["created_at_utc"]),
            "last_synced_utc": row.get("last_synced_utc"),
            "snapshot": snap,
        }

    @staticmethod
    def _row_to_claim(row: dict[str, Any]) -> BiTemporalClaim:
        return BiTemporalClaim(
            claim_id=str(row["claim_id"]),
            protocol_slug=str(row["protocol_slug"]),
            claim_key=str(row["claim_key"]),
            claim_value=str(row["claim_value"]),
            receipt_ids=json.loads(row["receipt_ids_json"]),
            valid_from_utc=datetime.fromisoformat(str(row["valid_from_utc"])),
            valid_to_utc=datetime.fromisoformat(str(row["valid_to_utc"])) if row["valid_to_utc"] else None,
            ingested_at_utc=datetime.fromisoformat(str(row["ingested_at_utc"])),
            superseded_by=row["superseded_by"],
        )
