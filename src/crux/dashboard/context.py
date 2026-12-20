"""Shared Dashboard application context, request models, caches, and helpers (CRUX-32)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path, PurePosixPath
from typing import Any, Literal, get_args

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..daemon.briefing import run_daily_autopilot
from ..daemon.filter_pipeline import MaterialityFilterPipeline
from ..daemon.telegram_bot import poll_telegram_updates_once
from ..daemon.watchers import execute_watch_sweep_with_actions
from ..ledger.scoring import ResolvedForecast
from ..ledger.store import HashChainLedger, LedgerTamperError
from ..opportunities.charts import parse_invalidation_price_decimal
from ..opportunities.funding import compute_trade_accrued_funding_usd
from ..opportunities.paper_trader import (
    derive_optional_target_price_str,
    evaluate_open_journal_triggers,
    is_auto_paper_enabled,
)
from ..opportunities.scorer import run_opportunity_scan
from ..opportunities.universe import to_decimal
from ..ratchet.contagion_graph import ContagionGraph
from ..registry import load_registry
from ..schemas.forecast import OracleTemplate
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from ..storage.bitemporal import compute_trade_pnl_decimal
from ..storage.factory import CruxStore, get_store
from ..verifiers.runner import FORBIDDEN_SECRET_ENV_VARS
from .analytics import friendly_chain_name, latest_metric, load_protocol_receipts
from .auth import LoginRateLimiter

STATIC_DIR = Path(__file__).parent / "static"
LANDING_DIR = STATIC_DIR / "landing"
COCKPIT_DIR = STATIC_DIR / "cockpit"

_FEATURED_SHOWCASE_SLUGS: tuple[str, ...] = ("aave", "hyperliquid", "pendle", "pyusd-solana")
_ORACLE_TEMPLATE_COUNT: int = len(get_args(get_args(OracleTemplate)[0]))
_SHOWCASE_CACHE_TTL_SEC: float = 15.0
_GEN_TS_RE = re.compile(r"\*\*Generated \(UTC\):\*\*\s*([0-9T:\-\.+Z]+)")
_MAX_JOURNAL_USD = Decimal("1000000000000")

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
  <title>CRUX — Autonomous Crypto Forensic Intelligence</title>
  <style>
    :root { color-scheme: dark; }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      min-height: 100vh; display: grid; place-items: center; padding: 24px;
      background: radial-gradient(circle at 20% 10%, rgba(16, 185, 129, 0.08), transparent 45%), #07090e;
      color: #eef1f6; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
    }
    .shell {
      width: 100%; max-width: 560px; padding: 36px 32px; border-radius: 14px;
      background: #0c1018; border: 1px solid rgba(255, 255, 255, 0.09); box-shadow: 0 24px 64px rgba(0, 0, 0, 0.55);
    }
    .eyebrow {
      display: inline-flex; align-items: center; gap: 8px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 11px; letter-spacing: 0.08em; text-transform: uppercase; color: #10b981; margin-bottom: 14px;
    }
    .dot { width: 7px; height: 7px; border-radius: 999px; background: #10b981; }
    h1 { font-size: 28px; font-weight: 700; letter-spacing: -0.02em; margin-bottom: 12px; }
    p { color: #9ca3af; font-size: 14.5px; line-height: 1.6; margin-bottom: 20px; }
    .cmd {
      padding: 10px 14px; border-radius: 8px; background: #07090e; border: 1px solid rgba(255, 255, 255, 0.08);
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; color: #cbd5e1; margin-bottom: 24px;
    }
    .cta {
      display: inline-flex; align-items: center; gap: 8px; padding: 11px 18px; border-radius: 9px;
      background: rgba(16, 185, 129, 0.16); border: 1px solid rgba(16, 185, 129, 0.45);
      color: #d1fae5; font-size: 14px; font-weight: 600; text-decoration: none;
    }
    .cta:hover { background: rgba(16, 185, 129, 0.24); }
  </style>
</head>
<body>
  <main class="shell">
    <div class="eyebrow"><span class="dot"></span>CRUX // Forensic Intelligence</div>
    <h1>Zero-Hallucination Crypto Forensics</h1>
    <p>The interactive landing bundle has not been compiled yet. Build the frontend bundle to unlock the full interactive overview, or launch the Intelligence Cockpit directly.</p>
    <div class="cmd">cd landing &amp;&amp; npm install &amp;&amp; npm run build</div>
    <a class="cta" href="/app">Launch Intelligence Cockpit →</a>
  </main>
</body>
</html>
"""


def _fmt_utc_z(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dossier_eval_timestamp(markdown: str) -> datetime | None:
    m = _GEN_TS_RE.search(markdown)
    if not m:
        return None
    raw = m.group(1).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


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


def _resolve_static_asset_path(root_dir: Path, asset_path: str) -> Path:
    """Safely resolve a relative file inside a static bundle directory (blocks traversal & symlink escape)."""
    if (
        not asset_path
        or "\x00" in asset_path
        or "\\" in asset_path
        or ":" in asset_path
        or asset_path.startswith("/")
    ):
        raise HTTPException(status_code=404, detail="Asset not found")
    parts = PurePosixPath(asset_path).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise HTTPException(status_code=404, detail="Asset not found")
    root_resolved = root_dir.resolve()
    candidate = (root_resolved / Path(*parts)).resolve()
    if candidate == root_resolved or not candidate.is_relative_to(root_resolved):
        raise HTTPException(status_code=404, detail="Asset not found")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    return candidate


def _resolve_landing_asset_path(landing_root: Path, asset_path: str) -> Path:
    return _resolve_static_asset_path(landing_root, asset_path)


def parse_optional_positive_decimal(raw: str | None, *, field_name: str) -> Decimal | None:
    if raw is None or not str(raw).strip():
        return None
    val = to_decimal(raw, default=Decimal("-1"))
    if not val.is_finite() or val <= Decimal("0") or val > _MAX_JOURNAL_USD:
        raise HTTPException(
            status_code=400,
            detail=f"{field_name} must be a finite positive number <= {_MAX_JOURNAL_USD}",
        )
    return val


def enrich_setup_invalidation(setup: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(setup)
    inv_obj = enriched.get("invalidation")
    inv_cond = str(inv_obj.get("condition") or "") if isinstance(inv_obj, dict) else ""
    ref_px = to_decimal(enriched.get("reference_price_usd"), default=Decimal("0"))
    direction = str(enriched.get("direction") or "LONG")
    inv_price = parse_invalidation_price_decimal(
        inv_cond,
        reference_price_usd=ref_px if ref_px > Decimal("0") else None,
    )
    enriched["invalidation_price_usd"] = inv_price
    metrics = enriched.get("metrics") if isinstance(enriched.get("metrics"), dict) else None
    enriched["target_price_usd"] = derive_optional_target_price_str(
        entry_price_usd=ref_px if ref_px > Decimal("0") else None,
        invalidation_price_usd=inv_price,
        direction=direction,
        metrics=metrics,
    )
    tp1_str: str | None = None
    is_short = "SHORT" in direction.strip().upper()
    if isinstance(metrics, dict) and metrics.get("tp1_price_usd"):
        cand_tp1 = to_decimal(metrics.get("tp1_price_usd"), default=Decimal("0"))
        if ref_px > Decimal("0") and (
            (is_short and Decimal("0") < cand_tp1 < ref_px) or (not is_short and cand_tp1 > ref_px)
        ):
            tp1_str = str(cand_tp1)
    if tp1_str is None and ref_px > Decimal("0") and inv_price:
        inv_d = to_decimal(inv_price, default=Decimal("0"))
        if (is_short and inv_d > ref_px) or (not is_short and Decimal("0") < inv_d < ref_px):
            risk = abs(ref_px - inv_d)
            raw_tp1 = max(ref_px * Decimal("0.15"), ref_px - risk) if is_short else (ref_px + risk)
            tp1_str = str(raw_tp1.quantize(Decimal("0.0001") if raw_tp1 < Decimal("10") else Decimal("0.01"), rounding=ROUND_HALF_EVEN))
    enriched["tp1_price_usd"] = tp1_str
    return enriched


async def resolve_live_marks_for_dashboard(
    store: CruxStore,
    *,
    use_rest_fallback: bool = True,
    use_rest_cache: bool = True,
    max_age_sec: int = 90,
    required_symbols: set[str] | None = None,
) -> dict[str, Decimal]:
    """Read sub-second marks persisted by `crux-worker` WS feed, merging REST fallback for any missing open symbols (#10)."""
    ws_marks = store.get_live_mark_prices(max_age_sec=max_age_sec)
    missing_required = bool(required_symbols and any(sym not in ws_marks for sym in required_symbols))
    if ws_marks and not missing_required:
        return ws_marks
    if not use_rest_fallback:
        return ws_marks
    from . import app as _dash_app

    rest_marks = await _dash_app.fetch_live_hl_mark_prices(use_cache=use_rest_cache)
    if not ws_marks:
        return rest_marks
    merged = dict(rest_marks)
    merged.update(ws_marks)
    return merged


async def build_journal_payload(
    *,
    store: CruxStore,
    status: Literal["ALL", "OPEN", "CLOSED"] = "ALL",
    live_prices: bool = True,
    mark_overrides: dict[str, Decimal] | None = None,
) -> dict[str, Any]:
    """Compute 100% Decimal Trade Journal trades + combined summary (shared by REST `/api/journal` and `/ws/live`)."""
    all_trades = store.list_journal_trades(status=None, limit=0)
    mark_map: dict[str, Decimal] = {}
    open_syms = {str(t["asset_symbol"]).upper() for t in all_trades if t["status"] == "OPEN"}
    if mark_overrides is not None:
        mark_map = mark_overrides
    elif live_prices and open_syms:
        mark_map = await resolve_live_marks_for_dashboard(
            store, use_rest_fallback=True, required_symbols=open_syms
        )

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
                accrued_fund = compute_trade_accrued_funding_usd(store=store, trade=item)
                item["accrued_funding_usd"] = str(accrued_fund)
                if accrued_fund != Decimal("0.00"):
                    item["funding_usd"] = str(accrued_fund)
                    if u_usd is not None:
                        u_usd = (u_usd + accrued_fund).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                        orig_sz = to_decimal(item.get("size_usd"), default=sz)
                        if orig_sz > Decimal("0"):
                            u_pct = ((u_usd / orig_sz) * Decimal("100")).quantize(
                                Decimal("0.01"), rounding=ROUND_HALF_EVEN
                            )
                item["live_price_usd"] = str(live_px)
                item["unrealized_pnl_pct"] = str(u_pct)
                item["unrealized_pnl_usd"] = str(u_usd) if u_usd is not None else None
                if u_usd is not None:
                    total_unrealized_usd += u_usd
                    has_unrealized_usd = True
            else:
                accrued_fund = compute_trade_accrued_funding_usd(store=store, trade=item)
                item["accrued_funding_usd"] = str(accrued_fund)
                if accrued_fund != Decimal("0.00"):
                    item["funding_usd"] = str(accrued_fund)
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
        "as_of_utc": datetime.now(timezone.utc).isoformat(),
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


class AddProtocolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(..., min_length=2, max_length=64, pattern=r"^[a-z0-9-]+$")
    name: str = Field(..., min_length=1, max_length=80)
    category: str = Field(default="defi", min_length=2, max_length=40)
    tier: str = Field(default="custom", min_length=2, max_length=40)
    chain_id: str = Field(..., min_length=3, max_length=40)
    token_address: str = Field(..., min_length=4, max_length=128)
    defillama_slug: str | None = Field(default=None, pattern=r"^[a-z0-9-]+$")
    github_repo: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    snapshot_space: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]+$")
    cex_symbol: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
    tradoor_market: str | None = None
    hyperliquid_coin: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,24}$")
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
    tp1_price_usd: str | None = Field(default=None, max_length=40)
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
    """In-process dev fallback 24/7 Tier-0 watchdog loop manager (production delegates to `crux-worker`)."""

    def __init__(
        self,
        *,
        vault_dir: Path,
        db_path: Path,
        ledger_path: Path | None = None,
        shadow_db_path: Path | None = None,
        database_url: str | None = None,
    ) -> None:
        self.vault_dir = vault_dir
        self.db_path = db_path
        self.ledger_path = ledger_path or Path(".crux-runtime/ledger/ledger.jsonl")
        self.shadow_db_path = shadow_db_path or Path(".crux-runtime/shadow_ratchet.db")
        self.database_url = database_url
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
        self._lifecycle_lock: asyncio.Lock = asyncio.Lock()

    def _store(self) -> CruxStore:
        return get_store(self.db_path, database_url=self.database_url)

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

    def _resolve_target_slugs(self, store: CruxStore) -> list[str] | None:
        if self.slugs is not None:
            return self.slugs
        if self.scope == "all":
            return None
        if self.scope == "selected" and self.selected_slug:
            return [self.selected_slug]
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
                    store = self._store()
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

                try:
                    brief_store = self._store()
                    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                    if brief_store.get_state("last_daily_brief_day_utc") != today_utc:
                        await run_daily_autopilot(
                            vault_dir=self.vault_dir,
                            ledger_path=self.ledger_path,
                            db_path=self.db_path,
                            shadow_db_path=self.shadow_db_path,
                            database_url=self.database_url,
                            send_telegram=self.notify,
                            commit_resolutions=True,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_error = f"daily_brief: {exc}"

                try:
                    opp_store = self._store()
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
                                database_url=self.database_url,
                                use_llm_bear=True,
                                notify=self.notify,
                                dry_run_notify=not self.notify,
                                use_whale_cache=True,
                            )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_error = f"opportunity_scan: {exc}"

                try:
                    journal_store = self._store()
                    await evaluate_open_journal_triggers(
                        store=journal_store,
                        notify=self.notify,
                        dry_run_notify=not self.notify,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_error = f"journal_triggers: {exc}"

                should_poll_tg = bool(
                    os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
                    and os.getenv("TELEGRAM_CHAT_ID", "").strip()
                    and not os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
                )
                remaining_sleep = max(1, int(self.interval_sec))
                while self.running and remaining_sleep > 0:
                    if should_poll_tg:
                        try:
                            await poll_telegram_updates_once(store=self._store(), dry_run=not self.notify)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            self.last_error = f"telegram_poll: {exc}"
                    step = min(remaining_sleep, 15 if should_poll_tg else remaining_sleep)
                    await asyncio.sleep(step)
                    remaining_sleep -= step
        except asyncio.CancelledError:
            return

    async def _stop_unlocked(self) -> None:
        self.running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def start(
        self,
        *,
        interval_sec: int = 300,
        slugs: list[str] | None = None,
        scope: str = "portfolio",
        selected_slug: str | None = None,
        notify: bool = True,
    ) -> None:
        async with self._lifecycle_lock:
            self.interval_sec = interval_sec
            self.slugs = slugs
            self.scope = scope
            self.selected_slug = selected_slug
            self.notify = notify
            if self.running and self._task and not self._task.done():
                await self._stop_unlocked()
            self.running = True
            self.last_error = None
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        async with self._lifecycle_lock:
            await self._stop_unlocked()

    def snapshot(self, store: CruxStore, *, limit: int = 20) -> dict[str, Any]:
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


@dataclass
class DashboardContext:
    """Shared dependency container passed cleanly into modular FastAPI routers."""

    vault_dir: Path
    ledger_path: Path
    db_path: Path
    shadow_db_path: Path
    landing_dir: Path
    cockpit_dir: Path
    watchdog_ctrl: WatchdogLoopController
    database_url: str | None = None
    login_limiter: LoginRateLimiter = field(default_factory=LoginRateLimiter)
    showcase_cache_lock: threading.Lock = field(default_factory=threading.Lock)
    showcase_build_lock: threading.Lock = field(default_factory=threading.Lock)
    showcase_cache: dict[str, Any] = field(default_factory=lambda: {"key": None, "expires_at": 0.0, "payload": None})
    vault_overview_lock: threading.Lock = field(default_factory=threading.Lock)
    vault_overview_cache: dict[str, Any] = field(default_factory=lambda: {"expires_at": 0.0, "stats": None})
    contagion_lock: threading.Lock = field(default_factory=threading.Lock)
    contagion_cache: dict[str, Any] = field(
        default_factory=lambda: {"expires_at": 0.0, "edges": None, "chokepoints": None}
    )

    def get_store(self) -> CruxStore:
        return get_store(self.db_path, database_url=self.database_url)

    def collect_resolved_forecasts(self) -> list[ResolvedForecast]:
        ledger = HashChainLedger(self.ledger_path)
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

    def get_worker_health_snapshot(self) -> dict[str, Any]:
        store = self.get_store()
        raw_status = store.get_state("worker_status_json")
        hb_raw = store.get_state("worker_heartbeat_utc")
        status_doc: dict[str, Any] = {}
        if raw_status:
            try:
                parsed = json.loads(raw_status)
                if isinstance(parsed, dict):
                    status_doc = parsed
            except Exception:
                status_doc = {}
        heartbeat_age_sec: float | None = None
        worker_alive = False
        if hb_raw:
            try:
                hb_dt = datetime.fromisoformat(hb_raw.replace("Z", "+00:00"))
                if hb_dt.tzinfo is None:
                    hb_dt = hb_dt.replace(tzinfo=timezone.utc)
                raw_age = (datetime.now(timezone.utc) - hb_dt).total_seconds()
                heartbeat_age_sec = round(raw_age, 1)
                # Reject stale (>90s) AND far-future (>30s clock skew) heartbeats (#8)
                worker_alive = -30.0 <= raw_age <= 90.0
            except ValueError:
                heartbeat_age_sec = None
        return {
            "backend": store.backend_name,
            "external_worker_mode": os.getenv("CRUX_EXTERNAL_WORKER", "").strip() == "1",
            "worker_alive": worker_alive,
            "heartbeat_utc": hb_raw,
            "heartbeat_age_sec": heartbeat_age_sec,
            "in_process_watchdog_running": self.watchdog_ctrl.running,
            "worker_detail": status_doc,
        }
