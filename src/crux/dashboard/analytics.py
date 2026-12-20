"""Deterministic Decimal-exact investor analytics: Verdicts, Market Radar, and Side-by-Side Compare."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from ..registry import ProtocolEntry, load_registry
from ..schemas.discrepancy import DiscrepancyRecord
from ..schemas.identity import build_tradoor_deep_link
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus

CHAIN_LABELS: dict[str, str] = {
    "eip155:1": "Ethereum",
    "eip155:42161": "Arbitrum",
    "eip155:10": "Optimism",
    "eip155:8453": "Base",
    "eip155:137": "Polygon",
    "solana:mainnet-beta": "Solana",
    "hyperliquid:l1": "Hyperliquid",
}


def friendly_chain_name(chain_id: str) -> str:
    return CHAIN_LABELS.get(chain_id, chain_id)


def safe_decimal(raw: str | Decimal | int | None) -> Decimal | None:
    if raw is None or raw == "":
        return None
    try:
        return Decimal(str(raw))
    except InvalidOperation:
        return None


def fmt_usd_short(raw: str | Decimal | None) -> str:
    if raw is None or raw == "":
        return "N/A"
    n = safe_decimal(raw)
    if n is None:
        return str(raw)
    abs_n = abs(n)
    sign = "-" if n < 0 else ""
    if abs_n >= Decimal("1000000000"):
        return f"{sign}${(abs_n / Decimal('1000000000')).quantize(Decimal('0.01'))}B"
    if abs_n >= Decimal("1000000"):
        return f"{sign}${(abs_n / Decimal('1000000')).quantize(Decimal('0.01'))}M"
    if abs_n >= Decimal("1000"):
        return f"{sign}${(abs_n / Decimal('1000')).quantize(Decimal('0.1'))}K"
    return f"{sign}${abs_n.quantize(Decimal('0.01'))}"


def fmt_bps_display(raw: str | None) -> str:
    if not raw:
        return "—"
    bps = safe_decimal(raw)
    if bps is None:
        return str(raw)
    pct = (bps / Decimal("100")).quantize(Decimal("0.01"))
    return f"{pct}% ({bps.quantize(Decimal('1'))} bps)"


def fmt_prob_pct(raw: str | Decimal | None, places: str = "1") -> str:
    val = safe_decimal(raw)
    if val is None:
        return "—"
    pct = (val * Decimal("100")).quantize(Decimal(places))
    return f"{pct}%"


def load_protocol_receipts(vault_dir: Path, slug: str) -> list[EvidenceReceipt]:
    rcpt_dir = vault_dir / "protocols" / slug / "receipts"
    if not rcpt_dir.exists():
        return []
    out: list[EvidenceReceipt] = []
    for p in rcpt_dir.glob("E-*.json"):
        try:
            out.append(EvidenceReceipt.model_validate_json(p.read_text(encoding="utf-8")))
        except Exception:
            continue
    # Sort deterministically by verified observed_at_utc (never filesystem st_mtime, which ties on git checkout)
    out.sort(key=lambda r: (r.observed_at_utc, r.receipt_id), reverse=True)
    return out


def latest_metric(receipts: list[EvidenceReceipt], key: str) -> str | None:
    for r in receipts:
        if r.status == EvidenceStatus.VERIFIED and key in r.extracted_metrics:
            return r.extracted_metrics[key]
    return None


def latest_metric_with_receipt(receipts: list[EvidenceReceipt], key: str) -> tuple[str | None, str | None]:
    for r in receipts:
        if r.status == EvidenceStatus.VERIFIED and key in r.extracted_metrics:
            return r.extracted_metrics[key], r.receipt_id
    return None, None


def load_protocol_discrepancies(vault_dir: Path, slug: str, rcpt_ids: set[str]) -> list[DiscrepancyRecord]:
    discs: list[DiscrepancyRecord] = []
    disc_file = vault_dir / "protocols" / slug / "discrepancies.jsonl"
    if not disc_file.exists():
        return discs
    for line in disc_file.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                d_obj = DiscrepancyRecord.model_validate_json(line)
                if not d_obj.receipt_ids or any(rid in rcpt_ids for rid in d_obj.receipt_ids):
                    discs.append(d_obj)
            except Exception:
                continue
    return discs


def build_lvr_audit_summary(
    receipts: list[EvidenceReceipt],
    *,
    now: datetime | None = None,
    require_fresh: bool = False,
) -> dict[str, Any] | None:
    """Extract deterministic Net-LP-Yield vs LVR forensic breakdown from the single newest verified `lvr_lp_audit.py` receipt.

    When `require_fresh=True` (used by live Arena C3 & opportunity scorer telemetry), fails closed to `None`
    if the newest verified receipt has exceeded its Gate-D2 `freshness_ttl_sec`.
    """
    lvr_receipt = next(
        (
            r
            for r in receipts
            if r.status == EvidenceStatus.VERIFIED and r.verifier_name == "lvr_lp_audit.py"
        ),
        None,
    )
    if lvr_receipt is None:
        return None
    fresh = lvr_receipt.is_fresh(now=now)
    if require_fresh and not fresh:
        return None
    m = lvr_receipt.extracted_metrics
    net_d = safe_decimal(m.get("net_lp_yield_apr_pct"))
    gross_d = safe_decimal(m.get("gross_fee_apr_pct"))
    total_lvr_d = safe_decimal(m.get("total_lvr_apr_pct"))
    adj_lvr_d = safe_decimal(m.get("adjusted_lvr_apr_pct"))
    reward_d = safe_decimal(m.get("reward_emissions_apr_pct"))
    bleeding = m.get("lvr_bleeding_flag") == "true"
    emissions_mask = m.get("emissions_masking_lvr_flag") == "true"

    if bleeding:
        status = "crit" if (net_d is not None and net_d <= Decimal("-10.00")) or emissions_mask else "warn"
        verdict = f"LP Bleeding LVR ({net_d}% net)" if net_d is not None else "LP Bleeding LVR"
    elif net_d is not None and net_d >= Decimal("2.00"):
        status = "ok"
        verdict = f"+{net_d}% Net LP Yield"
    else:
        status = "warn"
        verdict = f"{net_d}% Net LP Yield (Tight)" if net_d is not None else "Break-Even / Tight"

    explanation = (
        f"Real trading fee APR ({gross_d or '0'}%) minus total LVR ({total_lvr_d or '0'}%, "
        f"with {adj_lvr_d or '0'}% external arb+gas leakage at {m.get('chain_block_time_sec', '12.0')}s blocks) "
        f"= {net_d or '0'}% net LP yield across {m.get('pool_count_audited', '0')} top AMM pool(s)."
    )
    if emissions_mask and reward_d is not None:
        explanation += f" Token emissions ({reward_d}% APR) mask negative real LP economics."

    return {
        "receipt_id": lvr_receipt.receipt_id,
        "observed_at_utc": lvr_receipt.observed_at_utc.isoformat(),
        "is_fresh": fresh,
        "status": status,
        "verdict": verdict,
        "explanation": explanation,
        "lvr_bleeding_flag": bleeding,
        "emissions_masking_lvr_flag": emissions_mask,
        "pool_count_audited": int(safe_decimal(m.get("pool_count_audited")) or Decimal("0")),
        "audited_tvl_usd": m.get("audited_tvl_usd"),
        "audited_tvl_display": fmt_usd_short(m.get("audited_tvl_usd")),
        "top_pool_symbol": m.get("top_pool_symbol"),
        "top_pool_chain": m.get("top_pool_chain"),
        "top_pool_tvl_usd": m.get("top_pool_tvl_usd"),
        "top_pool_tvl_display": fmt_usd_short(m.get("top_pool_tvl_usd")),
        "top_pool_fee_tier_bps": m.get("top_pool_fee_tier_bps"),
        "chain_block_time_sec": m.get("chain_block_time_sec"),
        "gas_delta_bps": m.get("gas_delta_bps"),
        "avg_fee_tier_bps": m.get("avg_fee_tier_bps"),
        "realized_vol_ann_pct": m.get("realized_vol_ann_pct"),
        "gross_fee_apr_pct": m.get("gross_fee_apr_pct"),
        "reward_emissions_apr_pct": m.get("reward_emissions_apr_pct"),
        "frictionless_lvr_apr_pct": m.get("frictionless_lvr_apr_pct"),
        "adjusted_lvr_apr_pct": m.get("adjusted_lvr_apr_pct"),
        "arb_fee_recapture_apr_pct": m.get("arb_fee_recapture_apr_pct"),
        "total_lvr_apr_pct": m.get("total_lvr_apr_pct"),
        "net_lp_yield_apr_pct": m.get("net_lp_yield_apr_pct"),
        "ci_band_half_width_pct": m.get("ci_band_half_width_pct"),
        "ci_concentration_mult": m.get("ci_concentration_mult"),
        "ci_breakeven_fee_apr_pct": m.get("ci_breakeven_fee_apr_pct"),
        "ci_expected_exit_days": m.get("ci_expected_exit_days"),
    }


def build_investor_summary(
    entry: ProtocolEntry,
    receipts: list[EvidenceReceipt],
    discrepancies: list[DiscrepancyRecord],
) -> dict[str, Any]:
    """Build a deterministic, Decimal-exact plain-English investor summary from verified receipts."""
    red_flags: list[dict[str, Any]] = []

    # 1. Contract Safety — read strictly from SINGLE newest verified control-plane receipt
    expected_ctrl_verifier = (
        "solana_mint_authority_audit.py"
        if entry.chain_id.startswith("solana:")
        else "evm_proxy_admin_audit.py"
    )
    ctrl_receipt = next(
        (
            r
            for r in receipts
            if r.status == EvidenceStatus.VERIFIED and r.verifier_name == expected_ctrl_verifier
        ),
        None,
    )
    cm = ctrl_receipt.extracted_metrics if ctrl_receipt else {}
    ctrl_rcpt = ctrl_receipt.receipt_id if ctrl_receipt else None

    sol_mint = cm.get("mint_authority_active")
    sol_freeze = cm.get("freeze_authority_active")
    sol_upg = cm.get("program_upgradeable")
    is_proxy = cm.get("is_upgradeable_proxy")
    admin_eoa = cm.get("admin_is_eoa")
    timelock_s = cm.get("timelock_delay_sec")
    safe_thresh = cm.get("safe_threshold")
    src_ver = cm.get("source_verified_any")
    trait = cm.get("contract_trait")

    if entry.chain_id.startswith("solana:"):
        if sol_mint == "true":
            c_status = "crit"
            c_verdict = "Team can still mint new tokens"
            c_detail = "Solana mint authority is active (supply is not locked)."
            red_flags.append({
                "severity": "high",
                "title": "Active token mint authority",
                "explanation": "The token issuer still holds permission to print unlimited new tokens on Solana.",
                "receipt_id": ctrl_rcpt,
            })
        elif sol_freeze == "true":
            c_status = "warn"
            c_verdict = "Issuer can freeze wallets"
            c_detail = "Minting is locked, but freeze authority remains active."
            red_flags.append({
                "severity": "medium",
                "title": "Active wallet freeze authority",
                "explanation": "The issuer can freeze token transfers for specific wallets on Solana.",
                "receipt_id": ctrl_rcpt,
            })
        elif sol_upg == "true":
            c_status = "warn"
            c_verdict = "Mint locked, program upgradeable"
            c_detail = "Token supply is fixed, though the on-chain program still has an active upgrade authority."
        elif sol_mint == "false":
            c_status = "ok"
            c_verdict = "Supply locked (mint revoked)"
            c_detail = "Verified on-chain: mint authority is permanently revoked."
        else:
            c_status = "warn"
            c_verdict = "Not yet audited on-chain"
            c_detail = "Click Refresh Live Data to verify Solana mint and program permissions."
    else:
        tl_sec = safe_decimal(timelock_s)
        if admin_eoa == "true":
            c_status = "crit"
            c_verdict = "Single wallet controls upgrades"
            c_detail = "Admin is a regular wallet (EOA), not a multisig or timelock."
            red_flags.append({
                "severity": "high",
                "title": "Single-wallet upgrade control",
                "explanation": "One private key can upgrade this smart contract without multisig approval.",
                "receipt_id": ctrl_rcpt,
            })
        elif is_proxy == "true":
            if tl_sec is not None and tl_sec >= Decimal("172800"):
                tl_hours = (tl_sec / Decimal("3600")).quantize(Decimal("1"))
                c_status = "ok"
                c_verdict = f"Upgradeable with {tl_hours}h timelock"
                c_detail = "Code is public and users get at least 48 hours notice before any upgrade."
            else:
                c_status = "warn"
                c_verdict = "Upgradeable contract (watch admin)"
                parts = []
                if src_ver == "true":
                    parts.append("source code verified")
                if safe_thresh:
                    parts.append(f"Safe multisig ({safe_thresh} signers)")
                else:
                    parts.append("no verified 48h timelock")
                c_detail = "Contract can be changed by its admin (" + ", ".join(parts) + ")."
                red_flags.append({
                    "severity": "medium",
                    "title": "Upgradeable smart contract",
                    "explanation": "The core contract uses a proxy that can be upgraded; watch governance and admin changes.",
                    "receipt_id": ctrl_rcpt,
                })
        elif is_proxy == "false":
            c_status = "ok"
            c_verdict = "Fixed contract (non-upgradeable)"
            c_detail = "Standard non-proxy contract verified directly on-chain."
        else:
            c_status = "warn"
            c_verdict = "Control check pending"
            c_detail = "Run Refresh Live Data to inspect live smart-contract ownership."
        if trait in {"rebasing", "fee_on_transfer"}:
            red_flags.append({
                "severity": "medium",
                "title": f"Special token mechanic ({trait.replace('_', ' ')})",
                "explanation": "Token balances shift automatically or deduct fees on transfer — verify DeFi compatibility.",
                "receipt_id": ctrl_rcpt,
            })

    # 2. Real TVL & Revenue
    net_tvl, tvl_rcpt = latest_metric_with_receipt(receipts, "net_deduplicated_tvl_usd")
    gross_tvl, _ = latest_metric_with_receipt(receipts, "gross_tvl_usd")
    excl_pct, _ = latest_metric_with_receipt(receipts, "excluded_tvl_pct")
    ann_fees, fee_rcpt = latest_metric_with_receipt(receipts, "annualized_fees_usd")
    rev_pct, _ = latest_metric_with_receipt(receipts, "revenue_to_fees_pct")
    econ_rcpt = tvl_rcpt or fee_rcpt
    excl_d = safe_decimal(excl_pct)
    if net_tvl or ann_fees:
        if excl_d is not None and excl_d >= Decimal("35"):
            e_status = "warn"
            e_verdict = f"{fmt_usd_short(net_tvl)} real TVL ({excl_d.quantize(Decimal('1'))}% fluff cut)"
            e_detail = f"Headline TVL is {fmt_usd_short(gross_tvl)}, but {excl_d.quantize(Decimal('0.1'))}% is borrowed/double-counted. Fees: {fmt_usd_short(ann_fees)}/yr."
            red_flags.append({
                "severity": "medium",
                "title": f"Headline TVL inflated by {excl_d.quantize(Decimal('0.1'))}%",
                "explanation": f"Stripping borrowed and double-counted assets cuts TVL from {fmt_usd_short(gross_tvl)} to {fmt_usd_short(net_tvl)}.",
                "receipt_id": econ_rcpt,
            })
        elif excl_d is not None and excl_d >= Decimal("20"):
            e_status = "warn"
            e_verdict = f"{fmt_usd_short(net_tvl)} real TVL · {fmt_usd_short(ann_fees)}/yr fees"
            e_detail = f"{excl_d.quantize(Decimal('0.1'))}% borrowed/double-counted TVL removed from {fmt_usd_short(gross_tvl)} headline."
        else:
            e_status = "ok"
            tvl_part = f"{fmt_usd_short(net_tvl)} real TVL" if net_tvl else "TVL N/A"
            fee_part = f"{fmt_usd_short(ann_fees)}/yr fees" if ann_fees else "Fees N/A"
            e_verdict = f"{tvl_part} · {fee_part}"
            if rev_pct:
                e_detail = f"Protocol keeps {rev_pct}% of fees as net revenue."
            elif excl_d is not None:
                e_detail = f"Verified from DefiLlama ({excl_d.quantize(Decimal('0.1'))}% borrowed/double-counted TVL excluded)."
            else:
                e_detail = "Verified from DefiLlama (double-count exclusion breakdown not reported for this asset)."
    else:
        e_status = "warn"
        e_verdict = "Economics data unavailable"
        e_detail = "No DefiLlama TVL or fee feed matched this asset."

    # 3. Exit Liquidity
    slip_250k, liq_rcpt = latest_metric_with_receipt(receipts, "sell_impact_250k_bps")
    depth_2pct, _ = latest_metric_with_receipt(receipts, "cex_depth_plus_minus_2pct_usd")
    dex_50k, _ = latest_metric_with_receipt(receipts, "dex_sell_impact_50k_bps")
    wash_ratio, _ = latest_metric_with_receipt(receipts, "dex_vol_to_liquidity_ratio")
    slip_d = safe_decimal(slip_250k)
    dex_50k_d = safe_decimal(dex_50k)
    if slip_250k == "BOOK_EXHAUSTED":
        l_status = "crit"
        l_verdict = "Danger: Orderbook too thin for $250K"
        l_detail = f"Live bids within ±2% hold only {fmt_usd_short(depth_2pct)} — large sells face severe slippage."
        red_flags.append({
            "severity": "high",
            "title": "Thin exit liquidity (book exhausted)",
            "explanation": f"Selling $250K exhausts visible bids (only {fmt_usd_short(depth_2pct)} within ±2%).",
            "receipt_id": liq_rcpt,
        })
    elif slip_d is not None:
        impact_pct = (slip_d / Decimal("100")).quantize(Decimal("0.01"))
        if impact_pct >= Decimal("2.00"):
            l_status = "crit"
            l_verdict = f"{impact_pct}% loss selling $250K (Thin)"
            l_detail = f"±2% orderbook depth is {fmt_usd_short(depth_2pct)} — expect heavy slippage on exits."
            red_flags.append({
                "severity": "high",
                "title": f"High exit slippage ({impact_pct}% on $250K)",
                "explanation": "Orderbooks are thin relative to a $250K exit size.",
                "receipt_id": liq_rcpt,
            })
        elif impact_pct >= Decimal("0.75"):
            l_status = "warn"
            l_verdict = f"{impact_pct}% impact selling $250K"
            l_detail = f"Moderate slippage ({slip_250k} bps). Live ±2% bid/ask depth: {fmt_usd_short(depth_2pct)}."
        else:
            l_status = "ok"
            l_verdict = f"{impact_pct}% impact selling $250K (Deep)"
            l_detail = f"Healthy exit liquidity with {fmt_usd_short(depth_2pct)} within ±2% of mid-price."
        if dex_50k_d is not None:
            dex_pct = (dex_50k_d / Decimal("100")).quantize(Decimal("0.01"))
            l_detail += f" On-chain DEX $50K sell impact: {dex_pct}%."
    else:
        l_status = "warn"
        l_verdict = "No live orderbook matched"
        l_detail = "Click Refresh Live Data or configure a CEX/DEX pair to measure real exit slippage."

    wash_d = safe_decimal(wash_ratio)
    if wash_d is not None and wash_d > Decimal("20"):
        red_flags.append({
            "severity": "medium",
            "title": f"Unusual DEX volume/liquidity ratio ({wash_d.quantize(Decimal('0.1'))}x)",
            "explanation": "24h DEX volume is unusually high compared to pool liquidity — possible wash trading or bot churn.",
            "receipt_id": liq_rcpt,
        })

    # 4. Devs & Governance
    commits_90d, gov_rcpt = latest_metric_with_receipt(receipts, "commits_90d_substantive")
    top3_pct, snap_rcpt = latest_metric_with_receipt(receipts, "snapshot_top3_voter_pct")
    nakamoto, _ = latest_metric_with_receipt(receipts, "snapshot_nakamoto_coeff")
    top3_d = safe_decimal(top3_pct)
    comm_d = safe_decimal(commits_90d)
    if top3_d is not None and top3_d >= Decimal("60"):
        g_status = "warn"
        g_rcpt = snap_rcpt
        g_verdict = f"Whale-dominated voting ({top3_d.quantize(Decimal('1'))}% top 3)"
        g_detail = f"Top 3 voters cast {top3_d.quantize(Decimal('0.1'))}% of recent governance votes (Nakamoto coeff: {nakamoto or '—'})."
        red_flags.append({
            "severity": "medium",
            "title": f"Centralized governance ({top3_d.quantize(Decimal('0.1'))}% top-3 vote share)",
            "explanation": "A small group of whale wallets controls recent Snapshot governance outcomes.",
            "receipt_id": g_rcpt,
        })
    elif comm_d is not None and comm_d >= Decimal("10"):
        g_status = "ok"
        g_rcpt = gov_rcpt
        g_verdict = f"Active core dev ({int(comm_d)} commits / 90d)"
        g_detail = (
            f"Top 3 voters hold {top3_d.quantize(Decimal('0.1'))}% of votes."
            if top3_d is not None
            else "Consistent substantive engineering commits on public GitHub."
        )
    elif comm_d is not None:
        g_status = "warn"
        g_rcpt = gov_rcpt
        g_verdict = f"Quiet repo ({int(comm_d)} commits / 90d)"
        g_detail = "Low recent commits on the tracked public repo (development may happen on a newer repo or private branch)."
    elif top3_d is not None:
        g_status = "ok"
        g_rcpt = snap_rcpt
        g_verdict = f"Governance checked ({top3_d.quantize(Decimal('1'))}% top-3 share)"
        g_detail = f"Snapshot voting concentration measured (Nakamoto coeff: {nakamoto or '—'})."
    else:
        g_status = "warn"
        g_rcpt = None
        g_verdict = "Governance check pending"
        g_detail = "No GitHub commit or Snapshot voting receipt verified for this asset yet."

    lvr_summary = build_lvr_audit_summary(receipts)
    if lvr_summary is not None and lvr_summary["lvr_bleeding_flag"]:
        red_flags.append({
            "severity": "high" if lvr_summary["status"] == "crit" else "medium",
            "title": f"AMM LPs bleeding LVR ({lvr_summary['net_lp_yield_apr_pct']}% net yield)",
            "explanation": lvr_summary["explanation"],
            "receipt_id": lvr_summary["receipt_id"],
        })

    seen_titles = {f["title"].lower() for f in red_flags}
    for d in discrepancies:
        sev = d.severity.value.lower()
        if sev not in {"critical", "high"}:
            continue
        t = f"{d.domain.replace('_', ' ').title()}: {d.status.value.replace('_', ' ').lower()}"
        if t.lower() in seen_titles:
            continue
        seen_titles.add(t.lower())
        red_flags.append({
            "severity": "high" if sev == "critical" else "medium",
            "title": t,
            "explanation": d.verified_reality[:200],
            "receipt_id": d.receipt_ids[0] if d.receipt_ids else None,
        })

    checks = [
        {
            "key": "safety",
            "title": "Contract Safety",
            "question": "Can devs rug or change rules?",
            "status": c_status,
            "verdict": c_verdict,
            "detail": c_detail,
            "receipt_id": ctrl_rcpt,
        },
        {
            "key": "economics",
            "title": "Real TVL & Fees",
            "question": "Is the money real or inflated?",
            "status": e_status,
            "verdict": e_verdict,
            "detail": e_detail,
            "receipt_id": econ_rcpt,
        },
        {
            "key": "liquidity",
            "title": "Exit Liquidity",
            "question": "Can you sell $250K safely?",
            "status": l_status,
            "verdict": l_verdict,
            "detail": l_detail,
            "receipt_id": liq_rcpt,
        },
        {
            "key": "governance",
            "title": "Devs & Governance",
            "question": "Active team & fair voting?",
            "status": g_status,
            "verdict": g_verdict,
            "detail": g_detail,
            "receipt_id": g_rcpt,
        },
    ]
    if lvr_summary is not None:
        checks.append({
            "key": "lp_lvr",
            "title": "LP Yield vs LVR",
            "question": "Do real fees beat adverse selection?",
            "status": lvr_summary["status"],
            "verdict": lvr_summary["verdict"],
            "detail": lvr_summary["explanation"],
            "receipt_id": lvr_summary["receipt_id"],
        })

    statuses = {c["status"] for c in checks}
    if "crit" in statuses or any(f["severity"] == "high" for f in red_flags):
        risk_level, risk_label = "high", "High Risk"
    elif "warn" in statuses or red_flags:
        risk_level, risk_label = "caution", "Caution — Review Flags"
    else:
        risk_level, risk_label = "low", "Low Risk"

    tvl_txt = f"{fmt_usd_short(net_tvl)} in real TVL" if net_tvl else "verified on-chain data"
    fee_txt = f" and {fmt_usd_short(ann_fees)}/yr in fees" if ann_fees else ""
    if risk_level == "high":
        top_issue = red_flags[0]["title"].lower() if red_flags else "critical risk flags"
        headline = f"{entry.name} shows {tvl_txt}{fee_txt}, but carries a high-risk warning: {top_issue}."
    elif risk_level == "caution":
        top_issue = red_flags[0]["title"].lower() if red_flags else "items worth monitoring"
        headline = f"{entry.name} shows {tvl_txt}{fee_txt} — review {len(red_flags) or 1} caution item(s), led by {top_issue}."
    else:
        headline = f"{entry.name} passes all {len(checks)} live checks with {tvl_txt}{fee_txt} and no critical red flags detected."

    return {
        "risk_level": risk_level,
        "risk_label": risk_label,
        "chain_label": friendly_chain_name(entry.chain_id),
        "headline": headline,
        "checks": checks,
        "red_flags": red_flags[:5],
    }


def _compute_fee_yield_pct(fees_raw: str | None, tvl_raw: str | None) -> Decimal | None:
    fees = safe_decimal(fees_raw)
    tvl = safe_decimal(tvl_raw)
    if fees is None or tvl is None or tvl <= Decimal("0") or fees < Decimal("0"):
        return None
    return ((fees / tvl) * Decimal("100")).quantize(Decimal("0.01"))


def build_market_radar(vault_dir: Path) -> dict[str, Any]:
    """Scan all registered protocols deterministically to surface anomalies, catalysts, and fee leaders."""
    reg = load_registry(vault_dir)
    signals: list[dict[str, Any]] = []
    fee_rows: list[tuple[Decimal, dict[str, Any]]] = []
    funding_rows: list[tuple[Decimal, dict[str, Any]]] = []
    gov_rows: list[dict[str, Any]] = []

    counts = {"high": 0, "caution": 0, "low": 0}

    for slug, entry in reg.items():
        rcpts = load_protocol_receipts(vault_dir, slug)
        discs = load_protocol_discrepancies(vault_dir, slug, {r.receipt_id for r in rcpts})
        inv = build_investor_summary(entry, rcpts, discs)
        counts[inv["risk_level"]] = counts.get(inv["risk_level"], 0) + 1
        chain_lbl = friendly_chain_name(entry.chain_id)

        # 1. High-risk security & liquidity signals from investor red_flags
        for rf in inv["red_flags"]:
            cat = "security_risk" if rf["severity"] == "high" else "liquidity_trap"
            if "governance" in rf["title"].lower():
                cat = "governance"
            elif "mint" in rf["title"].lower() or "wallet" in rf["title"].lower() or "contract" in rf["title"].lower():
                cat = "security_risk"
            signals.append({
                "protocol_slug": slug,
                "name": entry.name,
                "chain_label": chain_lbl,
                "category": entry.category,
                "signal_type": cat,
                "severity": rf["severity"],
                "title": rf["title"],
                "detail": rf["explanation"],
                "receipt_id": rf["receipt_id"],
            })

        # 2. Fee & real-yield leaders
        ann_fees, fee_rcpt = latest_metric_with_receipt(rcpts, "annualized_fees_usd")
        net_tvl, tvl_rcpt = latest_metric_with_receipt(rcpts, "net_deduplicated_tvl_usd")
        slip_250k, _ = latest_metric_with_receipt(rcpts, "sell_impact_250k_bps")
        fees_d = safe_decimal(ann_fees)
        if fees_d is not None and fees_d > Decimal("0"):
            fy = _compute_fee_yield_pct(ann_fees, net_tvl)
            fee_rows.append(
                (
                    fees_d,
                    {
                        "protocol_slug": slug,
                        "name": entry.name,
                        "chain_label": chain_lbl,
                        "category": entry.category,
                        "risk_level": inv["risk_level"],
                        "risk_label": inv["risk_label"],
                        "annualized_fees_display": fmt_usd_short(ann_fees),
                        "net_tvl_display": fmt_usd_short(net_tvl),
                        "fee_yield_pct_display": f"{fy}%" if fy is not None else "—",
                        "exit_slippage_display": fmt_bps_display(slip_250k),
                        "receipt_id": fee_rcpt or tvl_rcpt,
                    },
                )
            )

        # 3. Hyperliquid funding & OI extremes
        hl_fund, hl_rcpt = latest_metric_with_receipt(rcpts, "hl_funding_8h_bps")
        hl_oi, _ = latest_metric_with_receipt(rcpts, "hl_open_interest_usd")
        fund_d = safe_decimal(hl_fund)
        if fund_d is not None:
            ann_fund_pct = (fund_d * Decimal("3") * Decimal("365") / Decimal("100")).quantize(Decimal("0.1"))
            direction = "Crowded Long" if fund_d > Decimal("1.5") else ("Crowded Short" if fund_d < Decimal("-1.5") else "Balanced")
            funding_rows.append(
                (
                    abs(fund_d),
                    {
                        "protocol_slug": slug,
                        "name": entry.name,
                        "chain_label": chain_lbl,
                        "funding_8h_bps": str(fund_d.quantize(Decimal("0.01"))),
                        "annualized_funding_pct": f"{ann_fund_pct}%",
                        "open_interest_display": fmt_usd_short(hl_oi),
                        "stance": direction,
                        "receipt_id": hl_rcpt,
                    },
                )
            )
            if abs(fund_d) >= Decimal("2.0"):
                signals.append({
                    "protocol_slug": slug,
                    "name": entry.name,
                    "chain_label": chain_lbl,
                    "category": entry.category,
                    "signal_type": "perp_funding",
                    "severity": "medium",
                    "title": f"{direction}: {fund_d.quantize(Decimal('0.01'))} bps / 8h ({ann_fund_pct}% APR)",
                    "detail": f"Hyperliquid open interest: {fmt_usd_short(hl_oi)}. Extreme perp funding signals crowded positioning.",
                    "receipt_id": hl_rcpt,
                })

        # 4. Active governance catalysts
        props_cnt, snap_rcpt = latest_metric_with_receipt(rcpts, "recent_proposals_checked")
        disc_cnt, _ = latest_metric_with_receipt(rcpts, "discourse_recent_topics")
        top3_pct, _ = latest_metric_with_receipt(rcpts, "snapshot_top3_voter_pct")
        nakamoto, _ = latest_metric_with_receipt(rcpts, "snapshot_nakamoto_coeff")
        props_d = safe_decimal(props_cnt)
        disc_d = safe_decimal(disc_cnt)
        top3_d = safe_decimal(top3_pct)
        if (props_d is not None and props_d > 0) or (disc_d is not None and disc_d > 0):
            gov_rows.append({
                "protocol_slug": slug,
                "name": entry.name,
                "chain_label": chain_lbl,
                "proposals_checked": int(props_d) if props_d is not None else 0,
                "discourse_topics": int(disc_d) if disc_d is not None else 0,
                "top3_voter_pct": f"{top3_d.quantize(Decimal('0.1'))}%" if top3_d is not None else "—",
                "nakamoto_coeff": nakamoto or "—",
                "receipt_id": snap_rcpt,
            })

    # Rank signals: high severity first, then security -> liquidity -> funding -> governance
    type_rank = {"security_risk": 0, "liquidity_trap": 1, "perp_funding": 2, "governance": 3}
    signals.sort(key=lambda s: (0 if s["severity"] == "high" else 1, type_rank.get(s["signal_type"], 9), s["protocol_slug"]))
    fee_rows.sort(key=lambda pair: pair[0], reverse=True)
    funding_rows.sort(key=lambda pair: pair[0], reverse=True)
    gov_rows.sort(key=lambda g: (g["proposals_checked"] + g["discourse_topics"]), reverse=True)

    return {
        "summary": {
            "total_protocols": len(reg),
            "high_risk_count": counts["high"],
            "caution_count": counts["caution"],
            "low_risk_count": counts["low"],
            "signals_count": len(signals),
        },
        "signals": signals[:60],
        "fee_leaders": [row for _, row in fee_rows[:12]],
        "funding_extremes": [row for _, row in funding_rows[:12]],
        "governance_watch": gov_rows[:12],
    }


def build_comparison_matrix(slugs: list[str], vault_dir: Path) -> dict[str, Any]:
    """Build a side-by-side Decimal-exact investor comparison across 2 to 4 protocols."""
    reg = load_registry(vault_dir)
    clean_slugs: list[str] = []
    for raw in slugs:
        s = raw.strip().lower()
        if s and s in reg and s not in clean_slugs:
            clean_slugs.append(s)
    if len(clean_slugs) < 2:
        raise ValueError("Select at least 2 valid tokens to compare.")
    clean_slugs = clean_slugs[:4]

    cols: list[dict[str, Any]] = []
    tvl_vals: dict[str, Decimal] = {}
    fee_vals: dict[str, Decimal] = {}
    yield_vals: dict[str, Decimal] = {}
    lvr_net_vals: dict[str, Decimal] = {}
    slip_vals: dict[str, Decimal] = {}
    depth_vals: dict[str, Decimal] = {}
    flag_counts: dict[str, int] = {}

    for slug in clean_slugs:
        entry = reg[slug]
        rcpts = load_protocol_receipts(vault_dir, slug)
        discs = load_protocol_discrepancies(vault_dir, slug, {r.receipt_id for r in rcpts})
        inv = build_investor_summary(entry, rcpts, discs)
        lvr_sum = build_lvr_audit_summary(rcpts)
        check_map = {c["key"]: c for c in inv["checks"]}

        net_tvl, tvl_rcpt = latest_metric_with_receipt(rcpts, "net_deduplicated_tvl_usd")
        excl_pct, _ = latest_metric_with_receipt(rcpts, "excluded_tvl_pct")
        ann_fees, fee_rcpt = latest_metric_with_receipt(rcpts, "annualized_fees_usd")
        rev_pct, _ = latest_metric_with_receipt(rcpts, "revenue_to_fees_pct")
        slip_250k, liq_rcpt = latest_metric_with_receipt(rcpts, "sell_impact_250k_bps")
        depth_2pct, _ = latest_metric_with_receipt(rcpts, "cex_depth_plus_minus_2pct_usd")

        tvl_d = safe_decimal(net_tvl)
        fee_d = safe_decimal(ann_fees)
        fy_d = _compute_fee_yield_pct(ann_fees, net_tvl)
        lvr_net_d = safe_decimal(lvr_sum["net_lp_yield_apr_pct"]) if lvr_sum else None
        slip_d = safe_decimal(slip_250k)
        depth_d = safe_decimal(depth_2pct)
        excl_d = safe_decimal(excl_pct)

        if tvl_d is not None:
            tvl_vals[slug] = tvl_d
        if fee_d is not None:
            fee_vals[slug] = fee_d
        if fy_d is not None:
            yield_vals[slug] = fy_d
        if lvr_net_d is not None:
            lvr_net_vals[slug] = lvr_net_d
        if slip_d is not None:
            slip_vals[slug] = slip_d
        if depth_d is not None:
            depth_vals[slug] = depth_d
        flag_counts[slug] = len(inv["red_flags"])

        cols.append({
            "slug": slug,
            "name": entry.name,
            "chain_label": friendly_chain_name(entry.chain_id),
            "category": entry.category,
            "risk_level": inv["risk_level"],
            "risk_label": inv["risk_label"],
            "headline": inv["headline"],
            "tradoor_deep_link": build_tradoor_deep_link(entry.tradoor_market),
            "metrics": {
                "contract_safety": {
                    "display": check_map["safety"]["verdict"],
                    "status": check_map["safety"]["status"],
                    "receipt_id": check_map["safety"]["receipt_id"],
                },
                "real_tvl": {
                    "display": fmt_usd_short(net_tvl),
                    "sub": f"{excl_d.quantize(Decimal('0.1'))}% fluff removed" if excl_d is not None else "",
                    "receipt_id": tvl_rcpt,
                },
                "annualized_fees": {
                    "display": fmt_usd_short(ann_fees),
                    "sub": f"{rev_pct}% kept as revenue" if rev_pct else "",
                    "receipt_id": fee_rcpt,
                },
                "fee_yield": {
                    "display": f"{fy_d}%" if fy_d is not None else "—",
                    "sub": "Annual fees / Real TVL",
                    "receipt_id": fee_rcpt or tvl_rcpt,
                },
                "net_lp_yield": {
                    "display": f"{lvr_net_d}%" if lvr_net_d is not None else "—",
                    "sub": (
                        f"Fee {lvr_sum['gross_fee_apr_pct']}% − LVR {lvr_sum['total_lvr_apr_pct']}%"
                        if lvr_sum
                        else "AMM pools only"
                    ),
                    "status": lvr_sum["status"] if lvr_sum else None,
                    "receipt_id": lvr_sum["receipt_id"] if lvr_sum else None,
                },
                "exit_slippage_250k": {
                    "display": "Book Exhausted" if slip_250k == "BOOK_EXHAUSTED" else fmt_bps_display(slip_250k),
                    "status": check_map["liquidity"]["status"],
                    "receipt_id": liq_rcpt,
                },
                "orderbook_depth_2pct": {
                    "display": fmt_usd_short(depth_2pct),
                    "sub": "Live ±2% bid/ask depth",
                    "receipt_id": liq_rcpt,
                },
                "governance": {
                    "display": check_map["governance"]["verdict"],
                    "status": check_map["governance"]["status"],
                    "receipt_id": check_map["governance"]["receipt_id"],
                },
                "red_flags_count": {
                    "display": f"{len(inv['red_flags'])} warning(s)" if inv["red_flags"] else "0 warnings",
                    "status": "crit" if inv["risk_level"] == "high" else ("warn" if inv["red_flags"] else "ok"),
                    "receipt_id": inv["red_flags"][0]["receipt_id"] if inv["red_flags"] else None,
                },
            },
        })

    leaders = {
        "real_tvl": max(tvl_vals, key=lambda s: tvl_vals[s]) if tvl_vals else None,
        "annualized_fees": max(fee_vals, key=lambda s: fee_vals[s]) if fee_vals else None,
        "fee_yield": max(yield_vals, key=lambda s: yield_vals[s]) if yield_vals else None,
        "net_lp_yield": max(lvr_net_vals, key=lambda s: lvr_net_vals[s]) if lvr_net_vals else None,
        "exit_slippage_250k": min(slip_vals, key=lambda s: slip_vals[s]) if slip_vals else None,
        "orderbook_depth_2pct": max(depth_vals, key=lambda s: depth_vals[s]) if depth_vals else None,
        "red_flags_count": min(flag_counts, key=lambda s: flag_counts[s]) if flag_counts else None,
    }

    return {
        "slugs": clean_slugs,
        "protocols": cols,
        "leaders": leaders,
    }
