"""FastAPI Backend serving the Crux v2 Dark-Glass Intelligence Cockpit (127.0.0.1 local-only)."""

from __future__ import annotations

import asyncio
import hmac
import json
import mimetypes
import os
import re
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path, PurePosixPath
from typing import Any, Literal, get_args
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..agents.crux_court import run_crux_court
from ..cli import _run_audit_async
from ..daemon.briefing import analyze_portfolio, run_daily_autopilot
from ..daemon.filter_pipeline import MaterialityFilterPipeline
from ..daemon.notifier import MAX_DAILY_OPPORTUNITY_ALERTS
from ..daemon.telegram_bot import handle_telegram_update, poll_telegram_updates_once
from ..daemon.watchers import execute_watch_sweep_with_actions
from ..gates.citation_linter import lint_markdown_output
from ..ledger.resolver import resolve_open_opportunities, resolve_open_predictions
from ..ledger.scoring import (
    ResolvedForecast,
    compute_calibration_report,
    compute_engine_attribution,
    compute_engine_leg_attribution,
)
from ..ledger.store import HashChainLedger, LedgerTamperError
from ..llm import load_local_env
from ..opportunities.charts import (
    compute_chart_directional_move_decimal,
    fetch_asset_mini_chart,
    fetch_live_hl_mark_prices,
    parse_invalidation_price_decimal,
    resolve_chart_hours,
)
from ..opportunities.paper_trader import (
    auto_log_paper_trades,
    derive_optional_target_price_str,
    evaluate_open_journal_triggers,
    is_auto_paper_enabled,
)
from ..opportunities.scorer import run_opportunity_scan
from ..opportunities.universe import RegistryBridge, to_decimal
from ..ratchet.baselines import (
    fetch_deribit_implied_prob,
    fetch_kalshi_baseline,
    fetch_polymarket_baseline,
)
from ..ratchet.contagion_graph import ContagionGraph
from ..ratchet.shadow_runner import ShadowRatchetStore, draft_meta_postmortem_pr
from ..ratchet.simulator import run_mechanism_stress_simulation
from ..ratchet.stats_gate import evaluate_candidate_promotion
from ..registry import ProtocolEntry, append_protocol_to_registry, load_registry
from ..schemas.discrepancy import DiscrepancyRecord
from ..schemas.forecast import OracleTemplate
from ..schemas.identity import build_tradoor_deep_link
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from ..security.mcp_pin import inspect_mcp_lock_status
from ..security.prior_masker import mask_user_query
from ..security.quarantine import QuarantinedNarrative
from ..storage.bitemporal import BiTemporalStore, compute_trade_pnl_decimal
from ..verifiers.runner import FORBIDDEN_SECRET_ENV_VARS
from .analytics import (
    build_comparison_matrix,
    build_investor_summary,
    build_market_radar,
    fmt_bps_display,
    fmt_prob_pct,
    friendly_chain_name,
    latest_metric,
    load_protocol_discrepancies,
    load_protocol_receipts,
)
from .auth import (
    LOGIN_PAGE_HTML,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SEC,
    LoginRateLimiter,
    create_session_token,
    is_auth_enabled,
    sanitize_next_url,
    verify_credentials,
    verify_session_token,
)

STATIC_DIR = Path(__file__).parent / "static"
LANDING_DIR = STATIC_DIR / "landing"

_LANDING_MIME_TYPES: dict[str, str] = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
}

_LANDING_FALLBACK_HTML = """<!DOCTYPE html>
<html lang="en" class="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>CRUX v2 — Autonomous Crypto Forensic Intelligence</title>
  <style>
    :root { color-scheme: dark; }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      min-height: 100vh;
      display: grid;
      place-items: center;
      padding: 24px;
      background: radial-gradient(circle at 20% 10%, rgba(16, 185, 129, 0.08), transparent 45%), #07090e;
      color: #eef1f6;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
    }
    .shell {
      width: 100%;
      max-width: 560px;
      padding: 36px 32px;
      border-radius: 14px;
      background: #0c1018;
      border: 1px solid rgba(255, 255, 255, 0.09);
      box-shadow: 0 24px 64px rgba(0, 0, 0, 0.55);
    }
    .eyebrow {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 11px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: #10b981;
      margin-bottom: 14px;
    }
    .dot { width: 7px; height: 7px; border-radius: 999px; background: #10b981; }
    h1 { font-size: 28px; font-weight: 700; letter-spacing: -0.02em; margin-bottom: 12px; }
    p { color: #9ca3af; font-size: 14.5px; line-height: 1.6; margin-bottom: 20px; }
    .cmd {
      padding: 10px 14px;
      border-radius: 8px;
      background: #07090e;
      border: 1px solid rgba(255, 255, 255, 0.08);
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 12.5px;
      color: #cbd5e1;
      margin-bottom: 24px;
    }
    .cta {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 11px 18px;
      border-radius: 9px;
      background: rgba(16, 185, 129, 0.16);
      border: 1px solid rgba(16, 185, 129, 0.45);
      color: #d1fae5;
      font-size: 14px;
      font-weight: 600;
      text-decoration: none;
    }
    .cta:hover { background: rgba(16, 185, 129, 0.24); }
  </style>
</head>
<body>
  <main class="shell">
    <div class="eyebrow"><span class="dot"></span>CRUX v2 // Forensic Intelligence</div>
    <h1>Zero-Hallucination Crypto Forensics</h1>
    <p>The interactive landing bundle has not been compiled yet. Build the frontend bundle to unlock the full interactive overview, or launch the Intelligence Cockpit directly.</p>
    <div class="cmd">cd landing &amp;&amp; npm install &amp;&amp; npm run build</div>
    <a class="cta" href="/app">Launch Intelligence Cockpit →</a>
  </main>
</body>
</html>
"""


_FEATURED_SHOWCASE_SLUGS: tuple[str, ...] = ("aave", "hyperliquid", "pendle", "pyusd-solana")
_ORACLE_TEMPLATE_COUNT: int = len(get_args(get_args(OracleTemplate)[0]))
_SHOWCASE_CACHE_TTL_SEC: float = 15.0


def _fmt_utc_z(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _select_featured_receipt(slug: str, receipts: list[EvidenceReceipt]) -> EvidenceReceipt | None:
    verified = [r for r in receipts if r.status == EvidenceStatus.VERIFIED]
    if not verified:
        return None
    if slug == "pyusd-solana":
        for r in verified:
            if r.verifier_name == "solana_mint_authority_audit.py":
                return r
    else:
        for r in verified:
            if r.verifier_name == "protocol_economics_audit.py" and (
                "fees_30d_usd" in r.extracted_metrics or "net_deduplicated_tvl_usd" in r.extracted_metrics
            ):
                return r
    return verified[0]


def _build_public_showcase_payload(*, vault_dir: Path, ledger_path: Path) -> dict[str, Any]:
    """Build strictly public, zero-secrets telemetry & protocol showcase JSON from vault_dir."""
    reg = load_registry(vault_dir)
    chain_counts: dict[str, int] = {}
    category_counts: dict[str, int] = {}
    total_receipt_count = 0
    verified_receipt_count = 0
    unverified_receipt_count = 0
    receipts_by_slug: dict[str, list[EvidenceReceipt]] = {}
    protocols_out: list[dict[str, Any]] = []

    for slug, entry in reg.items():
        chain_counts[entry.chain_id] = chain_counts.get(entry.chain_id, 0) + 1
        category_counts[entry.category] = category_counts.get(entry.category, 0) + 1

        rcpts = load_protocol_receipts(vault_dir, slug)
        receipts_by_slug[slug] = rcpts
        ver_cnt = sum(1 for r in rcpts if r.status == EvidenceStatus.VERIFIED)
        total_receipt_count += len(rcpts)
        verified_receipt_count += ver_cnt
        unverified_receipt_count += len(rcpts) - ver_cnt

        latest_rcpt = rcpts[0] if rcpts else None
        protocols_out.append(
            {
                "slug": slug,
                "name": entry.name,
                "category": entry.category,
                "tier": entry.tier,
                "chain_id": entry.chain_id,
                "chain_label": friendly_chain_name(entry.chain_id),
                "token_address": entry.token_address,
                "expected_decimals": entry.expected_decimals,
                "is_lst_lrt": bool(entry.is_lst_lrt),
                "verified_receipts": ver_cnt,
                "total_receipts": len(rcpts),
                "latest_receipt_id": latest_rcpt.receipt_id if latest_rcpt else None,
                "latest_observed_utc": _fmt_utc_z(latest_rcpt.observed_at_utc) if latest_rcpt else None,
                "highlights": {
                    "net_tvl_usd": latest_metric(rcpts, "net_deduplicated_tvl_usd"),
                    "fees_30d_usd": latest_metric(rcpts, "fees_30d_usd"),
                    "sell_impact_250k_bps": latest_metric(rcpts, "sell_impact_250k_bps"),
                    "mid_price_usd": latest_metric(rcpts, "mid_price_usd"),
                    "is_upgradeable_proxy": latest_metric(rcpts, "is_upgradeable_proxy"),
                    "mint_authority_active": latest_metric(rcpts, "mint_authority_active"),
                },
            }
        )

    featured_receipts: list[dict[str, Any]] = []
    for slug in _FEATURED_SHOWCASE_SLUGS:
        entry = reg.get(slug)
        if entry is None:
            continue
        chosen = _select_featured_receipt(slug, receipts_by_slug.get(slug, []))
        if chosen is None:
            continue
        capped_metrics = {str(k): str(v) for k, v in list(chosen.extracted_metrics.items())[:8]}
        featured_receipts.append(
            {
                "slug": slug,
                "protocol_name": entry.name,
                "chain_id": entry.chain_id,
                "chain_label": friendly_chain_name(entry.chain_id),
                "receipt_id": chosen.receipt_id,
                "verifier_name": chosen.verifier_name,
                "source_id": chosen.source_id,
                "status": chosen.status.value,
                "block_or_bar_ts": chosen.block_or_bar_ts,
                "observed_at_utc": _fmt_utc_z(chosen.observed_at_utc),
                "raw_payload_sha256": chosen.raw_payload_sha256,
                "extracted_metrics": capped_metrics,
            }
        )

    g = ContagionGraph(":memory:")
    try:
        g.ingest_vault_shared_admins(vault_dir)
        raw_edges = g.conn.execute(
            """
            SELECT source_node, target_protocol, dependency_type, exposure_weight, evidence_note
            FROM contagion_edges
            ORDER BY source_node ASC, target_protocol ASC, dependency_type ASC
            """
        ).fetchall()
    finally:
        g.conn.close()

    dep_type_counts: dict[str, int] = {}
    edges_out: list[dict[str, Any]] = []
    for src, tgt, dep_type, weight, note in raw_edges:
        dep_key = str(dep_type)
        dep_type_counts[dep_key] = dep_type_counts.get(dep_key, 0) + 1
        edges_out.append(
            {
                "source_node": str(src),
                "target_protocol": str(tgt),
                "dependency_type": dep_key,
                "exposure_weight": float(weight),
                "evidence_note": str(note),
            }
        )
    dep_type_sorted = dict(sorted(dep_type_counts.items(), key=lambda kv: (-kv[1], kv[0])))

    ledger_chain_valid = True
    ledger_entry_count = 0
    if ledger_path.is_file():
        try:
            ledger_entry_count = HashChainLedger(ledger_path).verify_chain()
        except LedgerTamperError:
            ledger_chain_valid = False
            ledger_entry_count = 0

    chains_out = [
        {"chain_id": cid, "label": friendly_chain_name(cid), "count": cnt}
        for cid, cnt in sorted(chain_counts.items(), key=lambda kv: (-kv[1], friendly_chain_name(kv[0])))
    ]
    categories_out = [
        {"category": cat, "count": cnt}
        for cat, cnt in sorted(category_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    return {
        "schema_version": 1,
        "generated_at_utc": _fmt_utc_z(datetime.now(timezone.utc)),
        "telemetry": {
            "protocol_count": len(reg),
            "chain_count": len(chain_counts),
            "total_receipt_count": total_receipt_count,
            "verified_receipt_count": verified_receipt_count,
            "unverified_receipt_count": unverified_receipt_count,
            "contagion_edge_count": len(edges_out),
            "ledger_entry_count": ledger_entry_count,
            "ledger_chain_valid": ledger_chain_valid,
            "oracle_template_count": _ORACLE_TEMPLATE_COUNT,
            "stripped_secret_count": len(FORBIDDEN_SECRET_ENV_VARS),
        },
        "chains": chains_out,
        "categories": categories_out,
        "featured_receipts": featured_receipts,
        "contagion": {
            "edge_count": len(edges_out),
            "dependency_types": dep_type_sorted,
            "edges": edges_out,
        },
        "protocols": protocols_out,
    }


def _resolve_landing_asset_path(landing_root: Path, asset_path: str) -> Path:
    """Safely resolve a relative file inside the landing bundle directory (blocks path traversal & symlink escape)."""
    if (
        not asset_path
        or "\x00" in asset_path
        or "\\" in asset_path
        or ":" in asset_path
        or asset_path.startswith("/")
    ):
        raise HTTPException(status_code=404, detail="Landing asset not found")
    parts = PurePosixPath(asset_path).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise HTTPException(status_code=404, detail="Landing asset not found")
    root_resolved = landing_root.resolve()
    candidate = (root_resolved / Path(*parts)).resolve()
    if candidate == root_resolved or not candidate.is_relative_to(root_resolved):
        raise HTTPException(status_code=404, detail="Landing asset not found")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Landing asset not found")
    return candidate


class AddProtocolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(..., min_length=2, max_length=64, pattern=r"^[a-z0-9-]+$")
    name: str = Field(..., min_length=1, max_length=80)
    category: str = Field(default="defi", min_length=2, max_length=40)
    tier: str = Field(default="custom", min_length=2, max_length=40)
    chain_id: str = Field(..., min_length=3, max_length=40)
    token_address: str = Field(..., min_length=4, max_length=128)
    defillama_slug: str | None = None
    github_repo: str | None = None
    snapshot_space: str | None = None
    cex_symbol: str | None = None
    tradoor_market: str | None = None
    hyperliquid_coin: str | None = None
    expected_decimals: int | None = Field(default=None, ge=0, le=36)
    run_audit: bool = False


class WatchdogToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    interval_sec: int = Field(default=300, ge=30, le=86400)
    slugs: list[str] | None = None
    scope: Literal["portfolio", "selected", "all"] = "portfolio"
    selected_slug: str | None = None
    notify: bool = True


class RatchetProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", max_length=500)


class PortfolioItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["holding", "watching"] = "holding"
    notes: str = Field(default="", max_length=300)


class JournalOpenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    setup_id: str | None = Field(default=None, max_length=64)
    asset_symbol: str | None = Field(default=None, min_length=1, max_length=32)
    protocol_slug: str | None = Field(default=None, max_length=64)
    display_name: str | None = Field(default=None, max_length=120)
    direction: Literal["LONG", "SHORT", "LONG SETUP", "SHORT / FADE"] | None = None
    entry_price_usd: str | None = Field(default=None, max_length=40)
    invalidation_price_usd: str | None = Field(default=None, max_length=40)
    target_price_usd: str | None = Field(default=None, max_length=40)
    size_usd: str | None = Field(default=None, max_length=40)
    trade_mode: Literal["manual", "paper_auto"] = "manual"
    notes: str = Field(default="", max_length=500)


class JournalCloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exit_price_usd: str | None = Field(default=None, max_length=40)
    notes: str | None = Field(default=None, max_length=500)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(..., min_length=1, max_length=80)
    password: str = Field(..., min_length=1, max_length=256)


class WatchdogLoopController:
    """In-process 24/7 Tier-0 watchdog loop manager with daily autopilot brief & activity ring buffer."""

    def __init__(
        self,
        *,
        vault_dir: Path,
        db_path: Path,
        ledger_path: Path | None = None,
        shadow_db_path: Path | None = None,
    ) -> None:
        self.vault_dir = vault_dir
        self.db_path = db_path
        self.ledger_path = ledger_path or Path(".crux-runtime/ledger/ledger.jsonl")
        self.shadow_db_path = shadow_db_path or Path(".crux-runtime/shadow_ratchet.db")
        self.running: bool = False
        self.interval_sec: int = 300
        self.slugs: list[str] | None = None
        self.scope: str = "portfolio"
        self.selected_slug: str | None = None
        self.notify: bool = True
        self.cycles_completed: int = 0
        self.last_run_utc: str | None = None
        self.last_error: str | None = None
        self.last_summary: dict[str, Any] = {
            "protocols": 0,
            "seeded_claims": 0,
            "events_generated": 0,
            "admitted": 0,
            "patches_committed": 0,
            "alerts_sent": 0,
            "btc_delta_pct": None,
        }
        self._task: asyncio.Task[None] | None = None
        self._cycle_feed: deque[dict[str, Any]] = deque(maxlen=25)
        self.scan_lock: asyncio.Lock = asyncio.Lock()

    def record_cycle(self, summary: dict[str, Any], *, source: str, slugs: list[str] | None = None) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        self.cycles_completed += 1
        self.last_run_utc = now_iso
        self.last_error = None
        self.last_summary = dict(summary)
        scope = ",".join(slugs) if slugs else f"all({summary.get('protocols', 0)})"
        self._cycle_feed.appendleft(
            {
                "kind": "cycle",
                "id": f"cycle-{self.cycles_completed}",
                "protocol_slug": scope,
                "domain": source,
                "severity": "INFO",
                "materiality_z": 0.0,
                "disposition": "WATCH_SWEEP",
                "detail": (
                    f"protocols={summary.get('protocols', 0)} · seeded={summary.get('seeded_claims', 0)} · "
                    f"events={summary.get('events_generated', 0)} · admitted={summary.get('admitted', 0)} · "
                    f"patches={summary.get('patches_committed', 0)} · alerts={summary.get('alerts_sent', 0)}"
                ),
                "receipt_id": None,
                "timestamp_utc": now_iso,
            }
        )

    def _resolve_target_slugs(self, store: BiTemporalStore) -> list[str] | None:
        """Resolve which tokens 24/7 Watchdog should monitor based on explicit slugs or chosen scope."""
        if self.slugs is not None:
            return self.slugs
        if self.scope == "all":
            return None
        if self.scope == "selected" and self.selected_slug:
            return [self.selected_slug]
        # Default 'portfolio' scope: monitor pinned Portfolio tokens, falling back to selected token (never blind all-50 spam!)
        pinned = [row["protocol_slug"] for row in store.list_portfolio()]
        if pinned:
            return pinned
        if self.selected_slug:
            return [self.selected_slug]
        return ["aave"]

    async def _loop(self) -> None:
        try:
            while self.running:
                try:
                    store = BiTemporalStore(self.db_path)
                    pipe = MaterialityFilterPipeline(store)
                    target_slugs = self._resolve_target_slugs(store)
                    res = await execute_watch_sweep_with_actions(
                        store=store,
                        pipeline=pipe,
                        vault_dir=self.vault_dir,
                        slugs=target_slugs,
                        llm_patch=False,
                        dry_run=not self.notify,
                    )
                    summary: dict[str, Any] = {
                        "protocols": res.protocols,
                        "seeded_claims": res.seeded_claims,
                        "events_generated": res.events_generated,
                        "admitted": res.admitted,
                        "patches_committed": res.patches_committed,
                        "alerts_sent": res.alerts_sent,
                        "btc_delta_pct": res.btc_delta_pct,
                    }
                    self.record_cycle(summary, source="daemon_loop", slugs=target_slugs)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_error = str(exc)
                    self._cycle_feed.appendleft(
                        {
                            "kind": "error",
                            "id": f"err-{self.cycles_completed + 1}",
                            "protocol_slug": "daemon",
                            "domain": "daemon_loop",
                            "severity": "WARN",
                            "materiality_z": 0.0,
                            "disposition": "ERROR",
                            "detail": str(exc)[:140],
                            "receipt_id": None,
                            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                        }
                    )

                # Isolate daily autopilot so a transient sweep error never blocks the daily brief & auto-resolver
                try:
                    brief_store = BiTemporalStore(self.db_path)
                    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                    if brief_store.get_state("last_daily_brief_day_utc") != today_utc:
                        await run_daily_autopilot(
                            vault_dir=self.vault_dir,
                            ledger_path=self.ledger_path,
                            db_path=self.db_path,
                            shadow_db_path=self.shadow_db_path,
                            send_telegram=self.notify,
                            commit_resolutions=True,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_error = f"daily_brief: {exc}"

                # Isolate 15-minute $0 Opportunities Engine scan loop (auto-locks >=70, Telegram >=80 <=3/day)
                try:
                    opp_store = BiTemporalStore(self.db_path)
                    last_scan_raw = opp_store.get_state("last_opportunity_scan_utc")
                    now_dt = datetime.now(timezone.utc)
                    due_scan = True
                    if last_scan_raw:
                        try:
                            due_scan = (now_dt - datetime.fromisoformat(last_scan_raw)) >= timedelta(seconds=900)
                        except ValueError:
                            due_scan = True
                    if due_scan:
                        async with self.scan_lock:
                            await run_opportunity_scan(
                                vault_dir=self.vault_dir,
                                ledger_path=self.ledger_path,
                                db_path=self.db_path,
                                use_llm_bear=True,
                                notify=self.notify,
                                dry_run_notify=not self.notify,
                                use_whale_cache=True,
                            )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_error = f"opportunity_scan: {exc}"

                # Isolate open-journal stop-hit, target-hit, and auto-paper horizon expiry checks (every cycle)
                try:
                    journal_store = BiTemporalStore(self.db_path)
                    await evaluate_open_journal_triggers(
                        store=journal_store,
                        notify=self.notify,
                        dry_run_notify=not self.notify,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_error = f"journal_triggers: {exc}"

                # Interactive Telegram Co-Pilot polling when webhook secret is not configured (CRUX-30)
                should_poll_tg = bool(
                    os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
                    and os.getenv("TELEGRAM_CHAT_ID", "").strip()
                    and not os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
                )
                remaining_sleep = max(1, int(self.interval_sec))
                while self.running and remaining_sleep > 0:
                    if should_poll_tg:
                        try:
                            tg_store = BiTemporalStore(self.db_path)
                            await poll_telegram_updates_once(store=tg_store, dry_run=not self.notify)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            self.last_error = f"telegram_poll: {exc}"
                    step = min(remaining_sleep, 15 if should_poll_tg else remaining_sleep)
                    await asyncio.sleep(step)
                    remaining_sleep -= step
        except asyncio.CancelledError:
            return

    async def start(
        self,
        *,
        interval_sec: int = 300,
        slugs: list[str] | None = None,
        scope: str = "portfolio",
        selected_slug: str | None = None,
        notify: bool = True,
    ) -> None:
        self.interval_sec = interval_sec
        self.slugs = slugs
        self.scope = scope
        self.selected_slug = selected_slug
        self.notify = notify
        if self.running and self._task and not self._task.done():
            await self.stop()
        self.running = True
        self.last_error = None
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self.running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    def snapshot(self, store: BiTemporalStore, *, limit: int = 20) -> dict[str, Any]:
        db_items = store.list_recent_activity(limit=limit)
        merged = list(self._cycle_feed) + db_items
        merged.sort(key=lambda x: str(x.get("timestamp_utc", "")), reverse=True)
        return {
            "running": self.running,
            "interval_sec": self.interval_sec,
            "slugs": self._resolve_target_slugs(store),
            "scope": self.scope,
            "cycles_completed": self.cycles_completed,
            "last_run_utc": self.last_run_utc,
            "last_error": self.last_error,
            "last_summary": self.last_summary,
            "activity": merged[:limit],
        }


_GEN_TS_RE = re.compile(r"\*\*Generated \(UTC\):\*\*\s*([0-9T:\-\.+Z]+)")


def _dossier_eval_timestamp(markdown: str) -> datetime | None:
    """Extract dossier generation UTC timestamp for archival Gate D2 provenance verification."""
    m = _GEN_TS_RE.search(markdown)
    if not m:
        return None
    raw = m.group(1).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def create_dashboard_app(
    *,
    vault_dir: Path = Path("crux-vault"),
    ledger_path: Path = Path(".crux-runtime/ledger/ledger.jsonl"),
    db_path: Path = Path(".crux-runtime/crux.db"),
    shadow_db_path: Path = Path(".crux-runtime/shadow_ratchet.db"),
    landing_dir: Path | None = None,
) -> FastAPI:
    load_local_env()
    resolved_landing_dir = landing_dir if landing_dir is not None else LANDING_DIR
    watchdog_ctrl = WatchdogLoopController(
        vault_dir=vault_dir,
        db_path=db_path,
        ledger_path=ledger_path,
        shadow_db_path=shadow_db_path,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if os.getenv("CRUX_AUTOSTART_WATCHDOG", "").strip() == "1":
            raw_scope = os.getenv("CRUX_WATCHDOG_SCOPE", "portfolio").strip().lower()
            scope = raw_scope if raw_scope in {"portfolio", "selected", "all"} else "portfolio"
            try:
                interval_sec = max(30, min(86400, int(os.getenv("CRUX_WATCHDOG_INTERVAL_SEC", "300").strip())))
            except ValueError:
                interval_sec = 300
            notify = os.getenv("CRUX_WATCHDOG_NOTIFY", "1").strip() != "0"
            await watchdog_ctrl.start(interval_sec=interval_sec, scope=scope, notify=notify)
        yield
        await watchdog_ctrl.stop()

    app = FastAPI(title="Crux v2 Intelligence Console", version="0.2.0", lifespan=lifespan)
    login_limiter = LoginRateLimiter()
    showcase_cache_lock = threading.Lock()
    showcase_build_lock = threading.Lock()
    showcase_cache: dict[str, Any] = {"key": None, "expires_at": 0.0, "payload": None}
    vault_overview_cache: dict[str, Any] = {"expires_at": 0.0, "stats": None}
    contagion_cache: dict[str, Any] = {"expires_at": 0.0, "edges": None, "chokepoints": None}

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request, next: str | None = Query(None)) -> Any:
        safe_next = sanitize_next_url(next, default="/app")
        if not is_auth_enabled():
            return RedirectResponse(url=safe_next, status_code=303)
        if verify_session_token(request.cookies.get(SESSION_COOKIE_NAME)):
            return RedirectResponse(url=safe_next, status_code=303)
        return HTMLResponse(LOGIN_PAGE_HTML)

    @app.post("/api/auth/login")
    async def api_auth_login(req: LoginRequest, request: Request) -> JSONResponse:
        if not is_auth_enabled():
            return JSONResponse({"status": "ok", "auth_enabled": False})
        # Use rightmost X-Forwarded-For (set by trusted Caddy reverse proxy) + account-level bucket
        xff_parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        client_ip = xff_parts[-1] if xff_parts else (request.client.host if request.client else "unknown")
        account_key = f"acct:{req.username.strip().lower()}"
        if login_limiter.is_blocked(client_ip) or login_limiter.is_blocked(account_key):
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many failed sign-in attempts. Please wait 15 minutes and try again."},
            )
        if not verify_credentials(req.username, req.password):
            login_limiter.record_failure(client_ip)
            login_limiter.record_failure(account_key)
            return JSONResponse(status_code=401, content={"detail": "Invalid username or password."})
        login_limiter.record_success(client_ip)
        login_limiter.record_success(account_key)
        token = create_session_token(req.username.strip())
        is_https = (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").strip().lower() == "https"
        )
        resp = JSONResponse({"status": "ok", "username": req.username.strip()})
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            max_age=SESSION_TTL_SEC,
            httponly=True,
            secure=is_https,
            samesite="lax",
            path="/",
        )
        return resp

    @app.post("/api/auth/logout")
    async def api_auth_logout() -> JSONResponse:
        resp = JSONResponse({"status": "ok"})
        resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return resp

    def _collect_resolved_forecasts() -> list[ResolvedForecast]:
        ledger = HashChainLedger(ledger_path)
        commits, resolutions = ledger.list_commits_and_resolutions()
        res_map = {(r["contract_id"], r["pred_id"]): int(r["outcome"]) for r in resolutions}
        return [
            ResolvedForecast(
                c["contract_id"],
                p["pred_id"],
                c["canonical_asset"]["protocol_slug"],
                Decimal(str(p["p_model"])),
                Decimal(str(p["p_baseline"])),
                res_map[(c["contract_id"], p["pred_id"])],
            )
            for c in commits
            for p in c.get("falsifiable_predictions", [])
            if (c["contract_id"], p["pred_id"]) in res_map
        ]

    @app.get("/", response_class=HTMLResponse)
    def landing_index() -> HTMLResponse:
        landing_html = resolved_landing_dir / "index.html"
        if landing_html.is_file():
            return HTMLResponse(
                landing_html.read_text(encoding="utf-8"),
                headers={"Cache-Control": "no-cache"},
            )
        return HTMLResponse(_LANDING_FALLBACK_HTML, headers={"Cache-Control": "no-cache"})

    @app.get("/app", response_class=HTMLResponse)
    def cockpit_app() -> HTMLResponse:
        html_path = STATIC_DIR / "index.html"
        return HTMLResponse(html_path.read_text(encoding="utf-8"))

    @app.get("/dashboard")
    async def dashboard_redirect() -> RedirectResponse:
        return RedirectResponse(url="/app", status_code=302)

    @app.get("/landing-assets/{asset_path:path}")
    def landing_assets(asset_path: str) -> FileResponse:
        target = _resolve_landing_asset_path(resolved_landing_dir, asset_path)
        ext = target.suffix.lower()
        media_type = _LANDING_MIME_TYPES.get(ext) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        cache_control = (
            "public, max-age=31536000, immutable"
            if asset_path.startswith("assets/")
            else ("no-cache" if ext == ".html" else "public, max-age=3600")
        )
        return FileResponse(
            path=target,
            media_type=media_type,
            headers={"Cache-Control": cache_control},
        )

    @app.get("/api/public/showcase")
    def api_public_showcase() -> JSONResponse:
        """Fast, read-only, zero-secrets public telemetry & protocol showcase payload for `/`."""
        def _current_cache_key() -> tuple[int | None, int | None, int | None, int | None]:
            reg_path = vault_dir / "registry.yaml"
            reg_st = reg_path.stat() if reg_path.is_file() else None
            led_st = ledger_path.stat() if ledger_path.is_file() else None
            return (
                reg_st.st_mtime_ns if reg_st else None,
                reg_st.st_size if reg_st else None,
                led_st.st_mtime_ns if led_st else None,
                led_st.st_size if led_st else None,
            )

        def _get_cached_payload(
            key: tuple[int | None, int | None, int | None, int | None],
        ) -> dict[str, Any] | None:
            now_mono = time.monotonic()
            with showcase_cache_lock:
                cached_payload = showcase_cache["payload"]
                if (
                    cached_payload is not None
                    and showcase_cache["key"] == key
                    and now_mono < float(showcase_cache["expires_at"])
                ):
                    return cached_payload
            return None

        cache_key = _current_cache_key()
        cached = _get_cached_payload(cache_key)
        if cached is not None:
            return JSONResponse(cached, headers={"Cache-Control": "public, max-age=15"})

        with showcase_build_lock:
            cache_key = _current_cache_key()
            cached = _get_cached_payload(cache_key)
            if cached is not None:
                return JSONResponse(cached, headers={"Cache-Control": "public, max-age=15"})

            payload = _build_public_showcase_payload(vault_dir=vault_dir, ledger_path=ledger_path)
            with showcase_cache_lock:
                showcase_cache["key"] = cache_key
                showcase_cache["expires_at"] = time.monotonic() + _SHOWCASE_CACHE_TTL_SEC
                showcase_cache["payload"] = payload
        return JSONResponse(payload, headers={"Cache-Control": "public, max-age=15"})

    @app.get("/static/vendor/lightweight-charts.standalone.production.js")
    async def static_vendor_lightweight_charts() -> FileResponse:
        asset_path = STATIC_DIR / "vendor" / "lightweight-charts.standalone.production.js"
        if not asset_path.is_file():
            raise HTTPException(status_code=404, detail="Vendored Lightweight Charts bundle not found")
        return FileResponse(
            path=asset_path,
            media_type="application/javascript",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/api/overview")
    async def api_overview() -> dict[str, Any]:
        now_mono = time.monotonic()
        cached_stats = vault_overview_cache.get("stats")
        if cached_stats is not None and now_mono < float(vault_overview_cache["expires_at"]):
            protocols_total, dossiers_passed, total_receipts, verified_receipts, court_verdicts = cached_stats
        else:
            reg = load_registry(vault_dir)
            dossiers_passed = 0
            total_receipts = 0
            verified_receipts = 0
            court_verdicts = 0

            for slug in reg:
                rcpts = load_protocol_receipts(vault_dir, slug)
                total_receipts += len(rcpts)
                verified_receipts += sum(1 for r in rcpts if r.status == EvidenceStatus.VERIFIED)
                dossier = vault_dir / "protocols" / slug / "dossier.md"
                if dossier.exists():
                    md_text = dossier.read_text(encoding="utf-8")
                    rmap = {r.receipt_id: r for r in rcpts}
                    if lint_markdown_output(md_text, rmap, now=_dossier_eval_timestamp(md_text)).passed:
                        dossiers_passed += 1
                if (vault_dir / "protocols" / slug / "court_verdict.md").exists():
                    court_verdicts += 1
            protocols_total = len(reg)
            vault_overview_cache["stats"] = (
                protocols_total,
                dossiers_passed,
                total_receipts,
                verified_receipts,
                court_verdicts,
            )
            vault_overview_cache["expires_at"] = now_mono + 30.0

        ledger = HashChainLedger(ledger_path)
        ledger_intact = True
        commits: list[dict] = []
        resolutions: list[dict] = []
        try:
            commits, resolutions = ledger.list_commits_and_resolutions()
        except LedgerTamperError:
            ledger_intact = False

        res_map = {(r["contract_id"], r["pred_id"]): int(r["outcome"]) for r in resolutions}
        resolved_objs = [
            ResolvedForecast(
                c["contract_id"],
                p["pred_id"],
                c["canonical_asset"]["protocol_slug"],
                Decimal(str(p["p_model"])),
                Decimal(str(p["p_baseline"])),
                res_map[(c["contract_id"], p["pred_id"])],
            )
            for c in commits
            for p in c.get("falsifiable_predictions", [])
            if (c["contract_id"], p["pred_id"]) in res_map
        ]
        cal = compute_calibration_report(resolved_objs)
        store = BiTemporalStore(db_path)
        tel = store.get_telemetry()
        ratchet = ShadowRatchetStore(shadow_db_path)

        return {
            "auth_enabled": is_auth_enabled(),
            "protocols_total": protocols_total,
            "gate_d2_passed": dossiers_passed,
            "court_verdicts_count": court_verdicts,
            "total_receipts": total_receipts,
            "verified_receipts": verified_receipts,
            "ledger": {
                "intact": ledger_intact,
                "commits": len(commits),
                "resolved": cal.n_total,
                "kish_n_eff": str(cal.kish_n_eff),
                "brier_model": str(cal.brier_model),
                "brier_baseline": str(cal.brier_baseline),
                "bss": str(cal.brier_skill_score),
                "ece": str(cal.ece_10bin),
                "murphy_reliability": str(cal.murphy_reliability),
                "murphy_resolution": str(cal.murphy_resolution),
                "murphy_uncertainty": str(cal.murphy_uncertainty),
            },
            "budget": store.get_daily_budget(),
            "mcp_lock": inspect_mcp_lock_status(),
            "watchdog": {
                "total_events": tel.total_events,
                "filtered_zero_llm": tel.filtered_zero_llm,
                "zero_llm_filter_pct": tel.zero_llm_filter_pct,
                "emitted_alerts": tel.emitted_alerts,
                "false_positive_pct": tel.false_positive_pct,
            },
            "ratchet": {
                "n_trials_cumulative": ratchet.get_cumulative_n_trials(),
                "candidates": [
                    {
                        "candidate_id": c.candidate_id,
                        "trial_number": c.trial_number,
                        "status": c.status,
                        "created_at_utc": c.created_at_utc.isoformat(),
                        "resolved_pairs": len(ratchet.get_resolved_pairs(c.candidate_id)),
                    }
                    for c in ratchet.list_candidates()
                ],
            },
        }

    @app.get("/api/protocols")
    async def api_protocols() -> list[dict[str, Any]]:
        reg = load_registry(vault_dir)
        store = BiTemporalStore(db_path)
        portfolio_map = {item["protocol_slug"]: item["status"] for item in store.list_portfolio()}
        items: list[dict[str, Any]] = []
        for slug, entry in reg.items():
            rcpts = load_protocol_receipts(vault_dir, slug)
            ver = sum(1 for r in rcpts if r.status == EvidenceStatus.VERIFIED)
            dossier_exists = (vault_dir / "protocols" / slug / "dossier.md").exists()
            court_exists = (vault_dir / "protocols" / slug / "court_verdict.md").exists()
            claims = store.list_active_claims(slug)

            discs = load_protocol_discrepancies(vault_dir, slug, {r.receipt_id for r in rcpts})
            inv_sum = build_investor_summary(entry, rcpts, discs)
            r_lvl = inv_sum["risk_level"]
            health = "critical" if r_lvl == "high" else ("warn" if r_lvl == "caution" else "verified")
            risk_label = "High Risk" if r_lvl == "high" else ("Caution" if r_lvl == "caution" else "Low Risk")
            slip_250k = latest_metric(rcpts, "sell_impact_250k_bps")
            items.append(
                {
                    "slug": slug,
                    "name": entry.name,
                    "category": entry.category,
                    "tier": entry.tier,
                    "chain_id": entry.chain_id,
                    "chain_label": friendly_chain_name(entry.chain_id),
                    "token_address": entry.token_address,
                    "tradoor_deep_link": build_tradoor_deep_link(entry.tradoor_market),
                    "receipts_verified": ver,
                    "receipts_total": len(rcpts),
                    "has_dossier": dossier_exists,
                    "has_court": court_exists,
                    "active_claims": len(claims),
                    "net_tvl_usd": latest_metric(rcpts, "net_deduplicated_tvl_usd"),
                    "annualized_fees_usd": latest_metric(rcpts, "annualized_fees_usd"),
                    "sell_impact_250k_bps": slip_250k,
                    "health": health,
                    "risk_label": risk_label,
                    "portfolio_status": portfolio_map.get(slug),
                }
            )
        return items

    @app.get("/api/protocols/{slug}")
    async def api_protocol_detail(slug: str, monthly_unlock_usd: str = Query("5000000")) -> dict[str, Any]:
        reg = load_registry(vault_dir)
        if slug not in reg:
            raise HTTPException(status_code=404, detail=f"Unknown protocol: {slug}")
        entry = reg[slug]
        proto_dir = vault_dir / "protocols" / slug
        rcpts = load_protocol_receipts(vault_dir, slug)
        dossier_md = (proto_dir / "dossier.md").read_text(encoding="utf-8") if (proto_dir / "dossier.md").exists() else ""
        court_md = (proto_dir / "court_verdict.md").read_text(encoding="utf-8") if (proto_dir / "court_verdict.md").exists() else ""
        rmap = {r.receipt_id: r for r in rcpts}
        dossier_gate_passed = (
            lint_markdown_output(dossier_md, rmap, now=_dossier_eval_timestamp(dossier_md)).passed
            if dossier_md
            else False
        )
        receipts_fresh_now = (
            lint_markdown_output(dossier_md, rmap).passed if dossier_md else False
        )

        store = BiTemporalStore(db_path)
        claims = [c.model_dump(mode="json") for c in store.list_active_claims(slug)]
        portfolio_item = next((p for p in store.list_portfolio() if p["protocol_slug"] == slug), None)

        discs = load_protocol_discrepancies(vault_dir, slug, {r.receipt_id for r in rcpts})
        investor_summary = build_investor_summary(entry, rcpts, discs)

        sim_data: dict[str, Any] | None = None
        if any(r.status == EvidenceStatus.VERIFIED for r in rcpts):
            scenarios, calc_rcpt = run_mechanism_stress_simulation(
                protocol_slug=slug,
                receipts=rcpts,
                monthly_unlock_usd=monthly_unlock_usd,
                horizon_days=90,
            )
            sim_data = {
                "calc_receipt_id": calc_rcpt.calc_receipt_id,
                "scenarios": [
                    {
                        "scenario_name": s.scenario_name,
                        "projected_net_fees_usd": str(s.projected_net_fees_usd),
                        "projected_unlock_sell_usd": str(s.projected_unlock_sell_usd),
                        "net_flow_balance_usd": str(s.net_flow_balance_usd),
                        "projected_tvl_usd": str(s.projected_tvl_usd),
                        "estimated_exit_slippage_bps": str(s.estimated_exit_slippage_bps),
                        "estimated_exit_slippage_display": fmt_bps_display(str(s.estimated_exit_slippage_bps)),
                        "solvency_flag": s.solvency_flag,
                    }
                    for s in scenarios
                ],
            }

        return {
            "protocol": entry.model_dump(mode="json"),
            "tradoor_deep_link": build_tradoor_deep_link(entry.tradoor_market),
            "portfolio_status": portfolio_item["status"] if portfolio_item else None,
            "investor_summary": investor_summary,
            "kpis": {
                "gross_tvl_usd": latest_metric(rcpts, "gross_tvl_usd"),
                "net_tvl_usd": latest_metric(rcpts, "net_deduplicated_tvl_usd"),
                "excluded_tvl_pct": latest_metric(rcpts, "excluded_tvl_pct"),
                "annualized_fees_usd": latest_metric(rcpts, "annualized_fees_usd"),
                "fees_30d_usd": latest_metric(rcpts, "fees_30d_usd"),
                "revenue_30d_usd": latest_metric(rcpts, "revenue_30d_usd"),
                "revenue_to_fees_pct": latest_metric(rcpts, "revenue_to_fees_pct"),
                "fdv_usd": latest_metric(rcpts, "fdv_usd"),
                "mid_price_usd": latest_metric(rcpts, "mid_price_usd"),
                "depth_2pct_usd": latest_metric(rcpts, "cex_depth_plus_minus_2pct_usd"),
                "sell_impact_250k_bps": latest_metric(rcpts, "sell_impact_250k_bps"),
                "dex_sell_impact_50k_bps": latest_metric(rcpts, "dex_sell_impact_50k_bps"),
                "elr_250k": latest_metric(rcpts, "executable_liquidity_ratio_250k"),
                "proxy_standard": latest_metric(rcpts, "proxy_standard"),
                "is_token_2022": latest_metric(rcpts, "is_token_2022"),
                "mint_authority_active": latest_metric(rcpts, "mint_authority_active"),
                "program_upgradeable": latest_metric(rcpts, "program_upgradeable"),
                "extension_count": latest_metric(rcpts, "extension_count"),
                "commits_90d_substantive": latest_metric(rcpts, "commits_90d_substantive"),
                "snapshot_top3_voter_pct": latest_metric(rcpts, "snapshot_top3_voter_pct"),
                "snapshot_nakamoto_coeff": latest_metric(rcpts, "snapshot_nakamoto_coeff"),
            },
            "dossier_markdown": dossier_md,
            "dossier_gate_d2_passed": dossier_gate_passed,
            "receipts_fresh_now": receipts_fresh_now,
            "court_markdown": court_md,
            "receipts": [r.model_dump(mode="json") for r in rcpts],
            "active_claims": claims,
            "simulation": sim_data,
        }

    @app.get("/api/radar")
    async def api_radar() -> dict[str, Any]:
        """Scan all registered protocols deterministically for live risks, funding extremes, governance & fee leaders."""
        return build_market_radar(vault_dir)

    @app.get("/api/compare")
    async def api_compare(slugs: str = Query("aave,compound,morpho")) -> dict[str, Any]:
        """Compare 2 to 4 protocols side-by-side with Decimal-exact verified metrics."""
        slug_list = [s.strip().lower() for s in slugs.split(",") if s.strip()]
        try:
            return build_comparison_matrix(slug_list, vault_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/portfolio")
    async def api_portfolio() -> dict[str, Any]:
        """Return pinned holdings/watch items plus shared Portfolio Domino Risk analysis."""
        return analyze_portfolio(vault_dir=vault_dir, db_path=db_path)

    @app.put("/api/portfolio/{slug}")
    async def api_portfolio_upsert(slug: str, req: PortfolioItemRequest) -> dict[str, Any]:
        reg = load_registry(vault_dir)
        if slug not in reg:
            raise HTTPException(status_code=404, detail=f"Unknown protocol: {slug}")
        store = BiTemporalStore(db_path)
        item = store.upsert_portfolio_item(protocol_slug=slug, status=req.status, notes=req.notes)
        return {"status": "ok", "item": item}

    @app.delete("/api/portfolio/{slug}")
    async def api_portfolio_delete(slug: str) -> dict[str, Any]:
        store = BiTemporalStore(db_path)
        removed = store.remove_portfolio_item(slug)
        return {"status": "ok", "removed": removed}

    @app.post("/api/actions/daily-brief")
    async def api_daily_brief(send_telegram: bool = Query(False)) -> dict[str, Any]:
        """Preview or send today's <=120-word Morning Brief to Telegram + auto-grade matured predictions."""
        return await run_daily_autopilot(
            vault_dir=vault_dir,
            ledger_path=ledger_path,
            db_path=db_path,
            shadow_db_path=shadow_db_path,
            send_telegram=send_telegram,
            commit_resolutions=send_telegram,
        )

    @app.get("/api/contagion")
    async def api_contagion(origin: str = Query("oracle:chainlink")) -> dict[str, Any]:
        now_mono = time.monotonic()
        if contagion_cache["edges"] is None or now_mono >= float(contagion_cache["expires_at"]):
            g_build = ContagionGraph()
            try:
                g_build.ingest_vault_shared_admins(vault_dir)
                g_build.ingest_registry_dependencies(vault_dir)
                contagion_cache["chokepoints"] = g_build.top_systemic_chokepoints(limit=10)
                contagion_cache["edges"] = [
                    {"source": r[0], "target": r[1], "type": r[2], "weight": float(r[3]), "note": r[4]}
                    for r in g_build.conn.execute(
                        "SELECT source_node, target_protocol, dependency_type, exposure_weight, evidence_note FROM contagion_edges"
                    ).fetchall()
                ]
                contagion_cache["expires_at"] = now_mono + 30.0
            finally:
                g_build.conn.close()

        from ..ratchet.contagion_graph import ContagionEdge

        g = ContagionGraph(seed_defaults=False)
        try:
            g.add_edges(
                [
                    ContagionEdge(e["source"], e["target"], e["type"], float(e["weight"]), e["note"])
                    for e in contagion_cache["edges"]
                ]
            )
            hits, elapsed_ms = g.query_blast_radius(origin)
        finally:
            g.conn.close()
        chokepoints = contagion_cache["chokepoints"]
        all_edges = contagion_cache["edges"]
        return {
            "origin": origin,
            "elapsed_ms": elapsed_ms,
            "hits": [
                {
                    "target_protocol": h.target_protocol,
                    "hop_depth": h.hop_depth,
                    "compounded_exposure": h.compounded_exposure,
                    "dependency_path": h.dependency_path,
                    "dependency_types": h.dependency_types,
                }
                for h in hits
            ],
            "chokepoints": [{"node": c[0], "exposed_count": c[1], "cumulative_exposure": c[2]} for c in chokepoints],
            "edges": all_edges,
        }

    @app.get("/api/ledger")
    async def api_ledger() -> dict[str, Any]:
        ledger = HashChainLedger(ledger_path)
        try:
            commits, resolutions = ledger.list_commits_and_resolutions()
            enriched: list[dict[str, Any]] = []
            for c in list(reversed(commits))[:40]:
                c_copy = dict(c)
                preds = []
                for p in c.get("falsifiable_predictions") or []:
                    p_copy = dict(p)
                    p_copy["p_model_pct"] = fmt_prob_pct(p.get("p_model"), "1")
                    p_copy["p_baseline_pct"] = fmt_prob_pct(p.get("p_baseline"), "1")
                    preds.append(p_copy)
                c_copy["falsifiable_predictions"] = preds
                enriched.append(c_copy)
            return {"intact": True, "commits": enriched, "resolutions": resolutions}
        except LedgerTamperError as exc:
            return {"intact": False, "error": str(exc), "commits": [], "resolutions": []}

    @app.get("/api/mcp-status")
    async def api_mcp_status() -> dict[str, Any]:
        return inspect_mcp_lock_status()

    @app.get("/api/baselines")
    async def api_baselines(query: str = Query("bitcoin"), currency: str = Query("BTC")) -> list[dict[str, Any]]:
        results = await asyncio.gather(
            fetch_polymarket_baseline(query=query),
            fetch_kalshi_baseline(),
            fetch_deribit_implied_prob(currency=currency),
            return_exceptions=True,
        )
        out: list[dict[str, Any]] = []
        for res in results:
            if isinstance(res, BaseException) or res is None:
                continue
            out.append(
                {
                    "venue": res.venue,
                    "market_id": res.market_id,
                    "question": res.question,
                    "p_baseline": str(res.p_baseline),
                    "p_baseline_pct": fmt_prob_pct(res.p_baseline, "0.1"),
                    "liquidity_or_oi_usd": str(res.liquidity_or_oi_usd),
                    "receipt_id": res.receipt.receipt_id,
                    "metrics": res.receipt.extracted_metrics,
                }
            )
        return out

    @app.post("/api/actions/audit/{slug}")
    async def api_run_audit(slug: str, llm: bool = Query(True)) -> dict[str, Any]:
        reg = load_registry(vault_dir)
        if slug not in reg:
            raise HTTPException(status_code=404, detail=f"Unknown protocol: {slug}")
        path, rcpts, discs, used_model = await _run_audit_async(
            reg[slug],
            vault_dir=vault_dir,
            ledger_path=ledger_path,
            raw_query=None,
            commit_forecast=True,
            enable_llm=llm,
        )
        return {
            "status": "ok",
            "dossier": str(path),
            "receipts_verified": sum(1 for r in rcpts if r.status == EvidenceStatus.VERIFIED),
            "receipts_total": len(rcpts),
            "flags": len(discs),
            "model": used_model,
        }

    @app.post("/api/actions/court/{slug}")
    async def api_run_court(slug: str) -> dict[str, Any]:
        reg = load_registry(vault_dir)
        if slug not in reg:
            raise HTTPException(status_code=404, detail=f"Unknown protocol: {slug}")
        entry = reg[slug]
        proto_dir = vault_dir / "protocols" / slug
        rcpts = load_protocol_receipts(vault_dir, slug)
        if not rcpts:
            _, rcpts, _, _ = await _run_audit_async(
                entry,
                vault_dir=vault_dir,
                ledger_path=ledger_path,
                raw_query=None,
                commit_forecast=False,
            )

        # Deduplicate keeping the newest VERIFIED receipt per (verifier_name, source_id)
        latest_by_source: dict[tuple[str, str], EvidenceReceipt] = {}
        for r in rcpts:
            key = (r.verifier_name, r.source_id)
            prev = latest_by_source.get(key)
            if prev is None or (prev.status != EvidenceStatus.VERIFIED and r.status == EvidenceStatus.VERIFIED):
                latest_by_source[key] = r
        selected_rcpts = list(latest_by_source.values())
        selected_ids = {r.receipt_id for r in selected_rcpts}

        # Load persisted discrepancies.jsonl matching selected receipts & narratives.json if present
        discs: list[DiscrepancyRecord] = []
        disc_file = proto_dir / "discrepancies.jsonl"
        if disc_file.exists():
            for line in disc_file.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        d_obj = DiscrepancyRecord.model_validate_json(line)
                        if not d_obj.receipt_ids or any(rid in selected_ids for rid in d_obj.receipt_ids):
                            discs.append(d_obj)
                    except Exception:
                        continue
        narratives: list[QuarantinedNarrative] = []
        narr_file = proto_dir / "narratives.json"
        if narr_file.exists():
            try:
                narratives = [
                    QuarantinedNarrative.model_validate(item)
                    for item in json.loads(narr_file.read_text(encoding="utf-8"))
                ]
            except Exception:
                narratives = []

        masked = mask_user_query(protocol_slug=slug, canonical_asset=entry.to_canonical_asset())
        res = await run_crux_court(
            entry=entry,
            masked=masked,
            receipts=selected_rcpts,
            discrepancies=discs,
            narratives=narratives,
        )
        # Gate D2 fail-closed: only persist court_verdict.md, contract JSON & hash-chained ledger commit on D2 pass
        ledger_committed = False
        if res.passed_gate_d2:
            (proto_dir / "court_verdict.md").write_text(res.full_report_markdown, encoding="utf-8")
            if res.forecast_contract is not None:
                cdir = proto_dir / "contracts"
                cdir.mkdir(parents=True, exist_ok=True)
                (cdir / f"{res.forecast_contract.contract_id}.json").write_text(
                    res.forecast_contract.model_dump_json(indent=2),
                    encoding="utf-8",
                )
                ledger = HashChainLedger(ledger_path)
                ledger.commit_contract(res.forecast_contract)
                ledger_committed = True
                try:
                    shadow = ShadowRatchetStore(shadow_db_path)
                    for pred in res.forecast_contract.falsifiable_predictions:
                        shadow.record_live_shadow_forecast_for_active_candidates(
                            forecast_key=f"{res.forecast_contract.contract_id}:{pred.pred_id}",
                            protocol_slug=slug,
                            observed_at_utc=res.forecast_contract.created_at_utc,
                            p_champion=pred.p_model,
                            p_baseline=pred.p_baseline,
                        )
                except Exception:
                    pass
        return {
            "status": "ok",
            "blue_d1": res.blue.passed_gate_d1,
            "red_d1": res.red.passed_gate_d1,
            "judge_model": res.judge_model,
            "judge_d2": res.passed_gate_d2,
            "ledger_committed": ledger_committed,
            "elapsed_sec": res.elapsed_sec,
            "estimated_cost_usd": res.estimated_cost_usd,
            "quant_calc_id": res.quant_calc_receipt.calc_receipt_id if res.quant_calc_receipt else None,
            "contract_id": res.forecast_contract.contract_id if res.forecast_contract else None,
            "cruxes_count": len(res.unresolved_cruxes),
        }

    @app.post("/api/protocols")
    async def api_add_protocol(req: AddProtocolRequest) -> dict[str, Any]:
        """Validate and persist a custom canonical protocol into registry.yaml (+ optional immediate audit)."""
        def _clean_opt(val: str | None) -> str | None:
            return val.strip() if isinstance(val, str) and val.strip() else None

        try:
            entry = ProtocolEntry(
                slug=req.slug.strip().lower(),
                name=req.name.strip(),
                category=req.category.strip().lower(),
                tier=req.tier.strip().lower(),
                chain_id=req.chain_id.strip(),
                token_address=req.token_address.strip(),
                defillama_slug=_clean_opt(req.defillama_slug),
                github_repo=_clean_opt(req.github_repo),
                snapshot_space=_clean_opt(req.snapshot_space),
                cex_symbol=_clean_opt(req.cex_symbol),
                tradoor_market=_clean_opt(req.tradoor_market),
                hyperliquid_coin=_clean_opt(req.hyperliquid_coin),
                expected_decimals=req.expected_decimals,
            )
            saved = append_protocol_to_registry(entry, vault_dir=vault_dir)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ValueError as exc:
            msg = str(exc)
            code = 409 if "already" in msg.lower() else 400
            raise HTTPException(status_code=code, detail=msg) from exc

        audit_summary: dict[str, Any] | None = None
        if req.run_audit:
            path, rcpts, discs, used_model = await _run_audit_async(
                saved,
                vault_dir=vault_dir,
                ledger_path=ledger_path,
                raw_query=None,
                commit_forecast=True,
                enable_llm=True,
            )
            audit_summary = {
                "dossier": str(path),
                "receipts_verified": sum(1 for r in rcpts if r.status == EvidenceStatus.VERIFIED),
                "receipts_total": len(rcpts),
                "flags": len(discs),
                "model": used_model,
            }

        return {
            "status": "ok",
            "protocol": saved.model_dump(mode="json"),
            "tradoor_deep_link": build_tradoor_deep_link(saved.tradoor_market),
            "audit": audit_summary,
        }

    @app.get("/api/watchdog/status")
    async def api_watchdog_status(limit: int = Query(20, ge=1, le=50)) -> dict[str, Any]:
        store = BiTemporalStore(db_path)
        return watchdog_ctrl.snapshot(store, limit=limit)

    @app.post("/api/actions/watchdog/toggle")
    async def api_watchdog_toggle(req: WatchdogToggleRequest) -> dict[str, Any]:
        if req.enabled:
            await watchdog_ctrl.start(
                interval_sec=req.interval_sec,
                slugs=req.slugs,
                scope=req.scope,
                selected_slug=req.selected_slug,
                notify=req.notify,
            )
        else:
            await watchdog_ctrl.stop()
        store = BiTemporalStore(db_path)
        return watchdog_ctrl.snapshot(store)

    @app.post("/api/actions/resolve")
    async def api_resolve_forecasts(dry_run: bool = Query(True)) -> dict[str, Any]:
        async with watchdog_ctrl.scan_lock:
            previews = await resolve_open_predictions(
                ledger_path=ledger_path,
                vault_dir=vault_dir,
                dry_run=dry_run,
            )
            opp_graded = await resolve_open_opportunities(
                ledger_path=ledger_path,
                db_path=db_path,
                dry_run=dry_run,
            )
        due_count = sum(1 for p in previews if p.due)
        committed_count = sum(1 for p in previews if p.due and p.outcome is not None and not dry_run)
        return {
            "status": "ok",
            "dry_run": dry_run,
            "checked": len(previews),
            "due_count": due_count,
            "committed_count": committed_count,
            "opportunities_graded": len(opp_graded),
            "opportunity_resolutions": opp_graded,
            "previews": [
                {
                    "contract_id": p.contract_id,
                    "pred_id": p.pred_id,
                    "protocol_slug": p.protocol_slug,
                    "due": p.due,
                    "resolve_at_utc": p.resolve_at_utc,
                    "outcome": p.outcome,
                    "receipt_id": p.receipt_id,
                    "note": p.note,
                }
                for p in previews[:30]
            ],
        }

    @app.post("/api/actions/ratchet/propose")
    async def api_ratchet_propose(req: RatchetProposeRequest | None = None) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        base_playbook = vault_dir / "playbooks" / "forensic-base.md"
        cand_dir = vault_dir / "playbooks" / "candidates"
        cand_dir.mkdir(parents=True, exist_ok=True)
        ratchet = ShadowRatchetStore(shadow_db_path)
        next_trial = ratchet.get_cumulative_n_trials() + 1
        cand_id = f"cand-{now.strftime('%Y%m%d-%H%M%S')}-t{next_trial}"
        cand_path = cand_dir / f"{cand_id}.md"
        base_text = base_playbook.read_text(encoding="utf-8") if base_playbook.exists() else "# Crux Forensic Playbook\n"
        custom_note = (req.note.strip() if req and req.note else "") or (
            "Prospective forward-only challenger candidate registered via Crux Console (Gate V5.1: zero back-replay)."
        )
        patch_block = (
            f"\n\n## Prospective Shadow Candidate (`{cand_id}` — HUMAN PR APPROVAL REQUIRED)\n"
            f"- **Created (UTC):** {now.strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
            f"- **Hypothesis / Refinement:** {custom_note}\n"
            "- **Anti-Leakage Invariant (Gate V5.1):** Strictly forward out-of-sample evaluation only.\n"
        )
        cand_path.write_text(base_text.rstrip() + patch_block, encoding="utf-8")
        cand = ratchet.register_candidate(
            candidate_id=cand_id,
            parent_playbook=str(base_playbook),
            candidate_path=cand_path,
            created_at_utc=now,
        )
        return {
            "status": "ok",
            "candidate_id": cand.candidate_id,
            "trial_number": cand.trial_number,
            "created_at_utc": cand.created_at_utc.isoformat(),
            "candidate_path": str(cand_path),
            "playbook_sha256": cand.playbook_sha256,
        }

    @app.post("/api/actions/ratchet/postmortem")
    async def api_ratchet_postmortem() -> dict[str, Any]:
        resolved_objs = _collect_resolved_forecasts()
        ratchet = ShadowRatchetStore(shadow_db_path)
        cand, cand_path = draft_meta_postmortem_pr(
            resolved_forecasts=resolved_objs,
            base_playbook_path=vault_dir / "playbooks" / "forensic-base.md",
            candidates_dir=vault_dir / "playbooks" / "candidates",
            store=ratchet,
        )
        excerpt = "\n".join(cand_path.read_text(encoding="utf-8").splitlines()[-14:])
        return {
            "status": "ok",
            "candidate_id": cand.candidate_id,
            "trial_number": cand.trial_number,
            "resolved_analyzed": len(resolved_objs),
            "candidate_path": str(cand_path),
            "created_at_utc": cand.created_at_utc.isoformat(),
            "excerpt": excerpt,
        }

    @app.post("/api/actions/ratchet/evaluate/{candidate_id}")
    async def api_ratchet_evaluate(candidate_id: str) -> dict[str, Any]:
        ratchet = ShadowRatchetStore(shadow_db_path)
        try:
            cand = ratchet.get_candidate(candidate_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        pairs = ratchet.get_resolved_pairs(cand.candidate_id)
        dec = evaluate_candidate_promotion(
            candidate_id=cand.candidate_id,
            pairs=pairs,
            n_trials_cumulative=ratchet.get_cumulative_n_trials(),
        )
        return {
            "status": "ok",
            "candidate_id": dec.candidate_id,
            "approved_for_human_pr": dec.approved_for_human_pr,
            "n_resolved": dec.n_resolved,
            "n_trials_cumulative": dec.n_trials_cumulative,
            "kish_n_eff": str(dec.challenger_report.kish_n_eff),
            "challenger_bss": str(dec.challenger_report.brier_skill_score),
            "champion_bss": str(dec.champion_report.brier_skill_score),
            "challenger_ece": str(dec.challenger_report.ece_10bin),
            "dsr_probability": dec.dsr_probability,
            "blocking_reasons": dec.blocking_reasons,
        }

    @app.post("/api/actions/watch-once")
    async def api_watch_once(
        slugs: str | None = Query(None),
        dry_run: bool = Query(False),
    ) -> dict[str, Any]:
        store = BiTemporalStore(db_path)
        pipe = MaterialityFilterPipeline(store)
        s_list = [s.strip() for s in slugs.split(",") if s.strip()] if slugs else None
        res = await execute_watch_sweep_with_actions(
            store=store,
            pipeline=pipe,
            vault_dir=vault_dir,
            slugs=s_list,
            llm_patch=False,
            dry_run=dry_run,
        )
        summary: dict[str, Any] = {
            "protocols": res.protocols,
            "seeded_claims": res.seeded_claims,
            "events_generated": res.events_generated,
            "admitted": res.admitted,
            "patches_committed": res.patches_committed,
            "alerts_sent": res.alerts_sent,
            "btc_delta_pct": res.btc_delta_pct,
        }
        watchdog_ctrl.record_cycle(summary, source="manual_sweep", slugs=s_list)
        return summary

    # --- Public Read-Only Middleware (`CRUX_PUBLIC_READONLY=1`, Slice 5) ---
    @app.middleware("http")
    async def public_readonly_guard(request: Request, call_next: Any) -> Any:
        is_readonly = os.getenv("CRUX_PUBLIC_READONLY", "").strip() == "1"
        path = request.url.path
        method = request.method.upper()
        if path in {"/api/auth/login", "/api/auth/logout", "/api/telegram/webhook"}:
            return await call_next(request)
        if path == "/api/public/showcase" and method in {"GET", "HEAD", "OPTIONS"}:
            return await call_next(request)
        is_private_journal = path == "/api/journal" or path.startswith("/api/journal/")
        is_mutating = method not in {"GET", "HEAD", "OPTIONS"}
        if is_readonly and (is_mutating or is_private_journal):
            admin_token = os.getenv("CRUX_ADMIN_TOKEN", "").strip()
            auth_header = request.headers.get("authorization", "").strip()
            expected = f"Bearer {admin_token}"
            if not admin_token or not hmac.compare_digest(
                auth_header.encode("utf-8"), expected.encode("utf-8")
            ):
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": "Dashboard is running in CRUX_PUBLIC_READONLY=1 mode. Mutating endpoints and private Trade Journal require Authorization: Bearer <CRUX_ADMIN_TOKEN>."
                    },
                )
        return await call_next(request)

    # --- Session Cookie Auth Guard (Registered after readonly so it executes outermost first) ---
    @app.middleware("http")
    async def session_auth_guard(request: Request, call_next: Any) -> Any:
        if not is_auth_enabled():
            return await call_next(request)
        path = request.url.path
        method = request.method.upper()
        if (
            path in {
                "/",
                "/healthz",
                "/login",
                "/api/auth/login",
                "/api/auth/logout",
                "/api/telegram/webhook",
                "/favicon.ico",
                "/static/vendor/lightweight-charts.standalone.production.js",
            }
            or (path == "/api/public/showcase" and method in {"GET", "HEAD", "OPTIONS"})
            or path.startswith("/landing-assets/")
        ):
            return await call_next(request)

        # Allow valid HttpOnly signed session cookie
        if verify_session_token(request.cookies.get(SESSION_COOKIE_NAME)):
            return await call_next(request)

        # Allow valid Bearer CRUX_ADMIN_TOKEN for programmatic scripts/monitors
        admin_token = os.getenv("CRUX_ADMIN_TOKEN", "").strip()
        if admin_token:
            auth_header = request.headers.get("authorization", "").strip()
            expected = f"Bearer {admin_token}"
            if hmac.compare_digest(auth_header.encode("utf-8"), expected.encode("utf-8")):
                return await call_next(request)

        if path.startswith("/api/"):
            return JSONResponse(status_code=401, content={"detail": "Authentication required."})
        target_path = path if not request.url.query else f"{path}?{request.url.query}"
        safe_next = sanitize_next_url(target_path, default="/app")
        login_url = f"/login?next={quote(safe_next, safe='/')}"
        return RedirectResponse(url=login_url, status_code=303)

    # --- Opportunities Engine & Alpha Attribution Endpoints (Slices 3 & 4) ---
    def _enrich_setup_invalidation(setup: dict[str, Any]) -> dict[str, Any]:
        enriched = dict(setup)
        inv_obj = enriched.get("invalidation")
        inv_cond = str(inv_obj.get("condition") or "") if isinstance(inv_obj, dict) else ""
        ref_px = to_decimal(enriched.get("reference_price_usd"), default=Decimal("0"))
        inv_price = parse_invalidation_price_decimal(
            inv_cond,
            reference_price_usd=ref_px if ref_px > Decimal("0") else None,
        )
        enriched["invalidation_price_usd"] = inv_price
        metrics = enriched.get("metrics") if isinstance(enriched.get("metrics"), dict) else None
        enriched["target_price_usd"] = derive_optional_target_price_str(
            entry_price_usd=ref_px if ref_px > Decimal("0") else None,
            invalidation_price_usd=inv_price,
            direction=str(enriched.get("direction") or "LONG"),
            metrics=metrics,
        )
        return enriched

    @app.get("/api/opportunities")
    async def api_opportunities(
        min_score: float = Query(0.0, ge=0.0, le=100.0),
        engine: str | None = Query(None),
        horizon: str | None = Query(None),
        status: str = Query("OPEN"),
        limit: int = Query(30, ge=1, le=100),
    ) -> dict[str, Any]:
        store = BiTemporalStore(db_path)
        min_dec = Decimal(str(min_score)) if min_score > 0 else None
        all_matching = store.list_opportunity_setups(
            status=status if status != "ALL" else None,
            min_score=min_dec,
            engine=engine or None,
            horizon=horizon or None,
            limit=0,
        )
        returned_raw = all_matching[:limit]
        top_70_raw = [s for s in all_matching if Decimal(str(s["score"])) >= Decimal("70")][:5]
        top_raw = top_70_raw if top_70_raw else returned_raw[:5]

        enriched_by_id: dict[str, dict[str, Any]] = {}

        def _get_enriched(row: dict[str, Any]) -> dict[str, Any]:
            sid = str(row.get("setup_id") or "")
            if sid and sid in enriched_by_id:
                return enriched_by_id[sid]
            item = _enrich_setup_invalidation(row)
            if sid:
                enriched_by_id[sid] = item
            return item

        returned = [_get_enriched(s) for s in returned_raw]
        top_setups = [_get_enriched(s) for s in top_raw]
        return {
            "last_scan_utc": store.get_state("last_opportunity_scan_utc"),
            "public_readonly": os.getenv("CRUX_PUBLIC_READONLY", "").strip() == "1",
            "daily_alerts_used": store.count_opportunity_alerts_today(include_dry_run=False),
            "daily_alerts_cap": MAX_DAILY_OPPORTUNITY_ALERTS,
            "total_setups": len(all_matching),
            "returned_setups": len(returned),
            "actionable_count": sum(1 for s in all_matching if Decimal(str(s["score"])) >= Decimal("70")),
            "alert_grade_count": sum(1 for s in all_matching if Decimal(str(s["score"])) >= Decimal("80")),
            "locked_count": sum(1 for s in all_matching if s.get("locked_in_ledger")),
            "top_setups": top_setups,
            "setups": returned,
        }

    @app.post("/api/actions/scan")
    async def api_run_opportunity_scan(
        notify: bool = Query(False),
        use_llm: bool = Query(True),
        use_cache: bool = Query(True),
    ) -> dict[str, Any]:
        async with watchdog_ctrl.scan_lock:
            res = await run_opportunity_scan(
                vault_dir=vault_dir,
                ledger_path=ledger_path,
                db_path=db_path,
                use_llm_bear=use_llm,
                notify=notify,
                dry_run_notify=not notify,
                use_whale_cache=use_cache,
            )
        return {
            "status": "ok",
            "scanned_at_utc": res.scanned_at_utc,
            "btc_benchmark_price_usd": str(res.btc_benchmark_price_usd) if res.btc_benchmark_price_usd else None,
            "total_setups": len(res.setups),
            "locked_new_count": res.locked_new_count,
            "alerts_sent_count": res.alerts_sent_count,
            "alerts_suppressed": res.alerts_suppressed,
            "engine_meta": res.engine_meta,
            "top_setups": [_enrich_setup_invalidation(json.loads(s.model_dump_json())) for s in res.top_setups],
        }

    @app.get("/api/engine-performance")
    async def api_engine_performance() -> dict[str, Any]:
        ledger = HashChainLedger(ledger_path)
        store = BiTemporalStore(db_path)
        intact = True
        commits: list[dict[str, Any]] = []
        resolutions: list[dict[str, Any]] = []
        try:
            commits, resolutions = ledger.list_opportunity_commits_and_resolutions()
        except LedgerTamperError:
            intact = False
        rows = compute_engine_attribution(commits, resolutions)
        leg_rows = compute_engine_leg_attribution(commits, resolutions)
        return {
            "ledger_intact": intact,
            "total_locked_setups": len(commits),
            "total_resolved_setups": len(resolutions),
            "engines": [json.loads(r.model_dump_json()) for r in rows],
            "engine_legs": [json.loads(r.model_dump_json()) for r in leg_rows],
            "leg_policies": store.list_engine_leg_policies(),
            "recent_resolutions": list(reversed(resolutions[-20:])),
        }

    _MAX_JOURNAL_USD = Decimal("1000000000000")

    def _parse_optional_positive_decimal(raw: str | None, *, field_name: str) -> Decimal | None:
        if raw is None or not str(raw).strip():
            return None
        val = to_decimal(raw, default=Decimal("-1"))
        if not val.is_finite() or val <= Decimal("0") or val > _MAX_JOURNAL_USD:
            raise HTTPException(
                status_code=400,
                detail=f"{field_name} must be a finite positive number <= {_MAX_JOURNAL_USD}",
            )
        return val

    @app.get("/api/charts/{symbol}")
    async def api_asset_chart(
        symbol: str,
        hours: int | None = Query(None, ge=12, le=336),
        interval: Literal["15m", "1h", "4h"] = Query("1h"),
        ref_price: str | None = Query(None),
        direction: str | None = Query(None),
        invalidation_text: str | None = Query(None, max_length=400),
    ) -> dict[str, Any]:
        sym = symbol.strip().upper()
        if not re.fullmatch(r"[A-Z0-9._-]{1,24}", sym):
            raise HTTPException(status_code=400, detail="Invalid symbol format")
        resolved_hours = resolve_chart_hours(interval, hours)
        defillama_coin_key: str | None = None
        try:
            reg = load_registry(vault_dir)
            bridge = RegistryBridge.from_registry(reg)
            ent, _ = bridge.match_hl_coin(sym)
            if ent is not None:
                if ent.chain_id == "eip155:1" and ent.token_address.startswith("0x"):
                    defillama_coin_key = f"ethereum:{ent.token_address}"
                elif ent.chain_id == "eip155:42161" and ent.token_address.startswith("0x"):
                    defillama_coin_key = f"arbitrum:{ent.token_address}"
                elif ent.chain_id == "eip155:8453" and ent.token_address.startswith("0x"):
                    defillama_coin_key = f"base:{ent.token_address}"
                elif ent.chain_id == "solana:mainnet-beta" and not ent.token_address.startswith("native:"):
                    defillama_coin_key = f"solana:{ent.token_address}"
                elif ent.defillama_slug:
                    defillama_coin_key = f"coingecko:{ent.defillama_slug}"
        except Exception:
            defillama_coin_key = None

        chart = dict(
            await fetch_asset_mini_chart(
                symbol=sym,
                hours=resolved_hours,
                interval=interval,
                defillama_coin_key=defillama_coin_key,
            )
        )
        chart.setdefault("hours", resolved_hours)
        ref_dec = to_decimal(ref_price, default=Decimal("0")) if ref_price else Decimal("0")
        latest_dec = to_decimal(chart.get("latest_price"), default=Decimal("0"))
        chart["change_since_ref_pct"] = (
            compute_chart_directional_move_decimal(
                latest_price_usd=latest_dec,
                reference_price_usd=ref_dec,
                direction=direction,
            )
            if ref_dec > Decimal("0") and latest_dec > Decimal("0")
            else None
        )
        if ref_dec > Decimal("0"):
            # Match /api/opportunities acceptance band strictly when ref_price is known so card & chart never disagree
            chart["invalidation_price_usd"] = parse_invalidation_price_decimal(
                invalidation_text,
                reference_price_usd=ref_dec,
            )
        else:
            low_dec = to_decimal(chart.get("low_period"), default=Decimal("0"))
            high_dec = to_decimal(chart.get("high_period"), default=Decimal("0"))
            chart["invalidation_price_usd"] = parse_invalidation_price_decimal(
                invalidation_text,
                min_price_usd=low_dec if low_dec > Decimal("0") else None,
                max_price_usd=high_dec if high_dec > Decimal("0") else None,
            )
        return chart

    @app.get("/api/journal")
    async def api_list_journal(
        status: Literal["ALL", "OPEN", "CLOSED"] = Query("ALL"),
        live_prices: bool = Query(True),
    ) -> dict[str, Any]:
        store = BiTemporalStore(db_path)
        all_trades = store.list_journal_trades(status=None, limit=0)
        mark_map: dict[str, Decimal] = {}
        has_open = any(t["status"] == "OPEN" for t in all_trades)
        if live_prices and has_open:
            mark_map = await fetch_live_hl_mark_prices(use_cache=True)

        enriched_all: list[dict[str, Any]] = []
        open_count = 0
        closed_count = 0
        wins = 0
        realized_pcts: list[Decimal] = []
        total_realized_usd = Decimal("0.00")
        total_unrealized_usd = Decimal("0.00")
        has_realized_usd = False
        has_unrealized_usd = False
        taken_setup_ids: list[str] = []

        for tr in all_trades:
            item = dict(tr)
            if item.get("setup_id"):
                taken_setup_ids.append(str(item["setup_id"]))
            if item["status"] == "OPEN":
                open_count += 1
                sym = str(item["asset_symbol"]).upper()
                live_px = mark_map.get(sym)
                if item.get("tp1_realized_usd") is not None:
                    total_realized_usd += to_decimal(item.get("tp1_realized_usd"))
                    has_realized_usd = True
                if live_px is not None:
                    entry_px = to_decimal(item["entry_price_usd"])
                    sz = to_decimal(item.get("remaining_size_usd") or item.get("size_usd"))
                    u_pct, u_usd = compute_trade_pnl_decimal(
                        direction=str(item["direction"]),
                        entry_price_usd=entry_px,
                        exit_or_mark_price_usd=live_px,
                        size_usd=sz if sz > Decimal("0") else None,
                    )
                    item["live_price_usd"] = str(live_px)
                    item["unrealized_pnl_pct"] = str(u_pct)
                    item["unrealized_pnl_usd"] = str(u_usd) if u_usd is not None else None
                    if u_usd is not None:
                        total_unrealized_usd += u_usd
                        has_unrealized_usd = True
                else:
                    item["live_price_usd"] = None
                    item["unrealized_pnl_pct"] = None
                    item["unrealized_pnl_usd"] = None
            else:
                closed_count += 1
                rp = to_decimal(item.get("realized_pnl_pct"), Decimal("0"))
                realized_pcts.append(rp)
                if rp > Decimal("0"):
                    wins += 1
                if item.get("realized_pnl_usd") is not None:
                    total_realized_usd += to_decimal(item.get("realized_pnl_usd"))
                    has_realized_usd = True
            enriched_all.append(item)

        win_rate = (
            ((Decimal(wins) / Decimal(closed_count)) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
            if closed_count > 0
            else None
        )
        avg_realized_pct = (
            (sum(realized_pcts, Decimal("0")) / Decimal(len(realized_pcts))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_EVEN
            )
            if realized_pcts
            else None
        )
        filtered = (
            enriched_all
            if status == "ALL"
            else [item for item in enriched_all if item["status"] == status]
        )
        has_total_usd = has_realized_usd or has_unrealized_usd
        total_combined_usd = (
            (total_realized_usd if has_realized_usd else Decimal("0.00"))
            + (total_unrealized_usd if has_unrealized_usd else Decimal("0.00"))
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        return {
            "trades": filtered,
            "taken_setup_ids": list(dict.fromkeys(taken_setup_ids)),
            "auto_paper_enabled": is_auto_paper_enabled(),
            "summary": {
                "open_count": open_count,
                "closed_count": closed_count,
                "wins": wins,
                "win_rate_pct": str(win_rate) if win_rate is not None else None,
                "avg_realized_pnl_pct": str(avg_realized_pct) if avg_realized_pct is not None else None,
                "total_realized_pnl_usd": str(total_realized_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))
                if has_realized_usd
                else None,
                "total_unrealized_pnl_usd": str(total_unrealized_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))
                if has_unrealized_usd
                else None,
                "total_pnl_usd": str(total_combined_usd) if has_total_usd else None,
            },
        }

    @app.post("/api/journal")
    async def api_open_journal_trade(req: JournalOpenRequest) -> dict[str, Any]:
        store = BiTemporalStore(db_path)
        setup_row: dict[str, Any] | None = None
        if req.setup_id:
            setup_row = store.get_opportunity_setup_by_id(req.setup_id)
            if setup_row is None:
                raise HTTPException(status_code=404, detail=f"Setup '{req.setup_id}' not found")

        sym = (req.asset_symbol or (setup_row["asset_symbol"] if setup_row else "")).strip().upper()
        if not sym:
            raise HTTPException(status_code=400, detail="asset_symbol or valid setup_id is required")
        direction = req.direction or (str(setup_row["direction"]) if setup_row else "LONG")
        disp_name = req.display_name or (str(setup_row["display_name"]) if setup_row else sym)
        proto_slug = req.protocol_slug or (setup_row.get("protocol_slug") if setup_row else None)

        explicit_entry = _parse_optional_positive_decimal(req.entry_price_usd, field_name="entry_price_usd")
        if explicit_entry is not None:
            entry_px = explicit_entry
        else:
            raw_setup_px = str(setup_row["reference_price_usd"]) if (setup_row and setup_row.get("reference_price_usd")) else None
            entry_px = to_decimal(raw_setup_px)
            if entry_px <= Decimal("0"):
                live_map = await fetch_live_hl_mark_prices(use_cache=True)
                entry_px = live_map.get(sym, Decimal("0"))
        if entry_px <= Decimal("0") or entry_px > _MAX_JOURNAL_USD:
            raise HTTPException(status_code=400, detail="Valid positive entry_price_usd is required")

        inv_px = _parse_optional_positive_decimal(req.invalidation_price_usd, field_name="invalidation_price_usd")
        if inv_px is None and setup_row is not None:
            inv_obj = setup_row.get("invalidation")
            inv_cond = str(inv_obj.get("condition") or "") if isinstance(inv_obj, dict) else ""
            parsed_inv = parse_invalidation_price_decimal(inv_cond, reference_price_usd=entry_px)
            if parsed_inv:
                cand_inv = to_decimal(parsed_inv, default=Decimal("0"))
                is_short = "SHORT" in direction.strip().upper()
                if (is_short and cand_inv > entry_px) or (not is_short and Decimal("0") < cand_inv < entry_px):
                    inv_px = cand_inv
        tgt_px = _parse_optional_positive_decimal(req.target_price_usd, field_name="target_price_usd")
        size_d = _parse_optional_positive_decimal(req.size_usd, field_name="size_usd")
        trade = store.open_journal_trade(
            asset_symbol=sym,
            direction=direction,
            entry_price_usd=entry_px,
            display_name=disp_name,
            setup_id=req.setup_id,
            protocol_slug=proto_slug,
            invalidation_price_usd=inv_px,
            target_price_usd=tgt_px,
            size_usd=size_d,
            trade_mode=req.trade_mode,
            notes=req.notes,
        )
        return {"status": "ok", "trade": trade}

    @app.post("/api/journal/auto-paper")
    async def api_auto_paper_sync(
        size_usd: str | None = Query(None),
        min_score: float | None = Query(None, ge=50.0, le=100.0),
        max_open: int | None = Query(None, ge=1, le=30),
    ) -> dict[str, Any]:
        parsed_size = _parse_optional_positive_decimal(size_usd, field_name="size_usd")
        parsed_score = Decimal(str(min_score)) if min_score is not None else None
        live_marks = await fetch_live_hl_mark_prices(use_cache=False)
        async with watchdog_ctrl.scan_lock:
            store = BiTemporalStore(db_path)
            opened = auto_log_paper_trades(
                store=store,
                live_mark_prices=live_marks,
                min_score=parsed_score,
                size_usd=parsed_size,
                max_open=max_open,
            )
        return {
            "status": "ok",
            "opened_count": len(opened),
            "opened_trades": opened,
        }

    @app.post("/api/journal/{trade_id}/close")
    async def api_close_journal_trade(trade_id: str, req: JournalCloseRequest | None = None) -> dict[str, Any]:
        store = BiTemporalStore(db_path)
        existing = store.get_journal_trade(trade_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Trade '{trade_id}' not found")
        if existing["status"] == "CLOSED":
            return {"status": "ok", "trade": existing}
        explicit_exit = _parse_optional_positive_decimal(
            req.exit_price_usd if req else None,
            field_name="exit_price_usd",
        )
        if explicit_exit is not None:
            exit_px = explicit_exit
        else:
            live_map = await fetch_live_hl_mark_prices(use_cache=False)
            exit_px = live_map.get(str(existing["asset_symbol"]).upper(), Decimal("0"))
        if exit_px <= Decimal("0") or exit_px > _MAX_JOURNAL_USD:
            raise HTTPException(status_code=400, detail="Could not fetch live exit price; pass explicit exit_price_usd")
        try:
            closed = store.close_journal_trade(
                trade_id,
                exit_price_usd=exit_px,
                notes=req.notes if req else None,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"status": "ok", "trade": closed}

    @app.delete("/api/journal/{trade_id}")
    async def api_delete_journal_trade(trade_id: str) -> dict[str, Any]:
        store = BiTemporalStore(db_path)
        deleted = store.delete_journal_trade(trade_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Trade '{trade_id}' not found")
        return {"status": "ok", "trade_id": trade_id}

    @app.post("/api/telegram/webhook")
    async def api_telegram_webhook(request: Request) -> JSONResponse:
        """Fail-closed Telegram Co-Pilot webhook verified by X-Telegram-Bot-Api-Secret-Token (CRUX-30)."""
        expected_secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
        provided_secret = request.headers.get("x-telegram-bot-api-secret-token", "").strip()
        if not expected_secret or not hmac.compare_digest(
            provided_secret.encode("utf-8"), expected_secret.encode("utf-8")
        ):
            return JSONResponse(status_code=403, content={"detail": "Invalid or unconfigured Telegram webhook secret."})
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Expected JSON object update")
        store = BiTemporalStore(db_path)
        dry_run = os.getenv("CRUX_TELEGRAM_WEBHOOK_DRY_RUN", "0").strip() == "1"
        result = await handle_telegram_update(payload, store=store, dry_run=dry_run)
        return JSONResponse(result)

    @app.get("/api/receipts/{receipt_id}")
    def api_get_receipt(receipt_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"E-[a-f0-9]{12}", receipt_id):
            raise HTTPException(status_code=400, detail="Invalid receipt_id format")
        store = BiTemporalStore(db_path)
        rcpt = store.get_receipt_by_id(receipt_id)
        if rcpt is not None:
            return rcpt
        # Fallback: check vault receipt files
        for p in vault_dir.glob(f"protocols/*/receipts/{receipt_id}.json"):
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
        raise HTTPException(status_code=404, detail=f"Receipt {receipt_id} not found")

    return app
