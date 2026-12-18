"""Live Daily Oracle Resolver covering ALL 6 Pinned Typed JSON Oracle Templates + Kalshi (Gates V4.2, V4.3)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pydantic import TypeAdapter

from ..llm import load_local_env
from ..proxy.clients.evm_rpc import (
    DECIMALS_SELECTOR,
    decode_abi_uint256,
    encode_balance_of_calldata,
    evm_rpc_call,
    pick_working_evm_rpc,
    rpc_candidates_for,
)
from ..proxy.clients.hypersync_duckdb import query_hypersync_erc20_transfers
from ..proxy.clients.markets import fetch_binance_historical_return_bps
from ..proxy.clients.transport import is_sandbox_mode, proxy_aware_get, proxy_aware_post
from ..ratchet.shadow_runner import ShadowRatchetStore
from ..registry import load_registry
from ..schemas.forecast import (
    ContractControlPlaneOracle,
    GovernanceProposalOracle,
    OnchainSupplyFlowOracle,
    OracleTemplate,
    PredictionMarketOracle,
    ProtocolNetRevenueOracle,
    RelativeReturnOracle,
)
from ..schemas.identity import CanonicalAsset
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from ..verifiers.decimals import scale_token_amount
from ..verifiers.evm_proxy_admin_audit import run_evm_proxy_admin_audit
from ..verifiers.protocol_economics_audit import run_protocol_economics_audit
from ..verifiers.solana_mint_authority_audit import run_solana_mint_authority_audit
from .oracle_templates import evaluate_oracle_template
from .scoring import (
    DEFAULT_ROUNDTRIP_SLIPPAGE_BPS,
    DEFAULT_ROUNDTRIP_TAKER_FEE_BPS,
    compute_engine_leg_attribution,
    compute_opportunity_return_metrics,
    evaluate_candle_path_execution,
)
from .store import HashChainLedger

_ORACLE_ADAPTER: TypeAdapter[OracleTemplate] = TypeAdapter(OracleTemplate)
_SCRIPT_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest() if Path(__file__).exists() else "0" * 64

# Approximate blocks per day for EVM historical window estimation
_BLOCKS_PER_DAY: dict[str, int] = {
    "eip155:1": 7200,
    "eip155:42161": 345600,
    "eip155:10": 43200,
    "eip155:8453": 43200,
}


@dataclass(frozen=True)
class ResolutionPreview:
    contract_id: str
    pred_id: str
    protocol_slug: str
    due: bool
    resolve_at_utc: str
    outcome: int | None
    receipt_id: str | None
    note: str


def _fallback_asset(protocol_slug: str, chain_id: str = "market:oracle") -> CanonicalAsset:
    clean_slug = "".join(ch if (ch.isalnum() or ch == "-") else "-" for ch in protocol_slug.lower()).strip("-") or "unknown"
    native_sym = "".join(ch for ch in protocol_slug.upper() if ch.isalnum() or ch in {"_", "-"})[:16]
    if len(native_sym) < 2:
        native_sym = (native_sym + "XX")[:2]
    return CanonicalAsset(protocol_slug=clean_slug[:64], chain_id=chain_id, token_address=f"native:{native_sym}")


def classify_snapshot_outcome(
    *,
    choices: list[str],
    scores: list[float],
    quorum: float,
    scores_total: float | None = None,
) -> tuple[str | None, str]:
    """Deterministically classify a closed Snapshot proposal using whole-word token matching (fail-closed)."""
    total = float(scores_total) if scores_total is not None else float(sum(scores))
    if not scores or total < quorum:
        return "DEFEATED", "quorum_not_met"
    top_idx = max(range(len(scores)), key=lambda i: scores[i])
    top_choice = str(choices[top_idx]) if top_idx < len(choices) else ""
    choice_tokens = set(re.findall(r"[a-z]+", top_choice.lower()))
    reject_words = {
        "against",
        "no",
        "reject",
        "rejected",
        "deny",
        "nay",
        "abstain",
        "cancel",
        "canceled",
        "cancelled",
        "none",
    }
    approve_words = {
        "for",
        "yes",
        "approve",
        "approved",
        "yae",
        "yea",
        "pass",
        "passed",
        "accept",
        "accepted",
    }
    is_reject = bool(choice_tokens & reject_words)
    is_approve = bool(choice_tokens & approve_words)
    if is_approve and not is_reject:
        return "PASSED", top_choice
    if is_reject and not is_approve:
        return "DEFEATED", top_choice
    return None, f"Ambiguous Snapshot winning choice {top_choice!r} — left unresolved (fail-closed)"


async def _fetch_live_observation(
    template: OracleTemplate,
    *,
    protocol_slug: str,
    vault_dir: Path,
) -> tuple[dict[str, Any] | None, EvidenceReceipt | None, str]:
    """Resolve live deterministic observations for ALL 6 pinned typed JSON oracle templates."""
    reg = load_registry(vault_dir)
    entry = reg.get(protocol_slug)
    asset = entry.to_canonical_asset() if entry is not None else _fallback_asset(protocol_slug)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # 1. ContractControlPlaneOracle (EVM proxy/Safe/Timelock & Solana mint/freeze)
    if isinstance(template, ContractControlPlaneOracle):
        if entry is None:
            return None, None, f"Protocol {protocol_slug} missing from registry"
        if template.chain_id.startswith("solana:"):
            rcpt, _ = await run_solana_mint_authority_audit(entry)
            if rcpt.status != EvidenceStatus.VERIFIED:
                return None, rcpt, rcpt.failure_reason or "Solana RPC unverified"
            return rcpt.metadata, rcpt, f"Solana slot {rcpt.extracted_metrics.get('solana_slot')}"
        rcpt, _ = await run_evm_proxy_admin_audit(entry)
        if rcpt.status != EvidenceStatus.VERIFIED:
            return None, rcpt, rcpt.failure_reason or "EVM RPC unverified"
        obs = dict(rcpt.metadata)
        if safe := rcpt.metadata.get("safe_admin_multisig"):
            obs["safe_threshold"] = safe.get("threshold", 0)
        return obs, rcpt, f"EVM block {rcpt.extracted_metrics.get('block_number')}"

    # 2. ProtocolNetRevenueOracle (Live DefiLlama 30d revenue/fees capture ratio — zero hardcoded '1'!)
    if isinstance(template, ProtocolNetRevenueOracle):
        if entry is None:
            return None, None, f"Protocol {protocol_slug} missing from registry"
        rcpts, _ = await run_protocol_economics_audit(entry)
        fee_r = next(
            (r for r in rcpts if r.source_id == "defillama_free:summary_fees" and r.status == EvidenceStatus.VERIFIED),
            None,
        )
        if fee_r is None:
            return None, None, "DefiLlama fees/revenue unverified"
        fees_30d = Decimal(fee_r.extracted_metrics.get("fees_30d_usd", "0"))
        rev_30d_raw = fee_r.extracted_metrics.get("revenue_30d_usd")
        if fees_30d <= 0 or rev_30d_raw is None:
            return None, fee_r, "DefiLlama revenue_30d_usd or fees_30d_usd unavailable (fail-closed)"
        return (
            {"revenue_usd": rev_30d_raw, "fees_usd": str(fees_30d)},
            fee_r,
            f"DefiLlama 30d revenue=${rev_30d_raw} / fees=${fees_30d}",
        )

    # 3. RelativeReturnOracle (Live Binance 30d daily candles for asset vs. BTC/ETH/SOL benchmark)
    if isinstance(template, RelativeReturnOracle):
        asset_ret = await fetch_binance_historical_return_bps(template.asset_symbol, days=30)
        bench_ret = await fetch_binance_historical_return_bps(template.benchmark_symbol, days=30)
        if asset_ret is None or bench_ret is None:
            return None, None, f"Binance klines unavailable for {template.asset_symbol} vs {template.benchmark_symbol}"
        excess = asset_ret - bench_ret
        payload = json.dumps(
            {
                "asset": template.asset_symbol,
                "benchmark": template.benchmark_symbol,
                "asset_return_bps": str(asset_ret),
                "benchmark_return_bps": str(bench_ret),
                "excess_return_bps": str(excess),
            },
            sort_keys=True,
        ).encode("utf-8")
        rid, psha = EvidenceReceipt.make_receipt_id(payload, "resolver.py:relative_return", now_iso)
        rcpt = EvidenceReceipt(
            receipt_id=rid,
            canonical_asset=asset,
            verifier_name="resolver.py",
            script_sha256=_SCRIPT_SHA,
            source_id=f"binance_klines:{template.asset_symbol}_vs_{template.benchmark_symbol}",
            block_or_bar_ts=now_iso,
            status=EvidenceStatus.VERIFIED,
            raw_payload_sha256=psha,
            extracted_metrics={
                "asset_return_bps": str(asset_ret),
                "benchmark_return_bps": str(bench_ret),
                "excess_return_bps": str(excess),
            },
        )
        return (
            {"asset_return_bps": str(asset_ret), "benchmark_return_bps": str(bench_ret)},
            rcpt,
            f"Binance 30d excess={excess} bps",
        )

    # 4. OnchainSupplyFlowOracle (Live EVM historical balanceOf delta -> Envio HyperSync fallback)
    if isinstance(template, OnchainSupplyFlowOracle):
        if not template.chain_id.startswith("eip155:") or entry is None or not entry.token_address.startswith("0x"):
            return None, None, f"On-chain supply flow oracle unsupported for chain {template.chain_id}"
        try:
            candidates, numeric_chain, _ = rpc_candidates_for(template.chain_id)
            rpc_url, host_lbl, blk_resp = await pick_working_evm_rpc(
                template.chain_id,
                candidates=candidates,
                expected_chain_id=numeric_chain,
            )
            direct_url = None if is_sandbox_mode() else rpc_url
            cur_blk = int(blk_resp["result"]["number"], 16)
            bpd = _BLOCKS_PER_DAY.get(template.chain_id, 7200)
            past_blk = max(1, cur_blk - (template.window_days * bpd))
            dec = entry.expected_decimals
            if dec is None:
                dec_resp = await evm_rpc_call(
                    chain_id=template.chain_id,
                    rpc_url=direct_url,
                    method="eth_call",
                    params=[{"to": entry.token_address, "data": DECIMALS_SELECTOR}, hex(cur_blk)],
                )
                live_dec = decode_abi_uint256(dec_resp.get("result"))
                if live_dec is None or not (0 <= live_dec <= 36):
                    return None, None, "Could not verify live token decimals() on-chain (fail-closed)"
                dec = live_dec
            calldata = encode_balance_of_calldata(template.watched_address)

            cur_resp = await evm_rpc_call(
                chain_id=template.chain_id,
                rpc_url=direct_url,
                method="eth_call",
                params=[{"to": entry.token_address, "data": calldata}, hex(cur_blk)],
            )
            past_resp = await evm_rpc_call(
                chain_id=template.chain_id,
                rpc_url=direct_url,
                method="eth_call",
                params=[{"to": entry.token_address, "data": calldata}, hex(past_blk)],
            )
            cur_raw = decode_abi_uint256(cur_resp.get("result"))
            past_raw = decode_abi_uint256(past_resp.get("result"))
            if cur_raw is not None and past_raw is not None:
                cur_norm = scale_token_amount(cur_raw, dec)
                past_norm = scale_token_amount(past_raw, dec)
                net_outflow = (past_norm - cur_norm).quantize(Decimal("0.0001"))
                payload = json.dumps(
                    {
                        "chain_id": template.chain_id,
                        "watched_address": template.watched_address,
                        "past_block": past_blk,
                        "current_block": cur_blk,
                        "past_balance": str(past_norm),
                        "current_balance": str(cur_norm),
                        "net_outflow_tokens": str(net_outflow),
                    },
                    sort_keys=True,
                ).encode("utf-8")
                rid, psha = EvidenceReceipt.make_receipt_id(payload, "resolver.py:supply_flow", str(cur_blk))
                rcpt = EvidenceReceipt(
                    receipt_id=rid,
                    canonical_asset=asset,
                    verifier_name="resolver.py",
                    script_sha256=_SCRIPT_SHA,
                    source_id=f"evm_balance_delta:{host_lbl}",
                    block_or_bar_ts=f"{past_blk}->{cur_blk}",
                    status=EvidenceStatus.VERIFIED,
                    raw_payload_sha256=psha,
                    extracted_metrics={
                        "past_balance_tokens": str(past_norm),
                        "current_balance_tokens": str(cur_norm),
                        "net_outflow_tokens": str(net_outflow),
                    },
                )
                return {"net_outflow_tokens": str(net_outflow)}, rcpt, f"EVM balance delta ({past_blk}->{cur_blk})"

            # Fallback to Envio HyperSync + DuckDB log aggregation when archive state is unavailable
            hs_rcpt = await query_hypersync_erc20_transfers(
                asset=asset,
                from_block=past_blk,
                to_block=cur_blk,
                watched_address=template.watched_address,
                decimals=dec,
            )
            if hs_rcpt.status == EvidenceStatus.VERIFIED and "watched_net_outflow_tokens" in hs_rcpt.extracted_metrics:
                outflow_s = hs_rcpt.extracted_metrics["watched_net_outflow_tokens"]
                return {"net_outflow_tokens": outflow_s}, hs_rcpt, "Envio HyperSync+DuckDB transfer delta"
            return None, hs_rcpt, hs_rcpt.failure_reason or "Archive RPC & HyperSync unavailable"
        except Exception as exc:
            return None, None, f"Supply flow resolver error: {type(exc).__name__}: {exc}"

    # 5. GovernanceProposalOracle (Live Snapshot GraphQL & Tally GraphQL)
    if isinstance(template, GovernanceProposalOracle):
        if template.platform == "snapshot":
            q = """
            query($id: String!) {
              proposal(id: $id) {
                id
                title
                state
                choices
                scores
                scores_total
                quorum
              }
            }
            """
            resp = await proxy_aware_post(
                "https://hub.snapshot.org/graphql",
                allow_hosts={"hub.snapshot.org"},
                json_body={"query": q, "variables": {"id": template.proposal_id}},
            )
            if resp.status_code != 200 or not isinstance(resp.data, dict):
                return None, None, f"Snapshot HTTP {resp.status_code}"
            prop = (resp.data.get("data") or {}).get("proposal")
            if not isinstance(prop, dict):
                return None, None, f"Snapshot proposal {template.proposal_id} not found"
            raw_state = str(prop.get("state") or "").lower()
            if raw_state != "closed":
                return None, None, f"Snapshot proposal still {raw_state}"
            choices = [str(c) for c in (prop.get("choices") or [])]
            scores = [float(s or 0) for s in (prop.get("scores") or [])]
            quorum = float(prop.get("quorum") or 0)
            total = float(prop.get("scores_total") or sum(scores))
            mapped_state, detail = classify_snapshot_outcome(
                choices=choices,
                scores=scores,
                quorum=quorum,
                scores_total=total,
            )
            if mapped_state is None:
                return None, None, detail
            rid, psha = EvidenceReceipt.make_receipt_id(resp.content, "resolver.py:snapshot_gov", now_iso)
            rcpt = EvidenceReceipt(
                receipt_id=rid,
                canonical_asset=asset,
                verifier_name="resolver.py",
                script_sha256=_SCRIPT_SHA,
                source_id=f"snapshot_proposal:{template.space_or_governor}",
                block_or_bar_ts=now_iso,
                status=EvidenceStatus.VERIFIED,
                raw_payload_sha256=psha,
                extracted_metrics={
                    "proposal_state": mapped_state,
                    "scores_total": str(round(total, 2)),
                    "quorum": str(round(quorum, 2)),
                },
            )
            return {"proposal_state": mapped_state}, rcpt, f"Snapshot closed -> {mapped_state}"

        if template.platform == "tally":
            if not is_sandbox_mode():
                load_local_env()
            tally_key = "" if is_sandbox_mode() else os.getenv("TALLY_API_KEY", "").strip()
            if not tally_key:
                return None, None, "TALLY_API_KEY not configured (fail-closed)"
            tq = """
            query($id: IntID!) {
              proposal(input: {id: $id}) {
                id
                status
              }
            }
            """
            t_resp = await proxy_aware_post(
                "https://api.tally.xyz/query",
                allow_hosts={"api.tally.xyz"},
                headers={"Api-Key": tally_key, "Content-Type": "application/json"},
                json_body={"query": tq, "variables": {"id": template.proposal_id}},
            )
            if t_resp.status_code != 200 or not isinstance(t_resp.data, dict):
                return None, None, f"Tally HTTP {t_resp.status_code}"
            prop = (t_resp.data.get("data") or {}).get("proposal")
            if not isinstance(prop, dict):
                return None, None, f"Tally proposal {template.proposal_id} not found"
            st = str(prop.get("status") or "").upper()
            if st not in {"EXECUTED", "SUCCEEDED", "DEFEATED", "CANCELED", "EXPIRED"}:
                return None, None, f"Tally proposal still active ({st})"
            mapped = "EXECUTED" if st == "EXECUTED" else ("PASSED" if st == "SUCCEEDED" else "DEFEATED")
            rid, psha = EvidenceReceipt.make_receipt_id(t_resp.content, "resolver.py:tally_gov", now_iso)
            rcpt = EvidenceReceipt(
                receipt_id=rid,
                canonical_asset=asset,
                verifier_name="resolver.py",
                script_sha256=_SCRIPT_SHA,
                source_id=f"tally_proposal:{template.space_or_governor}",
                block_or_bar_ts=now_iso,
                status=EvidenceStatus.VERIFIED,
                raw_payload_sha256=psha,
                extracted_metrics={"proposal_state": mapped},
            )
            return {"proposal_state": mapped}, rcpt, f"Tally finalized -> {mapped}"

    # 6. PredictionMarketOracle (Polymarket Gamma AND Kalshi Public v2 — with real EvidenceReceipts!)
    if isinstance(template, PredictionMarketOracle):
        encoded_market_id = quote(template.market_id, safe="")
        if template.venue == "polymarket":
            resp = await proxy_aware_get(
                f"https://gamma-api.polymarket.com/markets/{encoded_market_id}",
                allow_hosts={"gamma-api.polymarket.com"},
            )
            if resp.status_code != 200 or not isinstance(resp.data, dict):
                return None, None, f"Polymarket HTTP {resp.status_code}"
            data = resp.data
            if not data.get("closed"):
                return None, None, "Polymarket market still open"
            outcome_str = str(data.get("outcome") or "").upper()
            if outcome_str not in {"YES", "NO"}:
                prices = data.get("outcomePrices")
                if isinstance(prices, str):
                    try:
                        prices = json.loads(prices)
                    except json.JSONDecodeError:
                        prices = None
                if isinstance(prices, list) and prices:
                    p0 = Decimal(str(prices[0]))
                    if p0 >= Decimal("0.99"):
                        outcome_str = "YES"
                    elif p0 <= Decimal("0.01"):
                        outcome_str = "NO"
                    else:
                        return None, None, f"Polymarket closed without settled final outcome (p0={p0})"
                else:
                    return None, None, "Polymarket closed without explicit settled outcome"
            rid, psha = EvidenceReceipt.make_receipt_id(resp.content, "resolver.py:polymarket", now_iso)
            rcpt = EvidenceReceipt(
                receipt_id=rid,
                canonical_asset=asset,
                verifier_name="resolver.py",
                script_sha256=_SCRIPT_SHA,
                source_id=f"polymarket_gamma:{template.market_id}",
                block_or_bar_ts=now_iso,
                status=EvidenceStatus.VERIFIED,
                raw_payload_sha256=psha,
                extracted_metrics={"resolved_outcome": outcome_str},
            )
            return {"resolved_outcome": outcome_str}, rcpt, f"Polymarket closed -> {outcome_str}"

        if template.venue == "kalshi":
            kalshi_url = f"https://api.elections.kalshi.com/trade-api/v2/markets/{encoded_market_id}"
            resp = await proxy_aware_get(
                kalshi_url,
                allow_hosts={"api.elections.kalshi.com"},
            )
            if resp.status_code == 429:
                await asyncio.sleep(0.6)
                resp = await proxy_aware_get(
                    kalshi_url,
                    allow_hosts={"api.elections.kalshi.com"},
                )
            if resp.status_code != 200 or not isinstance(resp.data, dict):
                return None, None, f"Kalshi HTTP {resp.status_code}"
            mkt = resp.data.get("market") or resp.data
            st = str(mkt.get("status") or "").lower()
            res_raw = str(mkt.get("result") or "").upper()
            if st not in {"settled", "finalized", "determined"} or res_raw not in {"YES", "NO"}:
                return None, None, f"Kalshi market not yet settled (status={st!r}, result={res_raw!r})"
            rid, psha = EvidenceReceipt.make_receipt_id(resp.content, "resolver.py:kalshi", now_iso)
            rcpt = EvidenceReceipt(
                receipt_id=rid,
                canonical_asset=asset,
                verifier_name="resolver.py",
                script_sha256=_SCRIPT_SHA,
                source_id=f"kalshi_v2:{template.market_id}",
                block_or_bar_ts=now_iso,
                status=EvidenceStatus.VERIFIED,
                raw_payload_sha256=psha,
                extracted_metrics={"resolved_outcome": res_raw},
            )
            return {"resolved_outcome": res_raw}, rcpt, f"Kalshi settled -> {res_raw}"

    return None, None, f"Unsupported oracle template: {template.template_id}"


async def resolve_open_predictions(
    *,
    ledger_path: Path,
    vault_dir: Path = Path("crux-vault"),
    dry_run: bool = False,
    shadow_db_path: Path | None = Path(".crux-runtime/shadow_ratchet.db"),
) -> list[ResolutionPreview]:
    """Evaluate due predictions (or preview live state on dry_run) and commit unconditional {0, 1} resolutions."""
    ledger = HashChainLedger(ledger_path)
    commits, resolutions = ledger.list_commits_and_resolutions()
    resolved_map = {(r["contract_id"], r["pred_id"]): int(r["outcome"]) for r in resolutions}
    now = datetime.now(timezone.utc)
    results: list[ResolutionPreview] = []
    shadow_store = ShadowRatchetStore(shadow_db_path) if (shadow_db_path is not None and not dry_run) else None

    for c in commits:
        cid = c["contract_id"]
        slug = c["canonical_asset"]["protocol_slug"]
        for p in c.get("falsifiable_predictions", []):
            pid = p["pred_id"]
            if (cid, pid) in resolved_map:
                if shadow_store is not None:
                    shadow_store.resolve_matching_observations(forecast_key=f"{cid}:{pid}", outcome=resolved_map[(cid, pid)])
                continue
            resolve_dt = datetime.fromisoformat(p["resolve_at_utc"].replace("Z", "+00:00"))
            is_due = resolve_dt <= now
            if not is_due and not dry_run:
                results.append(
                    ResolutionPreview(cid, pid, slug, False, p["resolve_at_utc"], None, None, "Not yet due")
                )
                continue

            try:
                tmpl = _ORACLE_ADAPTER.validate_python(p["oracle_template"])
                obs, rcpt, note = await _fetch_live_observation(tmpl, protocol_slug=slug, vault_dir=vault_dir)
            except Exception as exc:
                results.append(
                    ResolutionPreview(
                        cid, pid, slug, is_due, p["resolve_at_utc"], None, None, f"Resolver error: {type(exc).__name__}: {exc}"
                    )
                )
                continue
            if obs is None or rcpt is None:
                results.append(
                    ResolutionPreview(
                        cid, pid, slug, is_due, p["resolve_at_utc"], None, rcpt.receipt_id if rcpt else None, note
                    )
                )
                continue

            try:
                outcome = evaluate_oracle_template(tmpl, obs)
            except (ValueError, KeyError) as exc:
                results.append(
                    ResolutionPreview(
                        cid,
                        pid,
                        slug,
                        is_due,
                        p["resolve_at_utc"],
                        None,
                        rcpt.receipt_id,
                        f"Fail-closed oracle skip: {exc}",
                    )
                )
                continue
            rid = rcpt.receipt_id
            if is_due and not dry_run:
                rcpt_dir = vault_dir / "protocols" / slug / "receipts"
                rcpt_dir.mkdir(parents=True, exist_ok=True)
                (rcpt_dir / f"{rcpt.receipt_id}.json").write_text(rcpt.model_dump_json(indent=2), encoding="utf-8")
                ledger.commit_resolution(contract_id=cid, pred_id=pid, outcome=outcome, evidence_receipt_id=rid)
                if shadow_store is not None:
                    shadow_store.resolve_matching_observations(forecast_key=f"{cid}:{pid}", outcome=outcome)
            results.append(ResolutionPreview(cid, pid, slug, is_due, p["resolve_at_utc"], outcome, rid, note))

    return results


async def _fetch_live_spot_price_usd(
    symbol: str,
    *,
    hl_prices: dict[str, Decimal],
) -> Decimal | None:
    """Resolve live USD mark/last price for an asset symbol from Hyperliquid or Binance."""
    sym = symbol.strip().upper()
    if sym in hl_prices and hl_prices[sym] > Decimal("0"):
        return hl_prices[sym]
    pair = sym if sym.endswith(("USDT", "USDC")) else f"{sym}USDT"
    try:
        resp = await proxy_aware_get(
            f"https://api.binance.com/api/v3/ticker/price?symbol={pair}",
            allow_hosts={"api.binance.com"},
            timeout_s=10.0,
        )
        if resp.status_code == 200 and isinstance(resp.data, dict) and resp.data.get("price"):
            px = Decimal(str(resp.data["price"]))
            if px > Decimal("0"):
                return px
    except Exception:
        pass
    return None


MAX_OPPORTUNITY_RESOLUTION_LATENESS_HOURS = 48


async def _fetch_hl_window_candles(
    symbol: str,
    *,
    start_dt: datetime,
    end_dt: datetime,
    interval: str = "1h",
) -> list[dict[str, Any]]:
    """Fetch chronological Hyperliquid OHLCV bars over [start_dt, end_dt] for path-dependent grading."""
    start_ms = int(start_dt.timestamp() * 1000)
    end_ms = int(end_dt.timestamp() * 1000)
    if end_ms <= start_ms:
        return []
    try:
        resp = await proxy_aware_post(
            "https://api.hyperliquid.xyz/info",
            allow_hosts={"api.hyperliquid.xyz"},
            json_body={
                "type": "candleSnapshot",
                "req": {
                    "coin": symbol.strip().upper(),
                    "interval": interval,
                    "startTime": start_ms,
                    "endTime": end_ms,
                },
            },
            timeout_s=10.0,
        )
        if resp.status_code == 200 and isinstance(resp.data, list):
            interval_ms = 3_600_000 if interval == "1h" else (900_000 if interval == "15m" else 14_400_000)
            contained: list[dict[str, Any]] = []
            for row in resp.data:
                if not isinstance(row, dict):
                    continue
                raw_t = row.get("t")
                raw_T = row.get("T")
                if raw_t is not None:
                    try:
                        open_ms = int(raw_t)
                        close_ms = int(raw_T) if raw_T is not None else (open_ms + interval_ms)
                    except (ValueError, TypeError):
                        continue
                    if open_ms < start_ms or close_ms > end_ms:
                        continue
                contained.append(row)
            return contained
    except Exception:
        pass
    return []


async def resolve_open_opportunities(
    *,
    ledger_path: Path,
    db_path: Path = Path(".crux-runtime/crux.db"),
    database_url: str | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
    price_overrides: dict[str, Decimal] | None = None,
    candles_overrides: dict[str, list[dict[str, Any]]] | None = None,
    max_lateness_hours: int = MAX_OPPORTUNITY_RESOLUTION_LATENESS_HOURS,
) -> list[dict[str, Any]]:
    """Grade all due locked OpportunitySetups idempotently on execution-realistic path PnL + BTC excess."""
    from ..opportunities.charts import parse_invalidation_price_decimal
    from ..opportunities.universe import fetch_hyperliquid_perp_universe, to_decimal
    from ..storage.factory import get_store

    ref_now = now or datetime.now(timezone.utc)
    now_iso = ref_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    store = get_store(db_path, database_url=database_url)
    ledger = HashChainLedger(ledger_path)

    # Fetch ALL due locked setups oldest-due first (never truncated by a 200-row cap)
    due_rows = store.list_due_locked_opportunities(now=ref_now)
    if not due_rows:
        if not dry_run:
            import warnings

            try:
                all_commits, all_resolutions = ledger.list_opportunity_commits_and_resolutions()
                for leg in compute_engine_leg_attribution(all_commits, all_resolutions):
                    if leg.direction is None:
                        continue
                    store.upsert_engine_leg_policy(
                        engine=leg.engine,
                        direction=leg.direction,
                        source="ledger",
                        mode="SHADOW_ONLY" if leg.quarantined else "LIVE",
                        resolved_n=leg.resolved_calls,
                        avg_exec_return_pct=leg.avg_exec_return_pct,
                        win_rate_pct=leg.exec_win_rate_pct,
                        reason=(
                            f"Auto-quarantined (ledger): avg_exec={leg.avg_exec_return_pct}% across n={leg.resolved_calls}"
                            if leg.quarantined
                            else f"Active (ledger): avg_exec={leg.avg_exec_return_pct}% across n={leg.resolved_calls}"
                        ),
                        updated_at_utc=ref_now,
                    )
            except Exception as exc:
                warnings.warn(f"Engine-leg ledger policy sync failed: {type(exc).__name__}: {exc}", stacklevel=2)
        return []

    # Load existing ledger commits & resolutions upfront (commits anchor immutable locked levels; resolutions enforce idempotency)
    existing_commits, existing_resolutions = ledger.list_opportunity_commits_and_resolutions()
    existing_commit_by_id: dict[str, dict[str, Any]] = {
        str(c["setup_id"]): c for c in existing_commits if "setup_id" in c
    }
    existing_res_by_id: dict[str, dict[str, Any]] = {
        str(r["setup_id"]): r for r in existing_resolutions if "setup_id" in r
    }

    hl_prices: dict[str, Decimal] = dict(price_overrides or {})
    if not hl_prices:
        try:
            all_mkts, _, _, _ = await fetch_hyperliquid_perp_universe(min_day_vol_usd=Decimal("0"))
            for coin, mkt in all_mkts.items():
                hl_prices[coin] = mkt.mark_price_usd
        except Exception:
            pass

    btc_exit = await _fetch_live_spot_price_usd("BTC", hl_prices=hl_prices)

    graded: list[dict[str, Any]] = []
    for row in due_rows:
        sid = str(row.get("setup_id") or "")
        # 1. Idempotency recovery: if already resolved in append-only ledger, reconcile SQLite without re-committing
        if sid in existing_res_by_id:
            prev = existing_res_by_id[sid]
            if not dry_run:
                try:
                    store.mark_opportunity_resolved(
                        setup_id=sid,
                        resolved_at_utc=ref_now,
                        exit_price_usd=Decimal(str(prev["exit_price_usd"])),
                        btc_exit_price_usd=Decimal(str(prev["btc_exit_price_usd"])),
                        raw_return_pct=Decimal(str(prev["raw_return_pct"])),
                        excess_vs_btc_pct=Decimal(str(prev["excess_vs_btc_pct"])),
                        outcome=int(prev["outcome"]),
                        resolution_receipt_id=str(prev["evidence_receipt_id"]),
                        exec_return_pct=Decimal(str(prev["exec_return_pct"])) if prev.get("exec_return_pct") is not None else None,
                        exec_outcome=int(prev["exec_outcome"]) if prev.get("exec_outcome") is not None else None,
                        exit_reason=str(prev["exit_reason"]) if prev.get("exit_reason") is not None else None,
                        fee_bps=Decimal(str(prev["fee_bps"])) if prev.get("fee_bps") is not None else None,
                        funding_pct=Decimal(str(prev["funding_pct"])) if prev.get("funding_pct") is not None else None,
                    )
                except (ValueError, InvalidOperation, KeyError):
                    pass
            continue

        # 2. Per-row validation & over-horizon lateness guard (one bad row never aborts remaining rows)
        try:
            res_dt = datetime.fromisoformat(str(row["resolve_at_utc"]).replace("Z", "+00:00"))
            if res_dt.tzinfo is None:
                res_dt = res_dt.replace(tzinfo=timezone.utc)
            created_dt = datetime.fromisoformat(str(row["created_at_utc"]).replace("Z", "+00:00"))
            if created_dt.tzinfo is None:
                created_dt = created_dt.replace(tzinfo=timezone.utc)
        except (ValueError, KeyError, TypeError):
            continue

        if ref_now - res_dt > timedelta(hours=max_lateness_hours):
            if not dry_run:
                store.mark_opportunity_stale(setup_id=sid, resolved_at_utc=ref_now)
            continue

        if btc_exit is None or btc_exit <= Decimal("0"):
            continue

        entry_raw = row.get("reference_price_usd")
        btc_entry_raw = row.get("btc_benchmark_price_usd")
        if entry_raw is None or btc_entry_raw is None:
            continue
        try:
            entry_px = Decimal(str(entry_raw))
            btc_entry = Decimal(str(btc_entry_raw))
            if entry_px <= Decimal("0") or btc_entry <= Decimal("0"):
                continue
        except (InvalidOperation, ValueError):
            continue

        exit_px = await _fetch_live_spot_price_usd(str(row["asset_symbol"]), hl_prices=hl_prices)
        if exit_px is None or exit_px <= Decimal("0"):
            continue

        try:
            raw_ret, excess_ret, outcome = compute_opportunity_return_metrics(
                direction=str(row["direction"]),
                entry_price_usd=entry_px,
                exit_price_usd=exit_px,
                btc_entry_price_usd=btc_entry,
                btc_exit_price_usd=btc_exit,
            )
        except (ValueError, InvalidOperation):
            continue

        # 3. Path-dependent candle execution grading (prefer immutable OPPORTUNITY_COMMIT ledger levels!)
        sym = str(row["asset_symbol"]).strip().upper()
        locked_commit = existing_commit_by_id.get(sid)
        raw_metrics = (locked_commit.get("metrics") if isinstance(locked_commit, dict) else None) or row.get("metrics")
        metrics_map: dict[str, Any] = raw_metrics if isinstance(raw_metrics, dict) else {}
        raw_inv = (locked_commit.get("invalidation") if isinstance(locked_commit, dict) else None) or row.get("invalidation")
        inv_obj: dict[str, Any] = raw_inv if isinstance(raw_inv, dict) else {}
        inv_cond = str(inv_obj.get("condition") or "")
        stop_str = parse_invalidation_price_decimal(inv_cond, reference_price_usd=entry_px)
        stop_px = to_decimal(stop_str, default=Decimal("0")) if stop_str else None
        if stop_px is not None and stop_px <= Decimal("0"):
            stop_px = None
        tp1_px = to_decimal(metrics_map.get("tp1_price_usd"), default=Decimal("0"))
        tp1_opt = tp1_px if tp1_px > Decimal("0") else None
        tp2_px = to_decimal(metrics_map.get("target_price_usd"), default=Decimal("0"))
        tp2_opt = tp2_px if tp2_px > Decimal("0") else None
        funding_8h = to_decimal(metrics_map.get("hl_funding_8h_bps"), default=Decimal("0"))
        window_end_dt = min(ref_now, res_dt)
        horizon_hours = max(1, int((res_dt - created_dt).total_seconds() // 3600))
        start_ms = int(created_dt.timestamp() * 1000)
        end_ms = int(window_end_dt.timestamp() * 1000)

        candles: list[dict[str, Any]] = []
        if candles_overrides is not None and sym in candles_overrides:
            candles = candles_overrides[sym]
        elif price_overrides is None:
            candles = await _fetch_hl_window_candles(sym, start_dt=created_dt, end_dt=window_end_dt)

        exec_return_val: Decimal | None = None
        exec_outcome_val: int | None = None
        exit_reason_val: str = "UNVERIFIED_NO_CANDLES"
        total_fee_bps_val: Decimal | None = None
        funding_pct_val: Decimal | None = None
        if candles:
            try:
                exec_res = evaluate_candle_path_execution(
                    direction=str(row["direction"]),
                    entry_price_usd=entry_px,
                    candles=candles,
                    stop_price_usd=stop_px,
                    tp1_price_usd=tp1_opt,
                    tp2_price_usd=tp2_opt,
                    fallback_exit_price_usd=exit_px,
                    funding_8h_bps=funding_8h,
                    horizon_hours=horizon_hours,
                    start_ms=start_ms,
                    end_ms=end_ms,
                )
                exec_return_val = exec_res.net_exec_return_pct
                exec_outcome_val = exec_res.exec_outcome
                exit_reason_val = exec_res.exit_reason
                total_fee_bps_val = DEFAULT_ROUNDTRIP_TAKER_FEE_BPS + DEFAULT_ROUNDTRIP_SLIPPAGE_BPS
                funding_pct_val = exec_res.funding_pnl_pct
            except (ValueError, InvalidOperation):
                exit_reason_val = "UNVERIFIED_EXEC_ERROR"

        payload_doc: dict[str, Any] = {
            "setup_id": sid,
            "asset_symbol": row["asset_symbol"],
            "entry_price_usd": str(entry_px),
            "exit_price_usd": str(exit_px),
            "btc_entry_price_usd": str(btc_entry),
            "btc_exit_price_usd": str(btc_exit),
            "raw_return_pct": str(raw_ret),
            "excess_vs_btc_pct": str(excess_ret),
            "outcome": outcome,
            "exit_reason": exit_reason_val,
        }
        if exec_return_val is not None:
            payload_doc["exec_return_pct"] = str(exec_return_val)
        if exec_outcome_val is not None:
            payload_doc["exec_outcome"] = exec_outcome_val
        if total_fee_bps_val is not None:
            payload_doc["fee_bps"] = str(total_fee_bps_val)
        if funding_pct_val is not None:
            payload_doc["funding_pct"] = str(funding_pct_val)
        payload = json.dumps(payload_doc, sort_keys=True).encode("utf-8")
        rid, psha = EvidenceReceipt.make_receipt_id(payload, "resolver.py:opportunity", now_iso)
        rcpt_metrics: dict[str, str] = {
            "entry_price_usd": str(entry_px),
            "exit_price_usd": str(exit_px),
            "btc_entry_price_usd": str(btc_entry),
            "btc_exit_price_usd": str(btc_exit),
            "raw_return_pct": str(raw_ret),
            "excess_vs_btc_pct": str(excess_ret),
            "exit_reason": exit_reason_val,
        }
        if exec_return_val is not None:
            rcpt_metrics["exec_return_pct"] = str(exec_return_val)
        if total_fee_bps_val is not None:
            rcpt_metrics["fee_bps"] = str(total_fee_bps_val)
        if funding_pct_val is not None:
            rcpt_metrics["funding_pct"] = str(funding_pct_val)
        rcpt = EvidenceReceipt(
            receipt_id=rid,
            canonical_asset=_fallback_asset(str(row.get("protocol_slug") or row["asset_symbol"]).lower(), chain_id="perp:hyperliquid"),
            verifier_name="resolver.py",
            script_sha256=_SCRIPT_SHA,
            source_id=f"opportunity_resolution:{row['asset_symbol']}",
            block_or_bar_ts=now_iso,
            status=EvidenceStatus.VERIFIED,
            raw_payload_sha256=psha,
            extracted_metrics=rcpt_metrics,
        )
        if not dry_run:
            store.upsert_receipt(rcpt)
            ledger.commit_opportunity_resolution(
                setup_id=sid,
                primary_engine=str(row["primary_engine"]),
                asset_symbol=str(row["asset_symbol"]),
                direction=str(row["direction"]),
                horizon=str(row["horizon"]),
                entry_price_usd=str(entry_px),
                exit_price_usd=str(exit_px),
                btc_entry_price_usd=str(btc_entry),
                btc_exit_price_usd=str(btc_exit),
                raw_return_pct=str(raw_ret),
                excess_vs_btc_pct=str(excess_ret),
                outcome=outcome,
                evidence_receipt_id=rid,
                exec_return_pct=str(exec_return_val) if exec_return_val is not None else None,
                exec_outcome=exec_outcome_val,
                exit_reason=exit_reason_val,
                fee_bps=str(total_fee_bps_val) if total_fee_bps_val is not None else None,
                funding_pct=str(funding_pct_val) if funding_pct_val is not None else None,
            )
            store.mark_opportunity_resolved(
                setup_id=sid,
                resolved_at_utc=ref_now,
                exit_price_usd=exit_px,
                btc_exit_price_usd=btc_exit,
                raw_return_pct=raw_ret,
                excess_vs_btc_pct=excess_ret,
                outcome=outcome,
                resolution_receipt_id=rid,
                exec_return_pct=exec_return_val,
                exec_outcome=exec_outcome_val,
                exit_reason=exit_reason_val,
                fee_bps=total_fee_bps_val,
                funding_pct=funding_pct_val,
            )
        graded.append(
            {
                "setup_id": sid,
                "asset_symbol": row["asset_symbol"],
                "primary_engine": row["primary_engine"],
                "direction": row["direction"],
                "raw_return_pct": str(raw_ret),
                "excess_vs_btc_pct": str(excess_ret),
                "outcome": outcome,
                "exec_return_pct": str(exec_return_val) if exec_return_val is not None else None,
                "exec_outcome": exec_outcome_val,
                "exit_reason": exit_reason_val,
                "receipt_id": rid,
            }
        )

    # 4. Always reconcile empirical ledger engine-leg quarantine policies on non-dry runs (survives retries/recoveries)
    if not dry_run:
        import warnings

        try:
            all_commits, all_resolutions = ledger.list_opportunity_commits_and_resolutions()
            for leg in compute_engine_leg_attribution(all_commits, all_resolutions):
                if leg.direction is None:
                    continue
                store.upsert_engine_leg_policy(
                    engine=leg.engine,
                    direction=leg.direction,
                    source="ledger",
                    mode="SHADOW_ONLY" if leg.quarantined else "LIVE",
                    resolved_n=leg.resolved_calls,
                    avg_exec_return_pct=leg.avg_exec_return_pct,
                    win_rate_pct=leg.exec_win_rate_pct,
                    reason=(
                        f"Auto-quarantined (ledger): avg_exec={leg.avg_exec_return_pct}% across n={leg.resolved_calls}"
                        if leg.quarantined
                        else f"Active (ledger): avg_exec={leg.avg_exec_return_pct}% across n={leg.resolved_calls}"
                    ),
                    updated_at_utc=ref_now,
                )
        except Exception as exc:
            warnings.warn(f"Engine-leg ledger policy sync failed: {type(exc).__name__}: {exc}", stacklevel=2)
    return graded
