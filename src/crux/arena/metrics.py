"""Scientific Paper Strategy Arena Leaderboard, Promotion Gate & Cohort Detail Analytics (CRUX-44 / CRUX-45).

Hard Invariants:
- 100% `decimal.Decimal` arithmetic (ZERO `float` calls).
- Hard Noise Guardrail: any cohort with `2D Kish N_eff < 30` or `< 14` soak days is locked to `CALIBRATING / NOISE`.
- Non-Negotiable 5-Condition Production Promotion Gate (NEVER auto-promotes):
  1. Forward soak >= 45 calendar days across >= 2 distinct BTC regimes.
  2. 2D Kish N_eff >= 40 (asset x 72h epoch).
  3. Paired daily alpha vs C0 passes BOTH `BH-FDR q <= 0.10` (HAC) AND `DSR >= 0.95` (penalized by cumulative N_trials).
  4. BTC alpha > 0, `beta_variance_share <= 0.60`, net return stays positive under 2x slippage stress, Max DD <= 1.25x Control.
  5. Human PR review sign-off.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from ..opportunities.funding import compute_trade_accrued_funding_detail
from ..opportunities.paper_trader import PAPER_ROUNDTRIP_COST_BPS
from ..opportunities.universe import to_decimal
from ..ratchet.stats_gate import (
    compute_2d_kish_n_eff,
    compute_bh_fdr_qvalues,
    evaluate_paired_daily_alpha,
)
from ..storage.bitemporal import compute_trade_pnl_decimal
from ..storage.factory import CruxStore
from .runner import compute_cohort_mark_to_market, ensure_wave1_cohorts_registered
from .strategies import SCORE_BAND_ORDER, classify_score_band
from .tape import compute_completed_arena_soak_days

_ZERO = Decimal("0")
_ONE = Decimal("1")
_HUNDRED = Decimal("100")
_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")
_SLIPPAGE_STRESS_EXTRA_BPS = Decimal("5.0")  # Extra 5 bps (2x baseline 5 bps slippage -> 17 bps total roundtrip)


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _compute_max_drawdown_pct(equities: list[Decimal]) -> Decimal:
    if not equities:
        return Decimal("0.00")
    peak = equities[0]
    max_dd = _ZERO
    for eq in equities:
        if eq > peak:
            peak = eq
        if peak > _ZERO:
            dd = ((peak - eq) / peak) * _HUNDRED
            if dd > max_dd:
                max_dd = dd
    return max_dd.quantize(_Q2, rounding=ROUND_HALF_EVEN)


def _compute_btc_beta_r2(
    cohort_rets: list[Decimal],
    btc_rets: list[Decimal],
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Pure-Decimal OLS regression of daily cohort returns on daily BTC returns -> `(beta, alpha_pct, r2)`."""
    n = min(len(cohort_rets), len(btc_rets))
    if n < 5:
        return None, None, None
    ys = cohort_rets[:n]
    xs = btc_rets[:n]
    n_dec = Decimal(n)
    mx = sum(xs, _ZERO) / n_dec
    my = sum(ys, _ZERO) / n_dec
    var_x = sum(((x - mx) ** 2 for x in xs), _ZERO)
    var_y = sum(((y - my) ** 2 for y in ys), _ZERO)
    if var_x <= Decimal("1e-18"):
        return Decimal("0.00"), my.quantize(_Q4, rounding=ROUND_HALF_EVEN), Decimal("0.00")
    cov = sum(((xs[i] - mx) * (ys[i] - my) for i in range(n)), _ZERO)
    beta = cov / var_x
    alpha = my - (beta * mx)
    r2 = ((cov * cov) / (var_x * var_y)) if var_y > Decimal("1e-18") else _ZERO
    r2 = max(_ZERO, min(_ONE, r2))
    return (
        beta.quantize(_Q2, rounding=ROUND_HALF_EVEN),
        alpha.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        r2.quantize(_Q4, rounding=ROUND_HALF_EVEN),
    )


def _compute_stress_2x_net_pct(
    closed_trades: list[dict[str, Any]],
    open_trades: list[dict[str, Any]],
    unrealized_usd: Decimal,
    starting_equity_usd: Decimal,
) -> Decimal:
    """Recompute net portfolio return % under 2x slippage stress (+5 bps extra per closed & booked TP1 partial)."""
    if starting_equity_usd <= _ZERO:
        return Decimal("0.00")
    stressed_realized = _ZERO
    for tr in closed_trades:
        pnl = to_decimal(tr.get("realized_pnl_usd"), default=_ZERO)
        sz = to_decimal(tr.get("size_usd"), default=_ZERO)
        extra_slip = (sz * _SLIPPAGE_STRESS_EXTRA_BPS) / Decimal("10000")
        stressed_realized += pnl - extra_slip
    for tr in open_trades:
        if tr.get("tp1_realized_usd") is not None:
            tp1_pnl = to_decimal(tr.get("tp1_realized_usd"), default=_ZERO)
            orig_sz = to_decimal(tr.get("size_usd"), default=_ZERO)
            rem_sz = to_decimal(tr.get("remaining_size_usd"), default=orig_sz)
            booked_sz = max(_ZERO, orig_sz - rem_sz)
            extra_slip = (booked_sz * _SLIPPAGE_STRESS_EXTRA_BPS) / Decimal("10000")
            stressed_realized += tp1_pnl - extra_slip
    return (((stressed_realized + unrealized_usd) / starting_equity_usd) * _HUNDRED).quantize(
        _Q2, rounding=ROUND_HALF_EVEN
    )


def build_arena_overview_payload(
    store: CruxStore,
    *,
    mark_prices: dict[str, Decimal] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Assemble full Paper Strategy Arena leaderboard, equity curves, BH-FDR q-values, and 5-gate verdicts."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ensure_wave1_cohorts_registered(store, now=ref_now)
    marks = mark_prices if mark_prices is not None else store.get_live_mark_prices(max_age_sec=600, now=ref_now)
    cohorts = store.list_strategy_cohorts()
    n_trials_cum = max(1, store.get_arena_cumulative_trials())
    # Load full per-cohort NAV histories (limit=0) so peaks, drawdown, regimes & paired stats are never truncated (#3)
    all_nav = store.list_arena_daily_nav(cohort_id=None, limit=0)

    nav_by_cohort: dict[str, list[dict[str, Any]]] = {}
    for row in all_nav:
        nav_by_cohort.setdefault(str(row["cohort_id"]), []).append(row)

    # First pass: compute live MTM, equity curves, 2D Kish N_eff, and daily return maps per cohort
    daily_ret_maps: dict[str, dict[str, Decimal]] = {}
    btc_ret_map: dict[str, Decimal] = {}
    mtm_by_cohort: dict[str, dict[str, Any]] = {}
    prelim: dict[str, dict[str, Any]] = {}
    today_str = ref_now.strftime("%Y-%m-%d")

    for cohort in cohorts:
        cid = str(cohort["cohort_id"])
        mtm = compute_cohort_mark_to_market(store, cohort, mark_prices=marks, now=ref_now)
        mtm_by_cohort[cid] = mtm
        nav_rows = list(nav_by_cohort.get(cid, []))
        day_rets: dict[str, Decimal] = {}
        regimes_seen: set[str] = set()
        curve_points: list[dict[str, Any]] = []
        equities: list[Decimal] = [mtm["starting_equity_usd"]]

        # Seed registration day baseline ($10,000) if no NAV point yet
        reg_dt = _parse_iso_utc(cohort.get("registered_at_utc")) or ref_now
        reg_day = reg_dt.strftime("%Y-%m-%d")
        if not nav_rows or nav_rows[0]["day_utc"] > reg_day:
            curve_points.append({"day_utc": reg_day, "equity_usd": str(mtm["starting_equity_usd"])})

        for r in nav_rows:
            d_str = str(r["day_utc"])
            eq_d = to_decimal(r["equity_usd"], default=mtm["starting_equity_usd"])
            dr_d = to_decimal(r["daily_return_pct"], default=_ZERO)
            day_rets[d_str] = dr_d
            equities.append(eq_d)
            if r.get("btc_regime"):
                regimes_seen.add(str(r["btc_regime"]).upper())
            if r.get("btc_daily_return_pct") is not None:
                btc_ret_map[d_str] = to_decimal(r["btc_daily_return_pct"], default=_ZERO)
            curve_points.append({"day_utc": d_str, "equity_usd": str(eq_d)})

        # Append/update today's live MTM point so chart always renders live state from Day 0
        if not curve_points or curve_points[-1]["day_utc"] != today_str:
            curve_points.append({"day_utc": today_str, "equity_usd": str(mtm["equity_usd"])})
        else:
            curve_points[-1]["equity_usd"] = str(mtm["equity_usd"])
        equities.append(mtm["equity_usd"])

        daily_ret_maps[cid] = day_rets
        soak_days = max(len(nav_rows), max(0, (ref_now.date() - reg_dt.date()).days))

        # 2D Kish N_eff over closed + open Arena trades (asset x 72h epoch)
        closed_tr = mtm["closed_trades"]
        obs_pairs: list[tuple[str, datetime]] = []
        wins = 0
        for tr in closed_tr:
            dt_obs = _parse_iso_utc(tr.get("closed_at_utc")) or _parse_iso_utc(tr.get("opened_at_utc"))
            if dt_obs is not None:
                obs_pairs.append((str(tr["asset_symbol"]), dt_obs))
            if to_decimal(tr.get("realized_pnl_usd"), default=_ZERO) > _ZERO:
                wins += 1
        kish = compute_2d_kish_n_eff(obs_pairs, epoch_hours=72)

        start_eq = mtm["starting_equity_usd"]
        net_ret_pct = (
            (((mtm["equity_usd"] - start_eq) / start_eq) * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
            if start_eq > _ZERO
            else Decimal("0.00")
        )
        max_dd_pct = _compute_max_drawdown_pct(equities)
        drag_usd = (mtm["cumulative_fees_usd"] - mtm["cumulative_funding_usd"]).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        drag_pct = (
            ((drag_usd / start_eq) * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
            if start_eq > _ZERO
            else Decimal("0.00")
        )
        win_rate = (
            ((Decimal(wins) / Decimal(len(closed_tr))) * _HUNDRED).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
            if closed_tr
            else None
        )
        stress_2x_pct = _compute_stress_2x_net_pct(closed_tr, mtm["open_trades"], mtm["unrealized_pnl_usd"], start_eq)

        prelim[cid] = {
            "cohort": cohort,
            "mtm": mtm,
            "curve_points": curve_points,
            "soak_days": soak_days,
            "regimes_covered": len(regimes_seen),
            "n_trades_closed": len(closed_tr),
            "n_trades_open": len(mtm["open_trades"]),
            "wins": wins,
            "win_rate_pct": str(win_rate) if win_rate is not None else None,
            "kish": kish,
            "net_return_pct": net_ret_pct,
            "max_drawdown_pct": max_dd_pct,
            "fee_funding_drag_usd": drag_usd,
            "fee_funding_drag_pct": drag_pct,
            "stress_2x_net_pct": stress_2x_pct,
        }

    # Second pass: paired daily alpha vs C0: control-v3, BH-FDR q-values across challengers, BTC beta & 5-Gate verdicts
    ctrl_info = prelim.get("control-v3")
    ctrl_day_rets = daily_ret_maps.get("control-v3", {})
    ctrl_net_pct = ctrl_info["net_return_pct"] if ctrl_info is not None else Decimal("0.00")
    ctrl_max_dd = ctrl_info["max_drawdown_pct"] if ctrl_info is not None else Decimal("0.00")
    # If B0 has daily returns, merge into btc_ret_map fallback
    for d_str, r_d in daily_ret_maps.get("b0-btc-hodl", {}).items():
        btc_ret_map.setdefault(d_str, r_d)

    paired_by_cohort: dict[str, Any] = {}
    p_values_for_bh: dict[str, Decimal] = {}
    for cid, info in prelim.items():
        cohort = info["cohort"]
        my_rets = daily_ret_maps.get(cid, {})
        shared_days = sorted(set(my_rets) & set(ctrl_day_rets))
        chal_series = [my_rets[d] for d in shared_days]
        ctrl_series = [ctrl_day_rets[d] for d in shared_days]
        paired = evaluate_paired_daily_alpha(
            challenger_daily_returns=chal_series,
            control_daily_returns=ctrl_series,
            n_trials=n_trials_cum,
        )
        paired_by_cohort[cid] = paired
        if cohort["paradigm"] != "BENCHMARK" and cid != "control-v3":
            p_values_for_bh[cid] = paired.one_sided_p_value

    bh_q_map = compute_bh_fdr_qvalues(p_values_for_bh)

    leaderboard: list[dict[str, Any]] = []
    equity_curves: dict[str, list[dict[str, Any]]] = {}

    for cohort in cohorts:
        cid = str(cohort["cohort_id"])
        info = prelim[cid]
        mtm = info["mtm"]
        paired = paired_by_cohort[cid]
        my_rets = daily_ret_maps.get(cid, {})
        shared_btc_days = sorted(set(my_rets) & set(btc_ret_map))
        btc_beta, btc_alpha, btc_r2 = _compute_btc_beta_r2(
            [my_rets[d] for d in shared_btc_days],
            [btc_ret_map[d] for d in shared_btc_days],
        )

        # Own annualized Sharpe if C0 or benchmark with >=5 daily observations
        own_days = sorted(my_rets)
        if len(own_days) >= 5:
            own_series = [my_rets[d] for d in own_days]
            own_mean = sum(own_series, _ZERO) / Decimal(len(own_series))
            own_var = sum(((x - own_mean) ** 2 for x in own_series), _ZERO) / Decimal(len(own_series) - 1)
            ann_sharpe = (
                ((own_mean / own_var.sqrt()) * Decimal("365").sqrt()).quantize(_Q2, rounding=ROUND_HALF_EVEN)
                if own_var > _ZERO
                else Decimal("0.00")
            )
        else:
            ann_sharpe = paired.annualized_sharpe

        delta_vs_ctrl = (info["net_return_pct"] - ctrl_net_pct).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        n_eff_2d: Decimal = info["kish"]["n_eff_2d"]
        soak_days: int = info["soak_days"]
        bh_q = bh_q_map.get(cid)
        is_noise_locked = cohort["paradigm"] != "BENCHMARK" and (n_eff_2d < Decimal("30") or soak_days < 14)

        # Evaluate 5-Condition Production Promotion Gate (only for non-control TAKER_SWING challengers)
        gate_checks = {
            "soak_45d_2regimes": soak_days >= 45 and info["regimes_covered"] >= 2,
            "kish_2d_40": n_eff_2d >= Decimal("40"),
            "bh_fdr_and_dsr": (
                bh_q is not None
                and bh_q <= Decimal("0.10")
                and paired.dsr_probability >= Decimal("0.95")
                and paired.mean_daily_diff_pct > _ZERO
            ),
            "beta_stress_dd": (
                ctrl_info is not None
                and btc_alpha is not None
                and btc_alpha > _ZERO
                and btc_r2 is not None
                and btc_r2 <= Decimal("0.60")
                and info["stress_2x_net_pct"] > _ZERO
                and info["max_drawdown_pct"] <= (ctrl_max_dd * Decimal("1.25"))
            ),
        }

        if cohort["paradigm"] == "BENCHMARK":
            verdict = "BENCHMARK"
        elif cid == "control-v3":
            verdict = "CONTROL BASELINE"
        elif is_noise_locked:
            verdict = "CALIBRATING / NOISE"
        elif all(gate_checks.values()):
            verdict = "PROMOTION_ELIGIBLE"
        elif delta_vs_ctrl > _ZERO and paired.mean_daily_diff_pct > _ZERO:
            verdict = "SOAKING / PROMISING"
        else:
            verdict = "UNDERPERFORMING"

        equity_curves[cid] = info["curve_points"]
        leaderboard.append(
            {
                "cohort_id": cid,
                "display_name": cohort["display_name"],
                "paper_ref": cohort["paper_ref"],
                "paradigm": cohort["paradigm"],
                "strategy_key": cohort["strategy_key"],
                "parent_cohort_id": cohort["parent_cohort_id"],
                "status": cohort["status"],
                "trial_number": cohort["trial_number"],
                "config_sha256": cohort["config_sha256"],
                "registered_at_utc": cohort["registered_at_utc"],
                "starting_equity_usd": str(mtm["starting_equity_usd"]),
                "equity_usd": str(mtm["equity_usd"]),
                "realized_pnl_usd": str(mtm["realized_pnl_usd"]),
                "unrealized_pnl_usd": str(mtm["unrealized_pnl_usd"]),
                "net_return_pct": str(info["net_return_pct"]),
                "delta_vs_control_pct": str(delta_vs_ctrl),
                "annualized_sharpe": str(ann_sharpe),
                "max_drawdown_pct": str(info["max_drawdown_pct"]),
                "fee_funding_drag_usd": str(info["fee_funding_drag_usd"]),
                "fee_funding_drag_pct": str(info["fee_funding_drag_pct"]),
                "cumulative_fees_usd": str(mtm["cumulative_fees_usd"]),
                "cumulative_funding_usd": str(mtm["cumulative_funding_usd"]),
                "stress_2x_net_pct": str(info["stress_2x_net_pct"]),
                "soak_days": soak_days,
                "regimes_covered": info["regimes_covered"],
                "n_trades_open": info["n_trades_open"],
                "n_trades_closed": info["n_trades_closed"],
                "win_rate_pct": info["win_rate_pct"],
                "kish_n_eff_2d": str(n_eff_2d),
                "kish_n_eff_asset": str(info["kish"]["n_eff_asset"]),
                "kish_n_eff_epoch": str(info["kish"]["n_eff_epoch"]),
                "btc_beta": str(btc_beta) if btc_beta is not None else None,
                "btc_alpha_daily_pct": str(btc_alpha) if btc_alpha is not None else None,
                "btc_beta_r2": str(btc_r2) if btc_r2 is not None else None,
                "paired_days": paired.n_days,
                "hac_t_stat": str(paired.hac_t_stat),
                "one_sided_p_value": str(paired.one_sided_p_value),
                "bh_fdr_q": str(bh_q) if bh_q is not None else None,
                "dsr_probability": str(paired.dsr_probability),
                "is_noise_locked": is_noise_locked,
                "verdict": verdict,
                "promotion_gates": gate_checks,
            }
        )

    completed_soak_days = compute_completed_arena_soak_days(store, cohort_id="control-v3", now=ref_now)
    wave2_telemetry: dict[str, Any] = {
        "updated_at_utc": None,
        "btc_regime": "CHOP_NEUTRAL",
        "l2_verified_coins": 0,
        "mmhp_coins_monitored": 0,
        "mmhp_evaluated_coins": 0,
        "mmhp_flagged_coins": [],
        "arena_soak_days": completed_soak_days,
        "amsa_min_soak_days": 30,
        "amsa_gate_status": "ACTIVE_ALLOCATING" if completed_soak_days >= 30 else "WARMUP_NEUTRAL",
    }
    try:
        raw_w2 = store.get_state("arena_wave2_telemetry_json")
        if raw_w2:
            parsed_w2 = json.loads(raw_w2)
            if isinstance(parsed_w2, dict):
                wave2_telemetry.update(parsed_w2)
                req_soak = max(1, int(wave2_telemetry.get("amsa_min_soak_days") or 30))
                wave2_telemetry["arena_soak_days"] = completed_soak_days
                wave2_telemetry["amsa_min_soak_days"] = req_soak
                wave2_telemetry["amsa_gate_status"] = (
                    "ACTIVE_ALLOCATING" if completed_soak_days >= req_soak else "WARMUP_NEUTRAL"
                )
                raw_flagged = wave2_telemetry.get("mmhp_flagged_coins")
                wave2_telemetry["mmhp_flagged_coins"] = (
                    [str(x) for x in raw_flagged if x] if isinstance(raw_flagged, list) else []
                )
                for int_k in ("l2_verified_coins", "mmhp_coins_monitored", "mmhp_evaluated_coins"):
                    wave2_telemetry[int_k] = max(0, int(wave2_telemetry.get(int_k) or 0))
    except Exception:
        pass

    return {
        "as_of_utc": ref_now.isoformat(),
        "n_trials_cumulative": n_trials_cum,
        "execution_cost_bps": str(PAPER_ROUNDTRIP_COST_BPS),
        "noise_guardrail": {"min_soak_days": 14, "min_kish_n_eff_2d": 30},
        "promotion_gate_thresholds": {
            "min_soak_days": 45,
            "min_regimes": 2,
            "min_kish_n_eff_2d": 40,
            "max_bh_fdr_q": "0.10",
            "min_dsr": "0.95",
            "max_beta_r2": "0.60",
            "max_dd_vs_control_mult": "1.25",
        },
        "summary": {
            "total_cohorts": len(leaderboard),
            "active_cohorts": sum(1 for c in leaderboard if c["status"] == "SHADOW_ACTIVE"),
            "promotion_eligible_count": sum(1 for c in leaderboard if c["verdict"] == "PROMOTION_ELIGIBLE"),
            "control_equity_usd": str(mtm_by_cohort["control-v3"]["equity_usd"]) if "control-v3" in mtm_by_cohort else "10000.00",
            "control_net_return_pct": str(ctrl_net_pct),
        },
        "wave2_telemetry": wave2_telemetry,
        "leaderboard": leaderboard,
        "equity_curves": equity_curves,
    }


def _resolve_trade_score_band(meta: dict[str, Any]) -> str | None:
    """Resolve effective score band identically across new trades (`score_band`) and legacy trades (`raw_score` + overlays)."""
    raw_band = meta.get("score_band")
    if isinstance(raw_band, str) and raw_band in SCORE_BAND_ORDER:
        return raw_band
    if meta.get("effective_score") is not None:
        eff_val = to_decimal(meta.get("effective_score"), default=Decimal("-1"))
        if eff_val.is_finite() and eff_val >= _ZERO:
            return classify_score_band(eff_val)
    if meta.get("raw_score") is None:
        return None
    raw_val = to_decimal(meta.get("raw_score"), default=Decimal("-1"))
    if not raw_val.is_finite() or raw_val < _ZERO:
        return None
    eff_val = raw_val
    if meta.get("ou_boost_pts") is not None:
        boost = to_decimal(meta.get("ou_boost_pts"), default=_ZERO)
        if boost.is_finite() and boost != _ZERO:
            eff_val = min(_HUNDRED, eff_val + boost)
    if bool(meta.get("lvr_trap_applied")):
        pen = to_decimal(meta.get("lvr_penalty_pts"), default=Decimal("10.0"))
        if pen.is_finite() and pen > _ZERO:
            eff_val = max(_ZERO, eff_val - pen)
    return classify_score_band(eff_val)


def build_arena_cohort_detail_payload(
    store: CruxStore,
    cohort_id: str,
    *,
    mark_prices: dict[str, Decimal] | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Return full drill-down payload for one Arena cohort (frozen config, daily NAV, regime attribution, trades)."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cohort = store.get_strategy_cohort(cohort_id)
    if cohort is None:
        return None
    marks = mark_prices if mark_prices is not None else store.get_live_mark_prices(max_age_sec=600, now=ref_now)
    overview = build_arena_overview_payload(store, mark_prices=marks, now=ref_now)
    summary_row = next((c for c in overview["leaderboard"] if c["cohort_id"] == cohort["cohort_id"]), None)
    daily_nav = store.list_arena_daily_nav(cohort_id=cohort["cohort_id"], limit=365)
    raw_trades = store.list_arena_trades(cohort_id=cohort["cohort_id"], status=None, limit=0)

    enriched_trades: list[dict[str, Any]] = []
    regime_buckets: dict[str, list[Decimal]] = {}
    score_buckets: dict[str, dict[str, Any]] = {}
    for idx, tr in enumerate(raw_trades):
        item = dict(tr)
        raw_meta = item.get("decision_meta")
        meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        band_key = _resolve_trade_score_band(meta)

        if item["status"] == "OPEN":
            sym = str(item["asset_symbol"]).upper()
            live_px = marks.get(sym)
            accrued = compute_trade_accrued_funding_detail(store=store, trade=item, until_utc=ref_now, settled_only=True)[
                "funding_usd"
            ]
            item["accrued_funding_usd"] = str(accrued)
            entry_px = to_decimal(item.get("entry_price_usd"), default=_ZERO)
            rem_raw = item.get("remaining_size_usd") if item.get("remaining_size_usd") is not None else item.get("size_usd")
            rem_sz = to_decimal(rem_raw, default=_ZERO)
            open_unreal = accrued
            mark_valued = rem_sz <= _ZERO
            if live_px is not None and live_px > _ZERO and entry_px > _ZERO and rem_sz > _ZERO:
                u_pct, u_usd_raw = compute_trade_pnl_decimal(
                    direction=str(item["direction"]),
                    entry_price_usd=entry_px,
                    exit_or_mark_price_usd=live_px,
                    size_usd=rem_sz,
                )
                if u_usd_raw is not None:
                    open_unreal = u_usd_raw + accrued
                    u_usd = open_unreal.quantize(_Q2, rounding=ROUND_HALF_EVEN)
                    u_pct = ((u_usd / rem_sz) * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
                    mark_valued = True
                else:
                    u_usd = None
                item["live_price_usd"] = str(live_px)
                item["unrealized_pnl_pct"] = str(u_pct)
                item["unrealized_pnl_usd"] = str(u_usd) if u_usd is not None else None
            if band_key is not None:
                b_entry = score_buckets.setdefault(
                    band_key,
                    {
                        "open_trades": 0,
                        "closed_trades": 0,
                        "wins": 0,
                        "missing_mark_trades": 0,
                        "realized_pnl_usd": _ZERO,
                        "unrealized_pnl_usd": _ZERO,
                        "accrued_funding_usd": _ZERO,
                    },
                )
                b_entry["open_trades"] += 1
                if item.get("tp1_realized_usd") is not None:
                    b_entry["realized_pnl_usd"] += to_decimal(item.get("tp1_realized_usd"), default=_ZERO)
                b_entry["accrued_funding_usd"] += accrued
                if mark_valued:
                    b_entry["unrealized_pnl_usd"] += open_unreal
                else:
                    b_entry["missing_mark_trades"] += 1
        else:
            reg_key = str(item.get("btc_regime_at_entry") or "CHOP_NEUTRAL").upper()
            realized_val = to_decimal(item.get("realized_pnl_usd"), default=_ZERO)
            regime_buckets.setdefault(reg_key, []).append(realized_val)
            if band_key is not None:
                b_entry = score_buckets.setdefault(
                    band_key,
                    {
                        "open_trades": 0,
                        "closed_trades": 0,
                        "wins": 0,
                        "missing_mark_trades": 0,
                        "realized_pnl_usd": _ZERO,
                        "unrealized_pnl_usd": _ZERO,
                        "accrued_funding_usd": _ZERO,
                    },
                )
                b_entry["closed_trades"] += 1
                if realized_val > _ZERO:
                    b_entry["wins"] += 1
                b_entry["realized_pnl_usd"] += realized_val
        if idx < 250:
            enriched_trades.append(item)

    regime_attribution: list[dict[str, Any]] = []
    for reg_key, pnls in sorted(regime_buckets.items()):
        n = len(pnls)
        wins = sum(1 for p in pnls if p > _ZERO)
        net_usd = sum(pnls, _ZERO).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        wr = ((Decimal(wins) / Decimal(n)) * _HUNDRED).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN) if n > 0 else Decimal("0.0")
        regime_attribution.append(
            {
                "btc_regime": reg_key,
                "trades": n,
                "wins": wins,
                "win_rate_pct": str(wr),
                "net_pnl_usd": str(net_usd),
            }
        )

    score_band_attribution: list[dict[str, Any]] = []
    for b_key in SCORE_BAND_ORDER:
        bucket = score_buckets.get(b_key)
        if not bucket:
            continue
        closed_n = int(bucket["closed_trades"])
        wins_n = int(bucket["wins"])
        missing_n = int(bucket["missing_mark_trades"])
        valuation_complete = missing_n == 0
        real_usd = bucket["realized_pnl_usd"].quantize(_Q2, rounding=ROUND_HALF_EVEN)
        accrued_fund_usd = bucket["accrued_funding_usd"].quantize(_Q2, rounding=ROUND_HALF_EVEN)
        if valuation_complete:
            unreal_usd = bucket["unrealized_pnl_usd"].quantize(_Q2, rounding=ROUND_HALF_EVEN)
            net_usd = (real_usd + unreal_usd).quantize(_Q2, rounding=ROUND_HALF_EVEN)
            unreal_str: str | None = str(unreal_usd)
            net_str: str | None = str(net_usd)
        else:
            unreal_str = None
            net_str = None
        wr_band = (
            ((Decimal(wins_n) / Decimal(closed_n)) * _HUNDRED).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
            if closed_n > 0
            else None
        )
        score_band_attribution.append(
            {
                "score_band": b_key,
                "open_trades": int(bucket["open_trades"]),
                "closed_trades": closed_n,
                "wins": wins_n,
                "win_rate_pct": str(wr_band) if wr_band is not None else None,
                "realized_pnl_usd": str(real_usd),
                "unrealized_pnl_usd": unreal_str,
                "accrued_funding_usd": str(accrued_fund_usd),
                "net_pnl_usd": net_str,
                "missing_mark_trades": missing_n,
                "valuation_complete": valuation_complete,
            }
        )

    return {
        "as_of_utc": ref_now.isoformat(),
        "cohort": cohort,
        "summary": summary_row,
        "daily_nav": daily_nav,
        "regime_attribution": regime_attribution,
        "score_band_attribution": score_band_attribution,
        "trades": enriched_trades,
    }
