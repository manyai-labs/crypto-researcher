"""Unified 0-100 Decimal Opportunity Scorer, Forensic Trap Filter, Auto-Ledger Locker & Orchestrator.

Hard Invariants:
- 100% Decimal arithmetic (ZERO float calls).
- Every `Score >= 70` setup is automatically locked into SQLite `opportunity_setups` AND the SHA-256
  tamper-proof `HashChainLedger` (`OPPORTUNITY_COMMIT`) with live reference price + BTC benchmark.
- Forward-only entry locking (Gate V5.1): repeated 15-min scans within 24h reuse the locked entry
  price & commit hash instead of shifting entry prices retroactively.
- Forensic Trap Filter screens registered protocols against vault receipts (EOA admin, active Solana
  mint authority, thin book, wash volume) and heavily penalizes trapped LONG setups.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

from ..arena.runner import run_arena_scan_pass
from ..arena.tape import build_shared_market_tape
from ..daemon.notifier import deliver_opportunity_alert
from ..dashboard.analytics import build_lvr_audit_summary, load_protocol_receipts
from ..ledger.store import HashChainLedger
from ..registry import load_registry
from ..schemas.opportunity import (
    HorizonBucket,
    InvalidationRule,
    LinkageStatus,
    OpportunitySetup,
    OpportunitySignal,
    OpportunitySubScores,
    SetupDirection,
    SignalEngine,
)
from ..schemas.receipts import EvidenceReceipt
from ..storage.factory import get_store
from .bear_check import run_blind_bear_check
from .fee_breakouts import scan_fee_breakouts
from .funding import record_hl_funding_snapshot_from_markets
from .gov_catalysts import scan_governance_catalysts
from .hl_whales import scan_hyperliquid_whales
from .paper_trader import auto_log_paper_trades, is_auto_paper_enabled
from .universe import (
    DEFAULT_MIN_FEES_7D_USD,
    DEFAULT_MIN_HL_DAY_VOL_USD,
    DEFAULT_MIN_HL_DEPTH_2PCT_USD,
    DynamicProtocolCatalog,
    RegistryBridge,
    fetch_defillama_fee_universe,
    fetch_defillama_protocol_catalog,
    fetch_hyperliquid_perp_universe,
    to_decimal,
)
from .unlocks import compute_unlock_score_adjustment, fetch_unlock_cliff_for_asset

AUTO_LOCK_MIN_SCORE = Decimal("70")
INSTANT_ALERT_MIN_SCORE = Decimal("80")


@dataclass(frozen=True)
class OpportunityScanResult:
    scanned_at_utc: str
    btc_benchmark_price_usd: Decimal | None
    setups: list[OpportunitySetup]
    top_setups: list[OpportunitySetup]
    locked_new_count: int
    alerts_sent_count: int
    alerts_suppressed: list[str]
    engine_meta: dict[str, Any]


def inspect_vault_forensic_traps(
    *,
    protocol_slug: str | None,
    vault_dir: Path,
    depth_2pct_usd: Decimal | None = None,
) -> tuple[list[str], Decimal]:
    """Screen a candidate against verified vault receipts for structural security & liquidity traps.

    Returns `(trap_labels, penalty_points)` where `penalty_points >= 0` is subtracted from LONG setups.
    """
    traps: list[str] = []
    penalty = Decimal("0")

    if depth_2pct_usd is not None and depth_2pct_usd < DEFAULT_MIN_HL_DEPTH_2PCT_USD:
        traps.append(f"thin_orderbook_depth_${depth_2pct_usd:,.0f}")
        penalty += Decimal("25")

    if not protocol_slug:
        return traps, penalty

    rcpts = load_protocol_receipts(vault_dir, protocol_slug)
    if not rcpts:
        return traps, penalty

    latest_metrics: dict[str, str] = {}
    for r in rcpts:
        for k, v in r.extracted_metrics.items():
            latest_metrics.setdefault(k, v)

    if latest_metrics.get("is_eoa_admin") == "true":
        traps.append("single_eoa_upgrade_admin")
        penalty += Decimal("25")
    if latest_metrics.get("mint_authority_active") == "true":
        traps.append("solana_mint_authority_active")
        penalty += Decimal("25")
    if latest_metrics.get("freeze_authority_active") == "true":
        traps.append("solana_freeze_authority_active")
        penalty += Decimal("15")
    if latest_metrics.get("is_paused") == "true":
        traps.append("protocol_paused")
        penalty += Decimal("30")
    slip_250k = to_decimal(latest_metrics.get("sell_impact_250k_bps"), Decimal("-1"))
    if slip_250k >= Decimal("500"):
        traps.append(f"high_exit_slippage_{slip_250k}bps")
        penalty += Decimal("18")
    wash_ratio = to_decimal(latest_metrics.get("dex_vol_to_liquidity_ratio"), Decimal("-1"))
    if wash_ratio >= Decimal("25"):
        traps.append(f"extreme_vol_to_liq_{wash_ratio}x")
        penalty += Decimal("12")

    return traps, min(Decimal("45"), penalty)


def score_and_merge_signals(
    *,
    signals: list[OpportunitySignal],
    btc_benchmark_price_usd: Decimal | None,
    vault_dir: Path = Path("crux-vault"),
    now: datetime | None = None,
) -> list[OpportunitySetup]:
    """Combine multi-engine signals by canonical asset into ranked 0-100 Decimal OpportunitySetups."""
    ref_now = now or datetime.now(timezone.utc)
    grouped: dict[str, list[OpportunitySignal]] = {}

    for sig in signals:
        key = f"slug:{sig.protocol_slug}" if sig.protocol_slug else f"sym:{sig.asset_symbol.upper()}"
        grouped.setdefault(key, []).append(sig)

    setups: list[OpportunitySetup] = []
    for _key, sigs in grouped.items():
        sigs_sorted = sorted(sigs, key=lambda s: s.raw_strength, reverse=True)
        lead = sigs_sorted[0]

        engines_fired = list(dict.fromkeys(s.engine for s in sigs_sorted))
        primary_engine = SignalEngine.MULTI_ENGINE if len(engines_fired) >= 2 else lead.engine

        # Resolve direction: follow highest-conviction signal (conflict reduces confluence bonus)
        directions = {s.direction for s in sigs_sorted}
        conflict = (SetupDirection.LONG in directions) and (SetupDirection.SHORT in directions)
        direction = lead.direction

        # Sub-score feature attribution (persisted in SQLite for future empirical re-weighting)
        whale_pts = Decimal("0")
        squeeze_pts = Decimal("0")
        fee_pts = Decimal("0")
        gov_pts = Decimal("0")
        flow_delta_pts = Decimal("0")
        regime_adj_pts = Decimal("0")
        hl_flow_set = False
        hl_regime_set = False
        for s in sigs_sorted:
            if s.direction != direction and s.direction != SetupDirection.WATCH:
                continue
            if s.engine == SignalEngine.HL_WHALES:
                skew_abs = abs(to_decimal(s.metrics.get("whale_skew_pct")))
                fund_abs = abs(to_decimal(s.metrics.get("hl_funding_8h_bps")))
                net_abs = abs(to_decimal(s.metrics.get("whale_net_notional_usd")))
                total_w = int(to_decimal(s.metrics.get("whale_long_count")) + to_decimal(s.metrics.get("whale_short_count")))
                consensus_bonus = (
                    Decimal("12")
                    if (total_w >= 10 and net_abs >= Decimal("10000000"))
                    else (Decimal("6") if (total_w >= 6 and net_abs >= Decimal("3000000")) else Decimal("0"))
                )
                whale_pts = max(whale_pts, min(Decimal("60"), skew_abs * Decimal("0.55") + consensus_bonus))
                squeeze_pts = max(squeeze_pts, min(Decimal("32"), fund_abs * Decimal("7")))
                if whale_pts + squeeze_pts < s.raw_strength * Decimal("0.72"):
                    whale_pts = (s.raw_strength * Decimal("0.72")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
                if not hl_flow_set and "whale_flow_delta_pts" in s.metrics:
                    flow_delta_pts = to_decimal(s.metrics.get("whale_flow_delta_pts"))
                    hl_flow_set = True
                if not hl_regime_set and ("regime_adj_pts" in s.metrics or "trend_adj_pts" in s.metrics):
                    sig_regime = to_decimal(s.metrics.get("regime_adj_pts")) if "regime_adj_pts" in s.metrics else Decimal("0")
                    sig_trend = to_decimal(s.metrics.get("trend_adj_pts")) if "trend_adj_pts" in s.metrics else Decimal("0")
                    regime_adj_pts = max(Decimal("-24.0"), min(Decimal("12.0"), sig_regime + sig_trend))
                    hl_regime_set = True
            elif s.engine == SignalEngine.FEE_BREAKOUTS:
                fee_pts = max(fee_pts, (s.raw_strength * Decimal("0.84")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN))
            elif s.engine == SignalEngine.GOV_CATALYSTS:
                gov_pts = max(gov_pts, (s.raw_strength * Decimal("0.84")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN))

        # Liquidity quality sub-score (up to +14 pts for deep liquid markets)
        day_vol = next((s.day_volume_usd for s in sigs_sorted if s.day_volume_usd is not None), None)
        depth_2pct = next((s.depth_2pct_usd for s in sigs_sorted if s.depth_2pct_usd is not None), None)
        liq_pts = Decimal("0")
        if day_vol is not None:
            if day_vol >= Decimal("50000000"):
                liq_pts += Decimal("9")
            elif day_vol >= Decimal("10000000"):
                liq_pts += Decimal("6")
            elif day_vol >= DEFAULT_MIN_HL_DAY_VOL_USD:
                liq_pts += Decimal("3")
        if depth_2pct is not None:
            if depth_2pct >= Decimal("1000000"):
                liq_pts += Decimal("6")
            elif depth_2pct >= Decimal("300000"):
                liq_pts += Decimal("4")
            elif depth_2pct >= DEFAULT_MIN_HL_DEPTH_2PCT_USD:
                liq_pts += Decimal("2")
        elif lead.linkage_status == LinkageStatus.REGISTRY_VERIFIED:
            liq_pts += Decimal("4")

        # Multi-engine confluence bonus (+15 pts when >=2 aligned engines agree; -10 if conflicting)
        aligned_engines = {s.engine for s in sigs_sorted if s.direction == direction or s.direction == SetupDirection.WATCH}
        confluence_pts = Decimal("15") if (len(aligned_engines) >= 2 and not conflict) else (Decimal("-10") if conflict else Decimal("0"))

        # Forensic Trap Screening
        traps, raw_trap_penalty = inspect_vault_forensic_traps(
            protocol_slug=lead.protocol_slug,
            vault_dir=vault_dir,
            depth_2pct_usd=depth_2pct,
        )
        # Apply heavy trap penalty to LONG/WATCH setups; for SHORT / FADE, structural traps reinforce short thesis cleanly
        if direction == SetupDirection.SHORT:
            applied_penalty = Decimal("0")
            if traps:
                confluence_pts += Decimal("5")
        else:
            applied_penalty = raw_trap_penalty

        # Unlinked fundamentals conservatism discount:
        # -4 pts standard, -8 pts for unlinked SHORT unless confirmed by >=2 distinct SHORT engines OR crowded funding + fresh selling
        if lead.linkage_status == LinkageStatus.REGISTRY_VERIFIED:
            unlinked_adj = Decimal("0")
        elif direction == SetupDirection.SHORT:
            short_engines = {s.engine for s in sigs_sorted if s.direction == SetupDirection.SHORT}
            lead_funding = to_decimal(lead.metrics.get("hl_funding_8h_bps"))
            short_confirmed = (len(short_engines) >= 2 and not conflict) or (
                lead_funding >= Decimal("5.0") and flow_delta_pts > Decimal("0")
            )
            unlinked_adj = Decimal("-4") if short_confirmed else Decimal("-8")
        else:
            unlinked_adj = Decimal("-4")

        # Base engine strength anchored on best single engine + capped secondary contributions
        primary_component = max(whale_pts + squeeze_pts, fee_pts, gov_pts)
        # Cap single-engine contribution at 76 so reaching 80+ requires strong liquidity, flow velocity, OR confluence
        capped_primary = min(Decimal("76"), primary_component)
        total_raw = (
            capped_primary
            + liq_pts
            + confluence_pts
            + flow_delta_pts
            + regime_adj_pts
            + unlinked_adj
            - applied_penalty
        )
        final_score = max(Decimal("0"), min(Decimal("100"), total_raw)).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)

        sub_scores = OpportunitySubScores(
            whale_skew_pts=whale_pts.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
            squeeze_pts=squeeze_pts.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
            fee_accel_pts=fee_pts.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
            gov_catalyst_pts=gov_pts.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
            liquidity_pts=liq_pts.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
            confluence_pts=confluence_pts.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
            trap_penalty_pts=applied_penalty.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
            cex_flow_confirm_pts=Decimal("0.0"),
            whale_flow_delta_pts=flow_delta_pts.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
            regime_adj_pts=regime_adj_pts.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
        )

        # Merge metrics, receipt IDs, and venue links across contributing signals
        merged_metrics: dict[str, str] = {}
        merged_links: dict[str, str] = {}
        receipt_ids: list[str] = []
        summaries: list[str] = []
        ref_price: Decimal | None = None
        for s in sigs_sorted:
            if ref_price is None and s.reference_price_usd is not None:
                ref_price = s.reference_price_usd
            for mk, mv in s.metrics.items():
                merged_metrics.setdefault(mk, mv)
            for lk, lv in s.venue_links.items():
                merged_links.setdefault(lk, lv)
            if s.receipt.receipt_id not in receipt_ids:
                receipt_ids.append(s.receipt.receipt_id)
            summaries.append(s.summary)

        # Non-mutating LVR observability telemetry for linked DeFi protocols (keeps frozen C0 score intact; C3 consumes it)
        if lead.protocol_slug:
            try:
                lvr_sum = build_lvr_audit_summary(
                    load_protocol_receipts(vault_dir, lead.protocol_slug),
                    now=ref_now,
                    require_fresh=True,
                )
                if lvr_sum is not None:
                    merged_metrics["lvr_bleeding_flag"] = "true" if lvr_sum["lvr_bleeding_flag"] else "false"
                    if lvr_sum.get("net_lp_yield_apr_pct") is not None:
                        merged_metrics["lvr_net_lp_yield_apr_pct"] = str(lvr_sum["net_lp_yield_apr_pct"])
                    if lvr_sum.get("adjusted_lvr_apr_pct") is not None:
                        merged_metrics["lvr_adjusted_apr_pct"] = str(lvr_sum["adjusted_lvr_apr_pct"])
            except Exception:
                pass

        why_now = " ".join(summaries[:2])[:680]
        horizon: HorizonBucket = lead.horizon
        resolve_at = ref_now + timedelta(days=horizon.days)
        setup_hash = hashlib.sha256(
            f"{lead.asset_symbol}:{direction.value}:{horizon.value}:{ref_now.strftime('%Y-%m-%d')}:{receipt_ids[0]}".encode()
        ).hexdigest()[:12]
        setup_id = f"OPP-{ref_now.strftime('%Y%m%d')}-{setup_hash}"

        setups.append(
            OpportunitySetup(
                setup_id=setup_id,
                asset_symbol=lead.asset_symbol.upper(),
                protocol_slug=lead.protocol_slug,
                display_name=lead.display_name,
                linkage_status=lead.linkage_status,
                direction=direction,
                primary_engine=primary_engine,
                engines_fired=engines_fired,
                score=final_score,
                sub_scores=sub_scores,
                horizon=horizon,
                reference_price_usd=ref_price,
                btc_benchmark_price_usd=btc_benchmark_price_usd,
                day_volume_usd=day_vol,
                depth_2pct_usd=depth_2pct,
                why_now=why_now,
                invalidation=lead.invalidation,
                bear_risk=None,
                bear_gate_d2_passed=False,
                cex_flow_shadow_note=None,
                receipt_ids=receipt_ids,
                metrics=merged_metrics,
                venue_links=merged_links,
                traps_detected=traps,
                locked_in_ledger=False,
                ledger_commit_hash=None,
                created_at_utc=ref_now,
                resolve_at_utc=resolve_at,
            )
        )

    setups.sort(key=lambda x: (x.score, len(x.engines_fired), x.day_volume_usd or Decimal("0")), reverse=True)
    return setups


async def run_opportunity_scan(
    *,
    vault_dir: Path = Path("crux-vault"),
    ledger_path: Path = Path(".crux-runtime/ledger/ledger.jsonl"),
    db_path: Path = Path(".crux-runtime/crux.db"),
    database_url: str | None = None,
    use_llm_bear: bool = True,
    notify: bool = False,
    dry_run_notify: bool = False,
    use_whale_cache: bool = True,
    include_cex_flows: bool = True,
    top_bear_limit: int = 8,
    auto_paper_trade: bool | None = None,
    washburst_by_coin: dict[str, dict[str, Any]] | None = None,
) -> OpportunityScanResult:
    """Execute full live $0 Opportunities scan -> score -> Blind Bear -> Auto-Lock >=70 -> Telegram >=80."""
    now = datetime.now(timezone.utc)
    reg = load_registry(vault_dir)
    bridge = RegistryBridge.from_registry(reg)
    store = get_store(db_path, database_url=database_url)
    ledger = HashChainLedger(ledger_path)

    # 1. Fetch universes + 24h-cached DefiLlama protocol catalog in parallel (235 perps + 3,450+ protocols)
    hl_task = fetch_hyperliquid_perp_universe(min_day_vol_usd=DEFAULT_MIN_HL_DAY_VOL_USD)
    llama_task = fetch_defillama_fee_universe(min_7d_fees_usd=DEFAULT_MIN_FEES_7D_USD)
    cat_task = fetch_defillama_protocol_catalog(store=store, use_cache=True)
    hl_res, llama_res, cat_res = await asyncio.gather(hl_task, llama_task, cat_task, return_exceptions=True)

    dynamic_catalog = (
        cat_res
        if isinstance(cat_res, DynamicProtocolCatalog)
        else DynamicProtocolCatalog(by_symbol={}, ambiguous_symbols=frozenset())
    )

    all_hl_markets = {}
    liquid_hl_markets = []
    btc_px: Decimal | None = None
    if isinstance(hl_res, tuple):
        all_hl_markets, liquid_hl_markets, btc_px, _ = hl_res
        try:
            record_hl_funding_snapshot_from_markets(store, all_hl_markets, now=now)
        except Exception:
            pass

    liquid_llama_protocols = []
    if isinstance(llama_res, tuple):
        _, liquid_llama_protocols, _ = llama_res

    # 2. Run Core Trio alpha scanners in parallel
    whale_res, fee_res, gov_res = await asyncio.gather(
        scan_hyperliquid_whales(
            bridge=bridge,
            store=store,
            liquid_markets=liquid_hl_markets,
            use_cache=use_whale_cache,
        ),
        scan_fee_breakouts(
            bridge=bridge,
            hl_markets_by_coin=all_hl_markets,
            liquid_protocols=liquid_llama_protocols,
        ),
        scan_governance_catalysts(
            bridge=bridge,
            hl_markets_by_coin=all_hl_markets,
        ),
        return_exceptions=True,
    )

    all_signals: list[OpportunitySignal] = []
    engine_meta: dict[str, Any] = {
        "hl_universe_total": len(all_hl_markets),
        "hl_liquid_perps": len(liquid_hl_markets),
        "defillama_liquid_protocols": len(liquid_llama_protocols),
    }

    if isinstance(whale_res, tuple):
        all_signals.extend(whale_res[0])
        engine_meta["hl_whales"] = whale_res[1]
    else:
        engine_meta["hl_whales"] = {"error": str(whale_res)[:160]}

    if isinstance(fee_res, tuple):
        all_signals.extend(fee_res[0])
        engine_meta["fee_breakouts"] = fee_res[1]
    else:
        engine_meta["fee_breakouts"] = {"error": str(fee_res)[:160]}

    if isinstance(gov_res, tuple):
        all_signals.extend(gov_res[0])
        engine_meta["gov_catalysts"] = gov_res[1]
    else:
        engine_meta["gov_catalysts"] = {"error": str(gov_res)[:160]}

    # Store every fresh verified signal receipt in SQLite for Proof Drawer inspection & Gate D2
    receipt_store: dict[str, EvidenceReceipt] = {}
    for sig in all_signals:
        store.upsert_receipt(sig.receipt)
        receipt_store[sig.receipt.receipt_id] = sig.receipt

    # 3. Unified scoring + forensic trap screening
    raw_setups = score_and_merge_signals(
        signals=all_signals,
        btc_benchmark_price_usd=btc_px,
        vault_dir=vault_dir,
        now=now,
    )

    # 4. Blind Bear check (Gate D2) + Optional Shadow CEX Flow Confirmation + Auto-Lock Score >= 70
    final_setups: list[OpportunitySetup] = []
    observed_prices_for_features: dict[str, Decimal | None] = {}
    locked_new_count = 0
    alerts_sent_count = 0
    alerts_suppressed: list[str] = []

    # Optional lazy import of scored CEX flow confirmation engine (EVM + Solana SPL)
    cex_eval_fn = None
    if include_cex_flows:
        try:
            mod = importlib.import_module("crux.opportunities.cex_flows")
            cex_eval_fn = getattr(mod, "evaluate_cex_flow_confirmation", None)
        except Exception:
            cex_eval_fn = None

    for idx, setup in enumerate(raw_setups):
        updated = setup
        if updated.score >= AUTO_LOCK_MIN_SCORE or idx < top_bear_limit:
            # 4a. Scored CEX Flow Confirmation (EVM + Solana SPL) + DefiLlama 30d Token Unlock Cliff check
            score_adj = Decimal("0.0")
            cex_pts = Decimal("0.0")
            unlock_pts = Decimal("0.0")
            rids = list(updated.receipt_ids)
            traps_list = list(updated.traps_detected)
            engines_list = list(updated.engines_fired)
            cex_note = updated.cex_flow_shadow_note
            unlock_warn = updated.unlock_warning
            unlock_days = updated.unlock_days_away
            unlock_pct = updated.unlock_pct_supply
            entry_obj = reg.get(updated.protocol_slug) if updated.protocol_slug else None
            dyn_meta = dynamic_catalog.match_symbol(updated.asset_symbol) if entry_obj is None else None
            dyn_slugs = dyn_meta.slug_candidates if dyn_meta is not None else ()
            if dyn_meta is not None:
                enriched_metrics = dict(updated.metrics)
                enriched_metrics.setdefault("dynamic_defillama_slug", dyn_meta.defillama_slug)
                enriched_metrics.setdefault("dynamic_tvl_usd", str(dyn_meta.tvl_usd))
                enriched_metrics.setdefault("dynamic_category", dyn_meta.category)
                enriched_links = dict(updated.venue_links)
                enriched_links.setdefault("defillama", f"https://defillama.com/protocol/{dyn_meta.defillama_slug}")
                updated = updated.model_copy(
                    update={"metrics": enriched_metrics, "venue_links": enriched_links}
                )

            async def _run_cex(ent: Any = entry_obj, cur: OpportunitySetup = updated) -> Any:
                if cex_eval_fn is None or ent is None:
                    return None
                return await cex_eval_fn(
                    entry=ent,
                    direction=cur.direction,
                    reference_price_usd=cur.reference_price_usd,
                    vault_dir=vault_dir,
                )

            async def _run_unlock(ent: Any = entry_obj, dslugs: tuple[str, ...] = dyn_slugs, cur: OpportunitySetup = updated) -> Any:
                return await fetch_unlock_cliff_for_asset(
                    asset_symbol=cur.asset_symbol,
                    entry=ent,
                    dynamic_slugs=dslugs,
                    reference_price_usd=cur.reference_price_usd,
                    now=now,
                    store=store,
                )

            cex_out, unlock_out = await asyncio.gather(_run_cex(), _run_unlock(), return_exceptions=True)

            if cex_out is not None and not isinstance(cex_out, BaseException):
                if cex_out.receipt is not None:
                    store.upsert_receipt(cex_out.receipt)
                    receipt_store[cex_out.receipt.receipt_id] = cex_out.receipt
                    if cex_out.receipt.receipt_id not in rids:
                        rids.append(cex_out.receipt.receipt_id)
                if cex_out.note:
                    cex_note = cex_out.note
                if cex_out.score_delta != Decimal("0.0"):
                    cex_pts = cex_out.score_delta
                    score_adj += cex_pts
                if cex_out.confirmed_engine and SignalEngine.CEX_FLOWS not in engines_list:
                    engines_list.append(SignalEngine.CEX_FLOWS)

            if isinstance(unlock_out, tuple) and unlock_out[0] is not None and unlock_out[1] is not None:
                u_sum, u_rcpt = unlock_out
                store.upsert_receipt(u_rcpt)
                receipt_store[u_rcpt.receipt_id] = u_rcpt
                if u_rcpt.receipt_id not in rids:
                    rids.append(u_rcpt.receipt_id)
                u_delta, u_trap = compute_unlock_score_adjustment(summary=u_sum, direction=updated.direction)
                if u_delta != Decimal("0.0"):
                    unlock_pts = u_delta
                    score_adj += unlock_pts
                if u_trap and u_trap not in traps_list:
                    traps_list.append(u_trap)
                if u_sum.warning_text:
                    unlock_warn = f"{u_sum.warning_text} [{u_rcpt.receipt_id}]"
                    unlock_days = u_sum.days_until_next
                    unlock_pct = u_sum.unlock_pct_supply_30d

            if (
                score_adj != Decimal("0.0")
                or cex_note != updated.cex_flow_shadow_note
                or unlock_warn != updated.unlock_warning
                or rids != updated.receipt_ids
            ):
                new_score = max(Decimal("0"), min(Decimal("100"), updated.score + score_adj)).quantize(
                    Decimal("0.1"), rounding=ROUND_HALF_EVEN
                )
                new_primary = SignalEngine.MULTI_ENGINE if len(engines_list) >= 2 else updated.primary_engine
                new_sub = updated.sub_scores.model_copy(
                    update={
                        "cex_flow_confirm_pts": cex_pts.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
                        "unlock_penalty_pts": unlock_pts.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
                    }
                )
                updated = updated.model_copy(
                    update={
                        "score": new_score,
                        "sub_scores": new_sub,
                        "primary_engine": new_primary,
                        "engines_fired": engines_list,
                        "traps_detected": traps_list,
                        "cex_flow_shadow_note": cex_note,
                        "unlock_warning": unlock_warn,
                        "unlock_days_away": unlock_days,
                        "unlock_pct_supply": unlock_pct,
                        "receipt_ids": rids,
                    }
                )

            # 4b. 1-Pass Blind Bear Gate-D2 Check (sees updated CEX flows & unlock cliffs)
            if idx < top_bear_limit:
                bear_txt, bear_ok = await run_blind_bear_check(
                    updated,
                    receipt_store=receipt_store,
                    use_llm=use_llm_bear and updated.score >= AUTO_LOCK_MIN_SCORE,
                )
                updated = updated.model_copy(
                    update={"bear_risk": bear_txt, "bear_gate_d2_passed": bear_ok}
                )

        # Capture live observed price BEFORE any 24h lock restoration so feature snapshots stay point-in-time accurate
        live_observed_price = updated.reference_price_usd

        # Auto-lock EVERY Score >= 70 setup into SHA-256 HashChainLedger (forward-only deduplicated 24h)
        if updated.score >= AUTO_LOCK_MIN_SCORE:
            existing_lock = store.get_recent_locked_setup(
                asset_symbol=updated.asset_symbol,
                direction=updated.direction.value,
                horizon=updated.horizon.value,
                within_hours=24,
                now=now,
            )
            if existing_lock is None:
                # Authoritative fallback: check immutable ledger commits in case prior DB upsert failed (#30)
                try:
                    cutoff_dt = now - timedelta(hours=24)
                    led_commits, _ = ledger.list_opportunity_commits_and_resolutions()
                    for c in reversed(led_commits):
                        if (
                            str(c.get("asset_symbol") or "").upper() == updated.asset_symbol.upper()
                            and str(c.get("direction") or "") == updated.direction.value
                            and str(c.get("horizon") or "") == updated.horizon.value
                        ):
                            c_dt = datetime.fromisoformat(str(c["created_at_utc"]).replace("Z", "+00:00"))
                            if c_dt.tzinfo is None:
                                c_dt = c_dt.replace(tzinfo=timezone.utc)
                            if c_dt >= cutoff_dt:
                                existing_lock = c
                                break
                except Exception:
                    existing_lock = None
            if existing_lock is not None:
                # Preserve original forward-only entry price, invalidation, execution levels, timestamps & ledger hash!
                locked_inv_raw = existing_lock.get("invalidation")
                locked_inv = (
                    InvalidationRule.model_validate(locked_inv_raw)
                    if isinstance(locked_inv_raw, dict)
                    else updated.invalidation
                )
                locked_metrics = dict(updated.metrics)
                existing_metrics = existing_lock.get("metrics")
                if isinstance(existing_metrics, dict):
                    for k in (
                        "invalidation_stop_price_usd",
                        "invalidation_buffer_pct",
                        "tp1_price_usd",
                        "target_price_usd",
                        "hl_funding_8h_bps",
                        "reference_price_usd",
                    ):
                        if k in existing_metrics:
                            locked_metrics[k] = str(existing_metrics[k])
                updated = updated.model_copy(
                    update={
                        "setup_id": str(existing_lock["setup_id"]),
                        "created_at_utc": datetime.fromisoformat(str(existing_lock["created_at_utc"])),
                        "resolve_at_utc": datetime.fromisoformat(str(existing_lock["resolve_at_utc"])),
                        "reference_price_usd": (
                            to_decimal(existing_lock["reference_price_usd"])
                            if existing_lock.get("reference_price_usd")
                            else updated.reference_price_usd
                        ),
                        "btc_benchmark_price_usd": (
                            to_decimal(existing_lock["btc_benchmark_price_usd"])
                            if existing_lock.get("btc_benchmark_price_usd")
                            else updated.btc_benchmark_price_usd
                        ),
                        "invalidation": locked_inv,
                        "metrics": locked_metrics,
                        "locked_in_ledger": True,
                        "ledger_commit_hash": existing_lock.get("ledger_commit_hash"),
                    }
                )
            else:
                rec = ledger.commit_opportunity_setup(updated)
                updated = updated.model_copy(
                    update={
                        "locked_in_ledger": True,
                        "ledger_commit_hash": str(rec["entry_hash"]),
                    }
                )
                locked_new_count += 1

        observed_prices_for_features[updated.setup_id] = live_observed_price
        store.upsert_opportunity_setup(updated)
        final_setups.append(updated)

        # 5. Instant Telegram alert strictly for Score >= 80 (enforcing Gate D2 + hard 3/day cap + 24h cooldown)
        if notify and updated.score >= INSTANT_ALERT_MIN_SCORE:
            res = await deliver_opportunity_alert(
                setup=updated,
                store=store,
                receipt_store=receipt_store,
                dry_run=dry_run_notify,
                now=now,
            )
            if res.suppressed_reason:
                alerts_suppressed.append(f"{updated.asset_symbol}:{res.suppressed_reason}")
            else:
                alerts_sent_count += 1

    final_setups.sort(
        key=lambda x: (x.score, len(x.engines_fired), x.day_volume_usd or Decimal("0")),
        reverse=True,
    )
    # Persist structured 15-min numerical feature vectors for Phase 2 walk-forward backtester (zero LLM replay)
    if final_setups:
        ts_key = now.strftime("%Y%m%dT%H%M")
        btc_regime_tag = str((engine_meta.get("hl_whales") or {}).get("btc_regime") or "CHOP_NEUTRAL")
        feature_rows: list[dict[str, Any]] = []
        for s in final_setups:
            sid_hash = hashlib.sha256(
                f"{ts_key}:{s.setup_id}:{s.asset_symbol}:{s.protocol_slug or ''}:{s.direction.value}:{s.primary_engine.value}".encode()
            ).hexdigest()[:12]
            obs_px = observed_prices_for_features.get(s.setup_id, s.reference_price_usd)
            feature_rows.append(
                {
                    "snapshot_id": f"FEAT-{ts_key}-{sid_hash}",
                    "asset_symbol": s.asset_symbol,
                    "protocol_slug": s.protocol_slug,
                    "direction": s.direction.value,
                    "primary_engine": s.primary_engine.value,
                    "score": str(s.score),
                    "btc_regime": str(s.metrics.get("btc_regime") or btc_regime_tag),
                    "reference_price_usd": str(obs_px) if obs_px is not None else None,
                    "features": {
                        "sub_scores": json.loads(s.sub_scores.model_dump_json()),
                        "metrics": s.metrics,
                        "engines_fired": [e.value for e in s.engines_fired],
                        "traps_count": len(s.traps_detected),
                    },
                }
            )
        try:
            store.save_market_feature_snapshots(feature_rows, captured_at_utc=now)
            engine_meta["feature_snapshots_saved"] = len(feature_rows)
        except Exception as exc:
            engine_meta["feature_snapshots_saved"] = 0
            engine_meta["feature_snapshots_error"] = f"{type(exc).__name__}: {str(exc)[:140]}"

    should_paper = is_auto_paper_enabled() if auto_paper_trade is None else auto_paper_trade
    serialized_setups = [json.loads(s.model_dump_json()) for s in final_setups]
    live_marks = {coin: mkt.mark_price_usd for coin, mkt in all_hl_markets.items() if mkt.mark_price_usd > Decimal("0")}
    if should_paper:
        opened_paper = auto_log_paper_trades(
            store=store,
            setups=serialized_setups,
            live_mark_prices=live_marks,
            now=now,
        )
        engine_meta["auto_paper_opened"] = len(opened_paper)

    # 6. Paper Strategy Arena pass on single SharedMarketTape (0 extra HTTP calls, 0 Telegram, isolated from live journal)
    active_trade_coins: list[str] = []
    seen_tc: set[str] = set()
    for s in final_setups:
        c = s.asset_symbol.strip().upper()
        if c and c not in seen_tc and c in all_hl_markets:
            seen_tc.add(c)
            active_trade_coins.append(c)
            if len(active_trade_coins) >= 32:
                break
    for m in liquid_hl_markets:
        if len(active_trade_coins) >= 32:
            break
        c = m.coin.strip().upper()
        if c and c not in seen_tc:
            seen_tc.add(c)
            active_trade_coins.append(c)
    engine_meta["active_trade_coins"] = active_trade_coins

    try:
        btc_regime_for_tape = str((engine_meta.get("hl_whales") or {}).get("btc_regime") or "CHOP_NEUTRAL")
        tape = build_shared_market_tape(
            store,
            all_hl_markets=all_hl_markets,
            setups=serialized_setups,
            btc_price_usd=btc_px,
            btc_regime=btc_regime_for_tape,
            now=now,
            vault_dir=vault_dir,
            washburst_by_coin=washburst_by_coin,
        )
        arena_res = run_arena_scan_pass(store, tape, now=now)
        engine_meta["arena_scan"] = arena_res

        # Persist compact Stage 3 Wave 2 telemetry summary (1 JSON state row; zero raw tick DB writes)
        wb_map = tape.washburst_by_coin
        wb_evaluated = [k for k, v in wb_map.items() if isinstance(v, dict) and v.get("status") == "evaluated"]
        wb_flagged = sorted(
            k
            for k, v in wb_map.items()
            if isinstance(v, dict) and (v.get("is_wash_burst") or v.get("is_elevated"))
        )
        wave2_payload = {
            "updated_at_utc": now.isoformat(),
            "btc_regime": tape.btc_regime,
            "l2_verified_coins": len(tape.depth_2pct_by_coin),
            "mmhp_coins_monitored": len(wb_map),
            "mmhp_evaluated_coins": len(wb_evaluated),
            "mmhp_flagged_coins": wb_flagged[:16],
            "arena_soak_days": tape.arena_soak_days,
            "amsa_min_soak_days": 30,
            "amsa_gate_status": "ACTIVE_ALLOCATING" if tape.arena_soak_days >= 30 else "WARMUP_NEUTRAL",
        }
        store.set_state("arena_wave2_telemetry_json", json.dumps(wave2_payload, sort_keys=True))
    except Exception as exc:
        engine_meta["arena_scan_error"] = f"{type(exc).__name__}: {str(exc)[:140]}"

    store.set_state("last_opportunity_scan_utc", now.isoformat())
    top_setups = [s for s in final_setups if s.score >= AUTO_LOCK_MIN_SCORE][:5]
    if not top_setups:
        top_setups = final_setups[:5]

    return OpportunityScanResult(
        scanned_at_utc=now.isoformat(),
        btc_benchmark_price_usd=btc_px,
        setups=final_setups,
        top_setups=top_setups,
        locked_new_count=locked_new_count,
        alerts_sent_count=alerts_sent_count,
        alerts_suppressed=alerts_suppressed,
        engine_meta=engine_meta,
    )
