"""Tier-0 $0-LLM Deterministic Watchers & Unified Patch/Notify Sweep Pipeline (CRUX-11, Gate V6.4).

Key Invariants:
- Stores EVERY polled receipt inside SQLite (`BiTemporalStore`), writing JSON files into Git-tracked
  `crux-vault/protocols/<slug>/receipts/` ONLY when an event is ADMITTED (eliminating vault sprawl).
- Fetches live BTC 24h delta once per sweep so Stage 4 macro-beta suppression runs live.
- Uses rolling historical standard deviation from `bitemporal_claims` history for materiality z-scores.
- Unifies CLI (`crux watch`) and Dashboard (`WatchdogLoopController`) on `execute_watch_sweep_with_actions`
  so admitted deltas ALWAYS trigger Gate D2 wiki patching + Telegram/Discord alert delivery.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..proxy.clients.markets import fetch_btc_24h_delta_pct
from ..registry import ProtocolEntry, load_registry
from ..schemas.claims import BiTemporalClaim
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from ..storage.factory import CruxStore
from ..verifiers.evm_proxy_admin_audit import run_evm_proxy_admin_audit
from ..verifiers.exit_liquidity_audit import run_exit_liquidity_audit
from ..verifiers.github_governance_audit import run_github_governance_audit
from ..verifiers.protocol_economics_audit import run_protocol_economics_audit
from ..verifiers.solana_mint_authority_audit import run_solana_mint_authority_audit
from .filter_pipeline import FilterDecision, MaterialityFilterPipeline, WatchEvent
from .notifier import deliver_delta_brief


@dataclass(frozen=True)
class WatchCycleOutcome:
    protocol_slug: str
    receipts_collected: int
    seeded_claims: int
    events_generated: int
    admitted_events: list[tuple[WatchEvent, FilterDecision]]


@dataclass(frozen=True)
class WatchSweepSummary:
    protocols: int
    seeded_claims: int
    events_generated: int
    admitted: int
    patches_committed: int
    alerts_sent: int
    btc_delta_pct: float | None


def _make_event_id(slug: str, claim_key: str, receipt_id: str) -> str:
    h = hashlib.sha256(f"{slug}:{claim_key}:{receipt_id}".encode()).hexdigest()[:12]
    return f"EV-{h}"


def _make_claim_id(slug: str, claim_key: str, receipt_id: str) -> str:
    h = hashlib.sha256(f"claim:{slug}:{claim_key}:{receipt_id}".encode()).hexdigest()[:12]
    return f"CLM-{h}"


def _pct_delta_decimal(old_s: str, new_s: str) -> Decimal | None:
    try:
        old_v = Decimal(old_s)
        new_v = Decimal(new_s)
        if old_v == 0:
            return None
        return ((new_v - old_v) / abs(old_v)) * Decimal("100")
    except (InvalidOperation, ValueError):
        return None


def _is_material_directional_change(
    metric_key: str,
    old_val: str,
    new_val: str,
    delta_pct: Decimal | None,
) -> bool:
    """Filter out benign improvements (deeper book, lower slippage) & tiny funding noise."""
    if metric_key == "cex_depth_plus_minus_2pct_usd":
        # Deeper orderbook is good news — only alert on sharp liquidity drops (>= 35%)
        return delta_pct is not None and delta_pct <= Decimal("-35")
    if metric_key == "sell_impact_250k_bps":
        if new_val == "BOOK_EXHAUSTED":
            return old_val != "BOOK_EXHAUSTED"
        try:
            new_d = Decimal(new_val)
        except InvalidOperation:
            return False
        # Lower slippage is good news — only alert when slippage worsens >= 50% AND exceeds 100 bps (1%)
        return delta_pct is not None and delta_pct >= Decimal("50") and new_d >= Decimal("100")
    if metric_key == "hl_funding_8h_bps":
        try:
            new_d = Decimal(new_val)
            old_d = Decimal(old_val)
        except InvalidOperation:
            return False
        # Ignore normal +/- 1-4 bps funding noise; alert only when funding enters extreme (>= 5 bps / 8h) territory
        return abs(new_d) >= Decimal("5.0") and abs(new_d - old_d) >= Decimal("3.0")
    if metric_key == "hl_open_interest_usd":
        try:
            new_d = Decimal(new_val)
        except InvalidOperation:
            return False
        return delta_pct is not None and abs(delta_pct) >= Decimal("35") and new_d >= Decimal("10000000")
    if metric_key == "net_deduplicated_tvl_usd":
        return delta_pct is not None and (delta_pct <= Decimal("-20") or delta_pct >= Decimal("50"))
    if metric_key in {"revenue_30d_usd", "fees_24h_usd"}:
        return delta_pct is not None and abs(delta_pct) >= Decimal("40")
    return True


def _rolling_sigma_pct(store: CruxStore, slug: str, claim_key: str, *, default_sigma: float) -> float:
    """Compute empirical rolling standard deviation of % moves from bi-temporal claim history."""
    hist = store.list_claim_history(slug, claim_key)
    vals: list[float] = []
    for h in hist[-12:]:
        try:
            vals.append(float(Decimal(h.claim_value)))
        except (InvalidOperation, ValueError):
            continue
    if len(vals) < 4:
        return default_sigma
    pct_moves: list[float] = []
    for i in range(1, len(vals)):
        if vals[i - 1] != 0:
            pct_moves.append(((vals[i] - vals[i - 1]) / abs(vals[i - 1])) * 100.0)
    if len(pct_moves) < 3:
        return default_sigma
    mean = sum(pct_moves) / len(pct_moves)
    var = sum((x - mean) ** 2 for x in pct_moves) / (len(pct_moves) - 1)
    sigma = math.sqrt(max(var, 0.0))
    return max(default_sigma, sigma)


def _compare_and_build_events(
    entry: ProtocolEntry,
    receipt: EvidenceReceipt,
    store: CruxStore,
    *,
    btc_delta_pct: float | None = None,
) -> tuple[int, list[WatchEvent]]:
    """Diff a fresh VERIFIED receipt against active bi-temporal claims; seed baseline silently if unseen."""
    if receipt.status != EvidenceStatus.VERIFIED:
        return 0, []

    store.upsert_receipt(receipt)
    seeded = 0
    events: list[WatchEvent] = []
    now = datetime.now(timezone.utc)

    # Tracked high-signal claim keys per verifier: (metric_key, domain, is_security_critical, default_sigma_pct)
    watched_keys: list[tuple[str, str, bool, float]] = []
    if receipt.verifier_name == "evm_proxy_admin_audit.py":
        for k in (
            "eip1967_implementation",
            "eip1967_admin",
            "safe_threshold",
            "timelock_delay_sec",
            "is_paused",
            "safe_pending_txs",
            "source_verified_any",
        ):
            if k in receipt.extracted_metrics:
                watched_keys.append((k, "admin_proxy", True, 5.0))
    elif receipt.verifier_name == "solana_mint_authority_audit.py":
        for k in ("mint_authority_active", "freeze_authority_active", "extension_count", "program_upgrade_authority_active"):
            if k in receipt.extracted_metrics:
                watched_keys.append((k, "solana_mint", True, 5.0))
    elif receipt.verifier_name == "protocol_economics_audit.py":
        if "net_deduplicated_tvl_usd" in receipt.extracted_metrics:
            watched_keys.append(("net_deduplicated_tvl_usd", "economics_tvl", False, 5.0))
        if "revenue_30d_usd" in receipt.extracted_metrics:
            watched_keys.append(("revenue_30d_usd", "economics_tvl", False, 8.0))
        elif "fees_24h_usd" in receipt.extracted_metrics:
            watched_keys.append(("fees_24h_usd", "economics_tvl", False, 15.0))
    elif receipt.verifier_name == "exit_liquidity_audit.py":
        if "sell_impact_250k_bps" in receipt.extracted_metrics:
            watched_keys.append(("sell_impact_250k_bps", "exit_liquidity", False, 15.0))
        if "cex_depth_plus_minus_2pct_usd" in receipt.extracted_metrics:
            watched_keys.append(("cex_depth_plus_minus_2pct_usd", "exit_liquidity", False, 12.0))
        if "hl_funding_8h_bps" in receipt.extracted_metrics:
            watched_keys.append(("hl_funding_8h_bps", "exit_liquidity", False, 25.0))
        if "hl_open_interest_usd" in receipt.extracted_metrics:
            watched_keys.append(("hl_open_interest_usd", "exit_liquidity", False, 10.0))
    elif receipt.verifier_name == "github_governance_audit.py":
        if "snapshot_top3_voter_pct" in receipt.extracted_metrics:
            watched_keys.append(("snapshot_top3_voter_pct", "github_gov", False, 8.0))
        if "latest_proposal_state" in receipt.extracted_metrics:
            watched_keys.append(("latest_proposal_state", "github_gov", False, 5.0))

    for metric_key, domain, is_sec, default_sigma in watched_keys:
        new_val = receipt.extracted_metrics[metric_key]
        prior = store.get_active_claim(entry.slug, metric_key)
        if prior is None:
            store.record_claim(
                BiTemporalClaim(
                    claim_id=_make_claim_id(entry.slug, metric_key, receipt.receipt_id),
                    protocol_slug=entry.slug,
                    claim_key=metric_key,
                    claim_value=new_val,
                    receipt_ids=[receipt.receipt_id],
                    valid_from_utc=now,
                    ingested_at_utc=now,
                )
            )
            seeded += 1
            continue

        if prior.claim_value == new_val:
            continue

        if is_sec:
            z_score = 10.0
            severity = "CRITICAL"
            delta_pct = None
        else:
            delta_pct_dec = _pct_delta_decimal(prior.claim_value, new_val)
            # Suppress benign improvements & tiny routine market wiggles so Telegram only fires on real risks
            if not _is_material_directional_change(metric_key, prior.claim_value, new_val, delta_pct_dec):
                store.record_claim(
                    BiTemporalClaim(
                        claim_id=_make_claim_id(entry.slug, metric_key, receipt.receipt_id),
                        protocol_slug=entry.slug,
                        claim_key=metric_key,
                        claim_value=new_val,
                        receipt_ids=[receipt.receipt_id],
                        valid_from_utc=now,
                        ingested_at_utc=now,
                    )
                )
                continue
            delta_pct = float(delta_pct_dec) if delta_pct_dec is not None else None
            sigma = _rolling_sigma_pct(store, entry.slug, metric_key, default_sigma=default_sigma)
            z_score = abs(delta_pct) / sigma if delta_pct is not None else 3.5
            severity = "HIGH" if z_score >= 5.0 else "MEDIUM"

        events.append(
            WatchEvent(
                event_id=_make_event_id(entry.slug, metric_key, receipt.receipt_id),
                protocol_slug=entry.slug,
                domain=domain,
                claim_key=metric_key,
                old_value=prior.claim_value,
                new_value=new_val,
                severity=severity,
                materiality_z=round(z_score, 2),
                is_security_critical=is_sec,
                trigger_crux_court=is_sec or z_score >= 5.0,
                receipt=receipt,
                btc_delta_pct=btc_delta_pct if domain in {"economics_tvl", "exit_liquidity"} else None,
                asset_delta_pct=delta_pct,
                observed_at_utc=now,
            )
        )

    return seeded, events


async def poll_protocol_once(
    entry: ProtocolEntry,
    *,
    store: CruxStore,
    pipeline: MaterialityFilterPipeline,
    vault_dir: Path = Path("crux-vault"),
    btc_delta_pct: float | None = None,
    include_governance: bool = False,
) -> WatchCycleOutcome:
    """Run one deterministic $0-LLM poll cycle for a single protocol (persisting vault JSON ONLY on admitted events)."""
    receipts: list[EvidenceReceipt] = []
    if entry.chain_id.startswith("solana:"):
        r_sol, _ = await run_solana_mint_authority_audit(entry)
        receipts.append(r_sol)
    else:
        r_evm, _ = await run_evm_proxy_admin_audit(entry)
        receipts.append(r_evm)

    r_econ, _ = await run_protocol_economics_audit(entry)
    receipts.extend(r_econ)
    r_liq, _ = await run_exit_liquidity_audit(entry, include_dex_quotes=False)
    receipts.append(r_liq)

    if include_governance:
        r_gh, _ = await run_github_governance_audit(entry)
        receipts.extend(r_gh)

    seeded_total = 0
    all_events: list[WatchEvent] = []
    for r in receipts:
        seeded, evs = _compare_and_build_events(entry, r, store, btc_delta_pct=btc_delta_pct)
        seeded_total += seeded
        all_events.extend(evs)

    admitted: list[tuple[WatchEvent, FilterDecision]] = []
    for ev in all_events:
        dec = pipeline.evaluate(ev)
        if dec.admitted:
            admitted.append((ev, dec))

    # Persist receipts to Git-tracked vault ONLY when an event was admitted (prevents 50k+ unchanged file sprawl!)
    if admitted:
        rcpt_dir = vault_dir / "protocols" / entry.slug / "receipts"
        rcpt_dir.mkdir(parents=True, exist_ok=True)
        written: set[str] = set()
        for ev, _ in admitted:
            if ev.receipt.receipt_id not in written:
                (rcpt_dir / f"{ev.receipt.receipt_id}.json").write_text(
                    ev.receipt.model_dump_json(indent=2),
                    encoding="utf-8",
                )
                written.add(ev.receipt.receipt_id)

    return WatchCycleOutcome(
        protocol_slug=entry.slug,
        receipts_collected=len(receipts),
        seeded_claims=seeded_total,
        events_generated=len(all_events),
        admitted_events=admitted,
    )


async def run_watch_cycle(
    *,
    store: CruxStore,
    pipeline: MaterialityFilterPipeline,
    vault_dir: Path = Path("crux-vault"),
    slugs: list[str] | None = None,
    max_concurrency: int = 4,
    include_governance: bool = False,
) -> list[WatchCycleOutcome]:
    """Execute one bounded-concurrency $0-LLM watch sweep with live BTC macro-beta context."""

    reg = load_registry(vault_dir)
    targets = [reg[s] for s in slugs if s in reg] if slugs is not None else list(reg.values())
    btc_delta = await fetch_btc_24h_delta_pct()
    sem = asyncio.Semaphore(max_concurrency)

    async def _guarded(entry: ProtocolEntry) -> WatchCycleOutcome:
        async with sem:
            return await poll_protocol_once(
                entry,
                store=store,
                pipeline=pipeline,
                vault_dir=vault_dir,
                btc_delta_pct=btc_delta,
                include_governance=include_governance,
            )

    return list(await asyncio.gather(*(_guarded(e) for e in targets)))


async def execute_watch_sweep_with_actions(
    *,
    store: CruxStore,
    pipeline: MaterialityFilterPipeline,
    vault_dir: Path = Path("crux-vault"),
    slugs: list[str] | None = None,
    llm_patch: bool = False,
    dry_run: bool = False,
    include_governance: bool = False,
) -> WatchSweepSummary:
    """Unified Tier-0 sweep -> Gate D2 Surgical Wiki Patch -> Telegram/Discord Delta Brief delivery."""
    from ..agents.wiki_patcher import apply_surgical_wiki_patch

    reg = load_registry(vault_dir)
    btc_delta = await fetch_btc_24h_delta_pct()
    targets = [reg[s] for s in slugs if s in reg] if slugs is not None else list(reg.values())
    if not targets:
        return WatchSweepSummary(
            protocols=0,
            seeded_claims=0,
            events_generated=0,
            admitted=0,
            patches_committed=0,
            alerts_sent=0,
            btc_delta_pct=btc_delta,
        )
    sem = asyncio.Semaphore(4)

    async def _guarded(entry: ProtocolEntry) -> WatchCycleOutcome:
        async with sem:
            return await poll_protocol_once(
                entry,
                store=store,
                pipeline=pipeline,
                vault_dir=vault_dir,
                btc_delta_pct=btc_delta,
                include_governance=include_governance,
            )

    raw_outcomes = await asyncio.gather(*(_guarded(e) for e in targets), return_exceptions=True)
    outcomes: list[WatchCycleOutcome] = [o for o in raw_outcomes if isinstance(o, WatchCycleOutcome)]
    patches_committed = 0
    alerts_sent = 0

    for o in outcomes:
        entry = reg[o.protocol_slug]
        for ev, _dec in o.admitted_events:
            try:
                patch = await apply_surgical_wiki_patch(
                    entry=entry,
                    event=ev,
                    store=store,
                    vault_dir=vault_dir,
                    use_llm=llm_patch,
                )
            except Exception:
                continue
            if patch.committed:
                patches_committed += 1
                # Enforce daily alert cap right before delivery so parallel protocol polls can NEVER burst past the cap!
                if not ev.is_security_critical and store.count_recent_alerts(hours=24) >= pipeline.daily_alert_cap:
                    continue
                try:
                    await deliver_delta_brief(
                        protocol_slug=entry.slug,
                        domain=ev.domain,
                        brief_text=patch.brief_text,
                        receipt_ids=[ev.receipt.receipt_id],
                        store=store,
                        dry_run=dry_run,
                    )
                    alerts_sent += 1
                except Exception:
                    continue

    return WatchSweepSummary(
        protocols=len(outcomes),
        seeded_claims=sum(o.seeded_claims for o in outcomes),
        events_generated=sum(o.events_generated for o in outcomes),
        admitted=sum(len(o.admitted_events) for o in outcomes),
        patches_committed=patches_committed,
        alerts_sent=alerts_sent,
        btc_delta_pct=btc_delta,
    )
