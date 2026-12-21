"""Paper Strategy Arena Execution Runner, WS Trigger Monitor & Daily NAV Rollup (CRUX-43 / CRUX-44).

Hard Invariants:
- 100% `decimal.Decimal` arithmetic (ZERO `float` calls).
- Zero mutation of `trade_journal` and zero outbound Telegram alerts.
- Shared execution physics with live paper book: 12 bps taker fees, official settled hourly HL funding,
  +1R 50% TP1 partial + BE protection, monotonic 3-stage profit ratchet, and 0.25% peak-write deadband.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from ..opportunities.funding import (
    compute_trade_accrued_funding_detail,
    ensure_settled_hl_funding_history,
)
from ..opportunities.paper_trader import (
    PAPER_ROUNDTRIP_COST_BPS,
    _peak_exceeds_deadband,
    compute_profit_ratchet_levels,
)
from ..opportunities.universe import to_decimal
from ..storage.bitemporal import compute_trade_pnl_decimal
from ..storage.factory import CruxStore
from .models import compute_feys_varclock_size
from .strategies import WAVE1_COHORT_SPECS, get_strategy_for_key
from .tape import SharedMarketTape

_ZERO = Decimal("0")
_Q2 = Decimal("0.01")


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def ensure_wave1_cohorts_registered(
    store: CruxStore,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Idempotently ensure pre-registered Arena cohorts (Wave 1 C0..C4 + Wave 2 C5..C7 + B0..B2) exist."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    registered: list[dict[str, Any]] = []
    for spec in WAVE1_COHORT_SPECS:
        existing = store.get_strategy_cohort(spec["cohort_id"])
        if existing is not None:
            registered.append(existing)
            continue
        row = store.register_strategy_cohort(
            cohort_id=spec["cohort_id"],
            display_name=spec["display_name"],
            paper_ref=spec.get("paper_ref"),
            paradigm=spec["paradigm"],
            strategy_key=spec["strategy_key"],
            parent_cohort_id=spec.get("parent_cohort_id"),
            config=spec["config"],
            starting_equity_usd=spec["starting_equity_usd"],
            registered_at_utc=ref_now,
        )
        registered.append(row)
    return registered


def compute_cohort_mark_to_market(
    store: CruxStore,
    cohort: dict[str, Any],
    *,
    mark_prices: dict[str, Decimal],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute exact-Decimal live equity, realized/unrealized PnL, fees, and funding for one cohort."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cid = str(cohort["cohort_id"])
    start_eq = to_decimal(cohort.get("starting_equity_usd"), default=Decimal("10000.00"))
    trades = store.list_arena_trades(cohort_id=cid, status=None, limit=0)

    realized_usd = Decimal("0.00")
    unrealized_usd = Decimal("0.00")
    total_fees_usd = Decimal("0.00")
    total_funding_usd = Decimal("0.00")
    open_trades: list[dict[str, Any]] = []
    closed_trades: list[dict[str, Any]] = []
    missing_mark_symbols: list[str] = []

    for tr in trades:
        if tr["status"] == "CLOSED":
            closed_trades.append(tr)
            realized_usd += to_decimal(tr.get("realized_pnl_usd"), default=_ZERO)
            total_fees_usd += to_decimal(tr.get("fee_usd"), default=_ZERO)
            total_funding_usd += to_decimal(tr.get("funding_usd"), default=_ZERO)
        else:
            open_trades.append(tr)
            if tr.get("tp1_realized_usd") is not None:
                realized_usd += to_decimal(tr.get("tp1_realized_usd"), default=_ZERO)
            if tr.get("fee_usd") is not None:
                total_fees_usd += to_decimal(tr.get("fee_usd"), default=_ZERO)
            sym = str(tr["asset_symbol"]).upper()
            entry_px = to_decimal(tr["entry_price_usd"], default=_ZERO)
            rem_sz = to_decimal(tr.get("remaining_size_usd") or tr.get("size_usd"), default=_ZERO)
            live_px = mark_prices.get(sym)
            if live_px is not None and live_px > _ZERO and entry_px > _ZERO and rem_sz > _ZERO:
                _, u_usd = compute_trade_pnl_decimal(
                    direction=str(tr["direction"]),
                    entry_price_usd=entry_px,
                    exit_or_mark_price_usd=live_px,
                    size_usd=rem_sz,
                )
                if u_usd is not None:
                    unrealized_usd += u_usd
            elif rem_sz > _ZERO:
                missing_mark_symbols.append(sym)
            open_fund = compute_trade_accrued_funding_detail(
                store=store, trade=tr, until_utc=ref_now, settled_only=True
            )["funding_usd"]
            unrealized_usd += open_fund
            total_funding_usd += open_fund

    equity_usd = max(Decimal("0.00"), (start_eq + realized_usd + unrealized_usd)).quantize(
        _Q2, rounding=ROUND_HALF_EVEN
    )
    return {
        "starting_equity_usd": start_eq.quantize(_Q2, rounding=ROUND_HALF_EVEN),
        "equity_usd": equity_usd,
        "realized_pnl_usd": realized_usd.quantize(_Q2, rounding=ROUND_HALF_EVEN),
        "unrealized_pnl_usd": unrealized_usd.quantize(_Q2, rounding=ROUND_HALF_EVEN),
        "cumulative_fees_usd": total_fees_usd.quantize(_Q2, rounding=ROUND_HALF_EVEN),
        "cumulative_funding_usd": total_funding_usd.quantize(_Q2, rounding=ROUND_HALF_EVEN),
        "open_trades": open_trades,
        "closed_trades": closed_trades,
        "missing_mark_symbols": sorted(set(missing_mark_symbols)),
        "valuation_complete": len(missing_mark_symbols) == 0,
    }


def run_arena_scan_pass(
    store: CruxStore,
    tape: SharedMarketTape,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate every `SHADOW_ACTIVE` Arena cohort on one shared `SharedMarketTape` (0 extra HTTP calls)."""
    ref_now = (now or tape.scanned_at_utc).astimezone(timezone.utc)
    ensure_wave1_cohorts_registered(store, now=ref_now)
    active_cohorts = store.list_strategy_cohorts(status="SHADOW_ACTIVE")
    opened_by_cohort: dict[str, int] = {}
    errors: dict[str, str] = {}

    for cohort in active_cohorts:
        cid = str(cohort["cohort_id"])
        try:
            strat = get_strategy_for_key(str(cohort["strategy_key"]))
        except KeyError as exc:
            errors[cid] = str(exc)
            continue

        opened_by_cohort[cid] = 0
        try:
            mtm = compute_cohort_mark_to_market(store, cohort, mark_prices=tape.mark_prices, now=ref_now)
            open_trades = list(mtm["open_trades"])
            equity_usd = mtm["equity_usd"]
            orders = strat.decide_entries(
                tape=tape,
                open_trades=open_trades,
                cohort_row=cohort,
                store=store,
            )
            for order in orders:
                sym = order.asset_symbol.strip().upper()
                entry_px = tape.mark_prices.get(sym)
                if entry_px is None or entry_px <= _ZERO:
                    continue
                size_usd = strat.size_position(
                    order=order,
                    tape=tape,
                    equity_usd=equity_usd,
                    open_trades=open_trades,
                    cohort_row=cohort,
                )
                if size_usd <= _ZERO:
                    continue
                stop_px, tp1_px, target_px = strat.compute_exit_levels(
                    order=order,
                    entry_price_usd=entry_px,
                    tape=tape,
                    cohort_row=cohort,
                )
                try:
                    created = store.open_arena_trade(
                        cohort_id=cid,
                        asset_symbol=sym,
                        direction=order.direction,
                        entry_price_usd=entry_px,
                        size_usd=size_usd,
                        display_name=order.display_name,
                        setup_id=order.setup_id,
                        protocol_slug=order.protocol_slug,
                        invalidation_price_usd=stop_px,
                        tp1_price_usd=tp1_px,
                        target_price_usd=target_px,
                        primary_engine=order.primary_engine,
                        btc_regime_at_entry=tape.btc_regime,
                        decision_meta=order.decision_meta,
                        opened_at_utc=ref_now,
                    )
                except Exception as exc:
                    if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                        continue
                    raise
                open_trades.append(created)
                opened_by_cohort[cid] += 1
        except Exception as exc:
            errors[cid] = f"{type(exc).__name__}: {str(exc)[:140]}"

    return {
        "cohorts_evaluated": len(active_cohorts),
        "opened_by_cohort": opened_by_cohort,
        "total_opened": sum(opened_by_cohort.values()),
        "errors": errors,
    }


async def reconcile_pending_arena_funding(
    store: CruxStore,
    *,
    sync_settled_funding: bool = True,
) -> int:
    """Backfill and atomically reconcile settled hourly HL funding on any closed Arena trades marked pending."""
    closed = store.list_arena_trades(status="CLOSED", limit=0)
    reconciled = 0
    for tr in closed:
        meta = tr.get("decision_meta") or {}
        if not meta.get("funding_reconcile_pending"):
            continue
        open_dt = _parse_iso_utc(tr.get("opened_at_utc"))
        close_dt = _parse_iso_utc(tr.get("closed_at_utc"))
        if open_dt is None or close_dt is None:
            continue
        sym = str(tr["asset_symbol"]).upper()
        if sync_settled_funding:
            try:
                await ensure_settled_hl_funding_history(store, sym, opened_at_utc=open_dt, until_utc=close_dt)
            except Exception:
                continue
        detail = compute_trade_accrued_funding_detail(store=store, trade=tr, until_utc=close_dt, settled_only=True)
        if detail["is_complete"]:
            store.reconcile_arena_trade_funding(str(tr["trade_id"]), funding_usd=detail["funding_usd"])
            reconciled += 1
    return reconciled


async def evaluate_open_arena_triggers(
    *,
    store: CruxStore,
    mark_prices: dict[str, Decimal],
    mark_timestamps: dict[str, datetime] | None = None,
    sync_settled_funding_on_close: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run shared execution physics (stop/TP1/TP2/horizon + 3-stage ratchet + 0.25% deadband) on OPEN arena_trades.

    Rejects any mark observed strictly before a trade's `opened_at_utc` to prevent stale pre-entry WS ticks
    from stopping out newly opened positions.
    """
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if sync_settled_funding_on_close:
        try:
            await reconcile_pending_arena_funding(store, sync_settled_funding=True)
        except Exception:
            pass
    open_trades = store.list_arena_trades(status="OPEN", limit=0)
    if not open_trades or not mark_prices:
        return {"checked": len(open_trades), "auto_closed": 0, "tp1_partials": 0, "ratchet_updates": 0}

    cohorts_by_id = {c["cohort_id"]: c for c in store.list_strategy_cohorts()}
    auto_closed = 0
    tp1_partials = 0
    ratchet_updates = 0

    for trade in open_trades:
        cohort = cohorts_by_id.get(str(trade["cohort_id"]))
        # Buy-and-hold benchmarks with no stops/targets stay open continuously
        if trade.get("invalidation_price_usd") is None and trade.get("target_price_usd") is None and (
            cohort is not None and cohort.get("paradigm") == "BENCHMARK"
        ):
            continue

        sym = str(trade["asset_symbol"]).upper()
        live_px = mark_prices.get(sym)
        if live_px is None or live_px <= _ZERO:
            continue
        open_dt = _parse_iso_utc(trade.get("opened_at_utc"))
        quote_ts = mark_timestamps.get(sym) if mark_timestamps is not None else ref_now
        if quote_ts is not None and open_dt is not None and quote_ts < open_dt:
            # Never trigger stop/target/ratchet from a quote observed before the position opened (#9)
            continue
        side = str(trade["direction"]).upper()
        entry_px = to_decimal(trade.get("entry_price_usd"), default=_ZERO)
        if entry_px <= _ZERO:
            continue
        inv_px = to_decimal(trade.get("invalidation_price_usd"), default=_ZERO)
        init_stop_px = to_decimal(trade.get("initial_stop_price_usd") or trade.get("invalidation_price_usd"), default=_ZERO)
        peak_px_stored = to_decimal(trade.get("peak_favorable_price_usd"), default=_ZERO)
        cur_stage = str(trade.get("stop_ratchet_stage") or "INITIAL").strip().upper()
        tgt_px = to_decimal(trade.get("target_price_usd"), default=_ZERO)
        tp1_px = to_decimal(trade.get("tp1_price_usd"), default=_ZERO)
        rem_size_d = to_decimal(trade.get("remaining_size_usd") or trade.get("size_usd"), default=_ZERO)

        stop_hit = inv_px > _ZERO and ((side == "LONG" and live_px <= inv_px) or (side == "SHORT" and live_px >= inv_px))
        target_hit = tgt_px > _ZERO and ((side == "LONG" and live_px >= tgt_px) or (side == "SHORT" and live_px <= tgt_px))
        horizon_expired = False
        if trade.get("setup_id"):
            setup_row = store.get_opportunity_setup_by_id(str(trade["setup_id"]))
            resolve_dt = _parse_iso_utc(setup_row.get("resolve_at_utc")) if setup_row else None
            if resolve_dt is not None and ref_now >= resolve_dt:
                horizon_expired = True
        tp1_hit = (
            not trade.get("tp1_hit_at_utc")
            and tp1_px > _ZERO
            and not stop_hit
            and not target_hit
            and not horizon_expired
            and ((side == "LONG" and live_px >= tp1_px) or (side == "SHORT" and live_px <= tp1_px))
        )

        trigger_kind: str | None = None
        if stop_hit:
            trigger_kind = "stop"
        elif target_hit:
            trigger_kind = "target"
        elif horizon_expired:
            trigger_kind = "horizon"
        elif tp1_hit:
            trigger_kind = "tp1"

        if trigger_kind is None:
            ratchet = compute_profit_ratchet_levels(
                direction=side,
                entry_price_usd=entry_px,
                initial_stop_price_usd=init_stop_px,
                current_stop_price_usd=inv_px,
                live_price_usd=live_px,
                peak_favorable_price_usd=peak_px_stored if peak_px_stored > _ZERO else None,
                current_stage=cur_stage,
                tp1_already_hit=bool(trade.get("tp1_hit_at_utc")),
            )
            peak_worth_writing = ratchet["peak_improved"] and _peak_exceeds_deadband(
                peak_px_stored, ratchet["peak_favorable_price_usd"]
            )
            if not (peak_worth_writing or ratchet["stop_tightened"] or ratchet["stage_upgraded"]):
                continue
            _, applied, _ = store.update_arena_trailing_state(
                str(trade["trade_id"]),
                peak_favorable_price_usd=ratchet["peak_favorable_price_usd"],
                new_stop_price_usd=ratchet["next_stop_price_usd"] if ratchet["stop_tightened"] else None,
                stop_ratchet_stage=ratchet["next_stage"] if ratchet["stage_upgraded"] else None,
            )
            if applied:
                ratchet_updates += 1
            continue

        if trigger_kind == "tp1":
            booked_sz = (rem_size_d * Decimal("0.5")).quantize(_Q2, rounding=ROUND_HALF_EVEN)
            half_fee = ((booked_sz * PAPER_ROUNDTRIP_COST_BPS) / Decimal("10000")).quantize(_Q2, rounding=ROUND_HALF_EVEN)
            tp1_row, applied = store.record_arena_tp1_partial(
                str(trade["trade_id"]),
                tp1_fill_price_usd=live_px,
                partial_fraction=Decimal("0.5"),
                fee_usd=half_fee,
                hit_at_utc=ref_now,
            )
            if applied:
                tp1_partials += 1
                # Gap-through-1.25R post-TP1 trailing lock
                try:
                    post_stop = to_decimal(tp1_row.get("invalidation_price_usd"), default=inv_px)
                    post_peak = to_decimal(tp1_row.get("peak_favorable_price_usd"), default=live_px)
                    post_r = compute_profit_ratchet_levels(
                        direction=side,
                        entry_price_usd=entry_px,
                        initial_stop_price_usd=init_stop_px,
                        current_stop_price_usd=post_stop,
                        live_price_usd=live_px,
                        peak_favorable_price_usd=post_peak,
                        current_stage="TRAILING",
                        tp1_already_hit=True,
                    )
                    if post_r["stop_tightened"]:
                        _, r_ok, _ = store.update_arena_trailing_state(
                            str(trade["trade_id"]),
                            peak_favorable_price_usd=post_r["peak_favorable_price_usd"],
                            new_stop_price_usd=post_r["next_stop_price_usd"],
                            stop_ratchet_stage="TRAILING",
                        )
                        if r_ok:
                            ratchet_updates += 1
                except Exception:
                    pass
            continue

        # Close trade (always includes 12 bps taker fee + settled hourly HL funding)
        fee_usd = ((rem_size_d * PAPER_ROUNDTRIP_COST_BPS) / Decimal("10000")).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        if sync_settled_funding_on_close and open_dt is not None:
            try:
                await ensure_settled_hl_funding_history(store, sym, opened_at_utc=open_dt, until_utc=ref_now)
            except Exception:
                pass
        funding_detail = compute_trade_accrued_funding_detail(
            store=store, trade=trade, until_utc=ref_now, settled_only=True
        )
        accrued_fund = funding_detail["funding_usd"]
        funding_pending = sync_settled_funding_on_close and not funding_detail["is_complete"]
        _, raw_pnl_usd = compute_trade_pnl_decimal(
            direction=side,
            entry_price_usd=entry_px,
            exit_or_mark_price_usd=live_px,
            size_usd=rem_size_d if rem_size_d > _ZERO else None,
        )
        prior_tp1 = to_decimal(trade.get("tp1_realized_usd"), default=_ZERO)
        est_net = prior_tp1 + (raw_pnl_usd or _ZERO) - fee_usd + accrued_fund
        if trigger_kind == "stop":
            trail_thresh = entry_px * Decimal("0.995") if side == "SHORT" else entry_px * Decimal("1.005")
            closed_in_trail = (side == "LONG" and live_px >= trail_thresh) or (side == "SHORT" and live_px <= trail_thresh)
            fill_be = (side == "LONG" and live_px >= entry_px) or (side == "SHORT" and live_px <= entry_px)
            if cur_stage == "TRAILING" and closed_in_trail and est_net >= _ZERO:
                reason_code = "TRAILING_STOP_PROFIT"
            elif trade.get("tp1_hit_at_utc") and est_net >= _ZERO:
                reason_code = "TP1_THEN_BREAKEVEN"
            elif cur_stage == "BREAKEVEN" and fill_be and est_net >= _ZERO:
                reason_code = "BREAKEVEN_STOP"
            else:
                reason_code = "STOP_HIT"
        elif trigger_kind == "target":
            reason_code = "TARGET_HIT"
        else:
            reason_code = "HORIZON_EXPIRED"

        _, closed_ok = store.close_arena_trade_with_status(
            str(trade["trade_id"]),
            exit_price_usd=live_px,
            closed_at_utc=ref_now,
            fee_usd=fee_usd,
            funding_usd=accrued_fund,
            exit_reason=reason_code,
            funding_reconcile_pending=funding_pending,
        )
        if closed_ok:
            auto_closed += 1

    return {
        "checked": len(open_trades),
        "auto_closed": auto_closed,
        "tp1_partials": tp1_partials,
        "ratchet_updates": ratchet_updates,
    }


def sync_arena_quarantine_recovery(
    store: CruxStore,
    *,
    min_closed_trades: int = 8,
    min_win_rate_pct: Decimal = Decimal("45.0"),
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Unblock quarantined `SHADOW_ONLY` legs when `control-v3` Arena proves post-quarantine recovery (CRUX-40)."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    policies = store.list_engine_leg_policies()
    latest_shadow_by_leg: dict[tuple[str, str], datetime] = {}
    for pol in policies:
        if str(pol.get("mode") or "").upper() != "SHADOW_ONLY":
            continue
        dt = _parse_iso_utc(pol.get("updated_at_utc"))
        if dt is None:
            continue
        key = (str(pol["engine"]).strip().lower(), str(pol["direction"]).strip().upper())
        if key not in latest_shadow_by_leg or dt > latest_shadow_by_leg[key]:
            latest_shadow_by_leg[key] = dt
    if not latest_shadow_by_leg:
        return []

    closed_c0 = store.list_arena_trades(cohort_id="control-v3", status="CLOSED", limit=0)
    recovered: list[dict[str, Any]] = []
    for (eng, direction), shadow_dt in latest_shadow_by_leg.items():
        # Filter STRICTLY to Arena trades opened & closed AFTER the quarantine timestamp
        qualifying: list[tuple[datetime, dict[str, Any]]] = []
        for tr in closed_c0:
            tr_eng = str(tr.get("primary_engine") or "").strip().lower()
            tr_dir = "SHORT" if "SHORT" in str(tr.get("direction") or "").upper() else "LONG"
            if tr_eng != eng or tr_dir != direction:
                continue
            open_dt = _parse_iso_utc(tr.get("opened_at_utc"))
            close_dt = _parse_iso_utc(tr.get("closed_at_utc"))
            if open_dt is None or close_dt is None or open_dt <= shadow_dt:
                continue
            qualifying.append((open_dt, tr))
        if len(qualifying) < min_closed_trades:
            continue
        n = len(qualifying)
        wins = 0
        tot_pct = _ZERO
        tot_usd = _ZERO
        earliest_open = min(dt for dt, _ in qualifying)
        for _, tr in qualifying:
            pct = to_decimal(tr.get("realized_pnl_pct"), default=_ZERO)
            usd = to_decimal(tr.get("realized_pnl_usd"), default=_ZERO)
            tot_pct += pct
            tot_usd += usd
            if usd > _ZERO or pct > _ZERO:
                wins += 1
        wr = ((Decimal(wins) / Decimal(n)) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
        avg_pct = (tot_pct / Decimal(n)).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        if tot_usd > _ZERO and avg_pct > _ZERO and wr >= min_win_rate_pct:
            store.upsert_engine_leg_policy(
                engine=eng,
                direction=direction,
                source="arena",
                mode="LIVE",
                resolved_n=n,
                avg_exec_return_pct=avg_pct,
                win_rate_pct=wr,
                reason=f"Arena Control v3 post-quarantine recovery: {wins}/{n} wins ({wr}%), avg +{avg_pct}%, net +${tot_usd}",
                qualifying_window_start_utc=earliest_open,
                updated_at_utc=ref_now,
            )
            recovered.append({"engine": eng, "direction": direction, "resolved_n": n, "win_rate_pct": str(wr)})
    return recovered


def snapshot_arena_daily_nav(
    store: CruxStore,
    *,
    mark_prices: dict[str, Decimal],
    btc_regime: str = "CHOP_NEUTRAL",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Snapshot daily MTM equity, daily returns, Feys CE risk haircut, and run Arena quarantine recovery."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    day_utc = ref_now.strftime("%Y-%m-%d")
    ensure_wave1_cohorts_registered(store, now=ref_now)
    cohorts = store.list_strategy_cohorts()

    # Compute BTC daily return from B0 buy-and-hold NAV history if available & completely marked
    btc_daily_ret: Decimal | None = None
    b0_cohort = next((c for c in cohorts if c["cohort_id"] == "b0-btc-hodl"), None)
    if b0_cohort is not None:
        b0_mtm = compute_cohort_mark_to_market(store, b0_cohort, mark_prices=mark_prices, now=ref_now)
        if b0_mtm["valuation_complete"]:
            b0_hist = [r for r in store.list_arena_daily_nav(cohort_id="b0-btc-hodl", limit=0) if r["day_utc"] < day_utc]
            prev_b0_eq = (
                to_decimal(b0_hist[-1]["equity_usd"], default=b0_mtm["starting_equity_usd"])
                if b0_hist
                else b0_mtm["starting_equity_usd"]
            )
            if prev_b0_eq > _ZERO:
                btc_daily_ret = (((b0_mtm["equity_usd"] - prev_b0_eq) / prev_b0_eq) * Decimal("100")).quantize(
                    Decimal("0.0001"), rounding=ROUND_HALF_EVEN
                )

    written: list[dict[str, Any]] = []
    incomplete_cohorts: dict[str, list[str]] = {}
    for cohort in cohorts:
        if cohort["status"] == "RETIRED":
            continue
        cid = str(cohort["cohort_id"])
        mtm = compute_cohort_mark_to_market(store, cohort, mark_prices=mark_prices, now=ref_now)
        if not mtm["valuation_complete"]:
            # Fail-closed: never persist partial/corrupted NAV when any OPEN position lacks a live mark (#5)
            incomplete_cohorts[cid] = list(mtm["missing_mark_symbols"])
            continue
        hist = [r for r in store.list_arena_daily_nav(cohort_id=cid, limit=0) if r["day_utc"] < day_utc]
        prev_eq = (
            to_decimal(hist[-1]["equity_usd"], default=mtm["starting_equity_usd"])
            if hist
            else mtm["starting_equity_usd"]
        )
        daily_ret = (
            (((mtm["equity_usd"] - prev_eq) / prev_eq) * Decimal("100")).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_EVEN
            )
            if prev_eq > _ZERO
            else Decimal("0.0000")
        )

        ce_haircut: Decimal | None = None
        if mtm["open_trades"]:
            feys_eval = compute_feys_varclock_size(
                candidate_symbol=str(mtm["open_trades"][0]["asset_symbol"]),
                candidate_direction=str(mtm["open_trades"][0]["direction"]),
                equity_usd=mtm["equity_usd"],
                open_trades=mtm["open_trades"],
                hourly_returns_by_coin={},
            )
            ce_haircut = -feys_eval.portfolio_qv_before

        nav_row = store.upsert_arena_daily_nav(
            cohort_id=cid,
            day_utc=day_utc,
            equity_usd=mtm["equity_usd"],
            daily_return_pct=daily_ret,
            realized_pnl_usd=mtm["realized_pnl_usd"],
            unrealized_pnl_usd=mtm["unrealized_pnl_usd"],
            cumulative_fees_usd=mtm["cumulative_fees_usd"],
            cumulative_funding_usd=mtm["cumulative_funding_usd"],
            ce_risk_haircut_usd=ce_haircut,
            btc_daily_return_pct=btc_daily_ret,
            btc_regime=btc_regime,
            open_positions=len(mtm["open_trades"]),
            updated_at_utc=ref_now,
        )
        written.append(nav_row)

    recovered = sync_arena_quarantine_recovery(store, now=ref_now)
    return {
        "day_utc": day_utc,
        "cohorts_snapshotted": len(written),
        "incomplete_cohorts": incomplete_cohorts,
        "valuation_complete": len(incomplete_cohorts) == 0,
        "quarantine_recovered": recovered,
    }
