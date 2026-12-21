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


def compute_completed_arena_soak_days(
    store: CruxStore,
    *,
    cohort_id: str = "control-v3",
    now: datetime | None = None,
) -> int:
    """Compute completed forward soak days strictly excluding today's incomplete NAV row (shared by tape & metrics)."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    today_utc = ref_now.strftime("%Y-%m-%d")
    prior_nav = [
        r
        for r in store.list_arena_daily_nav(cohort_id=cohort_id, limit=0)
        if bool(str(r.get("day_utc") or "").strip()) and str(r.get("day_utc") or "").strip() < today_utc
    ]
    cohort = store.get_strategy_cohort(cohort_id)
    reg_dt = _parse_utc_dt(cohort.get("registered_at_utc")) if cohort else None
    cal_days = max(0, (ref_now.date() - reg_dt.date()).days) if reg_dt is not None else 0
    return max(len(prior_nav), cal_days)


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
    # Stage 3 Wave 2 telemetry (0 extra HTTP calls): bounded in-memory HL trades MMHP summaries, L2 depth, & causal AMSA history
    washburst_by_coin: dict[str, dict[str, Any]] = field(default_factory=dict)
    depth_2pct_by_coin: dict[str, Decimal] = field(default_factory=dict)
    arena_soak_days: int = 0
    amsa_reference_trades: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    btc_regime_benchmark_avg_pct: Decimal = Decimal("0.00")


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
    washburst_by_coin: dict[str, dict[str, Any]] | None = None,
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

    depth_2pct_by_coin: dict[str, Decimal] = {}
    for s in setups:
        sym = str(s.get("asset_symbol") or "").strip().upper()
        if not sym:
            continue
        raw_m = s.get("metrics")
        m_dict = raw_m if isinstance(raw_m, dict) else {}
        d_raw = m_dict.get("hl_depth_2pct_usd") if m_dict.get("hl_depth_2pct_usd") is not None else s.get("depth_2pct_usd")
        d_val = to_decimal(d_raw, default=Decimal("0"))
        if d_val.is_finite() and d_val > Decimal("0"):
            depth_2pct_by_coin[sym] = d_val

    # Stage 3 AMSA causal reference evidence (loaded & validated atomically — partial failure fails closed neutral!)
    norm_regime = btc_regime.strip().upper() or "CHOP_NEUTRAL"
    arena_soak_days = 0
    amsa_ref_trades: list[dict[str, Any]] = []
    btc_reg_avg_pct = Decimal("0.00")
    try:
        today_utc = ref_now.strftime("%Y-%m-%d")
        cand_soak_days = compute_completed_arena_soak_days(store, cohort_id="control-v3", now=ref_now)

        # Collect causal closed trades from control-v3 + c4-all-signals-50 (deduped by setup_id first so shared setups never double-count)
        cand_ref_trades: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for ref_cid in ("control-v3", "c4-all-signals-50"):
            for tr in store.list_arena_trades(cohort_id=ref_cid, status="CLOSED", limit=0):
                closed_dt = _parse_utc_dt(tr.get("closed_at_utc"))
                if closed_dt is None or closed_dt >= ref_now:
                    continue
                sid = str(tr.get("setup_id") or "").strip()
                tid = str(tr.get("trade_id") or "").strip()
                dedup_key = f"setup:{sid}" if sid else f"trade:{tid}"
                if dedup_key and dedup_key not in seen_keys:
                    seen_keys.add(dedup_key)
                    cand_ref_trades.append(tr)

        # Compute BTC benchmark average 3-day equivalent return in the active regime from prior closed B0 daily NAV rows
        b0_nav = [
            r
            for r in store.list_arena_daily_nav(cohort_id="b0-btc-hodl", limit=0)
            if bool(str(r.get("day_utc") or "").strip()) and str(r.get("day_utc") or "").strip() < today_utc
        ]
        cand_btc_avg = Decimal("0.00")
        reg_b0_rets = [
            to_decimal(r.get("daily_return_pct"), default=Decimal("0"))
            for r in b0_nav
            if str(r.get("btc_regime") or "").strip().upper() == norm_regime
        ]
        if reg_b0_rets:
            cand_btc_avg = (sum(reg_b0_rets, Decimal("0")) / Decimal(len(reg_b0_rets))) * Decimal("3")

        # Atomic commit: publish AMSA evidence ONLY after all reads succeed cleanly
        arena_soak_days = cand_soak_days
        amsa_ref_trades = cand_ref_trades
        btc_reg_avg_pct = cand_btc_avg
    except Exception:
        arena_soak_days = 0
        amsa_ref_trades = []
        btc_reg_avg_pct = Decimal("0.00")

    norm_washburst = {
        str(k).strip().upper(): dict(v)
        for k, v in (washburst_by_coin or {}).items()
        if isinstance(v, dict) and str(k).strip()
    }

    return SharedMarketTape(
        scanned_at_utc=ref_now,
        btc_price_usd=btc_px,
        btc_regime=norm_regime,
        all_hl_markets=dict(all_hl_markets),
        setups=tuple(setups),
        funding_history_by_coin=funding_hist,
        hourly_returns_by_coin=hourly_rets,
        mark_prices=marks,
        lvr_bleeding_slugs=frozenset(lvr_bleeding),
        lvr_net_yield_by_slug=lvr_net_map,
        washburst_by_coin=norm_washburst,
        depth_2pct_by_coin=depth_2pct_by_coin,
        arena_soak_days=arena_soak_days,
        amsa_reference_trades=tuple(amsa_ref_trades),
        btc_regime_benchmark_avg_pct=btc_reg_avg_pct,
    )
