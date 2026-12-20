"""Immutable SharedMarketTape built once per 15-minute scan (O(1) HTTP footprint across all cohorts)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from ..opportunities.universe import HyperliquidPerpMarket, to_decimal
from ..storage.factory import CruxStore


@dataclass(frozen=True)
class SharedMarketTape:
    """Read-only point-in-time market snapshot shared across every active Arena cohort."""

    scanned_at_utc: datetime
    btc_price_usd: Decimal | None
    btc_regime: str
    all_hl_markets: dict[str, HyperliquidPerpMarket]
    setups: tuple[dict[str, Any], ...]
    funding_history_by_coin: dict[str, tuple[Decimal, ...]] = field(default_factory=dict)
    hourly_returns_by_coin: dict[str, tuple[Decimal, ...]] = field(default_factory=dict)
    mark_prices: dict[str, Decimal] = field(default_factory=dict)


def build_shared_market_tape(
    store: CruxStore,
    *,
    all_hl_markets: dict[str, HyperliquidPerpMarket],
    setups: list[dict[str, Any]],
    btc_price_usd: Decimal | None = None,
    btc_regime: str = "CHOP_NEUTRAL",
    now: datetime | None = None,
    funding_lookback_days: int = 14,
) -> SharedMarketTape:
    """Assemble `SharedMarketTape` strictly from already-fetched scan data + local DB (0 extra HTTP calls)."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    marks: dict[str, Decimal] = {
        coin.strip().upper(): mkt.mark_price_usd
        for coin, mkt in all_hl_markets.items()
        if mkt.mark_price_usd > Decimal("0")
    }
    btc_px = btc_price_usd if (btc_price_usd is not None and btc_price_usd > Decimal("0")) else marks.get("BTC")

    # Collect coins referenced by candidate setups + open Arena positions + BTC
    relevant_coins: set[str] = {"BTC"}
    for s in setups:
        sym = str(s.get("asset_symbol") or "").strip().upper()
        if sym:
            relevant_coins.add(sym)
    try:
        for tr in store.list_arena_trades(status="OPEN", limit=0):
            sym = str(tr.get("asset_symbol") or "").strip().upper()
            if sym:
                relevant_coins.add(sym)
    except Exception:
        pass

    since_dt = ref_now - timedelta(days=max(1, funding_lookback_days))
    funding_hist: dict[str, tuple[Decimal, ...]] = {}
    hourly_rets: dict[str, tuple[Decimal, ...]] = {}
    for coin in sorted(relevant_coins):
        rows = store.list_hl_funding_history(
            coin,
            since_utc=since_dt,
            until_utc=ref_now,
            limit=0,
            settled_only=True,
        )
        rates: list[Decimal] = []
        price_series: list[Decimal] = []
        for r in rows:
            rate_d = to_decimal(r.get("funding_1h_rate"), default=Decimal("0"))
            if rate_d.is_finite():
                rates.append(rate_d)
            mp_raw = r.get("mark_price_usd")
            if mp_raw:
                mp_d = to_decimal(mp_raw, default=Decimal("0"))
                if mp_d > Decimal("0"):
                    price_series.append(mp_d)
        if rates:
            funding_hist[coin] = tuple(rates)
        if len(price_series) >= 3:
            rets: list[Decimal] = []
            for idx in range(1, len(price_series)):
                prev_px = price_series[idx - 1]
                if prev_px > Decimal("0"):
                    rets.append((price_series[idx] - prev_px) / prev_px)
            if rets:
                hourly_rets[coin] = tuple(rets[-72:])

    return SharedMarketTape(
        scanned_at_utc=ref_now,
        btc_price_usd=btc_px,
        btc_regime=btc_regime.strip().upper() or "CHOP_NEUTRAL",
        all_hl_markets=dict(all_hl_markets),
        setups=tuple(setups),
        funding_history_by_coin=funding_hist,
        hourly_returns_by_coin=hourly_rets,
        mark_prices=marks,
    )
