"""Live $0 OHLCV Mini-Chart & Mark-Price Fetcher (Hyperliquid Candles + DefiLlama Spot Fallback).

Hard Invariants:
- 100% Decimal arithmetic (ZERO float calls).
- Bounded in-memory TTL cache (120s for candles, 30s for live mark prices) so dashboard refreshes stay snappy.
"""

from __future__ import annotations

import asyncio
import re
import time
import weakref
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any

from ..proxy.clients.transport import proxy_aware_get, proxy_aware_post
from .universe import to_decimal

_HL_INFO_URL = "https://api.hyperliquid.xyz/info"
_COINS_LLAMA_CHART_BASE = "https://coins.llama.fi/chart"

DEFAULT_HOURS_BY_INTERVAL: dict[str, int] = {
    "15m": 48,
    "1h": 72,
    "4h": 168,
}
MIN_CHART_HOURS = 12
MAX_CHART_HOURS = 336
MAX_LLAMA_SPAN = 336

_PLAIN_PRICE_RE = re.compile(r"^\s*\$?([0-9][0-9,]*(?:\.[0-9]+)?)\s*$")
_CLAUSE_SPLIT_RE = re.compile(r"(?:[;\n]+|,\s+(?=[A-Za-z])|\b(?:or|and|while)\b)", re.IGNORECASE)
_NON_PRICE_METRIC_RE = re.compile(
    r"\b(?:fees?|tvl|revenue|volume|vol|depth|slippage|oi|open\s+interest|"
    r"inflows?|outflows?|unlocks?|market\s+cap|mcap|fdv|notional|liquidity|run-?rate)\b",
    re.IGNORECASE,
)
_PCT_RELATIVE_PRICE_RE = re.compile(
    r"(?:>=|≥|>|more\s+than|over)?\s*(?<![0-9.+-])([+-]?[0-9]+(?:\.[0-9]+)?)\s*%\s*(below|under|above|over)\s*"
    r"\$([0-9][0-9,]*(?:\.[0-9]+)?)"
    r"(?![0-9,])(?!\.[0-9])"
    r"(?!\s*(?:[KMBT]\b|million\b|billion\b|thousand\b|/\s*(?:wk|week|day|d|mo|month|yr|year)\b))",
    re.IGNORECASE,
)
_DOLLAR_PRICE_RE = re.compile(
    r"\$([0-9][0-9,]*(?:\.[0-9]+)?)"
    r"(?![0-9,])(?!\.[0-9])"
    r"(?!\s*(?:[KMBT]\b|million\b|billion\b|thousand\b|/\s*(?:wk|week|day|d|mo|month|yr|year)\b))",
    re.IGNORECASE,
)

_CANDLE_CACHE: dict[tuple[str, str, int], tuple[int, dict[str, Any]]] = {}
_MARK_PRICE_CACHE: tuple[int, dict[str, Decimal]] | None = None
_MARK_FETCH_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
_CANDLE_TTL_SEC = 120
_MARK_TTL_SEC = 30
_MARK_STALE_GRACE_SEC = 120


def resolve_chart_hours(interval: str, hours: int | None = None) -> int:
    """Resolve default lookback hours per interval (15m->48h, 1h->72h, 4h->168h) bounded to 12..336."""
    default_h = DEFAULT_HOURS_BY_INTERVAL.get(interval, 72)
    chosen = default_h if hours is None else hours
    return max(MIN_CHART_HOURS, min(chosen, MAX_CHART_HOURS))


def _format_decimal_fixed(val: Decimal) -> str:
    """Serialize any finite Decimal in exact fixed-point form without lossy display quantization."""
    text = format(val, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def parse_invalidation_price_decimal(
    invalidation_text: str | None,
    *,
    reference_price_usd: Decimal | None = None,
    min_price_usd: Decimal | None = None,
    max_price_usd: Decimal | None = None,
) -> str | None:
    """Extract an invalidation trigger price in exact Decimal (ZERO float arithmetic).

    Supports:
    - Direct numeric / dollar values (e.g. `"63.50"`, `"$63.50"`, `"Price closes above $55"`)
    - Relative percentage thresholds (e.g. `"closes >8% below $250.5"` -> `"230.46"`)
    - Rejects non-price notional/run-rate strings (e.g. `"$1,200,000/wk"`, `"$5M TVL"`)
    - Applies optional scale-compatibility check (`0.4x .. 2.5x`) against chart/reference prices.
    """
    if not invalidation_text or not invalidation_text.strip():
        return None
    text = invalidation_text.strip()

    parsed: Decimal | None = None
    computed = False

    m_plain = _PLAIN_PRICE_RE.match(text)
    if m_plain:
        val = to_decimal(m_plain.group(1).replace(",", ""), default=Decimal("-1"))
        if val.is_finite() and val > Decimal("0"):
            parsed = val
    else:
        for raw_clause in _CLAUSE_SPLIT_RE.split(text):
            clause = raw_clause.strip()
            if not clause or _NON_PRICE_METRIC_RE.search(clause):
                continue
            m_rel = _PCT_RELATIVE_PRICE_RE.search(clause)
            if m_rel:
                pct = to_decimal(m_rel.group(1), default=Decimal("-1"))
                side = m_rel.group(2).lower()
                base = to_decimal(m_rel.group(3).replace(",", ""), default=Decimal("-1"))
                if not (
                    pct.is_finite()
                    and base.is_finite()
                    and Decimal("0") < pct < Decimal("100")
                    and base > Decimal("0")
                ):
                    return None
                with localcontext() as ctx:
                    ctx.prec = max(28, len(str(base)) + len(str(pct)) + 10)
                    factor = (
                        Decimal("1") - (pct / Decimal("100"))
                        if side in {"below", "under"}
                        else Decimal("1") + (pct / Decimal("100"))
                    )
                    parsed = base * factor
                computed = True
                break
            m_usd = _DOLLAR_PRICE_RE.search(clause)
            if m_usd:
                val = to_decimal(m_usd.group(1).replace(",", ""), default=Decimal("-1"))
                if val.is_finite() and val > Decimal("0"):
                    parsed = val
                    break

    if parsed is None or not parsed.is_finite() or parsed <= Decimal("0"):
        return None

    low_candidates = [p for p in (min_price_usd, reference_price_usd) if p is not None and p > Decimal("0")]
    high_candidates = [p for p in (max_price_usd, reference_price_usd) if p is not None and p > Decimal("0")]
    if low_candidates and high_candidates:
        low_bound = min(low_candidates) * Decimal("0.4")
        high_bound = max(high_candidates) * Decimal("2.5")
        if parsed < low_bound or parsed > high_bound:
            return None

    return _format_decimal_fixed(parsed) if computed else format(parsed, "f")


def normalize_and_dedupe_candles(candles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure every candle has integer epoch-second `time`, sorted strictly ascending & deduplicated."""
    by_time: dict[int, dict[str, Any]] = {}
    for row in candles:
        if not isinstance(row, dict):
            continue
        raw_time = row.get("time")
        raw_t = row.get("t")
        if raw_time is not None:
            t_s = int(to_decimal(raw_time))
            t_ms = int(to_decimal(raw_t)) if raw_t is not None else t_s * 1000
        elif raw_t is not None:
            t_ms = int(to_decimal(raw_t))
            t_s = t_ms // 1000
        else:
            continue
        if t_s <= 0:
            continue
        o_px = to_decimal(row.get("o"))
        h_px = to_decimal(row.get("h"))
        l_px = to_decimal(row.get("l"))
        c_px = to_decimal(row.get("c"))
        v_val = to_decimal(row.get("v"))
        if c_px <= Decimal("0"):
            continue
        if o_px <= Decimal("0"):
            o_px = c_px
        hi_px = max(h_px, o_px, c_px) if h_px > Decimal("0") else max(o_px, c_px)
        lo_px = min(l_px, o_px, c_px) if l_px > Decimal("0") else min(o_px, c_px)
        iso_str = str(row.get("iso") or datetime.fromtimestamp(t_s, tz=timezone.utc).strftime("%m-%d %H:%M"))
        item: dict[str, Any] = {
            "time": t_s,
            "t": t_ms,
            "iso": iso_str,
            "o": str(o_px),
            "h": str(hi_px),
            "l": str(lo_px),
            "c": str(c_px),
            "v": str(v_val if v_val >= Decimal("0") else Decimal("0")),
        }
        if row.get("T") is not None:
            close_ms = int(to_decimal(row.get("T")))
            if close_ms >= t_ms:
                item["T"] = close_ms
        by_time[t_s] = item
    return [by_time[ts] for ts in sorted(by_time)]


async def fetch_live_hl_mark_prices(*, use_cache: bool = True) -> dict[str, Decimal]:
    """Fetch all live Hyperliquid mid/mark prices in 1 keyless POST request (single-flight 30s cache, bounded grace)."""
    global _MARK_PRICE_CACHE
    now_s = int(time.time())
    if use_cache and _MARK_PRICE_CACHE is not None and (now_s - _MARK_PRICE_CACHE[0]) < _MARK_TTL_SEC:
        return dict(_MARK_PRICE_CACHE[1])

    loop = asyncio.get_running_loop()
    lock = _MARK_FETCH_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _MARK_FETCH_LOCKS[loop] = lock

    async with lock:
        now_s = int(time.time())
        if use_cache and _MARK_PRICE_CACHE is not None and (now_s - _MARK_PRICE_CACHE[0]) < _MARK_TTL_SEC:
            return dict(_MARK_PRICE_CACHE[1])
        try:
            resp = await proxy_aware_post(
                _HL_INFO_URL,
                allow_hosts={"api.hyperliquid.xyz"},
                json_body={"type": "allMids"},
                timeout_s=8.0,
            )
            if resp.status_code == 200 and isinstance(resp.data, dict):
                out: dict[str, Decimal] = {}
                for k, v in resp.data.items():
                    px = to_decimal(v)
                    if px > Decimal("0"):
                        out[str(k).strip().upper()] = px
                if out:
                    _MARK_PRICE_CACHE = (int(time.time()), out)
                    return dict(out)
        except Exception:
            pass
        # Never return stale marks when fresh marks were explicitly requested (`use_cache=False`) or beyond grace window
        if use_cache and _MARK_PRICE_CACHE is not None and (int(time.time()) - _MARK_PRICE_CACHE[0]) <= _MARK_STALE_GRACE_SEC:
            return dict(_MARK_PRICE_CACHE[1])
        return {}


def compute_chart_directional_move_decimal(
    *,
    latest_price_usd: Decimal,
    reference_price_usd: Decimal | None,
    direction: str | None = None,
) -> str | None:
    """Compute directional percentage move since reference price in exact Decimal."""
    if reference_price_usd is None or reference_price_usd <= Decimal("0") or latest_price_usd <= Decimal("0"):
        return None
    norm_dir = (direction or "").strip().upper()
    if "SHORT" in norm_dir:
        raw = ((reference_price_usd - latest_price_usd) / reference_price_usd) * Decimal("100")
    else:
        raw = ((latest_price_usd - reference_price_usd) / reference_price_usd) * Decimal("100")
    return str(raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))


def _format_indicator_price_decimal(val: Decimal) -> str:
    """Compact fixed-point Decimal formatting for EMA/VWAP chart overlay values."""
    abs_v = abs(val)
    if abs_v >= Decimal("100"):
        q = Decimal("0.01")
    elif abs_v >= Decimal("1"):
        q = Decimal("0.0001")
    elif abs_v >= Decimal("0.01"):
        q = Decimal("0.00001")
    else:
        q = Decimal("0.00000001")
    return _format_decimal_fixed(val.quantize(q, rounding=ROUND_HALF_EVEN))


def compute_candle_indicators_decimal(
    candles: list[dict[str, Any]],
    *,
    has_volume: bool = True,
) -> dict[str, list[dict[str, Any]]]:
    """Compute EMA 20, EMA 50, and rolling-window VWAP strictly in Decimal (zero float)."""
    if not candles:
        return {"ema20": [], "ema50": [], "vwap": []}

    closes = [to_decimal(c.get("c")) for c in candles]
    times = [int(c["time"]) for c in candles]

    def _compute_ema(period: int) -> list[dict[str, Any]]:
        if len(candles) < period:
            return []
        with localcontext() as ctx:
            ctx.prec = 28
            seed = sum(closes[:period], Decimal("0")) / Decimal(period)
            k = Decimal("2") / Decimal(period + 1)
            ema_val = seed
            series: list[dict[str, Any]] = [
                {"time": times[period - 1], "value": _format_indicator_price_decimal(ema_val)}
            ]
            for idx in range(period, len(candles)):
                ema_val = ((closes[idx] - ema_val) * k) + ema_val
                series.append({"time": times[idx], "value": _format_indicator_price_decimal(ema_val)})
            return series

    vwap_series: list[dict[str, Any]] = []
    if has_volume:
        with localcontext() as ctx:
            ctx.prec = 28
            cum_pv = Decimal("0")
            cum_vol = Decimal("0")
            for idx, row in enumerate(candles):
                vol = to_decimal(row.get("v"))
                if vol <= Decimal("0"):
                    continue
                hi = to_decimal(row.get("h"))
                lo = to_decimal(row.get("l"))
                cl = closes[idx]
                typical = (hi + lo + cl) / Decimal("3")
                cum_pv += typical * vol
                cum_vol += vol
                if cum_vol > Decimal("0"):
                    vwap_series.append(
                        {"time": times[idx], "value": _format_indicator_price_decimal(cum_pv / cum_vol)}
                    )

    return {
        "ema20": _compute_ema(20),
        "ema50": _compute_ema(50),
        "vwap": vwap_series,
    }


def classify_asset_trend_from_candles(
    candles: list[dict[str, Any]],
    *,
    has_volume: bool = True,
) -> dict[str, str]:
    """Classify asset 1h market structure strictly in unrounded Decimal using EMA20, EMA50, VWAP, and 12h slope.

    Returns dict with keys: `trend_state` (`STRONG_UPTREND` | `UPTREND` | `NEUTRAL` | `DOWNTREND` | `STRONG_DOWNTREND`),
    `ema20`, `ema50`, `vwap`, `slope_12h_pct`, and `sufficient_history` (`"true"` | `"false"`).
    """
    normalized = normalize_and_dedupe_candles(candles)
    if len(normalized) < 20:
        return {
            "trend_state": "NEUTRAL",
            "ema20": "",
            "ema50": "",
            "vwap": "",
            "slope_12h_pct": "",
            "sufficient_history": "false",
        }

    closes = [to_decimal(c.get("c")) for c in normalized]
    last_c = closes[-1]

    def _raw_ema(period: int) -> Decimal | None:
        if len(closes) < period:
            return None
        with localcontext() as ctx:
            ctx.prec = 28
            ema_val = sum(closes[:period], Decimal("0")) / Decimal(period)
            k = Decimal("2") / Decimal(period + 1)
            for idx in range(period, len(closes)):
                ema_val = ((closes[idx] - ema_val) * k) + ema_val
            return ema_val

    ema20_raw = _raw_ema(20)
    ema50_raw = _raw_ema(50)
    vwap_raw: Decimal | None = None
    if has_volume:
        with localcontext() as ctx:
            ctx.prec = 28
            cum_pv = Decimal("0")
            cum_vol = Decimal("0")
            for idx, row in enumerate(normalized):
                vol = to_decimal(row.get("v"))
                if vol <= Decimal("0"):
                    continue
                hi = to_decimal(row.get("h"))
                lo = to_decimal(row.get("l"))
                typical = (hi + lo + closes[idx]) / Decimal("3")
                cum_pv += typical * vol
                cum_vol += vol
            if cum_vol > Decimal("0"):
                vwap_raw = cum_pv / cum_vol

    # Select exact 12h reference candle by timestamp (±300s tolerance); unavailable if missing
    latest_ts = int(normalized[-1]["time"])
    target_ts = latest_ts - (12 * 3600)
    ref_12h_c: Decimal | None = None
    best_dt = 301
    for row in normalized:
        dt = abs(int(row["time"]) - target_ts)
        if dt < best_dt:
            best_dt = dt
            ref_12h_c = to_decimal(row["c"])

    slope_12h_raw: Decimal | None = None
    slope_12h_str = ""
    if ref_12h_c is not None and ref_12h_c > Decimal("0"):
        slope_12h_raw = ((last_c - ref_12h_c) / ref_12h_c) * Decimal("100")
        slope_12h_str = str(slope_12h_raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))

    above_e20 = ema20_raw is not None and ema20_raw > Decimal("0") and last_c > (ema20_raw * Decimal("1.002"))
    below_e20 = ema20_raw is not None and ema20_raw > Decimal("0") and last_c < (ema20_raw * Decimal("0.998"))
    e20_gt_e50 = (
        ema20_raw is not None
        and ema50_raw is not None
        and ema50_raw > Decimal("0")
        and ema20_raw > (ema50_raw * Decimal("1.003"))
    )
    e20_lt_e50 = (
        ema20_raw is not None
        and ema50_raw is not None
        and ema50_raw > Decimal("0")
        and ema20_raw < (ema50_raw * Decimal("0.997"))
    )
    above_vwap = vwap_raw is not None and vwap_raw > Decimal("0") and last_c > (vwap_raw * Decimal("1.002"))
    below_vwap = vwap_raw is not None and vwap_raw > Decimal("0") and last_c < (vwap_raw * Decimal("0.998"))
    no_vwap = vwap_raw is None or vwap_raw <= Decimal("0")

    has_slope = slope_12h_raw is not None
    if has_slope and (
        (above_e20 and e20_gt_e50 and (above_vwap or no_vwap) and slope_12h_raw >= Decimal("2.00"))
        or (above_e20 and (above_vwap or no_vwap) and slope_12h_raw >= Decimal("4.50"))
    ):
        state = "STRONG_UPTREND"
    elif has_slope and (
        (below_e20 and e20_lt_e50 and (below_vwap or no_vwap) and slope_12h_raw <= Decimal("-2.00"))
        or (below_e20 and (below_vwap or no_vwap) and slope_12h_raw <= Decimal("-4.50"))
    ):
        state = "STRONG_DOWNTREND"
    elif (above_e20 and (e20_gt_e50 or above_vwap or (has_slope and slope_12h_raw >= Decimal("1.20")))) or (
        e20_gt_e50 and has_slope and slope_12h_raw >= Decimal("0.50")
    ):
        state = "UPTREND"
    elif (below_e20 and (e20_lt_e50 or below_vwap or (has_slope and slope_12h_raw <= Decimal("-1.20")))) or (
        e20_lt_e50 and has_slope and slope_12h_raw <= Decimal("-0.50")
    ):
        state = "DOWNTREND"
    else:
        state = "NEUTRAL"

    return {
        "trend_state": state,
        "ema20": _format_indicator_price_decimal(ema20_raw) if ema20_raw is not None else "",
        "ema50": _format_indicator_price_decimal(ema50_raw) if ema50_raw is not None else "",
        "vwap": _format_indicator_price_decimal(vwap_raw) if vwap_raw is not None else "",
        "slope_12h_pct": slope_12h_str,
        "sufficient_history": "true",
    }


def _summarize_candles(
    *,
    symbol: str,
    source: str,
    interval: str,
    candles: list[dict[str, Any]],
    hours: int | None = None,
) -> dict[str, Any]:
    served_hours = resolve_chart_hours(interval, None) if hours is None else hours
    normalized = normalize_and_dedupe_candles(candles)
    if not normalized:
        return {
            "symbol": symbol,
            "source": source,
            "interval": interval,
            "hours": served_hours,
            "candles": [],
            "indicators": {"ema20": [], "ema50": [], "vwap": []},
            "latest_price": None,
            "change_period_pct": None,
            "high_period": None,
            "low_period": None,
        }
    highs = [to_decimal(c["h"]) for c in normalized]
    lows = [to_decimal(c["l"]) for c in normalized]
    first_c = to_decimal(normalized[0]["o"])
    last_c = to_decimal(normalized[-1]["c"])
    chg_pct: str | None = None
    if first_c > Decimal("0"):
        pct = (((last_c - first_c) / first_c) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        chg_pct = str(pct)
    indicators = compute_candle_indicators_decimal(normalized, has_volume=(source == "hyperliquid"))
    return {
        "symbol": symbol,
        "source": source,
        "interval": interval,
        "hours": served_hours,
        "candles": normalized,
        "indicators": indicators,
        "latest_price": str(last_c),
        "change_period_pct": chg_pct,
        "high_period": str(max(highs)),
        "low_period": str(min(lows)),
    }


async def fetch_asset_mini_chart(
    *,
    symbol: str,
    hours: int | None = None,
    interval: str = "1h",
    defillama_coin_key: str | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Fetch OHLCV candles from Hyperliquid (or DefiLlama spot chart fallback) for Lightweight Charts."""
    sym = symbol.strip().upper()
    clamped_hours = resolve_chart_hours(interval, hours)
    cache_key = (sym, interval, clamped_hours)
    now_s = int(time.time())
    if use_cache and cache_key in _CANDLE_CACHE:
        cached_ts, cached_val = _CANDLE_CACHE[cache_key]
        if (now_s - cached_ts) < _CANDLE_TTL_SEC:
            return cached_val

    end_ms = now_s * 1000
    start_ms = (now_s - clamped_hours * 3600) * 1000
    candles: list[dict[str, Any]] = []
    source = "hyperliquid"
    served_hours = clamped_hours

    try:
        resp = await proxy_aware_post(
            _HL_INFO_URL,
            allow_hosts={"api.hyperliquid.xyz"},
            json_body={
                "type": "candleSnapshot",
                "req": {"coin": sym, "interval": interval, "startTime": start_ms, "endTime": end_ms},
            },
            timeout_s=8.0,
        )
        if resp.status_code == 200 and isinstance(resp.data, list):
            for row in resp.data:
                if not isinstance(row, dict):
                    continue
                o_px = to_decimal(row.get("o"))
                h_px = to_decimal(row.get("h"))
                l_px = to_decimal(row.get("l"))
                c_px = to_decimal(row.get("c"))
                v_val = to_decimal(row.get("v"))
                t_ms = int(to_decimal(row.get("t")))
                t_s = t_ms // 1000
                if c_px <= Decimal("0") or t_ms <= 0 or t_s <= 0:
                    continue
                candles.append(
                    {
                        "time": t_s,
                        "t": t_ms,
                        "iso": datetime.fromtimestamp(t_s, tz=timezone.utc).strftime("%m-%d %H:%M"),
                        "o": str(o_px),
                        "h": str(h_px),
                        "l": str(l_px),
                        "c": str(c_px),
                        "v": str(v_val),
                    }
                )
    except Exception:
        candles = []

    # Fallback to DefiLlama spot chart when asset isn't listed on Hyperliquid
    if not candles and defillama_coin_key:
        source = "defillama_spot"
        try:
            if interval == "15m":
                llama_period = "15m"
                llama_span = max(2, min(clamped_hours * 4, MAX_LLAMA_SPAN))
                served_hours = max(1, llama_span // 4)
            elif interval == "4h":
                llama_period = "4h"
                llama_span = max(2, min((clamped_hours + 3) // 4, MAX_LLAMA_SPAN))
                served_hours = llama_span * 4
            else:
                llama_period = "1h"
                llama_span = max(2, min(clamped_hours, MAX_LLAMA_SPAN))
                served_hours = llama_span
            url = f"{_COINS_LLAMA_CHART_BASE}/{defillama_coin_key}?period={llama_period}&span={llama_span}"
            resp2 = await proxy_aware_get(
                url,
                allow_hosts={"coins.llama.fi"},
                timeout_s=8.0,
            )
            if resp2.status_code == 200 and isinstance(resp2.data, dict):
                coins_map = resp2.data.get("coins") or {}
                coin_entry = coins_map.get(defillama_coin_key) or (next(iter(coins_map.values())) if coins_map else None)
                prices = (coin_entry or {}).get("prices") or []
                for idx, pt in enumerate(prices):
                    px = to_decimal(pt.get("price"))
                    ts_s = int(to_decimal(pt.get("timestamp")))
                    if px <= Decimal("0") or ts_s <= 0:
                        continue
                    prev_px = to_decimal(prices[idx - 1].get("price"), px) if idx > 0 else px
                    hi = max(prev_px, px)
                    lo = min(prev_px, px)
                    candles.append(
                        {
                            "time": ts_s,
                            "t": ts_s * 1000,
                            "iso": datetime.fromtimestamp(ts_s, tz=timezone.utc).strftime("%m-%d %H:%M"),
                            "o": str(prev_px),
                            "h": str(hi),
                            "l": str(lo),
                            "c": str(px),
                            "v": "0",
                        }
                    )
        except Exception:
            candles = []

    result = _summarize_candles(
        symbol=sym,
        source=source,
        interval=interval,
        candles=candles,
        hours=served_hours,
    )
    if result["candles"]:
        _CANDLE_CACHE[cache_key] = (now_s, result)
    return result
