"""Automatic Paper-Trading & Open-Journal Stop/Target Telegram Monitor.

Hard Invariants:
- 100% Decimal financial arithmetic (ZERO float calls).
- Forward-only entry integrity (Gate V5.1): never opens expired setups and never books retrospective PnL at an
  old locked price — uses live mark prices when available and rejects stale (>30m) setups without live marks.
- Universal Gate D2 fail-closed enforcement: every outgoing journal trigger alert builds a verified EvidenceReceipt
  and passes `lint_markdown_output` before delivery.
- Non-duplicating & deduplicated alerts: stop-hit and target-hit Telegram pings fire at most once per open trade.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

from ..daemon.notifier import deliver_delta_brief
from ..gates.citation_linter import lint_markdown_output
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from ..storage.bitemporal import compute_trade_pnl_decimal
from ..storage.factory import CruxStore
from .charts import fetch_live_hl_mark_prices, parse_invalidation_price_decimal
from .funding import (
    compute_trade_accrued_funding_detail,
    ensure_settled_hl_funding_history,
)
from .universe import make_canonical_asset_for_signal, to_decimal

DEFAULT_PAPER_SIZE_USD = Decimal("1000")
DEFAULT_PAPER_MIN_SCORE = Decimal("70")
DEFAULT_PAPER_MAX_OPEN = 12
DEFAULT_PAPER_ALERT_RESERVE = 6
DEFAULT_PAPER_MAX_SAME_DIR = 4
DEFAULT_PAPER_STOP_COOLDOWN_HOURS = 48
ALERT_PRIORITY_MIN_SCORE = Decimal("80")
DEFAULT_FALLBACK_STOP_PCT = Decimal("6.0")
EARLY_BE_TRIGGER_R = Decimal("0.70")
EARLY_BE_MIN_GAIN_PCT = Decimal("3.0")
FEE_COVERED_BE_BUFFER_PCT = Decimal("0.25")  # +0.25% favorable side covers 12 bps roundtrip + slippage cushion
TRAILING_ACTIVATE_R = Decimal("1.25")
TRAILING_LOCK_FRACTION = Decimal("0.65")  # Lock 65% of peak favorable gain
TRAILING_MIN_ROOM_R = Decimal("0.65")  # Maintain at least 0.65R breathing room below/above peak
MAX_FALLBACK_REF_AGE_MINUTES = 30
PAPER_ROUNDTRIP_COST_BPS = Decimal("12.0")  # 7 bps HL taker (2x 3.5) + 5 bps slippage
PEAK_WRITE_DEADBAND_PCT = Decimal("0.25")  # Skip peak-only DB writes on <0.25% micro-ticks (stops/stages write immediately)
_SCRIPT_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest() if Path(__file__).exists() else "0" * 64


def _peak_exceeds_deadband(stored_peak: Decimal, new_peak: Decimal) -> bool:
    """Return True when `new_peak` moves past `stored_peak` by >= PEAK_WRITE_DEADBAND_PCT (or peak uninitialized)."""
    if new_peak <= Decimal("0"):
        return False
    if stored_peak <= Decimal("0"):
        return True
    delta_pct = (abs(new_peak - stored_peak) / stored_peak) * Decimal("100")
    return delta_pct >= PEAK_WRITE_DEADBAND_PCT


def is_auto_paper_enabled() -> bool:
    """Return True when CRUX_AUTO_PAPER_TRADE=1 is enabled in the environment."""
    return os.getenv("CRUX_AUTO_PAPER_TRADE", "0").strip() == "1"


def is_paper_fee_accounting_enabled() -> bool:
    """Return True when CRUX_PAPER_INCLUDE_FEES=1 is enabled for realistic fee/slippage deductions."""
    return os.getenv("CRUX_PAPER_INCLUDE_FEES", "0").strip() == "1"


def get_paper_max_same_direction() -> int:
    """Cap simultaneous open auto-paper trades in one direction so correlated alt exposure never piles up."""
    raw = os.getenv("CRUX_PAPER_MAX_SAME_DIR", "").strip()
    try:
        parsed = int(raw) if raw else DEFAULT_PAPER_MAX_SAME_DIR
    except ValueError:
        parsed = DEFAULT_PAPER_MAX_SAME_DIR
    return max(1, min(parsed, 30))


def is_leg_quarantine_enabled() -> bool:
    return os.getenv("CRUX_DISABLE_LEG_QUARANTINE", "0").strip() != "1"


def get_paper_size_usd() -> Decimal:
    raw = os.getenv("CRUX_PAPER_SIZE_USD", "").strip()
    val = to_decimal(raw, default=DEFAULT_PAPER_SIZE_USD) if raw else DEFAULT_PAPER_SIZE_USD
    if not val.is_finite() or val <= Decimal("0") or val > Decimal("10000000"):
        return DEFAULT_PAPER_SIZE_USD
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def get_paper_min_score() -> Decimal:
    raw = os.getenv("CRUX_PAPER_MIN_SCORE", "").strip()
    val = to_decimal(raw, default=DEFAULT_PAPER_MIN_SCORE) if raw else DEFAULT_PAPER_MIN_SCORE
    if not val.is_finite() or val < Decimal("40") or val > Decimal("100"):
        return DEFAULT_PAPER_MIN_SCORE
    return val


def get_paper_max_open() -> int:
    raw = os.getenv("CRUX_PAPER_MAX_OPEN", "").strip()
    try:
        parsed = int(raw) if raw else DEFAULT_PAPER_MAX_OPEN
    except ValueError:
        parsed = DEFAULT_PAPER_MAX_OPEN
    return max(1, min(parsed, 50))


def get_paper_alert_reserve() -> int:
    """Extra paper-book slots reserved exclusively for Score >= 80 Telegram alert-grade setups."""
    raw = os.getenv("CRUX_PAPER_ALERT_RESERVE", "").strip()
    try:
        parsed = int(raw) if raw else DEFAULT_PAPER_ALERT_RESERVE
    except ValueError:
        parsed = DEFAULT_PAPER_ALERT_RESERVE
    return max(0, min(parsed, 15))


def get_paper_stop_cooldown_hours() -> int:
    """Cooldown hours blocking re-entry on (symbol, direction) after a genuine losing STOP_HIT."""
    raw = os.getenv("CRUX_PAPER_STOP_COOLDOWN_HOURS", "").strip()
    try:
        parsed = int(raw) if raw else DEFAULT_PAPER_STOP_COOLDOWN_HOURS
    except ValueError:
        parsed = DEFAULT_PAPER_STOP_COOLDOWN_HOURS
    return max(0, min(parsed, 168))


def compute_profit_ratchet_levels(
    *,
    direction: str,
    entry_price_usd: Decimal,
    initial_stop_price_usd: Decimal,
    current_stop_price_usd: Decimal,
    live_price_usd: Decimal,
    peak_favorable_price_usd: Decimal | None = None,
    current_stage: str = "INITIAL",
    tp1_already_hit: bool = False,
) -> dict[str, Any]:
    """Compute monotonic 3-stage profit-locking stop levels strictly in Decimal (INITIAL -> BREAKEVEN -> TRAILING).

    Stages:
    - Stage 1 (BREAKEVEN): peak favorable move >= +0.70R AND >= +3.0% -> lock fee-covered BE (+0.25%).
    - Stage 2 (TP1): handled atomically by `record_journal_tp1_partial` (books 50%, sets BE, arms TRAILING).
    - Stage 3 (TRAILING): once peak >= +1.25R (or already trailing past +1.25R) -> dynamically trail off peak,
      locking `min(65% of peak gain, peak gain - 0.65R)` while never looser than fee-covered BE and never
      crossing past `live_price_usd`.
    """
    stage_rank = {"INITIAL": 0, "BREAKEVEN": 1, "TRAILING": 2}
    norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
    cur_stage = str(current_stage or "INITIAL").strip().upper()
    if cur_stage not in stage_rank:
        cur_stage = "INITIAL"

    raw_risk = (
        (entry_price_usd - initial_stop_price_usd)
        if norm_dir == "LONG"
        else (initial_stop_price_usd - entry_price_usd)
    )
    risk_dist = (
        raw_risk
        if raw_risk > Decimal("0")
        else (entry_price_usd * (DEFAULT_FALLBACK_STOP_PCT / Decimal("100")))
    )

    prev_peak = (
        peak_favorable_price_usd
        if (peak_favorable_price_usd is not None and peak_favorable_price_usd > Decimal("0"))
        else entry_price_usd
    )
    if norm_dir == "LONG":
        peak_px = max(prev_peak, live_price_usd, entry_price_usd)
        peak_improved = peak_px > prev_peak
        peak_gain_abs = peak_px - entry_price_usd
    else:
        peak_px = min(prev_peak, live_price_usd, entry_price_usd)
        peak_improved = peak_px < prev_peak
        peak_gain_abs = entry_price_usd - peak_px

    peak_gain_pct_raw = (
        (peak_gain_abs / entry_price_usd) * Decimal("100")
        if entry_price_usd > Decimal("0")
        else Decimal("0")
    )
    peak_r_raw = (
        peak_gain_abs / risk_dist
        if risk_dist > Decimal("0")
        else Decimal("0")
    )
    peak_gain_pct = peak_gain_pct_raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    peak_r = peak_r_raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

    be_frac = FEE_COVERED_BE_BUFFER_PCT / Decimal("100")
    be_stop = _format_level_decimal(
        entry_price_usd * (Decimal("1") - be_frac)
        if norm_dir == "SHORT"
        else entry_price_usd * (Decimal("1") + be_frac)
    )

    next_stage = cur_stage
    cand_stop = current_stop_price_usd

    # Stage 1: Early Breakeven Protection (+0.70R AND >= +3.0% move using exact unrounded Decimal)
    if peak_r_raw >= EARLY_BE_TRIGGER_R and peak_gain_pct_raw >= EARLY_BE_MIN_GAIN_PCT:
        if stage_rank["BREAKEVEN"] > stage_rank[next_stage]:
            next_stage = "BREAKEVEN"
        if norm_dir == "LONG":
            cand_stop = max(cand_stop, be_stop) if cand_stop > Decimal("0") else be_stop
        else:
            cand_stop = min(cand_stop, be_stop) if cand_stop > Decimal("0") else be_stop

    # Stage 3: Runner Profit Trail (once TP1 booked and/or runner reaches >= +1.25R exact unrounded)
    if tp1_already_hit or peak_r_raw >= TRAILING_ACTIVATE_R:
        if stage_rank["TRAILING"] > stage_rank[next_stage]:
            next_stage = "TRAILING"
        if norm_dir == "LONG":
            cand_stop = max(cand_stop, be_stop) if cand_stop > Decimal("0") else be_stop
        else:
            cand_stop = min(cand_stop, be_stop) if cand_stop > Decimal("0") else be_stop

        if peak_r_raw >= TRAILING_ACTIVATE_R:
            lock_gain = peak_gain_abs * TRAILING_LOCK_FRACTION
            room_capped_gain = peak_gain_abs - (risk_dist * TRAILING_MIN_ROOM_R)
            eff_locked_gain = min(lock_gain, room_capped_gain)
            if eff_locked_gain > Decimal("0"):
                trail_raw = (
                    max(entry_price_usd * Decimal("0.10"), entry_price_usd - eff_locked_gain)
                    if norm_dir == "SHORT"
                    else (entry_price_usd + eff_locked_gain)
                )
                trail_stop = _format_level_decimal(trail_raw)
                if norm_dir == "LONG":
                    cand_stop = max(cand_stop, be_stop, trail_stop)
                else:
                    cand_stop = min(cand_stop, be_stop, trail_stop)

    # Monotonic enforcement & protective-side guard (never loosen stop, never jump past live mark)
    final_stop = current_stop_price_usd
    if cand_stop > Decimal("0"):
        if norm_dir == "LONG":
            safe_cap = _format_level_decimal(live_price_usd * Decimal("0.995"))
            bounded = min(cand_stop, safe_cap) if cand_stop >= live_price_usd else cand_stop
            if current_stop_price_usd <= Decimal("0") or bounded > current_stop_price_usd:
                final_stop = bounded
        else:
            safe_floor = _format_level_decimal(live_price_usd * Decimal("1.005"))
            bounded = max(cand_stop, safe_floor) if cand_stop <= live_price_usd else cand_stop
            if current_stop_price_usd <= Decimal("0") or bounded < current_stop_price_usd:
                final_stop = bounded

    stop_tightened = (
        final_stop > Decimal("0")
        and (
            current_stop_price_usd <= Decimal("0")
            or (norm_dir == "LONG" and final_stop > current_stop_price_usd)
            or (norm_dir == "SHORT" and final_stop < current_stop_price_usd)
        )
    )
    # Only promote stage when stop has genuinely reached protective territory (or TP1 already hit)
    if next_stage != cur_stage and not tp1_already_hit:
        stop_is_be_or_better = (
            final_stop > Decimal("0")
            and ((norm_dir == "LONG" and final_stop >= be_stop) or (norm_dir == "SHORT" and final_stop <= be_stop))
        )
        if not stop_is_be_or_better:
            next_stage = cur_stage

    stage_upgraded = stage_rank[next_stage] > stage_rank[cur_stage]
    return {
        "peak_favorable_price_usd": peak_px,
        "next_stop_price_usd": final_stop,
        "next_stage": next_stage,
        "peak_r": peak_r,
        "peak_gain_pct": peak_gain_pct,
        "stop_tightened": stop_tightened,
        "stage_upgraded": stage_upgraded,
        "peak_improved": peak_improved,
    }


def _format_level_decimal(val: Decimal) -> Decimal:
    if val >= Decimal("100"):
        return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    if val >= Decimal("1"):
        return val.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
    if val >= Decimal("0.01"):
        return val.quantize(Decimal("0.00001"), rounding=ROUND_HALF_EVEN)
    return val.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_EVEN)


def compute_stop_and_target_for_setup(
    *,
    entry_price_usd: Decimal,
    direction: str,
    invalidation_condition: str | None = None,
    metrics: dict[str, Any] | None = None,
) -> tuple[Decimal, Decimal]:
    """Derive directionally valid Decimal stop & 2:1 R:R target prices for a setup."""
    norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
    fallback_frac = DEFAULT_FALLBACK_STOP_PCT / Decimal("100")

    parsed_stop_str = parse_invalidation_price_decimal(
        invalidation_condition,
        reference_price_usd=entry_price_usd,
    )
    stop_px = to_decimal(parsed_stop_str, default=Decimal("0")) if parsed_stop_str else Decimal("0")

    # Enforce strict directional separation so stop is always on the adverse side of entry (>= 1% away)
    min_sep = entry_price_usd * Decimal("0.01")
    if norm_dir == "SHORT":
        if stop_px <= entry_price_usd + min_sep:
            stop_px = entry_price_usd * (Decimal("1") + fallback_frac)
    else:
        if stop_px <= Decimal("0") or stop_px >= entry_price_usd - min_sep:
            stop_px = entry_price_usd * (Decimal("1") - fallback_frac)

    stop_px = _format_level_decimal(stop_px)

    # Prefer verified metric target if directionally valid, else compute clean 2:1 R:R target
    target_px = Decimal("0")
    if isinstance(metrics, dict) and metrics.get("target_price_usd"):
        cand = to_decimal(metrics.get("target_price_usd"), default=Decimal("0"))
        if norm_dir == "SHORT" and Decimal("0") < cand < entry_price_usd - min_sep:
            target_px = cand
        elif norm_dir == "LONG" and cand > entry_price_usd + min_sep:
            target_px = cand

    if target_px <= Decimal("0"):
        risk = abs(entry_price_usd - stop_px)
        if norm_dir == "SHORT":
            target_px = max(entry_price_usd * Decimal("0.10"), entry_price_usd - (risk * Decimal("2")))
        else:
            target_px = entry_price_usd + (risk * Decimal("2"))

    target_px = _format_level_decimal(target_px)
    return stop_px, target_px


def derive_optional_target_price_str(
    *,
    entry_price_usd: Decimal | None,
    invalidation_price_usd: str | None,
    direction: str,
    metrics: dict[str, Any] | None = None,
) -> str | None:
    """Return a clean Decimal target price string for UI display when entry & stop/metric are known."""
    if entry_price_usd is None or entry_price_usd <= Decimal("0"):
        return None
    norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
    min_sep = entry_price_usd * Decimal("0.01")
    if isinstance(metrics, dict) and metrics.get("target_price_usd"):
        cand = to_decimal(metrics.get("target_price_usd"), default=Decimal("0"))
        if (norm_dir == "SHORT" and Decimal("0") < cand < entry_price_usd - min_sep) or (
            norm_dir == "LONG" and cand > entry_price_usd + min_sep
        ):
            return format(_format_level_decimal(cand), "f").rstrip("0").rstrip(".") or "0"
    if invalidation_price_usd:
        inv_d = to_decimal(invalidation_price_usd, default=Decimal("0"))
        valid_stop = (norm_dir == "SHORT" and inv_d > entry_price_usd + min_sep) or (
            norm_dir == "LONG" and Decimal("0") < inv_d < entry_price_usd - min_sep
        )
        if valid_stop:
            risk = abs(entry_price_usd - inv_d)
            tgt = (
                max(entry_price_usd * Decimal("0.10"), entry_price_usd - (risk * Decimal("2")))
                if norm_dir == "SHORT"
                else entry_price_usd + (risk * Decimal("2"))
            )
            return format(_format_level_decimal(tgt), "f").rstrip("0").rstrip(".") or "0"
    return None


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def sync_journal_leg_quarantine(
    store: CruxStore,
    *,
    min_closed_trades: int = 8,
    max_win_rate_pct: Decimal = Decimal("45.0"),
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Inspect closed paper_auto trades per (engine, direction) and auto-quarantine bleeding legs to SHADOW_ONLY."""
    import re

    ref_now = now or datetime.now(timezone.utc)
    closed = [
        t
        for t in store.list_journal_trades(status="CLOSED", limit=0)
        if t.get("trade_mode") == "paper_auto"
    ]
    buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for tr in closed:
        eng = str(tr.get("primary_engine") or "").strip().lower()
        if not eng:
            m = re.search(r"Auto-paper\s*·\s*([a-z0-9_]+)", str(tr.get("notes") or ""), re.IGNORECASE)
            eng = m.group(1).lower() if m else "hl_whales"
        d = "SHORT" if "SHORT" in str(tr.get("direction") or "").upper() else "LONG"
        buckets.setdefault((eng, d), []).append(tr)

    updated: list[dict[str, Any]] = []
    for (eng, d), rows in buckets.items():
        n = len(rows)
        if n < min_closed_trades:
            continue
        wins = 0
        total_pct = Decimal("0")
        total_usd = Decimal("0")
        for r in rows:
            pct = to_decimal(r.get("realized_pnl_pct"))
            usd = to_decimal(r.get("realized_pnl_usd"))
            total_pct += pct
            total_usd += usd
            if pct > Decimal("0") or usd > Decimal("0"):
                wins += 1
        wr = ((Decimal(wins) / Decimal(n)) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
        avg_pct = (total_pct / Decimal(n)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        bleeding = total_usd < Decimal("0") and avg_pct < Decimal("0") and wr < max_win_rate_pct
        mode = "SHADOW_ONLY" if bleeding else "LIVE"
        reason = (
            f"Auto-quarantined from paper book: {wins}/{n} wins ({wr}%), avg {avg_pct}%, net ${total_usd}"
            if bleeding
            else f"Paper book healthy: {wins}/{n} wins ({wr}%), avg {avg_pct}%, net ${total_usd}"
        )
        store.upsert_engine_leg_policy(
            engine=eng,
            direction=d,
            source="paper",
            mode=mode,
            resolved_n=n,
            avg_exec_return_pct=avg_pct,
            win_rate_pct=wr,
            reason=reason,
            updated_at_utc=ref_now,
        )
        updated.append({"engine": eng, "direction": d, "mode": mode, "n": n, "win_rate_pct": str(wr), "avg_pct": str(avg_pct)})
    return updated


def auto_log_paper_trades(
    *,
    store: CruxStore,
    setups: list[dict[str, Any]] | None = None,
    live_mark_prices: dict[str, Decimal] | None = None,
    min_score: Decimal | None = None,
    size_usd: Decimal | None = None,
    max_open: int | None = None,
    alert_reserve: int | None = None,
    max_same_direction: int | None = None,
    stop_cooldown_hours: int | None = None,
    enforce_quarantine: bool | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Automatically open forward-only paper trades with directional cap, 48h stop-out cooldown & SHADOW_ONLY probation.

    Score >= 80 (Telegram alert-grade) setups are evaluated first and may use up to `alert_reserve`
    additional slots beyond `max_open` so lower-scoring 70-79 trades can never starve high-conviction alerts.
    """
    ref_now = now or datetime.now(timezone.utc)
    score_floor = min_score if min_score is not None else get_paper_min_score()
    pos_size = size_usd if size_usd is not None else get_paper_size_usd()
    open_cap = max_open if max_open is not None else get_paper_max_open()
    reserve = max(0, alert_reserve) if alert_reserve is not None else get_paper_alert_reserve()
    dir_cap = max_same_direction if max_same_direction is not None else get_paper_max_same_direction()
    cooldown_h = (
        max(0, stop_cooldown_hours)
        if stop_cooldown_hours is not None
        else get_paper_stop_cooldown_hours()
    )
    do_quarantine = is_leg_quarantine_enabled() if enforce_quarantine is None else enforce_quarantine
    hard_cap = open_cap + reserve

    if do_quarantine:
        sync_journal_leg_quarantine(store, now=ref_now)

    open_trades = store.list_journal_trades(status="OPEN", limit=0)
    open_paper = [t for t in open_trades if t.get("trade_mode") == "paper_auto"]
    open_paper_count = len(open_paper)
    open_dir_counts: dict[str, int] = {"LONG": 0, "SHORT": 0}
    for t in open_paper:
        td = "SHORT" if "SHORT" in str(t.get("direction") or "").upper() else "LONG"
        open_dir_counts[td] += 1
    if open_paper_count >= hard_cap:
        return []

    candidates = (
        list(setups)
        if setups is not None
        else store.list_opportunity_setups(status="OPEN", min_score=score_floor, limit=25)
    )
    candidates.sort(key=lambda s: to_decimal(s.get("score")), reverse=True)

    opened: list[dict[str, Any]] = []
    for setup in candidates:
        if open_paper_count >= hard_cap:
            break
        score_d = to_decimal(setup.get("score"))
        if score_d < score_floor:
            continue
        is_alert_grade = score_d >= ALERT_PRIORITY_MIN_SCORE
        if not is_alert_grade and open_paper_count >= open_cap:
            continue

        # Never admit already-expired setups into live paper trading
        resolve_dt = _parse_iso_utc(setup.get("resolve_at_utc"))
        if resolve_dt is not None and resolve_dt <= ref_now:
            continue

        setup_id = str(setup.get("setup_id") or "").strip()
        sym = str(setup.get("asset_symbol") or "").strip().upper()
        direction = str(setup.get("direction") or "LONG")
        norm_dir = "SHORT" if "SHORT" in direction.upper() else "LONG"
        engine = str(setup.get("primary_engine") or "scanner").strip().lower()
        if not sym:
            continue
        if "WATCH" in direction.upper():
            continue

        # Enforce automated SHADOW_ONLY quarantine on bleeding (engine, direction) legs
        if do_quarantine and store.is_engine_leg_shadow_only(engine, norm_dir):
            continue

        # Enforce correlated directional cap (alert-grade 80+ gets +2 directional reserve)
        eff_dir_cap = dir_cap + (2 if is_alert_grade else 0)
        if open_dir_counts.get(norm_dir, 0) >= eff_dir_cap:
            continue

        if setup_id and store.has_journal_trade_for_setup(setup_id):
            continue
        if store.has_open_journal_trade_for_symbol(sym, direction=direction):
            continue
        if cooldown_h > 0 and store.has_recent_stop_loss_for_symbol(
            sym,
            direction=direction,
            within_hours=cooldown_h,
            now=ref_now,
        ):
            continue

        # Forward-only entry price: prefer live mark price; only use setup reference price if freshly minted (<=30m)
        live_px = live_mark_prices.get(sym) if live_mark_prices is not None else None
        if live_px is not None and live_px > Decimal("0"):
            entry_px = live_px
            use_setup_levels = False
            created_dt = _parse_iso_utc(setup.get("created_at_utc"))
            if created_dt is not None and (ref_now - created_dt) <= timedelta(minutes=MAX_FALLBACK_REF_AGE_MINUTES):
                use_setup_levels = True
        else:
            created_dt = _parse_iso_utc(setup.get("created_at_utc"))
            if created_dt is not None and (ref_now - created_dt) > timedelta(minutes=MAX_FALLBACK_REF_AGE_MINUTES):
                continue
            entry_px = to_decimal(setup.get("reference_price_usd"), default=Decimal("0"))
            use_setup_levels = True

        if entry_px <= Decimal("0"):
            continue

        inv_obj = setup.get("invalidation")
        inv_cond = str(inv_obj.get("condition") or "") if (use_setup_levels and isinstance(inv_obj, dict)) else None
        metrics = setup.get("metrics") if (use_setup_levels and isinstance(setup.get("metrics"), dict)) else None
        stop_px, target_px = compute_stop_and_target_for_setup(
            entry_price_usd=entry_px,
            direction=direction,
            invalidation_condition=inv_cond,
            metrics=metrics,
        )
        # Derive +1R TP1 for scaled 50% partial profit + breakeven stop trail
        risk = abs(entry_px - stop_px)
        tp1_px = _format_level_decimal(
            max(entry_px * Decimal("0.15"), entry_px - risk) if norm_dir == "SHORT" else (entry_px + risk)
        )
        if isinstance(metrics, dict) and metrics.get("tp1_price_usd"):
            cand_tp1 = to_decimal(metrics.get("tp1_price_usd"), default=Decimal("0"))
            min_sep = entry_px * Decimal("0.01")
            if (norm_dir == "SHORT" and Decimal("0") < cand_tp1 < entry_px - min_sep) or (
                norm_dir == "LONG" and cand_tp1 > entry_px + min_sep
            ):
                tp1_px = _format_level_decimal(cand_tp1)

        horizon = str(setup.get("horizon") or "3d")
        try:
            trade = store.open_journal_trade(
                asset_symbol=sym,
                direction=direction,
                entry_price_usd=entry_px,
                display_name=str(setup.get("display_name") or sym),
                setup_id=setup_id or None,
                protocol_slug=setup.get("protocol_slug"),
                invalidation_price_usd=stop_px,
                target_price_usd=target_px,
                tp1_price_usd=tp1_px,
                size_usd=pos_size,
                trade_mode="paper_auto",
                primary_engine=engine,
                notes=f"Auto-paper · {engine} · score {score_d} · {horizon}",
                opened_at_utc=ref_now,
            )
        except Exception as exc:
            # Cross-process partial unique index prevented duplicate open trade; skip cleanly (#38)
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                continue
            raise
        opened.append(trade)
        open_paper_count += 1
        open_dir_counts[norm_dir] = open_dir_counts.get(norm_dir, 0) + 1

    return opened


def _build_journal_trigger_receipt(
    *,
    trade: dict[str, Any],
    trigger_kind: str,
    live_price_usd: Decimal,
    trigger_level_usd: Decimal | None,
    pnl_pct: Decimal,
    pnl_usd: Decimal | None,
    now: datetime,
) -> EvidenceReceipt:
    sym = str(trade["asset_symbol"]).upper()
    slug = str(trade.get("protocol_slug") or sym.lower())
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    metrics: dict[str, str] = {
        "trade_id": str(trade["trade_id"]),
        "asset_symbol": sym,
        "direction": str(trade["direction"]).upper(),
        "trigger_kind": trigger_kind,
        "entry_price_usd": str(trade["entry_price_usd"]),
        "live_price_usd": str(live_price_usd),
        "pnl_pct": str(pnl_pct),
        "pnl_abs_pct": str(abs(pnl_pct)),
    }
    if trigger_level_usd is not None:
        metrics["trigger_level_usd"] = str(trigger_level_usd)
    if pnl_usd is not None:
        metrics["pnl_usd"] = str(pnl_usd)
        metrics["pnl_abs_usd"] = str(abs(pnl_usd))

    payload_bytes = json.dumps(metrics, sort_keys=True).encode("utf-8")
    rid, psha = EvidenceReceipt.make_receipt_id(payload_bytes, "paper_trader.py", now_iso)
    asset = make_canonical_asset_for_signal(
        entry=None,
        fallback_slug=slug,
        chain_id="perp:hyperliquid",
    )
    return EvidenceReceipt(
        receipt_id=rid,
        canonical_asset=asset,
        verifier_name="paper_trader.py",
        script_sha256=_SCRIPT_SHA,
        source_id=f"hyperliquid_allMids:{sym}:{trade['trade_id']}",
        block_or_bar_ts=now_iso,
        observed_at_utc=now,
        status=EvidenceStatus.VERIFIED,
        freshness_ttl_sec=600,
        raw_payload_sha256=psha,
        extracted_metrics=metrics,
    )


def _format_journal_trigger_brief(
    *,
    trade: dict[str, Any],
    trigger_kind: str,
    live_price_usd: Decimal,
    trigger_level_usd: Decimal | None,
    pnl_pct: Decimal,
    pnl_usd: Decimal | None,
    auto_closed: bool,
    receipt_id: str,
    exit_reason: str | None = None,
) -> str:
    mode_tag = "[AUTO-PAPER]" if trade.get("trade_mode") == "paper_auto" else "[YOUR TRADE]"
    sym = str(trade["asset_symbol"]).upper()
    side = str(trade["direction"]).upper()
    entry_str = str(trade["entry_price_usd"])
    sign = "+" if pnl_pct > Decimal("0") else ""
    usd_part = ""
    if pnl_usd is not None:
        u_sign = "+" if pnl_usd > Decimal("0") else "-" if pnl_usd < Decimal("0") else ""
        usd_part = f" ({u_sign}${abs(pnl_usd):,.2f})"

    if trigger_kind == "stop":
        if exit_reason == "TRAILING_STOP_PROFIT":
            header = f"✅ CRUX TRAILING PROFIT LOCKED {mode_tag} — {sym} {side}"
            lvl_line = f"Trailing stop: ${trigger_level_usd} · Exit mark: ${live_price_usd} [{receipt_id}]"
        elif exit_reason in {"BREAKEVEN_STOP", "TP1_THEN_BREAKEVEN"}:
            header = f"🛡️ CRUX BREAKEVEN EXIT {mode_tag} — {sym} {side}"
            lvl_line = f"Protected stop: ${trigger_level_usd} · Exit mark: ${live_price_usd} [{receipt_id}]"
        else:
            header = f"🛑 CRUX STOP HIT {mode_tag} — {sym} {side}"
            lvl_line = f"Stop level: ${trigger_level_usd} · Live mark: ${live_price_usd} [{receipt_id}]"
    elif trigger_kind == "tp1":
        header = f"🎯 CRUX TP1 HIT (50% Booked · Stop → BE) {mode_tag} — {sym} {side}"
        lvl_line = f"TP1 level: ${trigger_level_usd} · Live mark: ${live_price_usd} [{receipt_id}]"
    elif trigger_kind == "ratchet_be":
        header = f"🔒 CRUX STOP → BREAKEVEN {mode_tag} — {sym} {side}"
        lvl_line = f"Protected stop: ${trigger_level_usd} · Live mark: ${live_price_usd} [{receipt_id}]"
    elif trigger_kind == "ratchet_trail":
        header = f"📈 CRUX TRAILING STOP ACTIVE {mode_tag} — {sym} {side}"
        lvl_line = f"Trailing stop: ${trigger_level_usd} · Live mark: ${live_price_usd} [{receipt_id}]"
    elif trigger_kind == "target":
        header = f"🎯 CRUX TARGET HIT {mode_tag} — {sym} {side}"
        lvl_line = f"Target level: ${trigger_level_usd} · Live mark: ${live_price_usd} [{receipt_id}]"
    else:
        header = f"⏱️ CRUX HORIZON CLOSED {mode_tag} — {sym} {side}"
        lvl_line = f"Setup horizon expired · Exit mark: ${live_price_usd} [{receipt_id}]"

    if trigger_kind == "tp1":
        action_line = "Action: Booked 50% at TP1 and moved stop to fee-covered breakeven."
    elif trigger_kind == "ratchet_be":
        action_line = "Action: Trade protected — stop ratcheted above entry fees."
    elif trigger_kind == "ratchet_trail":
        action_line = "Action: Runner trailing stop active — locking gains automatically."
    elif auto_closed:
        action_line = "Action: Auto-closed paper trade in Journal."
    else:
        action_line = "Action: Open manual trade — review & close on https://crux.aiglobe.tech."

    return "\n".join(
        [
            header,
            f"Entry: ${entry_str} · PnL: {sign}{pnl_pct}%{usd_part} [{receipt_id}]",
            lvl_line,
            action_line,
        ]
    )


async def evaluate_open_journal_triggers(
    *,
    store: CruxStore,
    mark_prices: dict[str, Decimal] | None = None,
    notify: bool = True,
    dry_run: bool = False,
    dry_run_notify: bool | None = None,
    preview_only: bool = False,
    include_execution_costs: bool | None = None,
    trade_ids: set[str] | None = None,
    ignore_stored_peak: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Check OPEN journal trades against live prices for stop, TP1 partial, TP2 target, horizon, and profit ratchet.

    Contract:
    - Evaluates prior stored stops/targets/horizon FIRST before tightening stops on the same tick.
    - When `trade_ids` is provided, restricts evaluation strictly to those trade IDs (never touching other trades).
    - When `ignore_stored_peak=True` (used by current-mark-only backfill), computes ratchets strictly from
      `live_px` without consulting any stale higher stored peak.
    - `dry_run_notify` (or legacy `dry_run`) suppresses outbound Telegram/Discord delivery while still
      persisting paper-trade state transitions.
    - `preview_only=True` performs read-only trigger detection without writing to storage or delivering alerts.
    """
    ref_now = now or datetime.now(timezone.utc)
    open_trades = store.list_journal_trades(status="OPEN", limit=0)
    if trade_ids is not None:
        open_trades = [t for t in open_trades if str(t.get("trade_id") or "") in trade_ids]
    if not open_trades:
        return {
            "checked": 0,
            "alerts_sent": 0,
            "auto_closed": 0,
            "tp1_partials": 0,
            "ratchet_updates": 0,
            "events": [],
        }

    effective_dry_notify = dry_run if dry_run_notify is None else dry_run_notify
    apply_costs = is_paper_fee_accounting_enabled() if include_execution_costs is None else include_execution_costs
    marks = mark_prices if mark_prices is not None else await fetch_live_hl_mark_prices(use_cache=False)
    alerts_sent = 0
    auto_closed = 0
    tp1_partials = 0
    ratchet_updates = 0
    events: list[dict[str, Any]] = []

    for trade in open_trades:
        sym = str(trade["asset_symbol"]).upper()
        live_px = marks.get(sym)
        if live_px is None or live_px <= Decimal("0"):
            continue

        side = str(trade["direction"]).upper()
        entry_px = to_decimal(trade.get("entry_price_usd"), default=Decimal("0"))
        if entry_px <= Decimal("0"):
            continue
        inv_px = to_decimal(trade.get("invalidation_price_usd"), default=Decimal("0"))
        init_stop_px = to_decimal(trade.get("initial_stop_price_usd") or trade.get("invalidation_price_usd"), default=Decimal("0"))
        peak_px_stored = to_decimal(trade.get("peak_favorable_price_usd"), default=Decimal("0"))
        cur_stage = str(trade.get("stop_ratchet_stage") or "INITIAL").strip().upper()
        tgt_px = to_decimal(trade.get("target_price_usd"), default=Decimal("0"))
        tp1_px = to_decimal(trade.get("tp1_price_usd"), default=Decimal("0"))
        rem_size_d = to_decimal(trade.get("remaining_size_usd") or trade.get("size_usd"), default=Decimal("0"))
        is_paper = trade.get("trade_mode") == "paper_auto"

        stop_hit = (
            inv_px > Decimal("0")
            and ((side == "LONG" and live_px <= inv_px) or (side == "SHORT" and live_px >= inv_px))
        )
        target_hit = (
            tgt_px > Decimal("0")
            and ((side == "LONG" and live_px >= tgt_px) or (side == "SHORT" and live_px <= tgt_px))
        )
        horizon_expired = False
        if is_paper and trade.get("setup_id"):
            setup_row = store.get_opportunity_setup_by_id(str(trade["setup_id"]))
            resolve_dt = _parse_iso_utc(setup_row.get("resolve_at_utc")) if setup_row else None
            if resolve_dt is not None and ref_now >= resolve_dt:
                horizon_expired = True
        tp1_hit = (
            is_paper
            and not trade.get("tp1_hit_at_utc")
            and tp1_px > Decimal("0")
            and not target_hit
            and not horizon_expired
            and ((side == "LONG" and live_px >= tp1_px) or (side == "SHORT" and live_px <= tp1_px))
        )

        trigger_kind: str | None = None
        trigger_level: Decimal | None = None
        if stop_hit and not trade.get("stop_alert_sent_at_utc"):
            trigger_kind = "stop"
            trigger_level = inv_px
        elif target_hit and not trade.get("target_alert_sent_at_utc"):
            trigger_kind = "target"
            trigger_level = tgt_px
        elif horizon_expired:
            trigger_kind = "horizon"
        elif tp1_hit:
            trigger_kind = "tp1"
            trigger_level = tp1_px

        # When no close/TP1 fired on this tick, advance monotonic peak & 3-stage profit ratchet
        if trigger_kind is None:
            effective_peak = None if ignore_stored_peak else (peak_px_stored if peak_px_stored > Decimal("0") else None)
            ratchet = compute_profit_ratchet_levels(
                direction=side,
                entry_price_usd=entry_px,
                initial_stop_price_usd=init_stop_px,
                current_stop_price_usd=inv_px,
                live_price_usd=live_px,
                peak_favorable_price_usd=effective_peak,
                current_stage=cur_stage,
                tp1_already_hit=bool(trade.get("tp1_hit_at_utc")),
            )
            if not is_paper:
                if (
                    not preview_only
                    and ratchet["peak_improved"]
                    and _peak_exceeds_deadband(peak_px_stored, ratchet["peak_favorable_price_usd"])
                ):
                    store.update_journal_trailing_state(
                        str(trade["trade_id"]),
                        peak_favorable_price_usd=ratchet["peak_favorable_price_usd"],
                    )
                continue

            peak_worth_writing = ratchet["peak_improved"] and _peak_exceeds_deadband(
                peak_px_stored, ratchet["peak_favorable_price_usd"]
            )
            needs_persist = peak_worth_writing or ratchet["stop_tightened"] or ratchet["stage_upgraded"]
            if not needs_persist:
                continue

            if preview_only:
                if ratchet["stage_upgraded"]:
                    r_kind = "ratchet_trail" if ratchet["next_stage"] == "TRAILING" else "ratchet_be"
                    r_pct, r_usd = compute_trade_pnl_decimal(
                        direction=side,
                        entry_price_usd=entry_px,
                        exit_or_mark_price_usd=live_px,
                        size_usd=rem_size_d if rem_size_d > Decimal("0") else None,
                    )
                    events.append(
                        {
                            "trade_id": trade["trade_id"],
                            "asset_symbol": sym,
                            "direction": side,
                            "trigger_kind": r_kind,
                            "live_price_usd": str(live_px),
                            "new_stop_price_usd": str(ratchet["next_stop_price_usd"]),
                            "stop_ratchet_stage": ratchet["next_stage"],
                            "pnl_pct": str(r_pct),
                            "pnl_usd": str(r_usd) if r_usd is not None else None,
                            "auto_closed": False,
                            "gate_d2_delivered": False,
                            "receipt_id": None,
                            "preview_only": True,
                        }
                    )
                continue

            note_tag: str | None = None
            if ratchet["stage_upgraded"]:
                if ratchet["next_stage"] == "BREAKEVEN":
                    note_tag = f"Stop->BE @ ${ratchet['next_stop_price_usd']}"
                elif ratchet["next_stage"] == "TRAILING":
                    note_tag = f"Trail active @ ${ratchet['next_stop_price_usd']}"

            updated_tr, ratchet_applied, committed_stage_upgrade = store.update_journal_trailing_state(
                str(trade["trade_id"]),
                peak_favorable_price_usd=ratchet["peak_favorable_price_usd"],
                new_stop_price_usd=ratchet["next_stop_price_usd"] if ratchet["stop_tightened"] else None,
                stop_ratchet_stage=ratchet["next_stage"] if ratchet["stage_upgraded"] else None,
                note_append=note_tag,
            )
            if ratchet_applied:
                ratchet_updates += 1
            if not (ratchet_applied and committed_stage_upgrade):
                continue

            committed_stage = str(updated_tr.get("stop_ratchet_stage") or ratchet["next_stage"]).upper()
            trigger_kind = "ratchet_trail" if committed_stage == "TRAILING" else "ratchet_be"
            trigger_level = to_decimal(updated_tr.get("invalidation_price_usd"), default=ratchet["next_stop_price_usd"])

        pnl_pct, pnl_usd = compute_trade_pnl_decimal(
            direction=side,
            entry_price_usd=entry_px,
            exit_or_mark_price_usd=live_px,
            size_usd=rem_size_d if rem_size_d > Decimal("0") else None,
        )

        if preview_only:
            events.append(
                {
                    "trade_id": trade["trade_id"],
                    "asset_symbol": sym,
                    "direction": side,
                    "trigger_kind": trigger_kind,
                    "live_price_usd": str(live_px),
                    "pnl_pct": str(pnl_pct),
                    "pnl_usd": str(pnl_usd) if pnl_usd is not None else None,
                    "auto_closed": False,
                    "gate_d2_delivered": False,
                    "receipt_id": None,
                    "preview_only": True,
                }
            )
            continue

        did_close = False
        reason_code: str | None = None
        if trigger_kind in {"ratchet_be", "ratchet_trail"}:
            # Already persisted atomically above; proceed directly to Gate-D2 notification & event emit
            pass
        elif trigger_kind == "tp1":
            booked_sz = (rem_size_d * Decimal("0.5")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
            half_fee = (
                ((booked_sz * PAPER_ROUNDTRIP_COST_BPS) / Decimal("10000")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_EVEN
                )
                if (apply_costs and booked_sz > Decimal("0"))
                else Decimal("0.00")
            )
            tp1_row, tp1_applied = store.record_journal_tp1_partial(
                str(trade["trade_id"]),
                tp1_fill_price_usd=live_px,
                partial_fraction=Decimal("0.5"),
                fee_usd=half_fee,
                hit_at_utc=ref_now,
            )
            if not tp1_applied:
                continue
            # If live price gapped past +1.25R on the TP1 tick, tighten trailing stop beyond BE (isolated so TP1 event is preserved)
            try:
                post_tp1_stop = to_decimal(tp1_row.get("invalidation_price_usd"), default=inv_px)
                post_tp1_peak = (
                    live_px
                    if ignore_stored_peak
                    else to_decimal(tp1_row.get("peak_favorable_price_usd"), default=live_px)
                )
                post_ratchet = compute_profit_ratchet_levels(
                    direction=side,
                    entry_price_usd=entry_px,
                    initial_stop_price_usd=init_stop_px,
                    current_stop_price_usd=post_tp1_stop,
                    live_price_usd=live_px,
                    peak_favorable_price_usd=post_tp1_peak,
                    current_stage="TRAILING",
                    tp1_already_hit=True,
                )
                if post_ratchet["stop_tightened"]:
                    _, r_ok, _ = store.update_journal_trailing_state(
                        str(trade["trade_id"]),
                        peak_favorable_price_usd=post_ratchet["peak_favorable_price_usd"],
                        new_stop_price_usd=post_ratchet["next_stop_price_usd"],
                        stop_ratchet_stage="TRAILING",
                    )
                    if r_ok:
                        ratchet_updates += 1
            except Exception:
                pass
            if tp1_row.get("tp1_realized_usd") is not None:
                booked_net_usd = to_decimal(tp1_row.get("tp1_realized_usd"))
                pnl_usd = booked_net_usd
                if booked_sz > Decimal("0"):
                    pnl_pct = ((booked_net_usd / booked_sz) * Decimal("100")).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_EVEN
                    )
            tp1_partials += 1
        elif is_paper:
            prev_notes = str(trade.get("notes") or "").strip()
            fee_usd: Decimal | None = None
            if apply_costs and rem_size_d > Decimal("0"):
                fee_usd = ((rem_size_d * PAPER_ROUNDTRIP_COST_BPS) / Decimal("10000")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_EVEN
                )
            # Best-effort sync of official settled HL fundingHistory in live mode (skip when mark_prices injected offline)
            open_dt_parsed = _parse_iso_utc(trade.get("opened_at_utc"))
            if mark_prices is None and open_dt_parsed is not None:
                try:
                    await ensure_settled_hl_funding_history(
                        store,
                        sym,
                        opened_at_utc=open_dt_parsed,
                        until_utc=ref_now,
                    )
                except Exception:
                    pass
            funding_detail = compute_trade_accrued_funding_detail(
                store=store,
                trade=trade,
                until_utc=ref_now,
                settled_only=True,
            )
            accrued_funding = funding_detail["funding_usd"]
            # Preserve distinction between missing settlement history vs verified 0.00 funding
            has_funding_coverage = (
                funding_detail["expected_hours"] == 0
                or funding_detail["covered_hours"] > 0
            )
            funding_param: Decimal | None = (
                accrued_funding
                if (accrued_funding != Decimal("0.00") or (apply_costs and has_funding_coverage and funding_detail["is_complete"]))
                else None
            )
            if trigger_kind == "stop":
                profit_trail_thresh = (
                    entry_px * Decimal("0.995") if side == "SHORT" else entry_px * Decimal("1.005")
                )
                closed_in_trail_profit = (
                    (side == "LONG" and live_px >= profit_trail_thresh)
                    or (side == "SHORT" and live_px <= profit_trail_thresh)
                )
                prior_tp1_usd = to_decimal(trade.get("tp1_realized_usd"), default=Decimal("0"))
                est_rem_net = (pnl_usd or Decimal("0")) - (fee_usd or Decimal("0")) + accrued_funding
                est_total_net = prior_tp1_usd + est_rem_net
                fill_at_or_better_be = (
                    (side == "LONG" and live_px >= entry_px)
                    or (side == "SHORT" and live_px <= entry_px)
                )
                if cur_stage == "TRAILING" and closed_in_trail_profit and est_total_net >= Decimal("0"):
                    reason_code = "TRAILING_STOP_PROFIT"
                elif trade.get("tp1_hit_at_utc") and est_total_net >= Decimal("0"):
                    reason_code = "TP1_THEN_BREAKEVEN"
                elif cur_stage == "BREAKEVEN" and fill_at_or_better_be and est_total_net >= Decimal("0"):
                    reason_code = "BREAKEVEN_STOP"
                else:
                    reason_code = "STOP_HIT"
            elif trigger_kind == "target":
                reason_code = "TARGET_HIT"
            else:
                reason_code = "HORIZON_EXPIRED"

            if reason_code == "TRAILING_STOP_PROFIT":
                reason_tag = f"Auto-closed on TRAILING PROFIT STOP @ ${live_px}"
            elif reason_code in {"BREAKEVEN_STOP", "TP1_THEN_BREAKEVEN"}:
                reason_tag = f"Auto-closed on BREAKEVEN STOP @ ${live_px}"
            elif trigger_kind == "stop":
                stage_ctx = f" (prior stage: {cur_stage})" if cur_stage != "INITIAL" else ""
                reason_tag = f"Auto-closed on STOP HIT @ ${live_px}{stage_ctx}"
            elif trigger_kind == "target":
                reason_tag = f"Auto-closed on TARGET HIT @ ${live_px}"
            else:
                reason_tag = f"Auto-closed at horizon expiry @ ${live_px}"

            merged_notes = f"{prev_notes} | {reason_tag}" if prev_notes else reason_tag
            closed_row, close_applied = store.close_journal_trade_with_status(
                str(trade["trade_id"]),
                exit_price_usd=live_px,
                notes=merged_notes,
                closed_at_utc=ref_now,
                fee_usd=fee_usd,
                funding_usd=funding_param,
                exit_reason=reason_code,
            )
            if not close_applied:
                continue
            pnl_pct = to_decimal(closed_row.get("realized_pnl_pct"), default=pnl_pct)
            if closed_row.get("realized_pnl_usd") is not None:
                pnl_usd = to_decimal(closed_row.get("realized_pnl_usd"))
            did_close = True
            auto_closed += 1

        delivered = False
        rcpt_id: str | None = None
        if notify:
            rcpt = _build_journal_trigger_receipt(
                trade=trade,
                trigger_kind=trigger_kind,
                live_price_usd=live_px,
                trigger_level_usd=trigger_level,
                pnl_pct=pnl_pct,
                pnl_usd=pnl_usd,
                now=ref_now,
            )
            store.upsert_receipt(rcpt)
            rcpt_id = rcpt.receipt_id
            brief = _format_journal_trigger_brief(
                trade=trade,
                trigger_kind=trigger_kind,
                live_price_usd=live_px,
                trigger_level_usd=trigger_level,
                pnl_pct=pnl_pct,
                pnl_usd=pnl_usd,
                auto_closed=did_close,
                receipt_id=rcpt.receipt_id,
                exit_reason=reason_code,
            )
            # Fail-closed Universal Gate D2 verification before any external Telegram/Discord delivery
            lint = lint_markdown_output(brief, {rcpt.receipt_id: rcpt}, now=ref_now)
            if lint.passed:
                res = await deliver_delta_brief(
                    protocol_slug=sym,
                    domain=f"journal_{trigger_kind}_alert",
                    brief_text=brief,
                    receipt_ids=[rcpt.receipt_id],
                    store=store,
                    dry_run=effective_dry_notify,
                )
                delivered = effective_dry_notify or bool(res.channels_sent)
                if delivered:
                    alerts_sent += 1

        if trigger_kind in {"stop", "target"} and (did_close or not notify or delivered):
            store.mark_journal_alert_sent(str(trade["trade_id"]), kind=trigger_kind, sent_at_utc=ref_now)

        events.append(
            {
                "trade_id": trade["trade_id"],
                "asset_symbol": sym,
                "direction": side,
                "trade_mode": trade.get("trade_mode"),
                "trigger": trigger_kind,
                "exit_reason": reason_code,
                "live_price_usd": str(live_px),
                "trigger_level_usd": str(trigger_level) if trigger_level is not None else None,
                "pnl_pct": str(pnl_pct),
                "pnl_usd": str(pnl_usd) if pnl_usd is not None else None,
                "auto_closed": did_close,
                "receipt_id": rcpt_id,
                "gate_d2_delivered": delivered,
            }
        )

    if auto_closed > 0 and is_leg_quarantine_enabled():
        sync_journal_leg_quarantine(store, now=ref_now)

    return {
        "checked": len(open_trades),
        "alerts_sent": alerts_sent,
        "auto_closed": auto_closed,
        "tp1_partials": tp1_partials,
        "ratchet_updates": ratchet_updates,
        "events": events,
    }


async def backfill_legacy_open_paper_trades(
    *,
    store: CruxStore,
    mark_prices: dict[str, Decimal] | None = None,
    apply_live_triggers: bool = True,
    notify: bool = False,
    dry_run: bool = True,
    include_execution_costs: bool | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Attach TP1, initial_stop, and live profit-ratchet protection onto legacy OPEN paper_auto trades.

    Safe & idempotent:
    - Uses ONLY current live mark prices (never stale higher historical peaks) so an underwater trade is
      never falsely tightened, while currently profitable trades (>= +0.70R or >= +1.0R) immediately lock BE / TP1.
    """
    ref_now = now or datetime.now(timezone.utc)
    open_trades = [t for t in store.list_journal_trades(status="OPEN", limit=0) if t.get("trade_mode") == "paper_auto"]
    if not open_trades:
        return {"backfilled": 0, "inspected": 0, "trades": [], "trigger_result": None}

    marks = mark_prices if mark_prices is not None else await fetch_live_hl_mark_prices(use_cache=False)
    backfilled_rows: list[dict[str, Any]] = []
    changed_count = 0
    fallback_frac = DEFAULT_FALLBACK_STOP_PCT / Decimal("100")

    for tr in open_trades:
        sym = str(tr["asset_symbol"]).upper()
        side = "SHORT" if "SHORT" in str(tr.get("direction") or "").upper() else "LONG"
        entry_px = to_decimal(tr.get("entry_price_usd"), default=Decimal("0"))
        if entry_px <= Decimal("0"):
            continue
        cur_stop = to_decimal(tr.get("invalidation_price_usd"), default=Decimal("0"))
        init_stop = to_decimal(tr.get("initial_stop_price_usd"), default=Decimal("0"))
        if init_stop <= Decimal("0"):
            if cur_stop > Decimal("0") and not tr.get("tp1_hit_at_utc"):
                init_stop = cur_stop
            else:
                init_stop = _format_level_decimal(
                    entry_px * (Decimal("1") + fallback_frac)
                    if side == "SHORT"
                    else entry_px * (Decimal("1") - fallback_frac)
                )
        risk = abs(entry_px - init_stop)
        if risk <= Decimal("0"):
            risk = entry_px * fallback_frac

        tp1_px = to_decimal(tr.get("tp1_price_usd"), default=Decimal("0"))
        if tp1_px <= Decimal("0"):
            tp1_px = _format_level_decimal(
                max(entry_px * Decimal("0.15"), entry_px - risk) if side == "SHORT" else (entry_px + risk)
            )
        tgt_px = to_decimal(tr.get("target_price_usd"), default=Decimal("0"))
        if tgt_px <= Decimal("0"):
            tgt_px = _format_level_decimal(
                max(entry_px * Decimal("0.10"), entry_px - (risk * Decimal("2.2")))
                if side == "SHORT"
                else (entry_px + (risk * Decimal("2.2")))
            )

        live_px = marks.get(sym)
        favorable_peak: Decimal | None = None
        if live_px is not None and live_px > Decimal("0"):
            if (side == "LONG" and live_px > entry_px) or (side == "SHORT" and live_px < entry_px):
                favorable_peak = live_px

        before_sig = (
            tr.get("invalidation_price_usd"),
            tr.get("initial_stop_price_usd"),
            tr.get("tp1_price_usd"),
            tr.get("target_price_usd"),
            tr.get("peak_favorable_price_usd"),
            tr.get("stop_ratchet_stage"),
        )
        updated = store.backfill_open_journal_protection(
            str(tr["trade_id"]),
            initial_stop_price_usd=init_stop,
            tp1_price_usd=tp1_px,
            target_price_usd=tgt_px,
            peak_favorable_price_usd=favorable_peak,
            stop_ratchet_stage=str(tr.get("stop_ratchet_stage") or "INITIAL"),
        )
        after_sig = (
            updated.get("invalidation_price_usd"),
            updated.get("initial_stop_price_usd"),
            updated.get("tp1_price_usd"),
            updated.get("target_price_usd"),
            updated.get("peak_favorable_price_usd"),
            updated.get("stop_ratchet_stage"),
        )
        row_changed = before_sig != after_sig
        if row_changed:
            changed_count += 1
        backfilled_rows.append(
            {
                "trade_id": updated["trade_id"],
                "asset_symbol": sym,
                "direction": side,
                "entry_price_usd": updated["entry_price_usd"],
                "initial_stop_price_usd": updated.get("initial_stop_price_usd"),
                "invalidation_price_usd_before": tr.get("invalidation_price_usd"),
                "tp1_price_usd": updated.get("tp1_price_usd"),
                "target_price_usd": updated.get("target_price_usd"),
                "live_mark_usd": str(live_px) if live_px is not None else None,
                "protection_changed": row_changed,
            }
        )

    trigger_result: dict[str, Any] | None = None
    selected_ids = {str(r["trade_id"]) for r in backfilled_rows}
    if apply_live_triggers and selected_ids:
        trigger_result = await evaluate_open_journal_triggers(
            store=store,
            mark_prices=marks,
            notify=notify,
            dry_run=dry_run,
            include_execution_costs=include_execution_costs,
            trade_ids=selected_ids,
            ignore_stored_peak=True,
            now=ref_now,
        )

    # Refresh after-state snapshot for transparent reporting
    for item in backfilled_rows:
        after = store.get_journal_trade(str(item["trade_id"]))
        if after is not None:
            item["status_after"] = after.get("status")
            item["invalidation_price_usd_after"] = after.get("invalidation_price_usd")
            item["stop_ratchet_stage_after"] = after.get("stop_ratchet_stage")
            item["tp1_hit_at_utc_after"] = after.get("tp1_hit_at_utc")
            item["tp1_realized_usd_after"] = after.get("tp1_realized_usd")
            item["remaining_size_usd_after"] = after.get("remaining_size_usd")

    return {
        "backfilled": changed_count,
        "inspected": len(backfilled_rows),
        "trades": backfilled_rows,
        "trigger_result": trigger_result,
    }
