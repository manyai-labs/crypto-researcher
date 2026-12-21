"""Pre-Registered Wave 1 Arena Strategies & Null Benchmarks (CRUX-44).

Every challenger cohort is a strict single-factor `+1 Paper` ablation over frozen `C0: control-v3`
sharing identical taker execution costs (12 bps roundtrip + realized hourly HL funding) and exit physics.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from ..opportunities.paper_trader import (
    ALERT_PRIORITY_MIN_SCORE,
    DEFAULT_FALLBACK_STOP_PCT,
    MAX_FALLBACK_REF_AGE_MINUTES,
    _format_level_decimal,
    compute_stop_and_target_for_setup,
)
from ..opportunities.universe import to_decimal
from ..storage.factory import CruxStore
from .models import (
    compute_amsa_regime_allocation,
    compute_feys_varclock_size,
    compute_fodra_drift_exit_levels,
    compute_glft_liquidity_cap,
    fit_le_ou_funding_model,
)
from .protocol import ArenaEntryOrder, ArenaStrategy
from .tape import SharedMarketTape

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")
_EIGHT_HOURS_IN_BPS = Decimal("80000")
SCORE_BAND_ORDER: tuple[str, ...] = ("80+", "75-79", "70-74", "60-69", "50-59", "<50")


def classify_score_band(score: Decimal) -> str:
    """Bucket a numeric setup score into a canonical attribution band using pure Decimal comparisons."""
    if not score.is_finite():
        return "<50"
    if score >= Decimal("80"):
        return "80+"
    if score >= Decimal("75"):
        return "75-79"
    if score >= Decimal("70"):
        return "70-74"
    if score >= Decimal("60"):
        return "60-69"
    if score >= Decimal("50"):
        return "50-59"
    return "<50"


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _horizon_hours(horizon_label: Any) -> int:
    raw = str(horizon_label or "3d").strip().lower()
    if raw.endswith("d") and raw[:-1].isdigit():
        return max(1, int(raw[:-1]) * 24)
    if raw.endswith("h") and raw[:-1].isdigit():
        return max(1, int(raw[:-1]))
    return 72


def _default_exit_levels(
    order: ArenaEntryOrder,
    entry_price_usd: Decimal,
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    if order.is_benchmark_hold:
        return None, None, None
    norm_dir = "SHORT" if "SHORT" in order.direction.upper() else "LONG"
    stop_px, target_px = compute_stop_and_target_for_setup(
        entry_price_usd=entry_price_usd,
        direction=norm_dir,
        invalidation_condition=order.invalidation_condition if order.use_setup_levels else None,
        metrics=order.metrics if order.use_setup_levels else None,
    )
    risk = abs(entry_price_usd - stop_px)
    tp1_px = _format_level_decimal(
        max(entry_price_usd * Decimal("0.15"), entry_price_usd - risk)
        if norm_dir == "SHORT"
        else (entry_price_usd + risk)
    )
    if order.use_setup_levels and isinstance(order.metrics, dict) and order.metrics.get("tp1_price_usd"):
        cand_tp1 = to_decimal(order.metrics.get("tp1_price_usd"), default=_ZERO)
        min_sep = entry_price_usd * Decimal("0.01")
        if (norm_dir == "SHORT" and _ZERO < cand_tp1 < entry_price_usd - min_sep) or (
            norm_dir == "LONG" and cand_tp1 > entry_price_usd + min_sep
        ):
            tp1_px = _format_level_decimal(cand_tp1)
    return stop_px, tp1_px, target_px


def _select_control_candidates(
    *,
    tape: SharedMarketTape,
    open_trades: list[dict[str, Any]],
    cohort_row: dict[str, Any],
    store: CruxStore,
    enforce_dir_cap: bool = True,
    score_override_fn: Any = None,
    direction_override_fn: Any = None,
) -> list[ArenaEntryOrder]:
    cfg = cohort_row.get("config") or {}
    cid = str(cohort_row["cohort_id"])
    score_floor = to_decimal(cfg.get("min_score"), default=Decimal("75"))
    open_cap = int(cfg.get("max_open", 12))
    reserve = int(cfg.get("alert_reserve", 6))
    dir_cap = int(cfg.get("max_same_direction", 4))
    cooldown_h = int(cfg.get("stop_cooldown_hours", 48))
    hard_cap = open_cap + reserve
    ref_now = tape.scanned_at_utc

    open_count = len(open_trades)
    if open_count >= hard_cap:
        return []
    open_dir_counts: dict[str, int] = {"LONG": 0, "SHORT": 0}
    open_sym_dirs: set[tuple[str, str]] = set()
    for t in open_trades:
        td = "SHORT" if "SHORT" in str(t.get("direction") or "").upper() else "LONG"
        open_dir_counts[td] += 1
        open_sym_dirs.add((str(t.get("asset_symbol") or "").upper(), td))

    ordered_setups = sorted(tape.setups, key=lambda s: to_decimal(s.get("score")), reverse=True)
    orders: list[ArenaEntryOrder] = []
    for setup in ordered_setups:
        if open_count >= hard_cap:
            break
        raw_score = to_decimal(setup.get("score"))
        if not raw_score.is_finite():
            continue
        resolve_dt = _parse_iso_utc(setup.get("resolve_at_utc"))
        if resolve_dt is not None and resolve_dt <= ref_now:
            continue
        sym = str(setup.get("asset_symbol") or "").strip().upper()
        raw_dir = str(setup.get("direction") or "LONG").strip().upper()
        if not sym or "WATCH" in raw_dir:
            continue
        norm_dir = "SHORT" if "SHORT" in raw_dir else "LONG"
        if direction_override_fn is not None:
            norm_dir = direction_override_fn(sym, norm_dir, setup, tape)

        decision_meta: dict[str, Any] = {"raw_score": str(raw_score)}
        eff_score = raw_score
        if score_override_fn is not None:
            res = score_override_fn(sym, norm_dir, raw_score, setup, tape)
            if res is None:
                continue  # Vetoed by paper overlay
            eff_score, extra_meta = res
            decision_meta.update(extra_meta)

        if not eff_score.is_finite():
            continue
        decision_meta["effective_score"] = str(eff_score)
        decision_meta["raw_score_band"] = classify_score_band(raw_score)
        decision_meta["score_band"] = classify_score_band(eff_score)

        if eff_score < score_floor:
            continue
        is_alert_grade = eff_score >= ALERT_PRIORITY_MIN_SCORE
        if not is_alert_grade and open_count >= open_cap:
            continue
        if enforce_dir_cap:
            eff_dir_cap = dir_cap + (2 if is_alert_grade else 0)
            if open_dir_counts.get(norm_dir, 0) >= eff_dir_cap:
                continue

        setup_id = str(setup.get("setup_id") or "").strip() or None
        if (sym, norm_dir) in open_sym_dirs:
            continue
        if setup_id and store.has_arena_trade_for_setup(cid, setup_id):
            continue
        if store.has_open_arena_trade(cid, sym, direction=norm_dir):
            continue
        if cooldown_h > 0 and store.has_recent_arena_stop_loss(
            cid, sym, direction=norm_dir, within_hours=cooldown_h, now=ref_now
        ):
            continue

        # Forward-only entry price gate (Gate V5.1): require live tape mark BEFORE reserving slot capacity (#14)
        live_px = tape.mark_prices.get(sym)
        if live_px is None or live_px <= _ZERO:
            continue
        created_dt = _parse_iso_utc(setup.get("created_at_utc"))
        use_setup_levels = (
            created_dt is not None and (ref_now - created_dt) <= timedelta(minutes=MAX_FALLBACK_REF_AGE_MINUTES)
        )

        inv_obj = setup.get("invalidation")
        inv_cond = str(inv_obj.get("condition") or "") if isinstance(inv_obj, dict) else None
        raw_metrics = setup.get("metrics")
        metrics: dict[str, Any] = dict(raw_metrics) if isinstance(raw_metrics, dict) else {}
        engine = str(setup.get("primary_engine") or "scanner").strip().lower()
        orders.append(
            ArenaEntryOrder(
                asset_symbol=sym,
                direction=norm_dir,
                display_name=str(setup.get("display_name") or sym),
                setup_id=setup_id,
                protocol_slug=setup.get("protocol_slug"),
                primary_engine=engine,
                invalidation_condition=inv_cond,
                metrics=metrics,
                score=eff_score,
                use_setup_levels=use_setup_levels,
                decision_meta=decision_meta,
            )
        )
        open_count += 1
        open_dir_counts[norm_dir] = open_dir_counts.get(norm_dir, 0) + 1
        open_sym_dirs.add((sym, norm_dir))

    return orders


class ControlV3Strategy:
    """C0: Exact frozen production Alpha Engine v2 rules (`Score >= 75`, flat $1,000, 3-stage ratchet)."""

    strategy_key = "control_v3"
    paradigm = "TAKER_SWING"

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]:
        return _select_control_candidates(
            tape=tape, open_trades=open_trades, cohort_row=cohort_row, store=store, enforce_dir_cap=True
        )

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal:
        _ = (order, tape, equity_usd, open_trades)
        cfg = cohort_row.get("config") or {}
        return to_decimal(cfg.get("flat_size_usd"), default=Decimal("1000.00"))

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        _ = (tape, cohort_row)
        return _default_exit_levels(order, entry_price_usd)


class BtcBuyHoldBenchmark:
    """B0: Passive 1x BTC buy-and-hold perp benchmark on the exact same forward-only clock & $10K base."""

    strategy_key = "btc_buy_hold"
    paradigm = "BENCHMARK"

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]:
        cid = str(cohort_row["cohort_id"])
        if open_trades or store.has_open_arena_trade(cid, "BTC", direction="LONG"):
            return []
        if tape.mark_prices.get("BTC", _ZERO) <= _ZERO:
            return []
        return [
            ArenaEntryOrder(
                asset_symbol="BTC",
                direction="LONG",
                display_name="Bitcoin Benchmark",
                primary_engine="benchmark",
                use_setup_levels=False,
                is_benchmark_hold=True,
                decision_meta={"benchmark": "btc_buy_hold"},
            )
        ]

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal:
        _ = (order, tape, open_trades)
        start_eq = to_decimal(cohort_row.get("starting_equity_usd"), default=Decimal("10000.00"))
        return max(Decimal("100.00"), equity_usd if equity_usd > _ZERO else start_eq)

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        _ = (order, entry_price_usd, tape, cohort_row)
        return None, None, None


class EqualWeightPerpsBenchmark:
    """B1: Passive equal-weight LONG basket across the top-8 most liquid HL perps."""

    strategy_key = "ew_perp_universe"
    paradigm = "BENCHMARK"

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]:
        cfg = cohort_row.get("config") or {}
        basket_n = max(1, min(12, int(cfg.get("basket_size", 8))))
        cid = str(cohort_row["cohort_id"])
        open_syms = {str(t.get("asset_symbol") or "").upper() for t in open_trades}
        if len(open_syms) >= basket_n:
            return []
        ranked = sorted(
            (m for m in tape.all_hl_markets.values() if m.mark_price_usd > _ZERO and m.day_volume_usd > _ZERO),
            key=lambda m: m.day_volume_usd,
            reverse=True,
        )
        orders: list[ArenaEntryOrder] = []
        for m in ranked:
            if len(open_syms) + len(orders) >= basket_n:
                break
            sym = m.coin.strip().upper()
            if sym in open_syms or store.has_open_arena_trade(cid, sym, direction="LONG"):
                continue
            orders.append(
                ArenaEntryOrder(
                    asset_symbol=sym,
                    direction="LONG",
                    display_name=sym,
                    primary_engine="benchmark",
                    use_setup_levels=False,
                    is_benchmark_hold=True,
                    decision_meta={"benchmark": "ew_perp_universe", "day_vol_usd": str(m.day_volume_usd)},
                )
            )
        return orders

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal:
        _ = (order, tape, open_trades)
        cfg = cohort_row.get("config") or {}
        basket_n = Decimal(max(1, min(12, int(cfg.get("basket_size", 8)))))
        start_eq = to_decimal(cohort_row.get("starting_equity_usd"), default=Decimal("10000.00"))
        base = equity_usd if equity_usd > _ZERO else start_eq
        return (base / basket_n).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        _ = (order, entry_price_usd, tape, cohort_row)
        return None, None, None


class RandomSignBenchmark:
    """B2: Deterministic SHA-256 coin-flip direction placebo on identical eligible setups & exits as C0."""

    strategy_key = "random_sign"
    paradigm = "BENCHMARK"

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]:
        day_str = tape.scanned_at_utc.strftime("%Y-%m-%d")

        def _det_flip(sym: str, _orig_dir: str, _setup: dict[str, Any], _tape: SharedMarketTape) -> str:
            digest = hashlib.sha256(f"crux-b2-null:{day_str}:{sym}".encode("utf-8")).digest()
            return "LONG" if (digest[0] % 2 == 0) else "SHORT"

        return _select_control_candidates(
            tape=tape,
            open_trades=open_trades,
            cohort_row=cohort_row,
            store=store,
            enforce_dir_cap=True,
            direction_override_fn=_det_flip,
        )

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal:
        _ = (order, tape, equity_usd, open_trades)
        cfg = cohort_row.get("config") or {}
        return to_decimal(cfg.get("flat_size_usd"), default=Decimal("1000.00"))

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        # Random direction may flip setup direction -> derive symmetric stop/target cleanly from entry
        _ = (tape, cohort_row)
        clean_order = ArenaEntryOrder(
            asset_symbol=order.asset_symbol,
            direction=order.direction,
            display_name=order.display_name,
            use_setup_levels=False,
        )
        return _default_exit_levels(clean_order, entry_price_usd)


class LeOuFundingStrategy:
    """C1 (`arXiv:2605.06405v1`): Single-factor OU+Jump funding carry EV gate & crowding-shock boost over C0."""

    strategy_key = "le_ou_funding"
    paradigm = "TAKER_SWING"

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]:
        cfg = cohort_row.get("config") or {}
        drag_r_limit = to_decimal(cfg.get("max_carry_drag_r_frac"), default=Decimal("0.35"))
        jump_thresh = to_decimal(cfg.get("jump_posterior_min"), default=Decimal("0.70"))
        jump_boost_pts = to_decimal(cfg.get("jump_boost_pts"), default=Decimal("5.0"))

        def _ou_eval(
            sym: str,
            norm_dir: str,
            raw_score: Decimal,
            setup: dict[str, Any],
            cur_tape: SharedMarketTape,
        ) -> tuple[Decimal, dict[str, Any]] | None:
            hist = cur_tape.funding_history_by_coin.get(sym, ())
            mkt = cur_tape.all_hl_markets.get(sym)
            cur_rate = (
                (mkt.funding_8h_bps / _EIGHT_HOURS_IN_BPS)
                if mkt is not None
                else None
            )
            h_hours = _horizon_hours(setup.get("horizon"))
            fit = fit_le_ou_funding_model(hist, horizon_hours=h_hours, current_rate_override=cur_rate)
            if fit is None:
                return raw_score, {"ou_status": "insufficient_history"}

            # Positive HL rate: SHORT receives (+), LONG pays (-)
            exp_carry_pct = (
                (fit.expected_cum_rate * _HUNDRED)
                if norm_dir == "SHORT"
                else (-fit.expected_cum_rate * _HUNDRED)
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

            raw_m = setup.get("metrics")
            metrics_map: dict[str, Any] = raw_m if isinstance(raw_m, dict) else {}
            r_pct = to_decimal(metrics_map.get("invalidation_buffer_pct"), default=DEFAULT_FALLBACK_STOP_PCT)
            if r_pct <= _ZERO:
                r_pct = DEFAULT_FALLBACK_STOP_PCT
            max_drag_pct = (r_pct * drag_r_limit).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

            if exp_carry_pct < -max_drag_pct:
                return None  # Veto: expected cumulative funding drag exceeds 0.35R

            boost = _ZERO
            aligned_shock = (norm_dir == "SHORT" and fit.latest_shock_sign > 0) or (
                norm_dir == "LONG" and fit.latest_shock_sign < 0
            )
            if fit.jump_posterior >= jump_thresh and aligned_shock:
                boost = jump_boost_pts

            new_score = min(_HUNDRED, raw_score + boost).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
            return new_score, {
                "ou_status": "fitted",
                "ou_kappa": str(fit.kappa_per_hour),
                "ou_half_life_h": str(fit.half_life_hours),
                "ou_f_bar_1h": str(fit.f_bar_1h),
                "ou_exp_carry_pct": str(exp_carry_pct),
                "ou_jump_post": str(fit.jump_posterior),
                "ou_boost_pts": str(boost),
            }

        return _select_control_candidates(
            tape=tape,
            open_trades=open_trades,
            cohort_row=cohort_row,
            store=store,
            enforce_dir_cap=True,
            score_override_fn=_ou_eval,
        )

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal:
        _ = (order, tape, equity_usd, open_trades)
        cfg = cohort_row.get("config") or {}
        return to_decimal(cfg.get("flat_size_usd"), default=Decimal("1000.00"))

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        _ = (tape, cohort_row)
        return _default_exit_levels(order, entry_price_usd)


class FeysVarClockSizingStrategy:
    """C2 (`arXiv:2606.01477v1`): Single-factor equity-scaled variance-clock sizing replacing flat $1K & count cap."""

    strategy_key = "feys_varclock_sizing"
    paradigm = "TAKER_SWING"

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]:
        # Single-factor delta: remove arbitrary max_same_direction count cap; covariance QV budget governs crowding
        return _select_control_candidates(
            tape=tape, open_trades=open_trades, cohort_row=cohort_row, store=store, enforce_dir_cap=False
        )

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal:
        cfg = cohort_row.get("config") or {}
        gamma = to_decimal(cfg.get("gamma"), default=Decimal("2.5"))
        target_vol = to_decimal(cfg.get("target_vol_budget"), default=Decimal("0.0055"))
        min_w = to_decimal(cfg.get("min_weight"), default=Decimal("0.03"))
        max_w = to_decimal(cfg.get("max_weight"), default=Decimal("0.15"))
        qv_cap = to_decimal(cfg.get("max_portfolio_qv_ratio"), default=Decimal("0.018"))

        # Derive fallback daily vol from 24h % move when hourly series is short
        fallback_vols: dict[str, Decimal] = {}
        for coin, mkt in tape.all_hl_markets.items():
            abs_chg = abs(mkt.change_24h_pct) / _HUNDRED
            if abs_chg > Decimal("0.01"):
                fallback_vols[coin.upper()] = max(Decimal("0.02"), min(Decimal("0.20"), abs_chg))

        res = compute_feys_varclock_size(
            candidate_symbol=order.asset_symbol,
            candidate_direction=order.direction,
            equity_usd=equity_usd,
            open_trades=open_trades,
            hourly_returns_by_coin={k: v for k, v in tape.hourly_returns_by_coin.items()},
            fallback_daily_vol_by_coin=fallback_vols,
            gamma=gamma,
            target_vol_budget=target_vol,
            min_weight=min_w,
            max_weight=max_w,
            max_portfolio_qv_ratio=qv_cap,
        )
        # Attach Feys telemetry into order decision_meta dict in-place (dict is mutable on frozen dataclass)
        order.decision_meta["feys_sigma_daily"] = str(res.sigma_daily)
        order.decision_meta["feys_corr_book"] = str(res.corr_with_book)
        order.decision_meta["feys_ce_haircut_usd"] = str(res.ce_risk_haircut_usd)
        order.decision_meta["feys_capped_by_qv"] = res.capped_by_qv
        return res.size_usd

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        _ = (tape, cohort_row)
        return _default_exit_levels(order, entry_price_usd)


class LvrDefiTrapStrategy:
    """C3 (`arXiv:2208.06046v6+2305.14604v3+2508.02971v1`): Single-factor -10 pt LVR trap penalty on DeFi LONGs over C0."""

    strategy_key = "lvr_defi_trap"
    paradigm = "TAKER_SWING"

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]:
        cfg = cohort_row.get("config") or {}
        penalty_pts = to_decimal(cfg.get("lvr_long_penalty_pts"), default=Decimal("10.0"))

        def _lvr_eval(
            sym: str,
            norm_dir: str,
            raw_score: Decimal,
            setup: dict[str, Any],
            cur_tape: SharedMarketTape,
        ) -> tuple[Decimal, dict[str, Any]] | None:
            _ = sym
            if norm_dir != "LONG":
                return raw_score, {"lvr_trap_applied": False}

            slug = str(setup.get("protocol_slug") or "").strip().lower()
            raw_m = setup.get("metrics")
            metrics_map: dict[str, Any] = raw_m if isinstance(raw_m, dict) else {}
            is_bleeding = (slug in cur_tape.lvr_bleeding_slugs) or (
                str(metrics_map.get("lvr_bleeding_flag") or "").strip().lower() == "true"
            )
            if not is_bleeding:
                return raw_score, {"lvr_trap_applied": False}

            penalized = max(_ZERO, raw_score - penalty_pts).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
            meta: dict[str, Any] = {
                "lvr_trap_applied": True,
                "lvr_penalty_pts": str(penalty_pts),
            }
            if slug and slug in cur_tape.lvr_net_yield_by_slug:
                meta["lvr_net_lp_yield_apr_pct"] = str(cur_tape.lvr_net_yield_by_slug[slug])
            elif metrics_map.get("lvr_net_lp_yield_apr_pct") is not None:
                meta["lvr_net_lp_yield_apr_pct"] = str(metrics_map["lvr_net_lp_yield_apr_pct"])
            return penalized, meta

        return _select_control_candidates(
            tape=tape,
            open_trades=open_trades,
            cohort_row=cohort_row,
            store=store,
            enforce_dir_cap=True,
            score_override_fn=_lvr_eval,
        )

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal:
        _ = (order, tape, equity_usd, open_trades)
        cfg = cohort_row.get("config") or {}
        return to_decimal(cfg.get("flat_size_usd"), default=Decimal("1000.00"))

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        _ = (tape, cohort_row)
        return _default_exit_levels(order, entry_price_usd)


class WideNetAllSignalsStrategy:
    """C4: Wide-net audit trading every directional signal (`Score >= 50`, no direction cap) with score-band attribution."""

    strategy_key = "wide_net_all_signals"
    paradigm = "TAKER_SWING"

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]:
        return _select_control_candidates(
            tape=tape, open_trades=open_trades, cohort_row=cohort_row, store=store, enforce_dir_cap=False
        )

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal:
        _ = (order, tape, equity_usd, open_trades)
        cfg = cohort_row.get("config") or {}
        return to_decimal(cfg.get("flat_size_usd"), default=Decimal("1000.00"))

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        _ = (tape, cohort_row)
        return _default_exit_levels(order, entry_price_usd)


class MmhpWashBurstVetoStrategy:
    """C5 (`arXiv:2502.04027v1`): Single-factor MMHP zero-return wash-burst veto & dampener over C0."""

    strategy_key = "mmhp_washburst_veto"
    paradigm = "TAKER_SWING"

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]:
        cfg = cohort_row.get("config") or {}
        veto_thresh = to_decimal(cfg.get("veto_score_threshold"), default=Decimal("70.0"))
        dampen_thresh = to_decimal(cfg.get("dampen_score_threshold"), default=Decimal("50.0"))
        dampen_pts = to_decimal(cfg.get("dampen_penalty_pts"), default=Decimal("12.0"))

        def _mmhp_eval(
            sym: str,
            _norm_dir: str,
            raw_score: Decimal,
            _setup: dict[str, Any],
            cur_tape: SharedMarketTape,
        ) -> tuple[Decimal, dict[str, Any]] | None:
            wb = cur_tape.washburst_by_coin.get(sym)
            if not wb or wb.get("status") != "evaluated":
                return raw_score, {"mmhp_status": "insufficient_trades"}
            wb_score = to_decimal(wb.get("wash_burst_score"), default=_ZERO)
            meta: dict[str, Any] = {
                "mmhp_score": str(wb_score),
                "mmhp_zero_ret_ratio": str(wb.get("zero_return_ratio", "0")),
                "mmhp_burst_ratio": str(wb.get("burst_intensity_ratio", "0")),
                "mmhp_trades_n": int(wb.get("sample_trades") or 0),
            }
            if wb_score >= veto_thresh:
                return None  # Hard veto: active wash-burst manipulation signature
            if wb_score >= dampen_thresh:
                penalized = max(_ZERO, raw_score - dampen_pts).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
                meta["mmhp_status"] = "dampened"
                meta["mmhp_penalty_pts"] = str(dampen_pts)
                return penalized, meta
            meta["mmhp_status"] = "clean"
            return raw_score, meta

        return _select_control_candidates(
            tape=tape,
            open_trades=open_trades,
            cohort_row=cohort_row,
            store=store,
            enforce_dir_cap=True,
            score_override_fn=_mmhp_eval,
        )

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal:
        _ = (order, tape, equity_usd, open_trades)
        cfg = cohort_row.get("config") or {}
        return to_decimal(cfg.get("flat_size_usd"), default=Decimal("1000.00"))

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        _ = (tape, cohort_row)
        return _default_exit_levels(order, entry_price_usd)


class DriftLiquidityOverlayStrategy:
    """C6 (`arXiv:1206.4810v1` + `arXiv:1105.3115v5`): GLFT L2 liquidity scaling/veto + Fodra drift-tilted exits."""

    strategy_key = "drift_liquidity_overlay"
    paradigm = "TAKER_SWING"

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]:
        cfg = cohort_row.get("config") or {}
        base_sz = to_decimal(cfg.get("flat_size_usd"), default=Decimal("1000.00"))
        min_sz = to_decimal(cfg.get("min_size_usd"), default=Decimal("350.00"))
        max_sz = to_decimal(cfg.get("max_size_usd"), default=Decimal("1400.00"))
        min_depth_veto = to_decimal(cfg.get("min_depth_veto_usd"), default=Decimal("150000"))
        max_slip_bps = to_decimal(cfg.get("max_slippage_bps"), default=Decimal("20.0"))
        sqrt24 = Decimal("24").sqrt()

        def _glft_eval(
            sym: str,
            _norm_dir: str,
            raw_score: Decimal,
            setup: dict[str, Any],
            cur_tape: SharedMarketTape,
        ) -> tuple[Decimal, dict[str, Any]] | None:
            mkt = cur_tape.all_hl_markets.get(sym)
            raw_m = setup.get("metrics")
            metrics_map: dict[str, Any] = raw_m if isinstance(raw_m, dict) else {}
            depth_2pct = cur_tape.depth_2pct_by_coin.get(sym)
            if depth_2pct is None and metrics_map.get("hl_depth_2pct_usd") is not None:
                cand_d = to_decimal(metrics_map.get("hl_depth_2pct_usd"), default=_ZERO)
                if cand_d > _ZERO:
                    depth_2pct = cand_d
            day_vol = mkt.day_volume_usd if mkt is not None else None

            # Causal daily vol estimate from hourly tape returns, ATR%, or 24h move
            sigma_daily = Decimal("0.055")
            rmap = cur_tape.hourly_returns_by_coin.get(sym)
            if rmap and len(rmap) >= 6:
                vals = list(rmap.values())
                mu = sum(vals, _ZERO) / Decimal(len(vals))
                var = sum(((x - mu) ** 2 for x in vals), _ZERO) / Decimal(len(vals) - 1)
                if var > _ZERO:
                    sigma_daily = max(Decimal("0.015"), min(Decimal("0.25"), var.sqrt() * sqrt24))
            elif metrics_map.get("atr_1h_pct") is not None:
                atr_pct = to_decimal(metrics_map.get("atr_1h_pct"), default=_ZERO)
                if atr_pct > _ZERO:
                    sigma_daily = max(Decimal("0.015"), min(Decimal("0.25"), (atr_pct / _HUNDRED) * sqrt24))
            elif mkt is not None and abs(mkt.change_24h_pct) > Decimal("1"):
                sigma_daily = max(Decimal("0.02"), min(Decimal("0.20"), abs(mkt.change_24h_pct) / _HUNDRED))

            glft = compute_glft_liquidity_cap(
                base_size_usd=base_sz,
                depth_2pct_usd=depth_2pct,
                day_volume_usd=day_vol,
                sigma_daily=sigma_daily,
                min_size_usd=min_sz,
                max_size_usd=max_sz,
                min_depth_veto_usd=min_depth_veto,
                max_slippage_bps=max_slip_bps,
            )
            if glft.vetoed or glft.size_usd <= _ZERO:
                return None  # Hard veto: GLFT thin-book or adverse-selection slippage cap breached
            return raw_score, {
                "glft_sized_usd": str(glft.size_usd),
                "glft_est_slip_bps": str(glft.est_slippage_bps),
                "glft_depth_factor": str(glft.depth_factor),
                "glft_vol_factor": str(glft.vol_factor),
                "glft_l2_verified": glft.l2_verified,
            }

        return _select_control_candidates(
            tape=tape,
            open_trades=open_trades,
            cohort_row=cohort_row,
            store=store,
            enforce_dir_cap=True,
            score_override_fn=_glft_eval,
        )

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal:
        _ = (tape, equity_usd, open_trades)
        cfg = cohort_row.get("config") or {}
        base_sz = to_decimal(cfg.get("flat_size_usd"), default=Decimal("1000.00"))
        sized = to_decimal(order.decision_meta.get("glft_sized_usd"), default=base_sz)
        return sized if sized > _ZERO else base_sz

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        _ = cohort_row
        base_stop, base_tp1, base_target = _default_exit_levels(order, entry_price_usd)
        if base_stop is None:
            return base_stop, base_tp1, base_target
        metrics = order.metrics if isinstance(order.metrics, dict) else {}
        trend_state = str(metrics.get("trend_state") or "NEUTRAL")
        slope_raw = metrics.get("trend_slope_12h_pct")
        slope_dec = to_decimal(slope_raw, default=Decimal("0")) if slope_raw not in (None, "") else None
        flow_raw = metrics.get("whale_flow_delta_pts")
        flow_dec = to_decimal(flow_raw, default=Decimal("0")) if flow_raw not in (None, "") else None
        fodra = compute_fodra_drift_exit_levels(
            direction=order.direction,
            entry_price_usd=entry_price_usd,
            base_stop_px=base_stop,
            trend_state=trend_state,
            slope_12h_pct=slope_dec,
            whale_flow_delta_pts=flow_dec,
            btc_regime=tape.btc_regime,
        )
        order.decision_meta["fodra_drift_tilt"] = str(fodra.drift_tilt)
        order.decision_meta["fodra_stop_r"] = str(fodra.stop_r_mult)
        order.decision_meta["fodra_tp1_r"] = str(fodra.tp1_r_mult)
        order.decision_meta["fodra_tp2_r"] = str(fodra.tp2_r_mult)
        return (
            _format_level_decimal(fodra.stop_price_usd),
            _format_level_decimal(fodra.tp1_price_usd),
            _format_level_decimal(fodra.target_price_usd),
        )


class AmsaGatedAllocatorStrategy:
    """C7 (`arXiv:2204.13265`): Statistically gated 3-env AMSA regime meta-allocator (hard 30d forward warmup)."""

    strategy_key = "amsa_gated_allocator"
    paradigm = "TAKER_SWING"

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]:
        cfg = cohort_row.get("config") or {}
        min_soak_days = int(cfg.get("min_soak_days", 30))
        min_leg_trades = int(cfg.get("min_leg_trades", 12))
        bench_wr = to_decimal(cfg.get("bench_win_rate_pct"), default=Decimal("40.0"))
        bench_ret = to_decimal(cfg.get("bench_avg_return_pct"), default=Decimal("-0.50"))

        def _amsa_eval(
            _sym: str,
            norm_dir: str,
            raw_score: Decimal,
            setup: dict[str, Any],
            cur_tape: SharedMarketTape,
        ) -> tuple[Decimal, dict[str, Any]] | None:
            eng = str(setup.get("primary_engine") or "scanner").strip().lower()
            dec = compute_amsa_regime_allocation(
                engine=eng,
                direction=norm_dir,
                btc_regime=cur_tape.btc_regime,
                soak_days=cur_tape.arena_soak_days,
                closed_reference_trades=cur_tape.amsa_reference_trades,
                btc_regime_benchmark_avg_pct=cur_tape.btc_regime_benchmark_avg_pct,
                min_soak_days=min_soak_days,
                min_leg_trades=min_leg_trades,
                bench_win_rate_pct=bench_wr,
                bench_avg_return_pct=bench_ret,
                as_of_utc=cur_tape.scanned_at_utc,
            )
            if dec.leg_action == "BENCHED":
                return None  # Rotated to AMSA idle_env after statistical soak proof
            eff_sc = max(_ZERO, min(_HUNDRED, raw_score + dec.score_adj_pts)).quantize(
                Decimal("0.1"), rounding=ROUND_HALF_EVEN
            )
            meta: dict[str, Any] = {
                "amsa_gate_status": dec.gate_status,
                "amsa_leg_action": dec.leg_action,
                "amsa_scope": dec.scope,
                "amsa_soak_days": dec.soak_days,
                "amsa_min_soak_days": dec.min_soak_days,
                "amsa_sample_n": dec.sample_n,
                "amsa_size_mult": str(dec.size_multiplier),
                "amsa_score_adj": str(dec.score_adj_pts),
            }
            if dec.win_rate_pct is not None:
                meta["amsa_leg_wr_pct"] = str(dec.win_rate_pct)
            if dec.mean_return_pct is not None:
                meta["amsa_leg_mean_pct"] = str(dec.mean_return_pct)
            return eff_sc, meta

        return _select_control_candidates(
            tape=tape,
            open_trades=open_trades,
            cohort_row=cohort_row,
            store=store,
            enforce_dir_cap=True,
            score_override_fn=_amsa_eval,
        )

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal:
        _ = (tape, equity_usd, open_trades)
        cfg = cohort_row.get("config") or {}
        base_sz = to_decimal(cfg.get("flat_size_usd"), default=Decimal("1000.00"))
        mult = to_decimal(order.decision_meta.get("amsa_size_mult"), default=Decimal("1.00"))
        mult = max(Decimal("0.50"), min(Decimal("1.50"), mult))
        return (base_sz * mult).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        _ = (tape, cohort_row)
        return _default_exit_levels(order, entry_price_usd)


_STRATEGY_REGISTRY: dict[str, ArenaStrategy] = {
    "control_v3": ControlV3Strategy(),
    "btc_buy_hold": BtcBuyHoldBenchmark(),
    "ew_perp_universe": EqualWeightPerpsBenchmark(),
    "random_sign": RandomSignBenchmark(),
    "le_ou_funding": LeOuFundingStrategy(),
    "feys_varclock_sizing": FeysVarClockSizingStrategy(),
    "lvr_defi_trap": LvrDefiTrapStrategy(),
    "wide_net_all_signals": WideNetAllSignalsStrategy(),
    "mmhp_washburst_veto": MmhpWashBurstVetoStrategy(),
    "drift_liquidity_overlay": DriftLiquidityOverlayStrategy(),
    "amsa_gated_allocator": AmsaGatedAllocatorStrategy(),
}


def get_strategy_for_key(strategy_key: str) -> ArenaStrategy:
    key = strategy_key.strip().lower()
    if key not in _STRATEGY_REGISTRY:
        raise KeyError(f"Unknown Arena strategy_key: {strategy_key!r}")
    return _STRATEGY_REGISTRY[key]


WAVE1_COHORT_SPECS: tuple[dict[str, Any], ...] = (
    {
        "cohort_id": "control-v3",
        "display_name": "C0: Control v3 (Frozen Prod)",
        "paper_ref": "Crux Alpha Engine v2",
        "paradigm": "TAKER_SWING",
        "strategy_key": "control_v3",
        "parent_cohort_id": None,
        "starting_equity_usd": Decimal("10000.00"),
        "config": {
            "version": "1.0",
            "min_score": "75",
            "flat_size_usd": "1000.00",
            "max_open": 12,
            "alert_reserve": 6,
            "max_same_direction": 4,
            "stop_cooldown_hours": 48,
            "roundtrip_cost_bps": "12.0",
        },
    },
    {
        "cohort_id": "c1-le-ou-funding",
        "display_name": "C1: Le OU+Jump Funding",
        "paper_ref": "arXiv:2605.06405v1",
        "paradigm": "TAKER_SWING",
        "strategy_key": "le_ou_funding",
        "parent_cohort_id": "control-v3",
        "starting_equity_usd": Decimal("10000.00"),
        "config": {
            "version": "1.0",
            "min_score": "75",
            "flat_size_usd": "1000.00",
            "max_open": 12,
            "alert_reserve": 6,
            "max_same_direction": 4,
            "stop_cooldown_hours": 48,
            "max_carry_drag_r_frac": "0.35",
            "jump_posterior_min": "0.70",
            "jump_boost_pts": "5.0",
            "roundtrip_cost_bps": "12.0",
        },
    },
    {
        "cohort_id": "c2-feys-varclock",
        "display_name": "C2: Feys VarClock Sizing",
        "paper_ref": "arXiv:2606.01477v1",
        "paradigm": "TAKER_SWING",
        "strategy_key": "feys_varclock_sizing",
        "parent_cohort_id": "control-v3",
        "starting_equity_usd": Decimal("10000.00"),
        "config": {
            "version": "1.0",
            "min_score": "75",
            "max_open": 12,
            "alert_reserve": 6,
            "stop_cooldown_hours": 48,
            "gamma": "2.5",
            "target_vol_budget": "0.0055",
            "min_weight": "0.03",
            "max_weight": "0.15",
            "max_portfolio_qv_ratio": "0.018",
            "roundtrip_cost_bps": "12.0",
        },
    },
    {
        "cohort_id": "c3-lvr-defi-trap",
        "display_name": "C3: LVR DeFi Trap Filter",
        "paper_ref": "arXiv:2208.06046v6+2305.14604v3+2508.02971v1",
        "paradigm": "TAKER_SWING",
        "strategy_key": "lvr_defi_trap",
        "parent_cohort_id": "control-v3",
        "starting_equity_usd": Decimal("10000.00"),
        "config": {
            "version": "1.0",
            "min_score": "75",
            "flat_size_usd": "1000.00",
            "max_open": 12,
            "alert_reserve": 6,
            "max_same_direction": 4,
            "stop_cooldown_hours": 48,
            "lvr_long_penalty_pts": "10.0",
            "roundtrip_cost_bps": "12.0",
        },
    },
    {
        "cohort_id": "c4-all-signals-50",
        "display_name": "C4: All-Signals Wide-Net (50+)",
        "paper_ref": "Wide-Net Score-Band Audit (50+)",
        "paradigm": "TAKER_SWING",
        "strategy_key": "wide_net_all_signals",
        "parent_cohort_id": "control-v3",
        "starting_equity_usd": Decimal("10000.00"),
        "config": {
            "version": "1.0",
            "min_score": "50",
            "flat_size_usd": "1000.00",
            "max_open": 50,
            "alert_reserve": 10,
            "stop_cooldown_hours": 6,
            "roundtrip_cost_bps": "12.0",
        },
    },
    {
        "cohort_id": "c5-mmhp-washburst-veto",
        "display_name": "C5: MMHP Wash-Burst Veto",
        "paper_ref": "arXiv:2502.04027v1",
        "paradigm": "TAKER_SWING",
        "strategy_key": "mmhp_washburst_veto",
        "parent_cohort_id": "control-v3",
        "starting_equity_usd": Decimal("10000.00"),
        "config": {
            "version": "1.0",
            "min_score": "75",
            "flat_size_usd": "1000.00",
            "max_open": 12,
            "alert_reserve": 6,
            "max_same_direction": 4,
            "stop_cooldown_hours": 48,
            "veto_score_threshold": "70.0",
            "dampen_score_threshold": "50.0",
            "dampen_penalty_pts": "12.0",
            "roundtrip_cost_bps": "12.0",
        },
    },
    {
        "cohort_id": "c6-drift-liquidity-overlay",
        "display_name": "C6: Drift + GLFT Liquidity",
        "paper_ref": "arXiv:1206.4810v1+1105.3115v5",
        "paradigm": "TAKER_SWING",
        "strategy_key": "drift_liquidity_overlay",
        "parent_cohort_id": "control-v3",
        "starting_equity_usd": Decimal("10000.00"),
        "config": {
            "version": "1.0",
            "min_score": "75",
            "flat_size_usd": "1000.00",
            "min_size_usd": "350.00",
            "max_size_usd": "1400.00",
            "min_depth_veto_usd": "150000",
            "max_slippage_bps": "20.0",
            "max_open": 12,
            "alert_reserve": 6,
            "max_same_direction": 4,
            "stop_cooldown_hours": 48,
            "roundtrip_cost_bps": "12.0",
        },
    },
    {
        "cohort_id": "c7-amsa-gated-allocator",
        "display_name": "C7: AMSA Regime Allocator",
        "paper_ref": "arXiv:2204.13265",
        "paradigm": "TAKER_SWING",
        "strategy_key": "amsa_gated_allocator",
        "parent_cohort_id": "control-v3",
        "starting_equity_usd": Decimal("10000.00"),
        "config": {
            "version": "1.0",
            "min_score": "75",
            "flat_size_usd": "1000.00",
            "max_open": 12,
            "alert_reserve": 6,
            "max_same_direction": 4,
            "stop_cooldown_hours": 48,
            "min_soak_days": 30,
            "min_leg_trades": 12,
            "bench_win_rate_pct": "40.0",
            "bench_avg_return_pct": "-0.50",
            "roundtrip_cost_bps": "12.0",
        },
    },
    {
        "cohort_id": "b0-btc-hodl",
        "display_name": "B0: BTC Buy & Hold",
        "paper_ref": "Passive Macro Beta",
        "paradigm": "BENCHMARK",
        "strategy_key": "btc_buy_hold",
        "parent_cohort_id": None,
        "starting_equity_usd": Decimal("10000.00"),
        "config": {"version": "1.0", "asset": "BTC", "leverage": "1.0"},
    },
    {
        "cohort_id": "b1-ew-perps",
        "display_name": "B1: Equal-Weight Top-8 Perps",
        "paper_ref": "Broad Perp Beta",
        "paradigm": "BENCHMARK",
        "strategy_key": "ew_perp_universe",
        "parent_cohort_id": None,
        "starting_equity_usd": Decimal("10000.00"),
        "config": {"version": "1.0", "basket_size": 8, "leverage": "1.0"},
    },
    {
        "cohort_id": "b2-random-sign",
        "display_name": "B2: Deterministic Random-Sign",
        "paper_ref": "Null Skill Placebo",
        "paradigm": "BENCHMARK",
        "strategy_key": "random_sign",
        "parent_cohort_id": "control-v3",
        "starting_equity_usd": Decimal("10000.00"),
        "config": {
            "version": "1.0",
            "min_score": "75",
            "flat_size_usd": "1000.00",
            "max_open": 12,
            "alert_reserve": 6,
            "max_same_direction": 4,
            "stop_cooldown_hours": 48,
            "roundtrip_cost_bps": "12.0",
        },
    },
)
