"""SQLite WAL bi-temporal claims store, event log, and alert-budget ledger (CRUX-10, Gates V1.2, V6.4)."""

from __future__ import annotations

import json
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from ..schemas.claims import BiTemporalClaim
from ..schemas.opportunity import OpportunitySetup
from ..schemas.receipts import EvidenceReceipt


def compute_trade_pnl_decimal(
    *,
    direction: str,
    entry_price_usd: Decimal,
    exit_or_mark_price_usd: Decimal,
    size_usd: Decimal | None = None,
) -> tuple[Decimal, Decimal | None]:
    """Compute directional percentage & optional USD PnL using exact Decimal math."""
    if entry_price_usd <= Decimal("0") or exit_or_mark_price_usd <= Decimal("0"):
        return Decimal("0.00"), (Decimal("0.00") if size_usd is not None else None)
    norm_dir = direction.strip().upper()
    if "SHORT" in norm_dir:
        raw_pct = ((entry_price_usd - exit_or_mark_price_usd) / entry_price_usd) * Decimal("100")
    else:
        raw_pct = ((exit_or_mark_price_usd - entry_price_usd) / entry_price_usd) * Decimal("100")
    pnl_pct = raw_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    pnl_usd: Decimal | None = None
    if size_usd is not None and size_usd > Decimal("0"):
        pnl_usd = ((raw_pct / Decimal("100")) * size_usd).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    return pnl_pct, pnl_usd


@dataclass(frozen=True)
class WatchdogTelemetry:
    total_events: int
    filtered_zero_llm: int
    emitted_alerts: int
    marked_false_positive: int
    zero_llm_filter_pct: float
    false_positive_pct: float


class BiTemporalStore:
    """Manages bi-temporal claims (valid_from/valid_to/ingested_at), event telemetry, and alert caps."""

    def __init__(self, db_path: Path | str = Path(".crux-runtime/crux.db")) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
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
                );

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
                );
                CREATE INDEX IF NOT EXISTS idx_claims_active
                    ON bitemporal_claims(protocol_slug, claim_key, valid_to_utc);

                CREATE TABLE IF NOT EXISTS event_log (
                    event_id TEXT PRIMARY KEY,
                    protocol_slug TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    materiality_z REAL NOT NULL,
                    disposition TEXT NOT NULL,
                    suppression_reason TEXT,
                    receipt_id TEXT,
                    observed_at_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_time
                    ON event_log(protocol_slug, domain, observed_at_utc);

                CREATE TABLE IF NOT EXISTS alert_log (
                    alert_id TEXT PRIMARY KEY,
                    protocol_slug TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    brief_text TEXT NOT NULL,
                    receipt_ids_json TEXT NOT NULL,
                    emitted_at_utc TEXT NOT NULL,
                    false_positive INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS budget_ledger (
                    day_utc TEXT PRIMARY KEY,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
                    reserved_cost_usd REAL NOT NULL DEFAULT 0.0,
                    calls_count INTEGER NOT NULL DEFAULT 0,
                    hard_cap_usd REAL NOT NULL DEFAULT 10.0
                );

                CREATE TABLE IF NOT EXISTS portfolio_holdings (
                    protocol_slug TEXT PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'holding',
                    notes TEXT NOT NULL DEFAULT '',
                    updated_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runtime_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );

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
                    resolution_receipt_id TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_opp_status_created
                    ON opportunity_setups(status, created_at_utc DESC);
                CREATE INDEX IF NOT EXISTS idx_opp_symbol_dir
                    ON opportunity_setups(asset_symbol, direction, horizon, created_at_utc DESC);

                CREATE TABLE IF NOT EXISTS trade_journal (
                    trade_id TEXT PRIMARY KEY,
                    setup_id TEXT,
                    asset_symbol TEXT NOT NULL,
                    protocol_slug TEXT,
                    display_name TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    entry_price_usd TEXT NOT NULL,
                    invalidation_price_usd TEXT,
                    target_price_usd TEXT,
                    size_usd TEXT,
                    trade_mode TEXT NOT NULL DEFAULT 'manual',
                    notes TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    opened_at_utc TEXT NOT NULL,
                    closed_at_utc TEXT,
                    exit_price_usd TEXT,
                    realized_pnl_pct TEXT,
                    realized_pnl_usd TEXT,
                    stop_alert_sent_at_utc TEXT,
                    target_alert_sent_at_utc TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_journal_status_opened
                    ON trade_journal(status, opened_at_utc DESC);
                CREATE INDEX IF NOT EXISTS idx_journal_setup
                    ON trade_journal(setup_id);
                """
            )
            # Non-destructive serialized schema migrations for existing runtime DBs
            conn.execute("BEGIN IMMEDIATE;")
            try:
                cols = {row["name"] for row in conn.execute("PRAGMA table_info(budget_ledger)").fetchall()}
                if "reserved_cost_usd" not in cols:
                    conn.execute("ALTER TABLE budget_ledger ADD COLUMN reserved_cost_usd REAL NOT NULL DEFAULT 0.0;")
                opp_cols = {row["name"] for row in conn.execute("PRAGMA table_info(opportunity_setups)").fetchall()}
                if "unlock_warning" not in opp_cols:
                    conn.execute("ALTER TABLE opportunity_setups ADD COLUMN unlock_warning TEXT;")
                if "unlock_days_away" not in opp_cols:
                    conn.execute("ALTER TABLE opportunity_setups ADD COLUMN unlock_days_away INTEGER;")
                if "unlock_pct_supply" not in opp_cols:
                    conn.execute("ALTER TABLE opportunity_setups ADD COLUMN unlock_pct_supply TEXT;")
                journal_cols = {row["name"] for row in conn.execute("PRAGMA table_info(trade_journal)").fetchall()}
                if "target_price_usd" not in journal_cols:
                    conn.execute("ALTER TABLE trade_journal ADD COLUMN target_price_usd TEXT;")
                if "trade_mode" not in journal_cols:
                    conn.execute("ALTER TABLE trade_journal ADD COLUMN trade_mode TEXT NOT NULL DEFAULT 'manual';")
                if "stop_alert_sent_at_utc" not in journal_cols:
                    conn.execute("ALTER TABLE trade_journal ADD COLUMN stop_alert_sent_at_utc TEXT;")
                if "target_alert_sent_at_utc" not in journal_cols:
                    conn.execute("ALTER TABLE trade_journal ADD COLUMN target_alert_sent_at_utc TEXT;")
                conn.commit()
            except sqlite3.OperationalError as exc:
                conn.rollback()
                if "duplicate column name" not in str(exc).lower():
                    raise

    def upsert_receipt(self, rcpt: EvidenceReceipt) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO evidence_receipts
                (receipt_id, protocol_slug, chain_id, token_address, verifier_name, status, observed_at_utc, raw_payload_sha256, metrics_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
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

    def get_active_claim(self, protocol_slug: str, claim_key: str) -> BiTemporalClaim | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM bitemporal_claims
                WHERE protocol_slug = ? AND claim_key = ? AND valid_to_utc IS NULL
                ORDER BY ingested_at_utc DESC LIMIT 1
                """,
                (protocol_slug, claim_key),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_claim(row)

    def list_active_claims(self, protocol_slug: str) -> list[BiTemporalClaim]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM bitemporal_claims
                WHERE protocol_slug = ? AND valid_to_utc IS NULL
                ORDER BY claim_key ASC
                """,
                (protocol_slug,),
            ).fetchall()
        return [self._row_to_claim(r) for r in rows]

    def list_claim_history(self, protocol_slug: str, claim_key: str) -> list[BiTemporalClaim]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM bitemporal_claims
                WHERE protocol_slug = ? AND claim_key = ?
                ORDER BY valid_from_utc ASC
                """,
                (protocol_slug, claim_key),
            ).fetchall()
        return [self._row_to_claim(r) for r in rows]

    def record_claim(self, claim: BiTemporalClaim) -> BiTemporalClaim | None:
        """Insert a new active claim, automatically closing (`valid_to_utc`) any superseded prior claim."""
        prior = self.get_active_claim(claim.protocol_slug, claim.claim_key)
        with self._connect() as conn:
            if prior is not None:
                if prior.claim_value == claim.claim_value:
                    return prior
                conn.execute(
                    """
                    UPDATE bitemporal_claims
                    SET valid_to_utc = ?, superseded_by = ?
                    WHERE claim_id = ?
                    """,
                    (claim.valid_from_utc.isoformat(), claim.claim_id, prior.claim_id),
                )
            conn.execute(
                """
                INSERT INTO bitemporal_claims
                (claim_id, protocol_slug, claim_key, claim_value, receipt_ids_json, valid_from_utc, valid_to_utc, ingested_at_utc, superseded_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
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
        return prior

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
        payload: dict,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO event_log
                (event_id, protocol_slug, domain, severity, materiality_z, disposition, suppression_reason, receipt_id, observed_at_utc, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    protocol_slug,
                    domain,
                    severity,
                    materiality_z,
                    disposition,
                    suppression_reason,
                    receipt_id,
                    observed_at_utc.isoformat(),
                    json.dumps(payload, sort_keys=True, default=str),
                ),
            )

    def count_recent_alerts(self, *, hours: int = 24, now: datetime | None = None) -> int:
        ref = now or datetime.now(timezone.utc)
        cutoff = (ref - timedelta(hours=hours)).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM alert_log WHERE emitted_at_utc >= ?",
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
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO alert_log
                (alert_id, protocol_slug, domain, channel, brief_text, receipt_ids_json, emitted_at_utc, false_positive)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (alert_id, protocol_slug, domain, channel, brief_text, json.dumps(receipt_ids), ts),
            )

    def mark_alert_false_positive(self, alert_id: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE alert_log SET false_positive = 1 WHERE alert_id = ?", (alert_id,))

    def get_telemetry(self) -> WatchdogTelemetry:
        with self._connect() as conn:
            tot_ev = int(conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0])
            filt_ev = int(conn.execute("SELECT COUNT(*) FROM event_log WHERE disposition = 'SUPPRESSED'").fetchone()[0])
            emitted = int(conn.execute("SELECT COUNT(*) FROM alert_log").fetchone()[0])
            fp = int(conn.execute("SELECT COUNT(*) FROM alert_log WHERE false_positive = 1").fetchone()[0])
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
        """Return newest Tier-0 watchdog events and emitted Delta Brief alerts for live console display."""
        with self._connect() as conn:
            ev_rows = conn.execute(
                """
                SELECT event_id, protocol_slug, domain, severity, materiality_z,
                       disposition, suppression_reason, receipt_id, observed_at_utc
                FROM event_log
                ORDER BY observed_at_utc DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            al_rows = conn.execute(
                """
                SELECT alert_id, protocol_slug, domain, channel, brief_text, emitted_at_utc
                FROM alert_log
                ORDER BY emitted_at_utc DESC
                LIMIT ?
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
        """Return today's LLM token/USD spend, in-flight reservations, and hard cap (Gate V6.1)."""
        day = day_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM budget_ledger WHERE day_utc = ?", (day,)).fetchone()
        if row is None:
            return {
                "day_utc": day,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "estimated_cost_usd": 0.0,
                "reserved_cost_usd": 0.0,
                "calls_count": 0,
                "hard_cap_usd": round(float(default_cap_usd), 4),
                "remaining_usd": round(float(default_cap_usd), 4),
                "exceeded": False,
            }
        spent = float(row["estimated_cost_usd"])
        reserved = float(row["reserved_cost_usd"]) if "reserved_cost_usd" in row.keys() else 0.0
        cap = float(row["hard_cap_usd"])
        effective = spent + max(0.0, reserved)
        return {
            "day_utc": row["day_utc"],
            "prompt_tokens": int(row["prompt_tokens"]),
            "completion_tokens": int(row["completion_tokens"]),
            "estimated_cost_usd": round(spent, 6),
            "reserved_cost_usd": round(max(0.0, reserved), 6),
            "calls_count": int(row["calls_count"]),
            "hard_cap_usd": round(cap, 4),
            "remaining_usd": round(max(0.0, cap - effective), 6),
            "exceeded": effective >= cap,
        }

    def reserve_llm_budget(
        self,
        *,
        projected_cost_usd: float,
        hard_cap_usd: float = 10.0,
        day_utc: str | None = None,
    ) -> tuple[str, float]:
        """Atomically reserve projected LLM cost via BEGIN IMMEDIATE before sending HTTP request.

        Returns `(day_utc, reserved_amount)` on success, or raises `PermissionError` if the
        projected cost plus already-spent and in-flight reserved amounts would exceed `hard_cap_usd`.
        """
        day = day_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        req_cost = max(0.0, float(projected_cost_usd))
        cap_in = float(hard_cap_usd)
        conn = self._connect()
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM budget_ledger WHERE day_utc = ?", (day,)).fetchone()
            if row is None:
                if req_cost > cap_in or cap_in <= 0.0:
                    conn.execute("ROLLBACK")
                    raise PermissionError(
                        f"Daily LLM budget cap reached ($0.0000 + projected ${req_cost:.4f} > ${cap_in:.2f} UTC)"
                    )
                conn.execute(
                    """
                    INSERT INTO budget_ledger
                    (day_utc, prompt_tokens, completion_tokens, estimated_cost_usd, reserved_cost_usd, calls_count, hard_cap_usd)
                    VALUES (?, 0, 0, 0.0, ?, 0, ?)
                    """,
                    (day, req_cost, cap_in),
                )
            else:
                spent = float(row["estimated_cost_usd"])
                reserved = max(0.0, float(row["reserved_cost_usd"]))
                effective_cap = min(float(row["hard_cap_usd"]), cap_in)
                if spent + reserved >= effective_cap or (spent + reserved + req_cost) > effective_cap:
                    conn.execute("ROLLBACK")
                    raise PermissionError(
                        f"Daily LLM budget cap reached "
                        f"(${spent + reserved:.4f} committed/in-flight + ${req_cost:.4f} > ${effective_cap:.2f} UTC)"
                    )
                conn.execute(
                    """
                    UPDATE budget_ledger
                    SET reserved_cost_usd = reserved_cost_usd + ?,
                        hard_cap_usd = MIN(hard_cap_usd, ?)
                    WHERE day_utc = ?
                    """,
                    (req_cost, cap_in, day),
                )
            conn.execute("COMMIT")
            return day, req_cost
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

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
        """Release an in-flight reservation and record actual LLM spend atomically."""
        conn = self._connect()
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE budget_ledger
                SET reserved_cost_usd = MAX(0.0, reserved_cost_usd - ?),
                    prompt_tokens = prompt_tokens + ?,
                    completion_tokens = completion_tokens + ?,
                    estimated_cost_usd = estimated_cost_usd + ?,
                    calls_count = calls_count + ?,
                    hard_cap_usd = MIN(hard_cap_usd, ?)
                WHERE day_utc = ?
                """,
                (
                    max(0.0, float(reserved_cost_usd)),
                    int(prompt_tokens),
                    int(completion_tokens),
                    max(0.0, float(actual_cost_usd)),
                    1 if count_call else 0,
                    float(hard_cap_usd),
                    day_utc,
                ),
            )
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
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
        """Atomically increment daily LLM spend in budget_ledger (Gate V6.1)."""
        day = day_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO budget_ledger (day_utc, prompt_tokens, completion_tokens, estimated_cost_usd, calls_count, hard_cap_usd)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(day_utc) DO UPDATE SET
                    prompt_tokens = prompt_tokens + excluded.prompt_tokens,
                    completion_tokens = completion_tokens + excluded.completion_tokens,
                    estimated_cost_usd = estimated_cost_usd + excluded.estimated_cost_usd,
                    calls_count = calls_count + 1,
                    hard_cap_usd = MIN(hard_cap_usd, excluded.hard_cap_usd)
                """,
                (day, int(prompt_tokens), int(completion_tokens), float(estimated_cost_usd), float(hard_cap_usd)),
            )
        return self.get_daily_budget(day_utc=day, default_cap_usd=hard_cap_usd)

    def list_portfolio(self) -> list[dict[str, str]]:
        """Return all pinned portfolio holdings and watch items sorted newest first."""
        with self._connect() as conn:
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

    def upsert_portfolio_item(
        self,
        *,
        protocol_slug: str,
        status: str = "holding",
        notes: str = "",
    ) -> dict[str, str]:
        """Pin or update a protocol in the user's portfolio (`holding` or `watching`)."""
        clean_status = status if status in {"holding", "watching"} else "holding"
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO portfolio_holdings (protocol_slug, status, notes, updated_at_utc)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(protocol_slug) DO UPDATE SET
                    status = excluded.status,
                    notes = excluded.notes,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (protocol_slug, clean_status, notes[:300], now_iso),
            )
        return {
            "protocol_slug": protocol_slug,
            "status": clean_status,
            "notes": notes[:300],
            "updated_at_utc": now_iso,
        }

    def remove_portfolio_item(self, protocol_slug: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM portfolio_holdings WHERE protocol_slug = ?", (protocol_slug,))
            return int(cur.rowcount or 0) > 0

    def get_state(self, key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM runtime_state WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def set_state(self, key: str, value: str) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runtime_state (key, value, updated_at_utc)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (key, value, now_iso),
            )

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
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM opportunity_setups
                WHERE asset_symbol = ? AND direction = ? AND horizon = ?
                  AND locked_in_ledger = 1 AND created_at_utc >= ?
                ORDER BY created_at_utc DESC LIMIT 1
                """,
                (asset_symbol.upper(), direction, horizon, cutoff),
            ).fetchone()
        return self._row_to_opportunity_dict(row) if row is not None else None

    def upsert_opportunity_setup(self, setup: OpportunitySetup) -> None:
        """Persist a scored OpportunitySetup and all individual sub-score features."""
        with self._connect() as conn:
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
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN'
                )
                ON CONFLICT(setup_id) DO UPDATE SET
                    primary_engine = excluded.primary_engine,
                    engines_fired_json = excluded.engines_fired_json,
                    score = excluded.score,
                    sub_scores_json = excluded.sub_scores_json,
                    why_now = excluded.why_now,
                    invalidation_json = excluded.invalidation_json,
                    bear_risk = CASE WHEN excluded.bear_risk IS NOT NULL THEN excluded.bear_risk ELSE opportunity_setups.bear_risk END,
                    bear_gate_d2_passed = CASE WHEN excluded.bear_risk IS NOT NULL THEN excluded.bear_gate_d2_passed ELSE opportunity_setups.bear_gate_d2_passed END,
                    cex_flow_shadow_note = excluded.cex_flow_shadow_note,
                    unlock_warning = excluded.unlock_warning,
                    unlock_days_away = excluded.unlock_days_away,
                    unlock_pct_supply = excluded.unlock_pct_supply,
                    receipt_ids_json = excluded.receipt_ids_json,
                    metrics_json = excluded.metrics_json,
                    venue_links_json = excluded.venue_links_json,
                    traps_detected_json = excluded.traps_detected_json,
                    locked_in_ledger = MAX(opportunity_setups.locked_in_ledger, excluded.locked_in_ledger),
                    ledger_commit_hash = COALESCE(opportunity_setups.ledger_commit_hash, excluded.ledger_commit_hash)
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

    def get_opportunity_setup_by_id(self, setup_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM opportunity_setups WHERE setup_id = ?", (setup_id,)).fetchone()
        return self._row_to_opportunity_dict(row) if row is not None else None

    # --- Trade Journal ("I Took This" 1-Click & Auto-Paper Tracker) ---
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
        size_usd: Decimal | None = None,
        trade_mode: str = "manual",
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
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO trade_journal (
                    trade_id, setup_id, asset_symbol, protocol_slug, display_name,
                    direction, entry_price_usd, invalidation_price_usd, target_price_usd,
                    size_usd, trade_mode, notes, status, opened_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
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
                    str(target_price_usd) if target_price_usd is not None else None,
                    str(size_usd) if size_usd is not None and size_usd > Decimal("0") else None,
                    norm_mode,
                    notes.strip()[:500],
                    now.isoformat(),
                ),
            )
            row = conn.execute("SELECT * FROM trade_journal WHERE trade_id = ?", (tid,)).fetchone()
        assert row is not None
        return self._row_to_journal_dict(row)

    def has_journal_trade_for_setup(self, setup_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM trade_journal WHERE setup_id = ? LIMIT 1",
                (setup_id,),
            ).fetchone()
        return row is not None

    def has_open_journal_trade_for_symbol(self, asset_symbol: str, *, direction: str | None = None) -> bool:
        sym = asset_symbol.strip().upper()
        with self._connect() as conn:
            if direction:
                norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
                row = conn.execute(
                    "SELECT 1 FROM trade_journal WHERE status = 'OPEN' AND UPPER(asset_symbol) = ? AND direction = ? LIMIT 1",
                    (sym, norm_dir),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM trade_journal WHERE status = 'OPEN' AND UPPER(asset_symbol) = ? LIMIT 1",
                    (sym,),
                ).fetchone()
        return row is not None

    def mark_journal_alert_sent(
        self,
        trade_id: str,
        *,
        kind: str,
        sent_at_utc: datetime | None = None,
    ) -> None:
        if kind == "stop":
            col = "stop_alert_sent_at_utc"
        elif kind == "target":
            col = "target_alert_sent_at_utc"
        else:
            raise ValueError(f"Unsupported journal alert kind: {kind!r}")
        ts = (sent_at_utc or datetime.now(timezone.utc)).isoformat()
        with self._connect() as conn:
            conn.execute(f"UPDATE trade_journal SET {col} = ? WHERE trade_id = ?", (ts, trade_id))

    def get_journal_trade(self, trade_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM trade_journal WHERE trade_id = ?", (trade_id,)).fetchone()
        return self._row_to_journal_dict(row) if row is not None else None

    def list_journal_trades(self, *, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status:
                if limit > 0:
                    rows = conn.execute(
                        "SELECT * FROM trade_journal WHERE status = ? ORDER BY opened_at_utc DESC LIMIT ?",
                        (status.upper(), limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM trade_journal WHERE status = ? ORDER BY opened_at_utc DESC",
                        (status.upper(),),
                    ).fetchall()
            elif limit > 0:
                rows = conn.execute(
                    "SELECT * FROM trade_journal ORDER BY CASE WHEN status = 'OPEN' THEN 0 ELSE 1 END, opened_at_utc DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM trade_journal ORDER BY CASE WHEN status = 'OPEN' THEN 0 ELSE 1 END, opened_at_utc DESC"
                ).fetchall()
        return [self._row_to_journal_dict(r) for r in rows]

    def close_journal_trade(
        self,
        trade_id: str,
        *,
        exit_price_usd: Decimal,
        notes: str | None = None,
        closed_at_utc: datetime | None = None,
    ) -> dict[str, Any]:
        if exit_price_usd <= Decimal("0"):
            raise ValueError("exit_price_usd must be > 0")
        trade = self.get_journal_trade(trade_id)
        if trade is None:
            raise KeyError(f"Trade '{trade_id}' not found")
        if trade["status"] == "CLOSED":
            return trade
        entry_px = Decimal(str(trade["entry_price_usd"]))
        size_d: Decimal | None = None
        if trade.get("size_usd"):
            try:
                size_d = Decimal(str(trade["size_usd"]))
            except InvalidOperation:
                size_d = None
        pnl_pct, pnl_usd = compute_trade_pnl_decimal(
            direction=str(trade["direction"]),
            entry_price_usd=entry_px,
            exit_or_mark_price_usd=exit_price_usd,
            size_usd=size_d,
        )
        now = closed_at_utc or datetime.now(timezone.utc)
        final_notes = notes.strip()[:500] if notes is not None else str(trade.get("notes") or "")
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE trade_journal
                SET status = 'CLOSED',
                    closed_at_utc = ?,
                    exit_price_usd = ?,
                    realized_pnl_pct = ?,
                    realized_pnl_usd = ?,
                    notes = ?
                WHERE trade_id = ? AND status = 'OPEN'
                """,
                (
                    now.isoformat(),
                    str(exit_price_usd),
                    str(pnl_pct),
                    str(pnl_usd) if pnl_usd is not None else None,
                    final_notes,
                    trade_id,
                ),
            )
            row = conn.execute("SELECT * FROM trade_journal WHERE trade_id = ?", (trade_id,)).fetchone()
        if row is None:
            raise KeyError(f"Trade '{trade_id}' not found")
        _ = cur.rowcount
        return self._row_to_journal_dict(row)

    def delete_journal_trade(self, trade_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM trade_journal WHERE trade_id = ?", (trade_id,))
        return cur.rowcount > 0

    @staticmethod
    def _row_to_journal_dict(row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        return {
            "trade_id": str(row["trade_id"]),
            "setup_id": row["setup_id"],
            "asset_symbol": str(row["asset_symbol"]),
            "protocol_slug": row["protocol_slug"],
            "display_name": str(row["display_name"]),
            "direction": str(row["direction"]),
            "entry_price_usd": str(row["entry_price_usd"]),
            "invalidation_price_usd": row["invalidation_price_usd"],
            "target_price_usd": row["target_price_usd"] if "target_price_usd" in keys else None,
            "size_usd": row["size_usd"],
            "trade_mode": str(row["trade_mode"]) if "trade_mode" in keys and row["trade_mode"] else "manual",
            "notes": str(row["notes"] or ""),
            "status": str(row["status"]),
            "opened_at_utc": str(row["opened_at_utc"]),
            "closed_at_utc": row["closed_at_utc"],
            "exit_price_usd": row["exit_price_usd"],
            "realized_pnl_pct": row["realized_pnl_pct"],
            "realized_pnl_usd": row["realized_pnl_usd"],
            "stop_alert_sent_at_utc": row["stop_alert_sent_at_utc"] if "stop_alert_sent_at_utc" in keys else None,
            "target_alert_sent_at_utc": row["target_alert_sent_at_utc"] if "target_alert_sent_at_utc" in keys else None,
        }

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
            clauses.append("status = ?")
            params.append(status)
        if engine:
            clauses.append("primary_engine = ?")
            params.append(engine)
        if horizon:
            clauses.append("horizon = ?")
            params.append(horizon)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM opportunity_setups
                {where_sql}
                ORDER BY locked_in_ledger DESC, CAST(score AS REAL) DESC, created_at_utc DESC
                """,
                tuple(params),
            ).fetchall()
        raw_list = [self._row_to_opportunity_dict(r) for r in rows]
        # Deduplicate repeated scans of the same (asset_symbol, direction, horizon), preferring locked then newest
        deduped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for item in raw_list:
            key = (
                str(item["asset_symbol"]).upper(),
                str(item["direction"]),
                str(item["horizon"]),
                str(item["status"]),
            )
            existing = deduped.get(key)
            if existing is None:
                deduped[key] = item
            else:
                if (bool(item["locked_in_ledger"]), str(item["created_at_utc"])) > (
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
        """Return ALL open locked setups due at or before `now` ordered oldest-due first (no row cap)."""
        ref_iso = (now or datetime.now(timezone.utc)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM opportunity_setups
                WHERE status = 'OPEN' AND locked_in_ledger = 1 AND resolve_at_utc <= ?
                ORDER BY resolve_at_utc ASC
                """,
                (ref_iso,),
            ).fetchall()
        return [self._row_to_opportunity_dict(r) for r in rows]

    def mark_opportunity_stale(self, *, setup_id: str, resolved_at_utc: datetime) -> None:
        """Mark an over-horizon overdue setup STALE so it is never graded against a distorted window."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE opportunity_setups
                SET status = 'STALE', resolved_at_utc = ?
                WHERE setup_id = ?
                """,
                (resolved_at_utc.isoformat(), setup_id),
            )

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
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE opportunity_setups
                SET status = 'RESOLVED',
                    resolved_at_utc = ?,
                    exit_price_usd = ?,
                    btc_exit_price_usd = ?,
                    raw_return_pct = ?,
                    excess_vs_btc_pct = ?,
                    outcome = ?,
                    resolution_receipt_id = ?
                WHERE setup_id = ?
                """,
                (
                    resolved_at_utc.isoformat(),
                    str(exit_price_usd),
                    str(btc_exit_price_usd),
                    str(raw_return_pct),
                    str(excess_vs_btc_pct),
                    int(outcome),
                    resolution_receipt_id,
                    setup_id,
                ),
            )

    def count_opportunity_alerts_today(
        self,
        *,
        day_utc: str | None = None,
        include_dry_run: bool = False,
    ) -> int:
        """Count instant opportunity alerts sent today (excludes dry-run & failed console_only in live mode)."""
        day = day_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        allowed = (
            ("telegram", "discord", "telegram,discord", "dry_run")
            if include_dry_run
            else ("telegram", "discord", "telegram,discord")
        )
        placeholders = ",".join("?" for _ in allowed)
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT COUNT(*) AS cnt FROM alert_log
                WHERE domain = 'opportunity_alert'
                  AND emitted_at_utc LIKE ?
                  AND channel IN ({placeholders})
                """,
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
            ("telegram", "discord", "telegram,discord", "dry_run")
            if include_dry_run
            else ("telegram", "discord", "telegram,discord")
        )
        placeholders = ",".join("?" for _ in allowed)
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT COUNT(*) AS cnt FROM alert_log
                WHERE domain = 'opportunity_alert'
                  AND UPPER(protocol_slug) = UPPER(?)
                  AND emitted_at_utc >= ?
                  AND channel IN ({placeholders})
                """,
                (asset_symbol.strip(), cutoff, *allowed),
            ).fetchone()
        return (int(row["cnt"]) if row else 0) > 0

    def get_receipt_by_id(self, receipt_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM evidence_receipts WHERE receipt_id = ?", (receipt_id,)).fetchone()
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

    @staticmethod
    def _row_to_opportunity_dict(row: sqlite3.Row) -> dict[str, Any]:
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
            "unlock_warning": row["unlock_warning"] if "unlock_warning" in row.keys() else None,
            "unlock_days_away": row["unlock_days_away"] if "unlock_days_away" in row.keys() else None,
            "unlock_pct_supply": row["unlock_pct_supply"] if "unlock_pct_supply" in row.keys() else None,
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
        }

    @staticmethod
    def _row_to_claim(row: sqlite3.Row) -> BiTemporalClaim:
        return BiTemporalClaim(
            claim_id=row["claim_id"],
            protocol_slug=row["protocol_slug"],
            claim_key=row["claim_key"],
            claim_value=row["claim_value"],
            receipt_ids=json.loads(row["receipt_ids_json"]),
            valid_from_utc=datetime.fromisoformat(row["valid_from_utc"]),
            valid_to_utc=datetime.fromisoformat(row["valid_to_utc"]) if row["valid_to_utc"] else None,
            ingested_at_utc=datetime.fromisoformat(row["ingested_at_utc"]),
            superseded_by=row["superseded_by"],
        )
