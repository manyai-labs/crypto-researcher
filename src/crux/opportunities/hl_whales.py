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
from ..storage.factory import CruxStore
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
_WHALE_CACHE_KEY = "hl_whale_positions_snapshot_v2"
_WHALE_CACHE_SCHEMA_VERSION = 2
_WHALE_CACHE_TTL_SEC = 900  # 15 minutes


@dataclass(frozen=True)
class WhaleWalletProfile:
    wallet_address: str
    archetype: str  # DIRECTIONAL | MM_HEDGED | FUNDING_ARB
    gross_notional_usd: Decimal
    net_notional_usd: Decimal
    symmetry_ratio: Decimal
    coins_count: int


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
    excluded_mm_count: int = 0
    excluded_mm_notional_usd: Decimal = Decimal("0.00")


def classify_whale_wallet(
    state: dict[str, Any],
    *,
    wallet_address: str = "",
) -> WhaleWalletProfile:
    """Classify a Hyperliquid whale account into DIRECTIONAL vs MM_HEDGED / FUNDING_ARB (CRUX-27)."""
    positions = state.get("assetPositions") or []
    gross_total = Decimal("0")
    net_total = Decimal("0")
    long_coins = 0
    short_coins = 0
    coins_seen = 0
    if isinstance(positions, list):
        for item in positions:
            pos = item.get("position") if isinstance(item, dict) else None
            if not isinstance(pos, dict):
                continue
            szi = to_decimal(pos.get("szi"))
            notional = abs(to_decimal(pos.get("positionValue")))
            if szi == Decimal("0") or notional < Decimal("10000"):
                continue
            coins_seen += 1
            gross_total += notional
            if szi > Decimal("0"):
                net_total += notional
                long_coins += 1
            else:
                net_total -= notional
                short_coins += 1

    sym_ratio = (
        (abs(net_total) / gross_total).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
        if gross_total > Decimal("0")
        else Decimal("1.0000")
    )
    if coins_seen >= 4 and sym_ratio < Decimal("0.25"):
        archetype = "MM_HEDGED"
    elif coins_seen >= 2 and long_coins >= 1 and short_coins >= 1 and sym_ratio < Decimal("0.18"):
        archetype = "FUNDING_ARB"
    else:
        archetype = "DIRECTIONAL"

    return WhaleWalletProfile(
        wallet_address=wallet_address.lower(),
        archetype=archetype,
        gross_notional_usd=gross_total.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN),
        net_notional_usd=net_total.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN),
        symmetry_ratio=sym_ratio,
        coins_count=coins_seen,
    )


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


def aggregate_whale_positions_with_profiles(
    states: list[dict[str, Any]],
    *,
    addresses: list[str] | None = None,
) -> tuple[dict[str, WhaleCohortAggregate], list[WhaleWalletProfile]]:
    """Aggregate open directional perp positions strictly from DIRECTIONAL traders (excluding MM/arb hedges)."""
    buckets: dict[str, dict[str, Any]] = {}
    profiles: list[WhaleWalletProfile] = []

    for idx, st in enumerate(states):
        attached_user = str(st.get("user") or "").strip()
        addr = (
            attached_user
            if attached_user
            else (
                addresses[idx]
                if (addresses is not None and idx < len(addresses))
                else f"wallet-{idx}"
            )
        )
        prof = classify_whale_wallet(st, wallet_address=addr)
        profiles.append(prof)
        is_excluded_mm = prof.archetype != "DIRECTIONAL"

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
                    "mm_cnt": 0,
                    "mm_usd": Decimal("0"),
                },
            )
            if is_excluded_mm:
                b["mm_cnt"] += 1
                b["mm_usd"] += notional
                continue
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
        mm_u: Decimal = b["mm_usd"].quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        if gross_u == Decimal("0") and b["mm_cnt"] == 0:
            continue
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
            excluded_mm_count=int(b["mm_cnt"]),
            excluded_mm_notional_usd=mm_u,
        )
    return out, profiles


def aggregate_whale_positions(states: list[dict[str, Any]]) -> dict[str, WhaleCohortAggregate]:
    """Aggregate open directional perp positions across the top whale cohort using exact Decimal math."""
    aggs, _ = aggregate_whale_positions_with_profiles(states)
    return aggs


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
    out_states: list[dict[str, Any]] = []
    for addr, r in zip(addresses, results, strict=False):
        if isinstance(r, dict):
            item = dict(r)
            item["user"] = addr
            out_states.append(item)
    return out_states


def _load_cached_whale_aggregates(
    store: CruxStore | None, *, now: datetime
) -> tuple[dict[str, WhaleCohortAggregate], int, int] | None:
    if store is None:
        return None
    raw = store.get_state(_WHALE_CACHE_KEY)
    if not raw:
        return None
    try:
        doc = json.loads(raw)
        if int(doc.get("schema_version", 0)) != _WHALE_CACHE_SCHEMA_VERSION:
            return None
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
                excluded_mm_count=int(item.get("excluded_mm_count", 0)),
                excluded_mm_notional_usd=to_decimal(item.get("excluded_mm_notional_usd")),
            )
        return aggs, int(doc.get("traders_polled", 0)), int(doc.get("mm_excluded_wallets", 0))
    except Exception:
        return None


def _save_cached_whale_aggregates(
    store: CruxStore | None,
    aggs: dict[str, WhaleCohortAggregate],
    traders_polled: int,
    *,
    mm_excluded_wallets: int = 0,
    now: datetime,
) -> None:
    if store is None:
        return
    payload = {
        "schema_version": _WHALE_CACHE_SCHEMA_VERSION,
        "cached_at_utc": now.isoformat(),
        "traders_polled": traders_polled,
        "mm_excluded_wallets": mm_excluded_wallets,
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
                "excluded_mm_count": a.excluded_mm_count,
                "excluded_mm_notional_usd": str(a.excluded_mm_notional_usd),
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


def compute_atr_pct_from_candles(candles: list[dict[str, Any]], *, period: int = 14) -> Decimal | None:
    """Compute exact Decimal ATR% (Average True Range / latest close * 100) from chronological OHLCV bars."""
    if len(candles) < 3:
        return None
    trs: list[Decimal] = []
    prev_close: Decimal | None = None
    last_close = Decimal("0")
    for bar in candles:
        if not isinstance(bar, dict):
            continue
        hi = to_decimal(bar.get("h"))
        lo = to_decimal(bar.get("l"))
        cl = to_decimal(bar.get("c"))
        if hi <= Decimal("0") or lo <= Decimal("0") or cl <= Decimal("0"):
            continue
        if prev_close is None:
            tr = hi - lo
        else:
            tr = max(hi - lo, abs(hi - prev_close), abs(lo - prev_close))
        trs.append(tr)
        prev_close = cl
        last_close = cl
    if not trs or last_close <= Decimal("0"):
        return None
    window = trs[-period:] if len(trs) >= period else trs
    avg_tr = sum(window, Decimal("0")) / Decimal(len(window))
    return ((avg_tr / last_close) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def classify_btc_macro_regime(
    *,
    btc_candles_4h: list[dict[str, Any]] | None = None,
    btc_change_24h_pct: Decimal | None = None,
) -> str:
    """Classify BTC macro trend into RISK_ON_BULL | RISK_OFF_BEAR | CHOP_NEUTRAL (100% Decimal)."""
    from .charts import compute_candle_indicators_decimal

    chg = btc_change_24h_pct if btc_change_24h_pct is not None else Decimal("0")
    ema_bull = False
    ema_bear = False
    if btc_candles_4h and len(btc_candles_4h) >= 50:
        ind = compute_candle_indicators_decimal(btc_candles_4h, has_volume=False)
        if ind["ema20"] and ind["ema50"]:
            e20 = to_decimal(ind["ema20"][-1]["value"])
            e50 = to_decimal(ind["ema50"][-1]["value"])
            if e50 > Decimal("0"):
                ratio = e20 / e50
                ema_bull = ratio >= Decimal("1.005")
                ema_bear = ratio <= Decimal("0.995")
    if (ema_bull and chg >= Decimal("-1.0")) or chg >= Decimal("3.5"):
        return "RISK_ON_BULL"
    if (ema_bear and chg <= Decimal("1.0")) or chg <= Decimal("-3.5"):
        return "RISK_OFF_BEAR"
    return "CHOP_NEUTRAL"


def compute_hl_scaled_levels_decimal(
    *,
    mark_price_usd: Decimal,
    change_24h_pct: Decimal,
    direction: SetupDirection,
    atr_1h_pct: Decimal | None = None,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Compute ATR-adaptive stop buffer (3.0%-7.5% when ATR known, else 5.0%-8.0%), stop, TP1 (+1.0R), TP2 (+2.2R)."""
    if atr_1h_pct is not None and atr_1h_pct > Decimal("0"):
        raw_buf = (atr_1h_pct * Decimal("3.2")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
        buffer_pct = max(Decimal("3.0"), min(Decimal("7.5"), raw_buf))
    else:
        vol_add = (abs(change_24h_pct) * Decimal("0.35")).quantize(Decimal("0.5"), rounding=ROUND_HALF_EVEN)
        buffer_pct = max(Decimal("5.0"), min(Decimal("8.0"), Decimal("5.0") + vol_add)).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_EVEN
        )
    buf_frac = buffer_pct / Decimal("100")
    if direction == SetupDirection.SHORT:
        stop_px = mark_price_usd * (Decimal("1") + buf_frac)
        tp1_px = max(mark_price_usd * Decimal("0.15"), mark_price_usd * (Decimal("1") - buf_frac))
        tp2_px = max(mark_price_usd * Decimal("0.10"), mark_price_usd * (Decimal("1") - (buf_frac * Decimal("2.2"))))
    else:
        stop_px = mark_price_usd * (Decimal("1") - buf_frac)
        tp1_px = mark_price_usd * (Decimal("1") + buf_frac)
        tp2_px = mark_price_usd * (Decimal("1") + (buf_frac * Decimal("2.2")))
    return buffer_pct, stop_px, tp1_px, tp2_px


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
    delta_by_coin: dict[str, tuple[Decimal | None, Decimal | None]] | None = None,
    atr_by_coin: dict[str, Decimal] | None = None,
    trend_by_coin: dict[str, dict[str, str]] | None = None,
    btc_regime: str = "CHOP_NEUTRAL",
    now: datetime | None = None,
) -> list[OpportunitySignal]:
    """Deterministically score archetype-filtered HL whale flow deltas + funding/OI squeezes."""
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
        d4h, d24h = (delta_by_coin or {}).get(mkt.coin, (None, None))

        # Bullish: strong net long directional whale skew OR crowded negative funding squeeze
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

        # Bearish: strong net short directional whale skew OR extreme positive crowded funding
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

        # Compute whale flow-delta adjustment (rewards fresh directional inflows; penalizes unwinds & static basis shorts)
        flow_delta_pts = Decimal("0.0")
        static_short_hedge_penalty = Decimal("0.0")
        if d4h is not None or d24h is not None:
            aligned_4h = (d4h if best_dir == SetupDirection.LONG else (-d4h)) if d4h is not None else Decimal("0")
            aligned_24h = (d24h if best_dir == SetupDirection.LONG else (-d24h)) if d24h is not None else Decimal("0")
            if aligned_4h >= Decimal("1500000") or aligned_24h >= Decimal("4000000"):
                flow_delta_pts = Decimal("10.0")
            elif aligned_4h >= Decimal("500000") or aligned_24h >= Decimal("1500000"):
                flow_delta_pts = Decimal("6.0")
            elif aligned_4h <= Decimal("-1000000") or aligned_24h <= Decimal("-2500000"):
                flow_delta_pts = Decimal("-12.0")
            # Basis-trade / spot-hedged static short dampener: require BOTH 4h & 24h windows measured so missing history never penalizes
            if (
                best_dir == SetupDirection.SHORT
                and funding < Decimal("3.5")
                and d4h is not None
                and d24h is not None
                and aligned_4h < Decimal("500000")
                and aligned_24h < Decimal("1500000")
            ):
                static_short_hedge_penalty = Decimal("-12.0")
                flow_delta_pts = min(flow_delta_pts, static_short_hedge_penalty)

        # BTC macro regime conditioning (dampens counter-trend squeezes unless extreme crowding confirms)
        regime_adj_pts = Decimal("0.0")
        if btc_regime == "RISK_ON_BULL":
            if best_dir == SetupDirection.SHORT and funding < Decimal("5.0") and flow_delta_pts <= Decimal("0"):
                regime_adj_pts = Decimal("-10.0")
            elif best_dir == SetupDirection.LONG:
                regime_adj_pts = Decimal("3.0")
        elif btc_regime == "RISK_OFF_BEAR":
            if best_dir == SetupDirection.LONG and funding > Decimal("-3.0") and flow_delta_pts <= Decimal("0"):
                regime_adj_pts = Decimal("-8.0")
            elif best_dir == SetupDirection.SHORT:
                regime_adj_pts = Decimal("3.0")

        # Hard 1h Asset Structure & Trend-Alignment Filter (stops shorting breakouts & rewards aligned momentum)
        trend_info = (trend_by_coin or {}).get(mkt.coin)
        trend_state = str((trend_info or {}).get("trend_state") or "NEUTRAL").strip().upper()
        trend_adj_pts = Decimal("0.0")
        if best_dir == SetupDirection.SHORT:
            if trend_state == "STRONG_UPTREND":
                trend_adj_pts = Decimal("-14.0")
            elif trend_state == "UPTREND":
                trend_adj_pts = Decimal("-7.0")
            elif trend_state == "DOWNTREND":
                trend_adj_pts = Decimal("4.0")
            elif trend_state == "STRONG_DOWNTREND":
                trend_adj_pts = Decimal("6.0")
        else:
            if trend_state == "STRONG_DOWNTREND":
                trend_adj_pts = Decimal("-10.0") if funding > Decimal("-1.5") else Decimal("-3.0")
            elif trend_state == "DOWNTREND":
                trend_adj_pts = Decimal("-4.0") if funding > Decimal("-1.5") else Decimal("0.0")
            elif trend_state == "UPTREND":
                trend_adj_pts = Decimal("4.0")
            elif trend_state == "STRONG_UPTREND":
                trend_adj_pts = Decimal("6.0")

        entry, linkage = bridge.match_hl_coin(mkt.coin)
        slug = entry.slug if entry is not None else None
        display_name = entry.name if entry is not None else f"{mkt.coin} Perp"
        asset = make_canonical_asset_for_signal(entry=entry, fallback_slug=mkt.coin.lower(), chain_id="perp:hyperliquid")

        atr_1h = (atr_by_coin or {}).get(mkt.coin)
        buffer_pct, stop_px, tp1_px, tp2_px = compute_hl_scaled_levels_decimal(
            mark_price_usd=mkt.mark_price_usd,
            change_24h_pct=mkt.change_24h_pct,
            direction=best_dir,
            atr_1h_pct=atr_1h,
        )
        stop_str = _format_stop_price_decimal(stop_px)
        tp1_str = _format_stop_price_decimal(tp1_px)
        target_str = _format_stop_price_decimal(tp2_px)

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
            "tp1_price_usd": tp1_str,
            "target_price_usd": target_str,
            "funding_norm_threshold_bps": "1.0",
            "whale_flip_threshold_pct": "0",
            "btc_regime": btc_regime,
            "whale_flow_delta_pts": str(flow_delta_pts),
            "static_short_hedge_penalty": str(static_short_hedge_penalty),
            "regime_adj_pts": str(regime_adj_pts),
            "trend_state": trend_state,
            "trend_adj_pts": str(trend_adj_pts),
        }
        if trend_info and trend_info.get("slope_12h_pct"):
            metrics["trend_slope_12h_pct"] = str(trend_info["slope_12h_pct"])
        if atr_1h is not None:
            metrics["atr_1h_pct"] = str(atr_1h)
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
            metrics["excluded_mm_count"] = str(agg.excluded_mm_count)
            metrics["excluded_mm_notional_usd"] = str(agg.excluded_mm_notional_usd)
        if d4h is not None:
            metrics["whale_delta_4h_usd"] = str(d4h)
        if d24h is not None:
            metrics["whale_delta_24h_usd"] = str(d24h)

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

        delta_note = ""
        if d4h is not None and abs(d4h) >= Decimal("100000"):
            d_sign = "+" if d4h > Decimal("0") else "-"
            delta_note = f", 4h whale flow {d_sign}${abs(d4h):,.0f}"
        trend_note = f", structure {trend_state.replace('_', ' ').lower()}" if trend_state != "NEUTRAL" else ""

        if best_dir == SetupDirection.LONG:
            whale_txt = (
                f"Directional HL whales {agg.skew_pct}% net long (${agg.net_notional_usd:,.0f} across {agg.total_whales} traders{delta_note})"
                if has_whale and agg is not None
                else "Short-squeeze funding setup"
            )
            summary = f"{whale_txt}; 8h funding {funding} bps, OI ${mkt.open_interest_usd:,.0f}, 24h vol ${mkt.day_volume_usd:,.0f}{trend_note} [{rid}]."
            invalidation = InvalidationRule(
                condition=f"Invalidated if {mkt.coin} closes below ${stop_str} ({buffer_pct}% stop) or top-whale net skew flips below 0%",
                metric="invalidation_stop_price_usd",
                threshold_value=f"< ${stop_str}",
                horizon_days=3,
            )
        else:
            whale_txt = (
                f"Directional HL whales {abs(agg.skew_pct)}% net short (${abs(agg.net_notional_usd):,.0f} across {agg.total_whales} traders{delta_note})"
                if has_whale and agg is not None
                else "Overcrowded long funding setup"
            )
            summary = f"{whale_txt}; 8h funding {funding} bps, OI ${mkt.open_interest_usd:,.0f}, 24h vol ${mkt.day_volume_usd:,.0f}{trend_note} [{rid}]."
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
    store: CruxStore | None = None,
    liquid_markets: list[HyperliquidPerpMarket] | None = None,
    top_n_traders: int = 50,
    min_day_vol_usd: Decimal = DEFAULT_MIN_HL_DAY_VOL_USD,
    min_depth_2pct_usd: Decimal = DEFAULT_MIN_HL_DEPTH_2PCT_USD,
    use_cache: bool = True,
) -> tuple[list[OpportunitySignal], dict[str, Any]]:
    """Run live $0 archetype-filtered Hyperliquid Top-50 whale flow-delta + funding/OI squeeze scan."""
    from .charts import classify_asset_trend_from_candles, fetch_asset_mini_chart

    now = datetime.now(timezone.utc)
    if liquid_markets is None:
        _, liquid_markets, _, _ = await fetch_hyperliquid_perp_universe(min_day_vol_usd=min_day_vol_usd)

    cached = _load_cached_whale_aggregates(store, now=now) if use_cache else None
    cache_hit = cached is not None
    mm_excluded_wallets = 0
    if cached is not None:
        whale_aggs, traders_polled, mm_excluded_wallets = cached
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
            whale_aggs, profiles = aggregate_whale_positions_with_profiles(states)
            mm_excluded_wallets = sum(1 for p in profiles if p.archetype != "DIRECTIONAL")
            if whale_aggs:
                _save_cached_whale_aggregates(
                    store,
                    whale_aggs,
                    traders_polled,
                    mm_excluded_wallets=mm_excluded_wallets,
                    now=now,
                )
            if store is not None:
                if profiles:
                    store.upsert_whale_wallet_profiles(
                        [
                            {
                                "wallet_address": p.wallet_address,
                                "archetype": p.archetype,
                                "gross_notional_usd": str(p.gross_notional_usd),
                                "net_notional_usd": str(p.net_notional_usd),
                                "symmetry_ratio": str(p.symmetry_ratio),
                                "coins_count": p.coins_count,
                            }
                            for p in profiles
                        ],
                        updated_at_utc=now,
                    )
                if whale_aggs:
                    store.save_whale_position_snapshots(
                        [
                            {
                                "coin": coin,
                                "directional_long_usd": str(a.long_notional_usd),
                                "directional_short_usd": str(a.short_notional_usd),
                                "directional_net_usd": str(a.net_notional_usd),
                                "directional_gross_usd": str(a.gross_notional_usd),
                                "directional_skew_pct": str(a.skew_pct),
                                "directional_long_cnt": a.long_whales,
                                "directional_short_cnt": a.short_whales,
                                "excluded_mm_cnt": a.excluded_mm_count,
                                "excluded_mm_notional_usd": str(a.excluded_mm_notional_usd),
                                "traders_polled": traders_polled,
                            }
                            for coin, a in whale_aggs.items()
                        ],
                        snapshot_ts_utc=now,
                        traders_polled=traders_polled,
                    )

    # Compute 4h & 24h directional whale flow deltas (coverage-guarded so partial polls never fabricate unwinds)
    delta_by_coin: dict[str, tuple[Decimal | None, Decimal | None]] = {}
    if store is not None and whale_aggs:
        for coin, agg in whale_aggs.items():
            d4 = store.get_whale_position_delta(
                coin,
                current_net_usd=agg.net_notional_usd,
                lookback_hours=4,
                current_traders_polled=traders_polled,
                now=now,
            )
            d24 = store.get_whale_position_delta(
                coin,
                current_net_usd=agg.net_notional_usd,
                lookback_hours=24,
                current_traders_polled=traders_polled,
                now=now,
            )
            if d4 is not None or d24 is not None:
                delta_by_coin[coin] = (d4, d24)

    # Classify BTC macro regime via cached 4h Hyperliquid candles + 24h delta
    btc_mkt = next((m for m in liquid_markets if m.coin == "BTC"), None)
    btc_candles_4h: list[dict[str, Any]] = []
    try:
        btc_chart = await fetch_asset_mini_chart(symbol="BTC", interval="4h", hours=240, use_cache=True)
        btc_candles_4h = list(btc_chart.get("candles") or []) if isinstance(btc_chart, dict) else []
    except Exception:
        btc_candles_4h = []
    try:
        btc_regime = classify_btc_macro_regime(
            btc_candles_4h=btc_candles_4h,
            btc_change_24h_pct=btc_mkt.change_24h_pct if btc_mkt is not None else None,
        )
    except Exception:
        btc_regime = "CHOP_NEUTRAL"

    # First pass without L2 depth/ATR to identify top candidate coins, then probe L2 + 1h ATR on candidates
    prelim = evaluate_hl_whale_and_squeeze_signals(
        liquid_markets=liquid_markets,
        whale_aggs=whale_aggs,
        depth_by_coin={},
        bridge=bridge,
        traders_polled=traders_polled,
        min_depth_2pct_usd=min_depth_2pct_usd,
        delta_by_coin=delta_by_coin,
        btc_regime=btc_regime,
        now=now,
    )
    candidate_coins = [s.asset_symbol for s in prelim[:36]]
    probed_coin_set = set(candidate_coins)
    depth_by_coin: dict[str, Decimal] = {}
    atr_by_coin: dict[str, Decimal] = {}
    trend_by_coin: dict[str, dict[str, str]] = {}
    if candidate_coins:
        sem = asyncio.Semaphore(6)

        async def _probe(c: str) -> tuple[str, Decimal | None, Decimal | None, dict[str, str] | None]:
            async with sem:
                depth_res, chart_res = await asyncio.gather(
                    _probe_l2_depth_2pct(c),
                    fetch_asset_mini_chart(symbol=c, interval="1h", hours=72, use_cache=True),
                    return_exceptions=True,
                )
                depth_v = depth_res if isinstance(depth_res, Decimal) else None
                atr_v: Decimal | None = None
                trend_v: dict[str, str] | None = None
                if isinstance(chart_res, dict):
                    raw_candles = chart_res.get("candles")
                    if isinstance(raw_candles, list):
                        try:
                            atr_v = compute_atr_pct_from_candles(raw_candles)
                        except Exception:
                            atr_v = None
                        try:
                            cand_trend = classify_asset_trend_from_candles(raw_candles)
                            if cand_trend.get("sufficient_history") == "true":
                                trend_v = cand_trend
                        except Exception:
                            trend_v = None
                return c, depth_v, atr_v, trend_v

        probed = await asyncio.gather(*(_probe(c) for c in candidate_coins), return_exceptions=True)
        for item in probed:
            if isinstance(item, tuple):
                c_sym, d_val, a_val, t_val = item
                if d_val is not None:
                    depth_by_coin[c_sym] = d_val
                if a_val is not None:
                    atr_by_coin[c_sym] = a_val
                if t_val is not None:
                    trend_by_coin[c_sym] = t_val

    probed_markets = [m for m in liquid_markets if m.coin in probed_coin_set] if probed_coin_set else liquid_markets
    final_signals = evaluate_hl_whale_and_squeeze_signals(
        liquid_markets=probed_markets,
        whale_aggs=whale_aggs,
        depth_by_coin=depth_by_coin,
        bridge=bridge,
        traders_polled=traders_polled,
        min_depth_2pct_usd=min_depth_2pct_usd,
        delta_by_coin=delta_by_coin,
        atr_by_coin=atr_by_coin,
        trend_by_coin=trend_by_coin,
        btc_regime=btc_regime,
        now=now,
    )
    meta = {
        "liquid_perps_scanned": len(liquid_markets),
        "traders_polled": traders_polled,
        "mm_excluded_wallets": mm_excluded_wallets,
        "whale_coins_tracked": len(whale_aggs),
        "whale_deltas_computed": len(delta_by_coin),
        "l2_books_verified": len(depth_by_coin),
        "atr_calibrated_coins": len(atr_by_coin),
        "trend_classified_coins": len(trend_by_coin),
        "btc_regime": btc_regime,
        "cache_hit": cache_hit,
    }
    return final_signals, meta
