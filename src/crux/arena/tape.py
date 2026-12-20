"""Immutable SharedMarketTape built once per 15-minute scan (O(1) HTTP footprint across all cohorts)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..dashboard.analytics import build_lvr_audit_summary, load_protocol_receipts
from ..opportunities.universe import HyperliquidPerpMarket, to_decimal
from ..storage.factory import CruxStore


def _parse_utc_dt(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


@dataclass(frozen=True)
class SharedMarketTape:
    """Read-only point-in-time market snapshot shared across every active Arena cohort."""

    scanned_at_utc: datetime
    btc_price_usd: Decimal | None
    btc_regime: str
    all_hl_markets: dict[str, HyperliquidPerpMarket]
    setups: tuple[dict[str, Any], ...]
    funding_history_by_coin: dict[str, tuple[Decimal, ...]] = field(default_factory=dict)
    # Timestamp-keyed (`ts_utc` ISO hour -> 1h fractional return) so cross-asset covariance aligns strictly on common intervals
    hourly_returns_by_coin: dict[str, dict[str, Decimal]] = field(default_factory=dict)
    mark_prices: dict[str, Decimal] = field(default_factory=dict)
    # Verified LVR bleeding flags from local `lvr_lp_audit.py` receipts (0 extra HTTP calls)
    lvr_bleeding_slugs: frozenset[str] = field(default_factory=frozenset)
    lvr_net_yield_by_slug: dict[str, Decimal] = field(default_factory=dict)


def build_shared_market_tape(
    store: CruxStore,
    *,
    all_hl_markets: dict[str, HyperliquidPerpMarket],
    setups: list[dict[str, Any]],
    btc_price_usd: Decimal | None = None,
    btc_regime: str = "CHOP_NEUTRAL",
    now: datetime | None = None,
    funding_lookback_days: int = 14,
    vault_dir: Path | None = None,
) -> SharedMarketTape:
    """Assemble `SharedMarketTape` strictly from already-fetched scan data + local DB (0 extra HTTP calls)."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    marks: dict[str, Decimal] = {
        coin.strip().upper(): mkt.mark_price_usd
        for coin, mkt in all_hl_markets.items()
        if mkt.mark_price_usd > Decimal("0")
    }
    btc_px = btc_price_usd if (btc_price_usd is not None and btc_price_usd > Decimal("0")) else marks.get("BTC")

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
    hourly_rets: dict[str, dict[str, Decimal]] = {}
    for coin in sorted(relevant_coins):
        rows = store.list_hl_funding_history(
            coin,
            since_utc=since_dt,
            until_utc=ref_now,
            limit=0,
            settled_only=True,
        )
        rates: list[Decimal] = []
        price_points: list[tuple[datetime, Decimal]] = []
        for r in rows:
            rate_d = to_decimal(r.get("funding_1h_rate"), default=Decimal("0"))
            if rate_d.is_finite():
                rates.append(rate_d)
            mp_raw = r.get("mark_price_usd")
            bar_dt = _parse_utc_dt(r.get("ts_utc"))
            if mp_raw and bar_dt is not None:
                mp_d = to_decimal(mp_raw, default=Decimal("0"))
                if mp_d > Decimal("0"):
                    price_points.append((bar_dt, mp_d))
        if rates:
            funding_hist[coin] = tuple(rates)
        if len(price_points) >= 3:
            # Compute strictly consecutive 1-hour returns keyed by ending UTC hour timestamp
            coin_rets: dict[str, Decimal] = {}
            for idx in range(1, len(price_points)):
                prev_dt, prev_px = price_points[idx - 1]
                cur_dt, cur_px = price_points[idx]
                if int((cur_dt - prev_dt).total_seconds()) == 3600 and prev_px > Decimal("0"):
                    coin_rets[cur_dt.strftime("%Y-%m-%dT%H:00:00Z")] = (cur_px - prev_px) / prev_px
            if coin_rets:
                # Keep newest 72 timestamp-aligned hourly intervals
                keep_keys = sorted(coin_rets)[-72:]
                hourly_rets[coin] = {k: coin_rets[k] for k in keep_keys}

    lvr_bleeding: set[str] = set()
    lvr_net_map: dict[str, Decimal] = {}
    if vault_dir is not None:
        slugs_in_setups = {
            str(s.get("protocol_slug") or "").strip().lower()
            for s in setups
            if s.get("protocol_slug")
        }
        for slug in sorted(slugs_in_setups):
            try:
                rcpts = load_protocol_receipts(vault_dir, slug)
                lvr_sum = build_lvr_audit_summary(rcpts, now=ref_now, require_fresh=True)
                if lvr_sum is not None:
                    net_val = to_decimal(lvr_sum.get("net_lp_yield_apr_pct"), default=Decimal("0"))
                    lvr_net_map[slug] = net_val
                    if lvr_sum.get("lvr_bleeding_flag"):
                        lvr_bleeding.add(slug)
            except Exception:
                continue

    return SharedMarketTape(
        scanned_at_utc=ref_now,
        btc_price_usd=btc_px,
        btc_regime=btc_regime.strip().upper() or "CHOP_NEUTRAL",
        all_hl_markets=dict(all_hl_markets),
        setups=tuple(setups),
        funding_history_by_coin=funding_hist,
        hourly_returns_by_coin=hourly_rets,
        mark_prices=marks,
        lvr_bleeding_slugs=frozenset(lvr_bleeding),
        lvr_net_yield_by_slug=lvr_net_map,
    )
