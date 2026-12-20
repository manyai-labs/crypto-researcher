"""Live $0 Token Unlock & Supply Cliff Scanner (DefiLlama Emissions Dataset).

Hard Invariants:
- 100% Decimal arithmetic (ZERO float calls).
- Exact slug resolution only (never fuzzy-matches colliding tickers).
- Every unlock warning emits a SHA-256 verified EvidenceReceipt for clickable Proof Drawer inspection.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

from ..proxy.clients.transport import proxy_aware_get
from ..registry import ProtocolEntry
from ..schemas.opportunity import SetupDirection
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from ..storage.factory import CruxStore
from .universe import make_canonical_asset_for_signal, to_decimal

_SCRIPT_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest() if Path(__file__).exists() else "0" * 64

_EMISSIONS_BASE = "https://defillama-datasets.llama.fi/emissions"

# Exact curated symbol -> DefiLlama emissions slug map (fail-closed; no fuzzy guessing)
_EXACT_SYMBOL_EMISSIONS_SLUGS: dict[str, str] = {
    "ARB": "arbitrum",
    "OP": "optimism",
    "HYPE": "hyperliquid",
    "ENA": "ethena",
    "ONDO": "ondo-finance",
    "PYTH": "pyth",
    "W": "wormhole",
    "JUP": "jupiter",
    "JTO": "jito",
    "AAVE": "aave",
    "UNI": "uniswap",
    "LDO": "lido",
    "PENDLE": "pendle",
    "EIGEN": "eigenlayer",
    "DYDX": "dydx",
    "BLUR": "blur",
    "MOVE": "movement",
    "MORPHO": "morpho",
    "AERO": "aerodrome",
    "GMX": "gmx",
    "SNX": "synthetix",
    "CRV": "curve-finance",
    "CVX": "convex-finance",
    "SUI": "sui",
    "APT": "aptos",
    "TIA": "celestia",
    "SEI": "sei",
    "STRK": "starknet",
    "ZK": "zksync",
    "WLD": "worldcoin",
    "IMX": "immutable",
    "AXS": "axie-infinity",
    "APE": "apecoin",
    "AVAX": "avalanche",
    "SOL": "solana",
    "PUMP": "pump",
}

_INSIDER_CATEGORIES: frozenset[str] = frozenset(
    {
        "insiders",
        "privatesale",
        "private_sale",
        "team",
        "investors",
        "founders",
        "advisors",
        "core contributors",
        "seed",
        "early contributors",
    }
)


@dataclass(frozen=True)
class UnlockCliffSummary:
    emissions_slug: str
    next_unlock_utc: str | None
    days_until_next: int | None
    tokens_30d: Decimal
    insider_tokens_30d: Decimal
    unlock_usd_30d: Decimal | None
    unlock_pct_supply_30d: Decimal | None
    event_count_30d: int
    next_category: str | None
    severity: str  # HIGH_CLIFF | MODERATE_CLIFF | LOW | NONE
    warning_text: str | None


def resolve_emissions_slug_candidates(
    *,
    asset_symbol: str,
    entry: ProtocolEntry | None = None,
    dynamic_slug: str | None = None,
    dynamic_slugs: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Return ordered exact DefiLlama emissions slug candidates (fail-closed)."""
    candidates: list[str] = []
    sym = asset_symbol.strip().upper()
    if sym in _EXACT_SYMBOL_EMISSIONS_SLUGS:
        candidates.append(_EXACT_SYMBOL_EMISSIONS_SLUGS[sym])
    if entry is not None:
        if entry.defillama_slug:
            candidates.append(entry.defillama_slug.strip().lower())
        candidates.append(entry.slug.strip().lower())
    if dynamic_slug and dynamic_slug.strip():
        candidates.append(dynamic_slug.strip().lower())
    if dynamic_slugs:
        for ds in dynamic_slugs:
            if isinstance(ds, str) and ds.strip():
                candidates.append(ds.strip().lower())
    return list(dict.fromkeys(c for c in candidates if c))


def _is_insider_event(ev: dict[str, Any]) -> bool:
    cat = str(ev.get("category") or "").strip().lower()
    desc = str(ev.get("description") or "").strip().lower()
    if cat in _INSIDER_CATEGORIES:
        return True
    return any(tok in desc for tok in ("team", "investor", "insider", "advisor", "contributor", "founder", "private"))


def parse_upcoming_unlock_cliffs(
    *,
    emissions_slug: str,
    payload: dict[str, Any],
    reference_price_usd: Decimal | None = None,
    window_days: int = 30,
    now: datetime | None = None,
) -> UnlockCliffSummary:
    """Parse scheduled future unlock cliffs in the next `window_days` using strict Decimal math."""
    ref_now = now or datetime.now(timezone.utc)
    now_ts = int(ref_now.timestamp())
    cutoff_ts = int((ref_now + timedelta(days=window_days)).timestamp())

    raw_meta = payload.get("metadata")
    metadata: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    raw_supply = payload.get("supplyMetrics")
    supply_metrics: dict[str, Any] = raw_supply if isinstance(raw_supply, dict) else {}

    # Prefer adjustedSupply / maxSupply / metadata.total for supply denominator
    supply_denom = Decimal("0")
    for raw_sup in (
        supply_metrics.get("adjustedSupply"),
        supply_metrics.get("maxSupply"),
        metadata.get("total"),
        metadata.get("overrideMaxSupply"),
    ):
        cand = to_decimal(raw_sup)
        if cand > Decimal("0"):
            supply_denom = cand
            break

    raw_events_val = metadata.get("events")
    raw_events: list[Any] = raw_events_val if isinstance(raw_events_val, list) else []
    upcoming: list[tuple[int, Decimal, bool, str]] = []
    for ev in raw_events:
        if not isinstance(ev, dict):
            continue
        ts = int(to_decimal(ev.get("timestamp")))
        if ts <= now_ts or ts > cutoff_ts:
            continue
        no_tokens_raw = ev.get("noOfTokens")
        tok_sum = Decimal("0")
        if isinstance(no_tokens_raw, list):
            for x in no_tokens_raw:
                tok_sum += to_decimal(x)
        else:
            tok_sum = to_decimal(no_tokens_raw)
        if tok_sum <= Decimal("0"):
            continue
        is_insider = _is_insider_event(ev)
        cat_label = str(ev.get("category") or ("insiders" if is_insider else "scheduled")).strip()
        upcoming.append((ts, tok_sum, is_insider, cat_label))

    if not upcoming:
        return UnlockCliffSummary(
            emissions_slug=emissions_slug,
            next_unlock_utc=None,
            days_until_next=None,
            tokens_30d=Decimal("0"),
            insider_tokens_30d=Decimal("0"),
            unlock_usd_30d=None,
            unlock_pct_supply_30d=None,
            event_count_30d=0,
            next_category=None,
            severity="NONE",
            warning_text=None,
        )

    upcoming.sort(key=lambda item: item[0])
    next_ts = upcoming[0][0]
    next_dt = datetime.fromtimestamp(next_ts, tz=timezone.utc)
    days_until = max(1, (next_ts - now_ts + 86399) // 86400)
    next_cat = upcoming[0][3]

    tokens_30d = sum((u[1] for u in upcoming), Decimal("0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    insider_30d = sum((u[1] for u in upcoming if u[2]), Decimal("0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    unlock_usd = (
        (tokens_30d * reference_price_usd).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)
        if reference_price_usd is not None and reference_price_usd > Decimal("0")
        else None
    )
    insider_usd = (
        (insider_30d * reference_price_usd).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)
        if reference_price_usd is not None and reference_price_usd > Decimal("0")
        else None
    )
    pct_supply = (
        ((tokens_30d / supply_denom) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        if supply_denom > Decimal("0")
        else None
    )

    # Classify severity deterministically
    high_pct = pct_supply is not None and pct_supply >= Decimal("2.00") and days_until <= 14
    high_usd = insider_usd is not None and insider_usd >= Decimal("15000000") and days_until <= 14
    mod_pct = pct_supply is not None and pct_supply >= Decimal("0.75")
    mod_usd = unlock_usd is not None and unlock_usd >= Decimal("5000000")

    if high_pct or high_usd:
        severity = "HIGH_CLIFF"
    elif mod_pct or mod_usd:
        severity = "MODERATE_CLIFF"
    else:
        severity = "LOW"

    warning_text: str | None = None
    if severity in {"HIGH_CLIFF", "MODERATE_CLIFF"}:
        parts: list[str] = [f"{tokens_30d:,.0f} tokens"]
        if unlock_usd is not None:
            if unlock_usd >= Decimal("1000000"):
                usd_m = (unlock_usd / Decimal("1000000")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
                parts.append(f"~${usd_m}M")
            else:
                parts.append(f"~${unlock_usd:,.0f}")
        if pct_supply is not None:
            parts.append(f"{pct_supply}% supply")
        insider_note = " (incl. team/investors)" if insider_30d > Decimal("0") else ""
        prefix = "MAJOR UNLOCK CLIFF" if severity == "HIGH_CLIFF" else "Upcoming unlock"
        warning_text = (
            f"{prefix} in {days_until}d ({next_dt.strftime('%Y-%m-%d')}): "
            f"{' · '.join(parts)} over next 30d{insider_note}"
        )

    return UnlockCliffSummary(
        emissions_slug=emissions_slug,
        next_unlock_utc=next_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        days_until_next=days_until,
        tokens_30d=tokens_30d,
        insider_tokens_30d=insider_30d,
        unlock_usd_30d=unlock_usd,
        unlock_pct_supply_30d=pct_supply,
        event_count_30d=len(upcoming),
        next_category=next_cat,
        severity=severity,
        warning_text=warning_text,
    )


def compute_unlock_score_adjustment(
    *,
    summary: UnlockCliffSummary,
    direction: SetupDirection,
) -> tuple[Decimal, str | None]:
    """Return `(score_delta, trap_label_or_none)` in exact Decimal for an unlock cliff."""
    if summary.severity == "HIGH_CLIFF":
        trap = (
            f"unlock_cliff_{summary.days_until_next}d_{summary.unlock_pct_supply_30d}pct"
            if summary.unlock_pct_supply_30d is not None
            else f"unlock_cliff_{summary.days_until_next}d"
        )
        if direction == SetupDirection.SHORT:
            return Decimal("4.0"), trap
        return Decimal("-8.0"), trap
    if summary.severity == "MODERATE_CLIFF":
        trap = (
            f"upcoming_unlock_{summary.days_until_next}d_{summary.unlock_pct_supply_30d}pct"
            if summary.unlock_pct_supply_30d is not None
            else f"upcoming_unlock_{summary.days_until_next}d"
        )
        if direction == SetupDirection.SHORT:
            return Decimal("2.0"), trap
        return Decimal("-4.0"), trap
    return Decimal("0.0"), None


def _prune_emissions_payload_for_cache(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep only the metadata/supplyMetrics fields needed by `parse_upcoming_unlock_cliffs`."""
    raw_meta = payload.get("metadata")
    meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    raw_supply = payload.get("supplyMetrics")
    supply: dict[str, Any] = raw_supply if isinstance(raw_supply, dict) else {}
    return {
        "metadata": {
            "events": meta.get("events") if isinstance(meta.get("events"), list) else [],
            "total": meta.get("total"),
            "overrideMaxSupply": meta.get("overrideMaxSupply"),
        },
        "supplyMetrics": {
            "adjustedSupply": supply.get("adjustedSupply"),
            "maxSupply": supply.get("maxSupply"),
        },
    }


async def fetch_unlock_cliff_for_asset(
    *,
    asset_symbol: str,
    entry: ProtocolEntry | None = None,
    dynamic_slug: str | None = None,
    dynamic_slugs: list[str] | tuple[str, ...] | None = None,
    reference_price_usd: Decimal | None = None,
    window_days: int = 30,
    now: datetime | None = None,
    store: CruxStore | None = None,
    cache_ttl_sec: int = 21600,
) -> tuple[UnlockCliffSummary | None, EvidenceReceipt | None]:
    """Fetch upcoming 30-day unlock cliff schedule from DefiLlama emissions dataset ($0) with 6h DB cache."""
    candidates = resolve_emissions_slug_candidates(
        asset_symbol=asset_symbol,
        entry=entry,
        dynamic_slug=dynamic_slug,
        dynamic_slugs=dynamic_slugs,
    )
    if not candidates:
        return None, None

    ref_now = now or datetime.now(timezone.utc)
    cache_key = f"unlock_cliff_cache_v1:{asset_symbol.strip().upper()}"
    payload: dict[str, Any] | None = None
    matched_slug: str | None = None
    cache_hit = False

    if store is not None and cache_ttl_sec > 0:
        try:
            raw_cached = store.get_state(cache_key)
            if raw_cached:
                cached_obj = json.loads(raw_cached)
                fetched_raw = str(cached_obj.get("fetched_at_utc") or "")
                fetched_dt = datetime.fromisoformat(fetched_raw.replace("Z", "+00:00"))
                if fetched_dt.tzinfo is None:
                    fetched_dt = fetched_dt.replace(tzinfo=timezone.utc)
                age_sec = (ref_now - fetched_dt).total_seconds()
                if 0 <= age_sec <= cache_ttl_sec and cached_obj.get("candidates") == candidates:
                    cache_hit = True
                    cached_slug = cached_obj.get("matched_slug")
                    cached_payload = cached_obj.get("payload")
                    if cached_slug is None:
                        return None, None
                    if isinstance(cached_slug, str) and isinstance(cached_payload, dict):
                        matched_slug = cached_slug
                        payload = cached_payload
                    else:
                        cache_hit = False
        except Exception:
            cache_hit = False

    if not cache_hit:
        all_confirmed_not_found = True
        for cand in candidates:
            url = f"{_EMISSIONS_BASE}/{cand}"
            try:
                resp = await proxy_aware_get(
                    url,
                    allow_hosts={"defillama-datasets.llama.fi"},
                    timeout_s=10.0,
                )
                if resp.status_code == 200 and isinstance(resp.data, dict) and (
                    "metadata" in resp.data or "documentedData" in resp.data
                ):
                    payload = resp.data
                    matched_slug = cand
                    break
                if resp.status_code not in {404, 410}:
                    all_confirmed_not_found = False
            except Exception:
                all_confirmed_not_found = False
                continue

        if store is not None and cache_ttl_sec > 0:
            if payload is not None and matched_slug is not None:
                try:
                    store.set_state(
                        cache_key,
                        json.dumps(
                            {
                                "fetched_at_utc": ref_now.isoformat(),
                                "candidates": candidates,
                                "matched_slug": matched_slug,
                                "payload": _prune_emissions_payload_for_cache(payload),
                            },
                            separators=(",", ":"),
                        ),
                    )
                except Exception:
                    pass
            elif all_confirmed_not_found:
                try:
                    store.set_state(
                        cache_key,
                        json.dumps(
                            {
                                "fetched_at_utc": ref_now.isoformat(),
                                "candidates": candidates,
                                "matched_slug": None,
                                "payload": None,
                            },
                            separators=(",", ":"),
                        ),
                    )
                except Exception:
                    pass

    if payload is None or matched_slug is None:
        return None, None

    summary = parse_upcoming_unlock_cliffs(
        emissions_slug=matched_slug,
        payload=payload,
        reference_price_usd=reference_price_usd,
        window_days=window_days,
        now=ref_now,
    )
    now_iso = ref_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    metrics: dict[str, str] = {
        "unlock_emissions_slug": summary.emissions_slug,
        "unlock_severity": summary.severity,
        "unlock_events_30d": str(summary.event_count_30d),
        "unlock_tokens_30d": str(summary.tokens_30d),
        "unlock_insider_tokens_30d": str(summary.insider_tokens_30d),
    }
    if summary.days_until_next is not None:
        metrics["unlock_days_until_next"] = str(summary.days_until_next)
    if summary.next_unlock_utc is not None:
        metrics["unlock_next_utc"] = summary.next_unlock_utc
    if summary.unlock_usd_30d is not None:
        metrics["unlock_usd_30d"] = str(summary.unlock_usd_30d)
    if summary.unlock_pct_supply_30d is not None:
        metrics["unlock_pct_supply_30d"] = str(summary.unlock_pct_supply_30d)

    raw_bytes = json.dumps({"slug": matched_slug, "metrics": metrics}, sort_keys=True).encode("utf-8")
    rid, psha = EvidenceReceipt.make_receipt_id(raw_bytes, "unlocks.py", now_iso)
    canonical = make_canonical_asset_for_signal(
        entry=entry,
        fallback_slug=matched_slug,
        chain_id=entry.chain_id if entry is not None else "perp:hyperliquid",
    )
    rcpt = EvidenceReceipt(
        receipt_id=rid,
        canonical_asset=canonical,
        verifier_name="unlocks.py",
        script_sha256=_SCRIPT_SHA,
        source_id=f"defillama_emissions:{matched_slug}",
        block_or_bar_ts=now_iso,
        status=EvidenceStatus.VERIFIED,
        freshness_ttl_sec=21600,
        raw_payload_sha256=psha,
        extracted_metrics=metrics,
    )
    return summary, rcpt
