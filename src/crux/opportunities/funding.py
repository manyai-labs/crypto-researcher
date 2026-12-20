"""Hyperliquid Hourly Funding History Capture & Exact-Decimal Realized Funding Accrual (CRUX-39).

Hard Invariants:
- 100% `decimal.Decimal` arithmetic (ZERO `float` calls).
- Settled vs live-estimate separation: `metaAndAssetCtxs` writes `source='estimate'` (for mark price & live preview)
  and NEVER overwrites official `source='settled'` records fetched from Hyperliquid `/info {"type": "fundingHistory"}`.
- Realized accrual uses settlement notional (`position_qty * settlement_mark_price`) whenever entry & settlement
  mark prices are available, falling back to remaining notional (`eff_size`), respecting TP1 50% size reduction.
- Hyperliquid funding sign convention: positive `funding_1h_rate` means LONG pays SHORT (`-notional * rate` for LONG,
  `+notional * rate` for SHORT); negative `funding_1h_rate` means SHORT pays LONG.
- All external HTTP calls route strictly through SSRF-hardened `proxy_aware_post` (`follow_redirects=False`).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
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


def expected_settlement_hours(opened_at_utc: datetime, until_utc: datetime) -> list[datetime]:
    """Return every UTC top-of-hour settlement timestamp strictly in `(opened_at_utc, until_utc]`."""
    open_dt = _parse_utc_dt(opened_at_utc)
    end_dt = _parse_utc_dt(until_utc)
    if open_dt is None or end_dt is None or end_dt <= open_dt:
        return []
    first = floor_to_utc_hour(open_dt) + timedelta(hours=1)
    last = floor_to_utc_hour(end_dt)
    if first > last:
        return []
    out: list[datetime] = []
    cur = first
    while cur <= last:
        out.append(cur)
        cur += timedelta(hours=1)
    return out


def record_hl_funding_snapshot_from_markets(
    store: CruxStore,
    all_hl_markets: dict[str, HyperliquidPerpMarket],
    *,
    now: datetime | None = None,
) -> int:
    """Persist live `metaAndAssetCtxs` funding estimates & mark prices (`source='estimate'`, never overwrites settled)."""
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
                "source": "estimate",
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
    """Fetch official settled hourly Hyperliquid funding history ($0 keyless POST `/info` via SSRF-hardened client)."""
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
                "source": "settled",
            }
        )
    return out


async def ensure_settled_hl_funding_history(
    store: CruxStore,
    coin: str,
    *,
    opened_at_utc: datetime,
    until_utc: datetime,
    timeout_s: float = 8.0,
) -> int:
    """Reconcile any missing settled hourly HL funding rows in `(opened_at_utc, until_utc]` via `/info fundingHistory`."""
    expected = expected_settlement_hours(opened_at_utc, until_utc)
    if not expected:
        return 0
    existing = store.list_hl_funding_history(
        coin,
        since_utc=expected[0],
        until_utc=expected[-1],
        limit=0,
        settled_only=True,
    )
    covered = {floor_to_utc_hour(dt) for r in existing if (dt := _parse_utc_dt(r.get("ts_utc"))) is not None}
    missing = [h for h in expected if h not in covered]
    if not missing:
        return 0
    # Hyperliquid returns up to ~500 rows per call; chunk in 400h windows for long holding periods
    total_upserted = 0
    cursor_start = missing[0]
    last_needed = missing[-1]
    while cursor_start <= last_needed:
        chunk_end = min(last_needed, cursor_start + timedelta(hours=399))
        fetched = await fetch_hl_funding_history(
            coin,
            start_time_ms=int(cursor_start.timestamp() * 1000),
            end_time_ms=int((chunk_end + timedelta(minutes=5)).timestamp() * 1000),
            timeout_s=timeout_s,
        )
        if fetched:
            total_upserted += store.upsert_hl_funding_history(fetched)
        cursor_start = chunk_end + timedelta(hours=1)
    return total_upserted


def compute_accrued_funding_usd(
    *,
    direction: str,
    size_usd: Decimal,
    opened_at_utc: datetime,
    until_utc: datetime,
    funding_rows: list[dict[str, Any]],
    entry_price_usd: Decimal | None = None,
    tp1_hit_at_utc: datetime | None = None,
    remaining_size_usd: Decimal | None = None,
    settled_only: bool = True,
) -> Decimal:
    """Integrate realized hourly Hyperliquid funding cashflows strictly in Decimal over `(opened_at_utc, until_utc]`.

    - Positive return = funding RECEIVED (credit).
    - Negative return = funding PAID (drag).
    - Uses settlement notional (`qty * settlement_mark_price`) when both `entry_price_usd > 0` and row
      `mark_price_usd > 0` are present; falls back cleanly to `eff_size`.
    - Respects 50% size reduction after `tp1_hit_at_utc` when `remaining_size_usd` is supplied.
    - When `settled_only=True` (default), excludes unsettled `source='estimate'` observations from realized cashflows.
    """
    if size_usd <= Decimal("0") or not funding_rows:
        return Decimal("0.00")
    open_dt = _parse_utc_dt(opened_at_utc)
    end_dt = _parse_utc_dt(until_utc)
    if open_dt is None or end_dt is None or end_dt <= open_dt:
        return Decimal("0.00")
    tp1_dt = _parse_utc_dt(tp1_hit_at_utc) if tp1_hit_at_utc is not None else None
    is_short = "SHORT" in direction.strip().upper()
    valid_entry = entry_price_usd if (entry_price_usd is not None and entry_price_usd > Decimal("0")) else None

    # Deduplicate by UTC hour; settled rows take precedence over estimates
    by_hour: dict[datetime, tuple[Decimal, Decimal | None, str]] = {}
    for row in funding_rows:
        src = str(row.get("source") or "settled").strip().lower()
        if settled_only and src != "settled":
            continue
        bar_dt = _parse_utc_dt(row.get("ts_utc"))
        if bar_dt is None:
            continue
        bar_h = floor_to_utc_hour(bar_dt)
        if bar_h <= open_dt or bar_h > end_dt:
            continue
        rate = to_decimal(row.get("funding_1h_rate"), default=Decimal("0"))
        if not rate.is_finite():
            continue
        mark_raw = row.get("mark_price_usd")
        mark_px = to_decimal(mark_raw, default=Decimal("0")) if mark_raw is not None else Decimal("0")
        valid_mark = mark_px if mark_px > Decimal("0") else None
        prev = by_hour.get(bar_h)
        if prev is not None and prev[2] == "settled" and src != "settled":
            continue
        by_hour[bar_h] = (rate, valid_mark if valid_mark is not None else (prev[1] if prev else None), src)

    total = Decimal("0")
    for bar_h in sorted(by_hour):
        rate, bar_mark_px, _src = by_hour[bar_h]
        eff_size = (
            remaining_size_usd
            if (tp1_dt is not None and bar_h > tp1_dt and remaining_size_usd is not None and remaining_size_usd >= Decimal("0"))
            else size_usd
        )
        if eff_size <= Decimal("0"):
            continue
        if valid_entry is not None and bar_mark_px is not None:
            qty = eff_size / valid_entry
            settlement_notional = qty * bar_mark_px
        else:
            settlement_notional = eff_size
        # Positive HL rate: LONG pays (-), SHORT receives (+)
        cashflow = (settlement_notional * rate) if is_short else (-settlement_notional * rate)
        total += cashflow

    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def compute_trade_accrued_funding_detail(
    *,
    store: CruxStore,
    trade: dict[str, Any],
    until_utc: datetime | None = None,
    settled_only: bool = True,
) -> dict[str, Any]:
    """Return accrued funding + coverage telemetry distinguishing missing intervals from genuine zero funding."""
    sym = str(trade.get("asset_symbol") or "").strip().upper()
    open_dt = _parse_utc_dt(trade.get("opened_at_utc"))
    end_dt = _parse_utc_dt(until_utc) or datetime.now(timezone.utc)
    orig_size = to_decimal(trade.get("size_usd"), default=Decimal("0"))
    if not sym or open_dt is None or orig_size <= Decimal("0") or end_dt <= open_dt:
        return {
            "funding_usd": Decimal("0.00"),
            "expected_hours": 0,
            "covered_hours": 0,
            "missing_hours": 0,
            "is_complete": True,
        }

    expected = expected_settlement_hours(open_dt, end_dt)
    if not expected:
        return {
            "funding_usd": Decimal("0.00"),
            "expected_hours": 0,
            "covered_hours": 0,
            "missing_hours": 0,
            "is_complete": True,
        }

    rem_raw = trade.get("remaining_size_usd")
    rem_size = to_decimal(rem_raw, default=orig_size) if rem_raw is not None else orig_size
    entry_px = to_decimal(trade.get("entry_price_usd"), default=Decimal("0"))
    tp1_dt = _parse_utc_dt(trade.get("tp1_hit_at_utc"))
    if str(trade.get("status") or "").upper() == "CLOSED" and rem_size <= Decimal("0") and tp1_dt is not None:
        # Closed trades zero remaining_size_usd; restore the 50% post-TP1 notional held between tp1_hit_at_utc and close
        rem_size = (orig_size * Decimal("0.5")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    rows = store.list_hl_funding_history(
        sym,
        since_utc=expected[0],
        until_utc=expected[-1],
        limit=0,
        settled_only=settled_only,
    )
    covered_set = {floor_to_utc_hour(dt) for r in rows if (dt := _parse_utc_dt(r.get("ts_utc"))) is not None}
    covered_count = sum(1 for h in expected if h in covered_set)
    funding_usd = compute_accrued_funding_usd(
        direction=str(trade.get("direction") or "LONG"),
        size_usd=orig_size,
        opened_at_utc=open_dt,
        until_utc=end_dt,
        funding_rows=rows,
        entry_price_usd=entry_px if entry_px > Decimal("0") else None,
        tp1_hit_at_utc=tp1_dt,
        remaining_size_usd=rem_size,
        settled_only=settled_only,
    )
    missing = max(0, len(expected) - covered_count)
    return {
        "funding_usd": funding_usd,
        "expected_hours": len(expected),
        "covered_hours": covered_count,
        "missing_hours": missing,
        "is_complete": missing == 0,
    }


def compute_trade_accrued_funding_usd(
    *,
    store: CruxStore,
    trade: dict[str, Any],
    until_utc: datetime | None = None,
    settled_only: bool = True,
) -> Decimal:
    """Compute realized hourly funding accrued on an open or closing trade using stored settled `hl_funding_history`."""
    detail = compute_trade_accrued_funding_detail(
        store=store,
        trade=trade,
        until_utc=until_utc,
        settled_only=settled_only,
    )
    return detail["funding_usd"]
