"""Hyperliquid Hourly Funding History Capture & Exact-Decimal Realized Funding Accrual (CRUX-39).

Hard Invariants:
- 100% `decimal.Decimal` arithmetic (ZERO `float` calls).
- Hyperliquid funding sign convention: positive `funding_1h_rate` means LONG pays SHORT (`-size * rate` for LONG,
  `+size * rate` for SHORT); negative `funding_1h_rate` means SHORT pays LONG.
- All external HTTP calls route strictly through SSRF-hardened `proxy_aware_post` (`follow_redirects=False`).
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any

from ..proxy.clients.transport import proxy_aware_post
from ..storage.factory import CruxStore
from .universe import HyperliquidPerpMarket, to_decimal

_HL_INFO_URL = "https://api.hyperliquid.xyz/info"
_EIGHT_HOURS_IN_BPS = Decimal("80000")  # funding_8h_bps = funding_1h_rate * 8 * 10000


def floor_to_utc_hour(dt: datetime) -> datetime:
    """Normalize any datetime to its UTC top-of-hour timestamp."""
    utc_dt = dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return utc_dt.replace(minute=0, second=0, microsecond=0)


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


def record_hl_funding_snapshot_from_markets(
    store: CruxStore,
    all_hl_markets: dict[str, HyperliquidPerpMarket],
    *,
    now: datetime | None = None,
) -> int:
    """Persist current top-of-hour HL 1h funding rates from already-fetched `metaAndAssetCtxs` (0 extra HTTP calls)."""
    if not all_hl_markets:
        return 0
    hour_dt = floor_to_utc_hour(now or datetime.now(timezone.utc))
    rows: list[dict[str, Any]] = []
    for coin, mkt in all_hl_markets.items():
        rate_1h = (mkt.funding_8h_bps / _EIGHT_HOURS_IN_BPS).quantize(Decimal("0.0000000001"), rounding=ROUND_HALF_EVEN)
        rows.append(
            {
                "ts_utc": hour_dt,
                "coin": coin.strip().upper(),
                "funding_1h_rate": str(rate_1h),
                "mark_price_usd": str(mkt.mark_price_usd) if mkt.mark_price_usd > Decimal("0") else None,
            }
        )
    return store.upsert_hl_funding_history(rows)


async def fetch_hl_funding_history(
    coin: str,
    *,
    start_time_ms: int,
    end_time_ms: int | None = None,
    timeout_s: float = 10.0,
) -> list[dict[str, Any]]:
    """Fetch official hourly Hyperliquid funding history ($0 keyless POST `/info` via SSRF-hardened client)."""
    sym = coin.strip().upper()
    if not sym:
        return []
    body: dict[str, Any] = {
        "type": "fundingHistory",
        "coin": sym,
        "startTime": int(start_time_ms),
    }
    if end_time_ms is not None:
        body["endTime"] = int(end_time_ms)
    try:
        resp = await proxy_aware_post(
            _HL_INFO_URL,
            allow_hosts={"api.hyperliquid.xyz"},
            json_body=body,
            timeout_s=timeout_s,
        )
    except Exception:
        return []
    if resp.status_code != 200 or not isinstance(resp.data, list):
        return []

    out: list[dict[str, Any]] = []
    for item in resp.data:
        if not isinstance(item, dict):
            continue
        raw_t = item.get("time")
        raw_rate = item.get("fundingRate")
        if raw_t is None or raw_rate is None:
            continue
        try:
            t_ms = int(Decimal(str(raw_t)))
            rate = Decimal(str(raw_rate))
        except (InvalidOperation, ValueError, TypeError):
            continue
        if t_ms <= 0 or not rate.is_finite():
            continue
        ts_dt = floor_to_utc_hour(datetime.fromtimestamp(t_ms / 1000.0, tz=timezone.utc))
        out.append(
            {
                "ts_utc": ts_dt,
                "coin": sym,
                "funding_1h_rate": str(rate),
                "mark_price_usd": None,
            }
        )
    return out


def compute_accrued_funding_usd(
    *,
    direction: str,
    size_usd: Decimal,
    opened_at_utc: datetime,
    until_utc: datetime,
    funding_rows: list[dict[str, Any]],
    tp1_hit_at_utc: datetime | None = None,
    remaining_size_usd: Decimal | None = None,
) -> Decimal:
    """Integrate realized hourly Hyperliquid funding cashflows strictly in Decimal over `(opened_at_utc, until_utc]`.

    - Positive return = funding RECEIVED (credit).
    - Negative return = funding PAID (drag).
    - Respects 50% size reduction after `tp1_hit_at_utc` when `remaining_size_usd` is supplied.
    """
    if size_usd <= Decimal("0") or not funding_rows:
        return Decimal("0.00")
    open_dt = _parse_utc_dt(opened_at_utc)
    end_dt = _parse_utc_dt(until_utc)
    if open_dt is None or end_dt is None or end_dt <= open_dt:
        return Decimal("0.00")
    tp1_dt = _parse_utc_dt(tp1_hit_at_utc) if tp1_hit_at_utc is not None else None
    is_short = "SHORT" in direction.strip().upper()

    # Deduplicate by UTC hour so duplicate inputs can never double-charge a settlement interval
    by_hour: dict[datetime, Decimal] = {}
    for row in funding_rows:
        bar_dt = _parse_utc_dt(row.get("ts_utc"))
        if bar_dt is None:
            continue
        bar_h = floor_to_utc_hour(bar_dt)
        if bar_h <= open_dt or bar_h > end_dt:
            continue
        rate = to_decimal(row.get("funding_1h_rate"), default=Decimal("0"))
        if not rate.is_finite():
            continue
        by_hour[bar_h] = rate

    total = Decimal("0")
    for bar_h in sorted(by_hour):
        rate = by_hour[bar_h]
        eff_size = (
            remaining_size_usd
            if (tp1_dt is not None and bar_h > tp1_dt and remaining_size_usd is not None and remaining_size_usd >= Decimal("0"))
            else size_usd
        )
        if eff_size <= Decimal("0"):
            continue
        # Positive HL rate: LONG pays (-), SHORT receives (+)
        cashflow = (eff_size * rate) if is_short else (-eff_size * rate)
        total += cashflow

    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def compute_trade_accrued_funding_usd(
    *,
    store: CruxStore,
    trade: dict[str, Any],
    until_utc: datetime | None = None,
) -> Decimal:
    """Compute realized hourly funding accrued on an open or closing trade using stored `hl_funding_history`."""
    sym = str(trade.get("asset_symbol") or "").strip().upper()
    open_dt = _parse_utc_dt(trade.get("opened_at_utc"))
    end_dt = _parse_utc_dt(until_utc) or datetime.now(timezone.utc)
    orig_size = to_decimal(trade.get("size_usd"), default=Decimal("0"))
    if not sym or open_dt is None or orig_size <= Decimal("0") or end_dt <= open_dt:
        return Decimal("0.00")

    rem_raw = trade.get("remaining_size_usd")
    rem_size = to_decimal(rem_raw, default=orig_size) if rem_raw is not None else orig_size
    tp1_dt = _parse_utc_dt(trade.get("tp1_hit_at_utc"))
    rows = store.list_hl_funding_history(sym, since_utc=open_dt, until_utc=end_dt, limit=2000)
    return compute_accrued_funding_usd(
        direction=str(trade.get("direction") or "LONG"),
        size_usd=orig_size,
        opened_at_utc=open_dt,
        until_utc=end_dt,
        funding_rows=rows,
        tp1_hit_at_utc=tp1_dt,
        remaining_size_usd=rem_size,
    )
