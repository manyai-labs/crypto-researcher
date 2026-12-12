"""$0 Hyperliquid Smart-Money Whale Skew + Funding/OI Squeeze Engine (1-3d Horizon).

Data sources (100% $0 keyless):
- `GET https://stats-data.hyperliquid.xyz/Mainnet/leaderboard` (Top-50 active profitable traders)
- `POST https://api.hyperliquid.xyz/info` (`clearinghouseState` w/ bounded concurrency + 15-min SQLite cache)
- `POST https://api.hyperliquid.xyz/info` (`metaAndAssetCtxs` + `l2Book` +-2% depth liquidity floor >= $150K)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

from ..proxy.clients.markets import fetch_hyperliquid_l2_book
from ..proxy.clients.transport import proxy_aware_get, proxy_aware_post
from ..schemas.opportunity import (
    HorizonBucket,
    InvalidationRule,
    OpportunitySignal,
    SetupDirection,
    SignalEngine,
)
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from ..storage.bitemporal import BiTemporalStore
from ..verifiers.exit_liquidity_audit import compute_plus_minus_2pct_depth
from .universe import (
    DEFAULT_MIN_HL_DAY_VOL_USD,
    DEFAULT_MIN_HL_DEPTH_2PCT_USD,
    HyperliquidPerpMarket,
    RegistryBridge,
    build_venue_links,
    fetch_hyperliquid_perp_universe,
    make_canonical_asset_for_signal,
    to_decimal,
)

_SCRIPT_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest() if Path(__file__).exists() else "0" * 64
_WHALE_CACHE_KEY = "hl_whale_positions_snapshot_v1"
_WHALE_CACHE_TTL_SEC = 900  # 15 minutes


@dataclass(frozen=True)
class WhaleCohortAggregate:
    coin: str
    long_notional_usd: Decimal
    short_notional_usd: Decimal
    net_notional_usd: Decimal
    gross_notional_usd: Decimal
    skew_pct: Decimal
    long_whales: int
    short_whales: int
    total_whales: int


def select_top_active_profitable_traders(
    leaderboard_payload: Any,
    *,
    limit: int = 50,
    min_account_value_usd: Decimal = Decimal("250000"),
    min_week_volume_usd: Decimal = Decimal("1000000"),
) -> list[str]:
    """Select up to `limit` profitable, active Hyperliquid traders by 30d PnL (falling back to allTime PnL)."""
    rows = leaderboard_payload.get("leaderboardRows") if isinstance(leaderboard_payload, dict) else []
    if not isinstance(rows, list):
        return []

    scored: list[tuple[Decimal, Decimal, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        addr = str(row.get("ethAddress") or "").strip().lower()
        if not addr.startswith("0x") or len(addr) != 42:
            continue
        acct_val = to_decimal(row.get("accountValue"))
        if acct_val < min_account_value_usd:
            continue
        win_map: dict[str, dict[str, Any]] = {}
        for item in row.get("windowPerformances") or []:
            if isinstance(item, list) and len(item) == 2 and isinstance(item[1], dict):
                win_map[str(item[0])] = item[1]

        week_vlm = to_decimal((win_map.get("week") or {}).get("vlm"))
        month_pnl = to_decimal((win_map.get("month") or {}).get("pnl"))
        all_pnl = to_decimal((win_map.get("allTime") or {}).get("pnl"))
        if week_vlm < min_week_volume_usd:
            continue
        if month_pnl <= Decimal("0") and all_pnl <= Decimal("0"):
            continue
        primary_pnl = month_pnl if month_pnl > Decimal("0") else (all_pnl / Decimal("10"))
        scored.append((primary_pnl, acct_val, addr))

    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [addr for _, _, addr in scored[:limit]]


def aggregate_whale_positions(states: list[dict[str, Any]]) -> dict[str, WhaleCohortAggregate]:
    """Aggregate open directional perp positions across the top whale cohort using exact Decimal math."""
    buckets: dict[str, dict[str, Any]] = {}
    for st in states:
        positions = st.get("assetPositions") or []
        if not isinstance(positions, list):
            continue
        for item in positions:
            pos = item.get("position") if isinstance(item, dict) else None
            if not isinstance(pos, dict):
                continue
            coin = str(pos.get("coin") or "").strip().upper()
            szi = to_decimal(pos.get("szi"))
            notional = abs(to_decimal(pos.get("positionValue")))
            if not coin or szi == Decimal("0") or notional < Decimal("10000"):
                continue
            b = buckets.setdefault(
                coin,
                {
                    "long_usd": Decimal("0"),
                    "short_usd": Decimal("0"),
                    "long_cnt": 0,
                    "short_cnt": 0,
                },
            )
            if szi > Decimal("0"):
                b["long_usd"] += notional
                b["long_cnt"] += 1
            else:
                b["short_usd"] += notional
                b["short_cnt"] += 1

    out: dict[str, WhaleCohortAggregate] = {}
    for coin, b in buckets.items():
        long_u: Decimal = b["long_usd"].quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        short_u: Decimal = b["short_usd"].quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        gross_u = (long_u + short_u).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        net_u = (long_u - short_u).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        skew = (
            ((net_u / gross_u) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
            if gross_u > Decimal("0")
            else Decimal("0.0")
        )
        out[coin] = WhaleCohortAggregate(
            coin=coin,
            long_notional_usd=long_u,
            short_notional_usd=short_u,
            net_notional_usd=net_u,
            gross_notional_usd=gross_u,
            skew_pct=skew,
            long_whales=int(b["long_cnt"]),
            short_whales=int(b["short_cnt"]),
            total_whales=int(b["long_cnt"]) + int(b["short_cnt"]),
        )
    return out


async def _fetch_whale_clearinghouse_states(
    addresses: list[str],
    *,
    max_concurrency: int = 6,
) -> list[dict[str, Any]]:
    """Fetch `clearinghouseState` across top traders with bounded concurrency and 429 retry."""
    sem = asyncio.Semaphore(max_concurrency)

    async def _one(addr: str) -> dict[str, Any] | None:
        async with sem:
            for attempt in range(2):
                try:
                    resp = await proxy_aware_post(
                        "https://api.hyperliquid.xyz/info",
                        allow_hosts={"api.hyperliquid.xyz"},
                        json_body={"type": "clearinghouseState", "user": addr},
                        timeout_s=12.0,
                    )
                    if resp.status_code == 200 and isinstance(resp.data, dict):
                        return resp.data
                    if resp.status_code == 429 and attempt == 0:
                        await asyncio.sleep(0.7)
                        continue
                    return None
                except Exception:
                    if attempt == 0:
                        await asyncio.sleep(0.3)
                        continue
                    return None
        return None

    results = await asyncio.gather(*(_one(a) for a in addresses), return_exceptions=True)
    return [r for r in results if isinstance(r, dict)]


def _load_cached_whale_aggregates(store: BiTemporalStore | None, *, now: datetime) -> tuple[dict[str, WhaleCohortAggregate], int] | None:
    if store is None:
        return None
    raw = store.get_state(_WHALE_CACHE_KEY)
    if not raw:
        return None
    try:
        doc = json.loads(raw)
        ts = datetime.fromisoformat(str(doc["cached_at_utc"]))
        if now - ts > timedelta(seconds=_WHALE_CACHE_TTL_SEC):
            return None
        aggs: dict[str, WhaleCohortAggregate] = {}
        for coin, item in (doc.get("coins") or {}).items():
            aggs[coin] = WhaleCohortAggregate(
                coin=coin,
                long_notional_usd=to_decimal(item["long_notional_usd"]),
                short_notional_usd=to_decimal(item["short_notional_usd"]),
                net_notional_usd=to_decimal(item["net_notional_usd"]),
                gross_notional_usd=to_decimal(item["gross_notional_usd"]),
                skew_pct=to_decimal(item["skew_pct"]),
                long_whales=int(item["long_whales"]),
                short_whales=int(item["short_whales"]),
                total_whales=int(item["total_whales"]),
            )
        return aggs, int(doc.get("traders_polled", 0))
    except Exception:
        return None


def _save_cached_whale_aggregates(
    store: BiTemporalStore | None,
    aggs: dict[str, WhaleCohortAggregate],
    traders_polled: int,
    *,
    now: datetime,
) -> None:
    if store is None:
        return
    payload = {
        "cached_at_utc": now.isoformat(),
        "traders_polled": traders_polled,
        "coins": {
            coin: {
                "long_notional_usd": str(a.long_notional_usd),
                "short_notional_usd": str(a.short_notional_usd),
                "net_notional_usd": str(a.net_notional_usd),
                "gross_notional_usd": str(a.gross_notional_usd),
                "skew_pct": str(a.skew_pct),
                "long_whales": a.long_whales,
                "short_whales": a.short_whales,
                "total_whales": a.total_whales,
            }
            for coin, a in aggs.items()
        },
    }
    store.set_state(_WHALE_CACHE_KEY, json.dumps(payload, sort_keys=True))


async def _probe_l2_depth_2pct(coin: str) -> Decimal | None:
    try:
        bids, asks, _ = await fetch_hyperliquid_l2_book(coin)
        mid = (bids[0][0] + asks[0][0]) / Decimal("2")
        return compute_plus_minus_2pct_depth(bids, asks, mid_price=mid)
    except Exception:
        return None


def _format_stop_price_decimal(price: Decimal) -> str:
    """Format a Decimal stop/target price cleanly across majors and micro-caps (zero float)."""
    if price >= Decimal("100"):
        q = price.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        return format(q, "f")
    if price >= Decimal("1"):
        q = price.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
        s = format(q, "f").rstrip("0")
        if s.endswith("."):
            return s + "00"
        dec_len = len(s.split(".")[1]) if "." in s else 0
        return s + ("0" * max(0, 2 - dec_len))
    if price >= Decimal("0.01"):
        q = price.quantize(Decimal("0.00001"), rounding=ROUND_HALF_EVEN)
        return format(q, "f").rstrip("0").rstrip(".") or "0"
    q = price.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_EVEN)
    return format(q, "f").rstrip("0").rstrip(".") or "0"


def compute_hl_stop_and_target_decimal(
    *,
    mark_price_usd: Decimal,
    change_24h_pct: Decimal,
    direction: SetupDirection,
) -> tuple[Decimal, Decimal, Decimal]:
    """Compute volatility-scaled stop buffer (6%-12%), invalidation stop, and 2:1 R:R target in Decimal."""
    vol_add = (abs(change_24h_pct) * Decimal("0.5")).quantize(Decimal("0.5"), rounding=ROUND_HALF_EVEN)
    buffer_pct = max(Decimal("6.0"), min(Decimal("12.0"), Decimal("6.0") + vol_add)).quantize(
        Decimal("0.1"), rounding=ROUND_HALF_EVEN
    )
    buf_frac = buffer_pct / Decimal("100")
    if direction == SetupDirection.SHORT:
        stop_px = mark_price_usd * (Decimal("1") + buf_frac)
        target_px = mark_price_usd * (Decimal("1") - (buf_frac * Decimal("2")))
    else:
        stop_px = mark_price_usd * (Decimal("1") - buf_frac)
        target_px = mark_price_usd * (Decimal("1") + (buf_frac * Decimal("2")))
    return buffer_pct, stop_px, target_px


def evaluate_hl_whale_and_squeeze_signals(
    *,
    liquid_markets: list[HyperliquidPerpMarket],
    whale_aggs: dict[str, WhaleCohortAggregate],
    depth_by_coin: dict[str, Decimal],
    bridge: RegistryBridge,
    traders_polled: int,
    min_depth_2pct_usd: Decimal = DEFAULT_MIN_HL_DEPTH_2PCT_USD,
    now: datetime | None = None,
) -> list[OpportunitySignal]:
    """Deterministically score Hyperliquid whale skew + funding/OI squeezes into OpportunitySignals."""
    ref_now = now or datetime.now(timezone.utc)
    now_iso = ref_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    signals: list[OpportunitySignal] = []

    for mkt in liquid_markets:
        # Exclude pure USD stablecoin perps if any appear
        if mkt.coin in {"USDC", "USDT", "DAI", "USDE", "FDUSD"}:
            continue
        depth_2pct = depth_by_coin.get(mkt.coin)
        if depth_2pct is not None and depth_2pct < min_depth_2pct_usd:
            continue

        agg = whale_aggs.get(mkt.coin)
        has_whale = agg is not None and agg.total_whales >= 3 and agg.gross_notional_usd >= Decimal("1000000")
        skew = agg.skew_pct if agg is not None else Decimal("0.0")
        funding = mkt.funding_8h_bps  # positive = longs pay shorts; negative = shorts pay longs
        oi_to_vol = (
            (mkt.open_interest_usd / mkt.day_volume_usd).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
            if mkt.day_volume_usd > Decimal("0")
            else Decimal("0.00")
        )

        # Bullish: strong net long whale skew OR crowded negative funding squeeze
        long_score = Decimal("0")
        if has_whale and skew >= Decimal("35"):
            long_score += min(Decimal("55"), (skew - Decimal("15")) * Decimal("0.75"))
            if agg is not None and agg.net_notional_usd >= Decimal("5000000"):
                long_score += Decimal("12")
            elif agg is not None and agg.net_notional_usd >= Decimal("2000000"):
                long_score += Decimal("6")
        if funding <= Decimal("-1.2"):
            long_score += min(Decimal("38"), abs(funding) * Decimal("10"))
            if oi_to_vol >= Decimal("0.35"):
                long_score += Decimal("8")

        # Bearish: strong net short whale skew OR extreme positive crowded funding
        short_score = Decimal("0")
        if has_whale and skew <= Decimal("-35"):
            short_score += min(Decimal("55"), (abs(skew) - Decimal("15")) * Decimal("0.75"))
            if agg is not None and abs(agg.net_notional_usd) >= Decimal("5000000"):
                short_score += Decimal("12")
            elif agg is not None and abs(agg.net_notional_usd) >= Decimal("2000000"):
                short_score += Decimal("6")
        if funding >= Decimal("3.5"):
            short_score += min(Decimal("38"), (funding - Decimal("1.5")) * Decimal("8"))
            if oi_to_vol >= Decimal("0.35"):
                short_score += Decimal("8")

        best_dir: SetupDirection | None = None
        raw_strength = Decimal("0")
        if long_score >= Decimal("42") and long_score >= short_score:
            best_dir = SetupDirection.LONG
            raw_strength = min(Decimal("100"), long_score).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
        elif short_score >= Decimal("42"):
            best_dir = SetupDirection.SHORT
            raw_strength = min(Decimal("100"), short_score).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)

        if best_dir is None:
            continue

        entry, linkage = bridge.match_hl_coin(mkt.coin)
        slug = entry.slug if entry is not None else None
        display_name = entry.name if entry is not None else f"{mkt.coin} Perp"
        asset = make_canonical_asset_for_signal(entry=entry, fallback_slug=mkt.coin.lower(), chain_id="perp:hyperliquid")

        buffer_pct, stop_px, target_px = compute_hl_stop_and_target_decimal(
            mark_price_usd=mkt.mark_price_usd,
            change_24h_pct=mkt.change_24h_pct,
            direction=best_dir,
        )
        stop_str = _format_stop_price_decimal(stop_px)
        target_str = _format_stop_price_decimal(target_px)

        metrics: dict[str, str] = {
            "hl_coin": mkt.coin,
            "reference_price_usd": str(mkt.mark_price_usd),
            "change_24h_pct": str(mkt.change_24h_pct),
            "hl_day_volume_usd": str(mkt.day_volume_usd),
            "hl_open_interest_usd": str(mkt.open_interest_usd),
            "hl_funding_8h_bps": str(funding),
            "hl_oi_to_vol_ratio": str(oi_to_vol),
            "traders_polled": str(traders_polled),
            "invalidation_buffer_pct": str(buffer_pct),
            "invalidation_stop_price_usd": stop_str,
            "target_price_usd": target_str,
            "funding_norm_threshold_bps": "1.0",
            "whale_flip_threshold_pct": "0",
        }
        if depth_2pct is not None:
            metrics["hl_depth_2pct_usd"] = str(depth_2pct)
        if agg is not None:
            metrics["whale_net_notional_usd"] = str(agg.net_notional_usd)
            metrics["whale_net_notional_abs_usd"] = str(abs(agg.net_notional_usd))
            metrics["whale_gross_notional_usd"] = str(agg.gross_notional_usd)
            metrics["whale_skew_pct"] = str(agg.skew_pct)
            metrics["whale_skew_abs_pct"] = str(abs(agg.skew_pct))
            metrics["whale_long_count"] = str(agg.long_whales)
            metrics["whale_short_count"] = str(agg.short_whales)

        payload_bytes = json.dumps({"coin": mkt.coin, "metrics": metrics}, sort_keys=True).encode("utf-8")
        rid, psha = EvidenceReceipt.make_receipt_id(payload_bytes, "hl_whales.py", now_iso)
        rcpt = EvidenceReceipt(
            receipt_id=rid,
            canonical_asset=asset,
            verifier_name="hl_whales.py",
            script_sha256=_SCRIPT_SHA,
            source_id=f"hyperliquid_whales:{mkt.coin}",
            block_or_bar_ts=now_iso,
            status=EvidenceStatus.VERIFIED,
            freshness_ttl_sec=1800,
            raw_payload_sha256=psha,
            extracted_metrics=metrics,
        )

        if best_dir == SetupDirection.LONG:
            whale_txt = (
                f"Top HL whales {agg.skew_pct}% net long (${agg.net_notional_usd:,.0f} across {agg.total_whales} traders)"
                if has_whale and agg is not None
                else "Short-squeeze funding setup"
            )
            summary = f"{whale_txt}; 8h funding {funding} bps, OI ${mkt.open_interest_usd:,.0f}, 24h vol ${mkt.day_volume_usd:,.0f} [{rid}]."
            invalidation = InvalidationRule(
                condition=f"Invalidated if {mkt.coin} closes below ${stop_str} ({buffer_pct}% stop) or top-whale net skew flips below 0%",
                metric="invalidation_stop_price_usd",
                threshold_value=f"< ${stop_str}",
                horizon_days=3,
            )
        else:
            whale_txt = (
                f"Top HL whales {abs(agg.skew_pct)}% net short (${abs(agg.net_notional_usd):,.0f} across {agg.total_whales} traders)"
                if has_whale and agg is not None
                else "Overcrowded long funding setup"
            )
            summary = f"{whale_txt}; 8h funding {funding} bps, OI ${mkt.open_interest_usd:,.0f}, 24h vol ${mkt.day_volume_usd:,.0f} [{rid}]."
            short_clause = (
                "or 8h funding normalizes below +1.0 bps"
                if funding >= Decimal("3.5")
                else "or top-whale net skew flips above 0%"
            )
            invalidation = InvalidationRule(
                condition=f"Invalidated if {mkt.coin} closes above ${stop_str} ({buffer_pct}% stop) {short_clause}",
                metric="invalidation_stop_price_usd",
                threshold_value=f"> ${stop_str}",
                horizon_days=3,
            )

        sig_id = f"SIG-HL-{hashlib.sha256(f'{mkt.coin}:{best_dir.value}:{rid}'.encode()).hexdigest()[:10]}"
        signals.append(
            OpportunitySignal(
                signal_id=sig_id,
                engine=SignalEngine.HL_WHALES,
                asset_symbol=mkt.coin,
                protocol_slug=slug,
                display_name=display_name,
                linkage_status=linkage,
                direction=best_dir,
                horizon=HorizonBucket.SQUEEZE_3D,
                raw_strength=raw_strength,
                reference_price_usd=mkt.mark_price_usd,
                day_volume_usd=mkt.day_volume_usd,
                depth_2pct_usd=depth_2pct,
                summary=summary,
                metrics=metrics,
                receipt=rcpt,
                invalidation=invalidation,
                venue_links=build_venue_links(hl_coin=mkt.coin, entry=entry),
                observed_at_utc=ref_now,
            )
        )

    signals.sort(key=lambda s: s.raw_strength, reverse=True)
    return signals


async def scan_hyperliquid_whales(
    *,
    bridge: RegistryBridge,
    store: BiTemporalStore | None = None,
    liquid_markets: list[HyperliquidPerpMarket] | None = None,
    top_n_traders: int = 50,
    min_day_vol_usd: Decimal = DEFAULT_MIN_HL_DAY_VOL_USD,
    min_depth_2pct_usd: Decimal = DEFAULT_MIN_HL_DEPTH_2PCT_USD,
    use_cache: bool = True,
) -> tuple[list[OpportunitySignal], dict[str, Any]]:
    """Run live $0 Hyperliquid Top-50 whale + funding/OI squeeze scan with L2 depth verification."""
    now = datetime.now(timezone.utc)
    if liquid_markets is None:
        _, liquid_markets, _, _ = await fetch_hyperliquid_perp_universe(min_day_vol_usd=min_day_vol_usd)

    cached = _load_cached_whale_aggregates(store, now=now) if use_cache else None
    cache_hit = cached is not None
    if cached is not None:
        whale_aggs, traders_polled = cached
    else:
        lb_resp = await proxy_aware_get(
            "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard",
            allow_hosts={"stats-data.hyperliquid.xyz"},
            timeout_s=20.0,
        )
        if lb_resp.status_code != 200 or not isinstance(lb_resp.data, dict):
            whale_aggs = {}
            traders_polled = 0
        else:
            addrs = select_top_active_profitable_traders(lb_resp.data, limit=top_n_traders)
            states = await _fetch_whale_clearinghouse_states(addrs, max_concurrency=6)
            traders_polled = len(states)
            whale_aggs = aggregate_whale_positions(states)
            if whale_aggs:
                _save_cached_whale_aggregates(store, whale_aggs, traders_polled, now=now)

    # First pass without L2 depth to identify top candidate coins, then probe live L2 depth on candidates only
    prelim = evaluate_hl_whale_and_squeeze_signals(
        liquid_markets=liquid_markets,
        whale_aggs=whale_aggs,
        depth_by_coin={},
        bridge=bridge,
        traders_polled=traders_polled,
        min_depth_2pct_usd=min_depth_2pct_usd,
        now=now,
    )
    candidate_coins = [s.asset_symbol for s in prelim[:18]]
    depth_by_coin: dict[str, Decimal] = {}
    if candidate_coins:
        sem = asyncio.Semaphore(6)

        async def _probe(c: str) -> tuple[str, Decimal | None]:
            async with sem:
                return c, await _probe_l2_depth_2pct(c)

        probed = await asyncio.gather(*(_probe(c) for c in candidate_coins), return_exceptions=True)
        for item in probed:
            if isinstance(item, tuple) and item[1] is not None:
                depth_by_coin[item[0]] = item[1]

    final_signals = evaluate_hl_whale_and_squeeze_signals(
        liquid_markets=liquid_markets,
        whale_aggs=whale_aggs,
        depth_by_coin=depth_by_coin,
        bridge=bridge,
        traders_polled=traders_polled,
        min_depth_2pct_usd=min_depth_2pct_usd,
        now=now,
    )
    meta = {
        "liquid_perps_scanned": len(liquid_markets),
        "traders_polled": traders_polled,
        "whale_coins_tracked": len(whale_aggs),
        "l2_books_verified": len(depth_by_coin),
        "cache_hit": cache_hit,
    }
    return final_signals, meta
