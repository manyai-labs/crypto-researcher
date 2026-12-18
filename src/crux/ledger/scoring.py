"""Unconditional Brier Score, Brier Skill Score (BSS), Murphy Decomposition, 10-bin ECE, and Kish N_eff (Gate V4.3)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from ..schemas.opportunity import EngineAttributionRow, SignalEngine


@dataclass(frozen=True)
class ResolvedForecast:
    contract_id: str
    pred_id: str
    protocol_slug: str
    p_model: Decimal
    p_baseline: Decimal
    outcome: int  # Strictly 0 or 1 — zero INVALIDATED_EARLY exclusion loophole


@dataclass(frozen=True)
class CalibrationReport:
    n_total: int
    kish_n_eff: Decimal
    brier_model: Decimal
    brier_baseline: Decimal
    brier_skill_score: Decimal
    ece_10bin: Decimal
    murphy_reliability: Decimal = Decimal("0.0000")
    murphy_resolution: Decimal = Decimal("0.0000")
    murphy_uncertainty: Decimal = Decimal("0.0000")


def compute_calibration_report(forecasts: list[ResolvedForecast]) -> CalibrationReport:
    """Compute exact Brier, BSS vs baseline, 10-bin ECE, Murphy decomposition, and cluster-adjusted Kish N_eff."""
    if not forecasts:
        return CalibrationReport(
            n_total=0,
            kish_n_eff=Decimal("0"),
            brier_model=Decimal("0"),
            brier_baseline=Decimal("0"),
            brier_skill_score=Decimal("0"),
            ece_10bin=Decimal("0"),
            murphy_reliability=Decimal("0"),
            murphy_resolution=Decimal("0"),
            murphy_uncertainty=Decimal("0"),
        )

    n = Decimal(len(forecasts))
    brier_m = sum((f.p_model - Decimal(f.outcome)) ** 2 for f in forecasts) / n
    brier_b = sum((f.p_baseline - Decimal(f.outcome)) ** 2 for f in forecasts) / n
    bss = Decimal("1") - (brier_m / brier_b) if brier_b > 0 else Decimal("0")

    # Base rate o_bar and Murphy uncertainty = o_bar * (1 - o_bar)
    o_bar = sum(Decimal(f.outcome) for f in forecasts) / n
    murphy_unc = o_bar * (Decimal("1") - o_bar)

    # 10-bin Expected Calibration Error (ECE)
    ece = Decimal("0")
    for b in range(10):
        lo = Decimal(b) / Decimal("10")
        hi = Decimal(b + 1) / Decimal("10")
        bucket = [
            f for f in forecasts
            if (lo <= f.p_model < hi) or (b == 9 and f.p_model == Decimal("1"))
        ]
        if not bucket:
            continue
        bn = Decimal(len(bucket))
        avg_conf = sum(f.p_model for f in bucket) / bn
        avg_acc = sum(Decimal(f.outcome) for f in bucket) / bn
        weight = bn / n
        ece += weight * abs(avg_conf - avg_acc)

    # Exact Murphy (1973) calibration-vs-discrimination decomposition grouped by unique p_model
    # Preserves exact identity: Brier = Reliability - Resolution + Uncertainty (zero binning residual)
    by_prob: dict[Decimal, list[int]] = {}
    for f in forecasts:
        by_prob.setdefault(f.p_model, []).append(f.outcome)
    murphy_rel = Decimal("0")
    murphy_res = Decimal("0")
    for p_val, outcomes in by_prob.items():
        kn = Decimal(len(outcomes))
        avg_o = sum(Decimal(o) for o in outcomes) / kn
        weight = kn / n
        murphy_rel += weight * ((p_val - avg_o) ** 2)
        murphy_res += weight * ((avg_o - o_bar) ** 2)

    # Cluster-adjusted Kish effective sample size across protocols (prevents correlated token inflation)
    counts_by_proto: dict[str, int] = {}
    for f in forecasts:
        counts_by_proto[f.protocol_slug] = counts_by_proto.get(f.protocol_slug, 0) + 1
    sum_w = sum((Decimal(c) for c in counts_by_proto.values()), Decimal("0"))
    sum_w2 = sum((Decimal(c) ** 2 for c in counts_by_proto.values()), Decimal("0"))
    kish = (sum_w ** 2) / sum_w2 if sum_w2 > 0 else Decimal("0")

    return CalibrationReport(
        n_total=len(forecasts),
        kish_n_eff=kish.quantize(Decimal("0.01")),
        brier_model=brier_m.quantize(Decimal("0.0001")),
        brier_baseline=brier_b.quantize(Decimal("0.0001")),
        brier_skill_score=bss.quantize(Decimal("0.0001")),
        ece_10bin=ece.quantize(Decimal("0.0001")),
        murphy_reliability=murphy_rel.quantize(Decimal("0.0001")),
        murphy_resolution=murphy_res.quantize(Decimal("0.0001")),
        murphy_uncertainty=murphy_unc.quantize(Decimal("0.0001")),
    )


DEFAULT_ROUNDTRIP_TAKER_FEE_BPS = Decimal("7.0")  # Hyperliquid ~3.5 bps entry + 3.5 bps exit
DEFAULT_ROUNDTRIP_SLIPPAGE_BPS = Decimal("5.0")  # Conservative 2.5 bps per side on liquid perps


@dataclass(frozen=True)
class ExecutionPathResult:
    """Execution-realistic path-dependent outcome over chronological OHLCV candles (100% Decimal)."""

    exit_price_usd: Decimal
    exit_reason: str  # STOP_HIT | TP2_HIT | TP1_THEN_BREAKEVEN | TP1_THEN_HORIZON | HORIZON_EXPIRED
    gross_return_pct: Decimal
    fee_and_slippage_pct: Decimal
    funding_pnl_pct: Decimal
    net_exec_return_pct: Decimal
    tp1_hit: bool
    exec_outcome: int  # Strictly 1 iff net_exec_return_pct > 0 else 0


def evaluate_candle_path_execution(
    *,
    direction: str,
    entry_price_usd: Decimal,
    candles: list[dict[str, Any]],
    stop_price_usd: Decimal | None = None,
    tp1_price_usd: Decimal | None = None,
    tp2_price_usd: Decimal | None = None,
    fallback_exit_price_usd: Decimal | None = None,
    funding_8h_bps: Decimal = Decimal("0"),
    fee_bps_roundtrip: Decimal = DEFAULT_ROUNDTRIP_TAKER_FEE_BPS,
    slippage_bps_roundtrip: Decimal = DEFAULT_ROUNDTRIP_SLIPPAGE_BPS,
    horizon_hours: int = 72,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> ExecutionPathResult:
    """Walk chronological OHLCV bars conservatively to compute execution-realistic net return.

    Invariants:
    - 100% Decimal arithmetic (zero float).
    - Conservative intra-bar tie-breaking: if both stop and TP fall inside the same bar, stop triggers first.
    - Scaled exit rule: when TP1 is hit first, 50% locks at TP1 and stop on remaining 50% trails to entry (breakeven).
    - Deducts round-trip taker fees, slippage, and pro-rated 8h perp funding across bars held.
    - `exec_outcome = 1` strictly iff `net_exec_return_pct > 0` (never grades a money-losing trade as a win).
    """
    if entry_price_usd <= Decimal("0"):
        raise ValueError("entry_price_usd must be positive")

    is_short = "SHORT" in direction.strip().upper()

    def _ret_pct(exit_px: Decimal) -> Decimal:
        if is_short:
            return ((entry_price_usd - exit_px) / entry_price_usd) * Decimal("100")
        return ((exit_px - entry_price_usd) / entry_price_usd) * Decimal("100")

    def _valid_stop(px: Decimal | None) -> Decimal | None:
        if px is None or px <= Decimal("0"):
            return None
        if is_short and px <= entry_price_usd:
            return None
        if not is_short and px >= entry_price_usd:
            return None
        return px

    def _valid_tp(px: Decimal | None) -> Decimal | None:
        if px is None or px <= Decimal("0"):
            return None
        if is_short and px >= entry_price_usd:
            return None
        if not is_short and px <= entry_price_usd:
            return None
        return px

    active_stop = _valid_stop(stop_price_usd)
    tp1 = _valid_tp(tp1_price_usd)
    tp2 = _valid_tp(tp2_price_usd)

    # Derive scaled TP1 (+1R) / TP2 (+2.5R) automatically when stop is set and explicit TPs omitted
    if active_stop is not None:
        risk = abs(entry_price_usd - active_stop)
        if tp1 is None:
            cand_tp1 = max(entry_price_usd * Decimal("0.10"), entry_price_usd - risk) if is_short else (entry_price_usd + risk)
            tp1 = _valid_tp(cand_tp1)
        if tp2 is None:
            cand_tp2 = (
                max(entry_price_usd * Decimal("0.10"), entry_price_usd - (risk * Decimal("2.5")))
                if is_short
                else (entry_price_usd + (risk * Decimal("2.5")))
            )
            tp2 = _valid_tp(cand_tp2)

    # Enforce TP1 strictly closer to entry than TP2 (discard misordered/equal TP1 so partial never sits beyond TP2)
    if tp1 is not None and tp2 is not None:
        if (not is_short and tp1 >= tp2) or (is_short and tp1 <= tp2):
            tp1 = None

    tp1_hit = False
    locked_half_ret = Decimal("0")
    exit_px = fallback_exit_price_usd if (fallback_exit_price_usd and fallback_exit_price_usd > Decimal("0")) else entry_price_usd
    exit_reason = "HORIZON_EXPIRED"
    full_bars = 0
    half_bars = 0

    for bar in candles:
        if not isinstance(bar, dict):
            continue
        # Enforce wholly contained setup window [start_ms, end_ms] whenever bars carry timestamps
        if start_ms is not None or end_ms is not None:
            raw_t = bar.get("t")
            raw_T = bar.get("T")
            if raw_t is not None:
                try:
                    bar_open_ms = int(raw_t)
                    bar_close_ms = int(raw_T) if raw_T is not None else bar_open_ms
                except (ValueError, TypeError):
                    continue
                if start_ms is not None and bar_open_ms < start_ms:
                    continue
                if end_ms is not None and bar_close_ms > end_ms:
                    continue
        try:
            hi = Decimal(str(bar.get("h")))
            lo = Decimal(str(bar.get("l")))
            cl = Decimal(str(bar.get("c")))
        except Exception:
            continue
        if not (hi.is_finite() and lo.is_finite() and cl.is_finite()):
            continue
        if hi <= Decimal("0") or lo <= Decimal("0") or cl <= Decimal("0"):
            continue
        if tp1_hit:
            half_bars += 1
        else:
            full_bars += 1
        exit_px = cl

        # 1. Check stop FIRST (conservative intra-bar tie-breaker)
        if active_stop is not None:
            hit_stop = (hi >= active_stop) if is_short else (lo <= active_stop)
            if hit_stop:
                exit_px = active_stop
                if tp1_hit:
                    # Remaining 50% stopped at breakeven (0% on 2nd half)
                    gross_pct = locked_half_ret + (_ret_pct(active_stop) * Decimal("0.5"))
                    exit_reason = "TP1_THEN_BREAKEVEN"
                else:
                    gross_pct = _ret_pct(active_stop)
                    exit_reason = "STOP_HIT"
                break

        # 2. Check TP1 (+1R) -> book 50% and move stop to breakeven
        if not tp1_hit and tp1 is not None:
            hit_tp1 = (lo <= tp1) if is_short else (hi >= tp1)
            if hit_tp1:
                tp1_hit = True
                locked_half_ret = _ret_pct(tp1) * Decimal("0.5")
                active_stop = entry_price_usd  # risk-free breakeven on remaining half

        # 3. Check TP2 (+2.5R) -> close full remainder
        if tp2 is not None:
            hit_tp2 = (lo <= tp2) if is_short else (hi >= tp2)
            if hit_tp2:
                exit_px = tp2
                if tp1_hit:
                    gross_pct = locked_half_ret + (_ret_pct(tp2) * Decimal("0.5"))
                else:
                    gross_pct = _ret_pct(tp2)
                exit_reason = "TP2_HIT"
                break
    else:
        if tp1_hit:
            gross_pct = locked_half_ret + (_ret_pct(exit_px) * Decimal("0.5"))
            exit_reason = "TP1_THEN_HORIZON"
        else:
            gross_pct = _ret_pct(exit_px)
            exit_reason = "HORIZON_EXPIRED"

    # Execution friction: round-trip taker fee + slippage
    friction_pct = ((fee_bps_roundtrip + slippage_bps_roundtrip) / Decimal("100")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_EVEN
    )

    # Funding PnL across holding duration weighted by open notional (100% before TP1, 50% after TP1)
    effective_hours = (
        (Decimal(full_bars) + (Decimal(half_bars) * Decimal("0.5")))
        if (full_bars + half_bars) > 0
        else Decimal(max(1, horizon_hours))
    )
    funding_intervals = effective_hours / Decimal("8")
    raw_funding_pct = (funding_8h_bps / Decimal("100")) * funding_intervals
    funding_pnl_pct = (raw_funding_pct if is_short else (-raw_funding_pct)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_EVEN
    )

    gross_q = gross_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    net_q = (gross_q - friction_pct + funding_pnl_pct).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    exec_outcome = 1 if net_q > Decimal("0") else 0

    return ExecutionPathResult(
        exit_price_usd=exit_px,
        exit_reason=exit_reason,
        gross_return_pct=gross_q,
        fee_and_slippage_pct=friction_pct,
        funding_pnl_pct=funding_pnl_pct,
        net_exec_return_pct=net_q,
        tp1_hit=tp1_hit,
        exec_outcome=exec_outcome,
    )


def compute_opportunity_return_metrics(
    *,
    direction: str,
    entry_price_usd: Decimal,
    exit_price_usd: Decimal,
    btc_entry_price_usd: Decimal,
    btc_exit_price_usd: Decimal,
) -> tuple[Decimal, Decimal, int]:
    """Compute exact Decimal (raw_return_pct, excess_vs_btc_pct, outcome) for a matured setup.

    Anti-illusion invariant (CRUX-26):
    - `raw_return_pct`: directional asset return (+ for LONG up / SHORT down).
    - `excess_vs_btc_pct = raw_return_pct - btc_return_pct`.
    - `outcome = 1` strictly iff BOTH `raw_return_pct > 0` AND `excess_vs_btc_pct > 0`,
      so a money-losing SHORT (-3%) during a BTC drop (-5%) is NEVER graded as a win!
    """
    if entry_price_usd <= Decimal("0") or btc_entry_price_usd <= Decimal("0"):
        raise ValueError("Entry and BTC benchmark prices must be positive")
    token_ret_pct = ((exit_price_usd - entry_price_usd) / entry_price_usd) * Decimal("100")
    btc_ret_pct = ((btc_exit_price_usd - btc_entry_price_usd) / btc_entry_price_usd) * Decimal("100")
    raw_ret_pct = (-token_ret_pct) if "SHORT" in direction.upper() else token_ret_pct
    excess_pct = raw_ret_pct - btc_ret_pct
    raw_q = raw_ret_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    excess_q = excess_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    outcome = 1 if (raw_q > Decimal("0") and excess_q > Decimal("0")) else 0
    return raw_q, excess_q, outcome


def _compute_execution_summary(
    resolved_list: list[dict[str, Any]],
) -> tuple[int, Decimal | None, Decimal | None, Decimal | None]:
    """Compute execution-graded `(exec_n, exec_win_rate_pct, avg_exec_return_pct, profit_factor)` strictly over path-graded rows.

    Legacy spot-only resolutions (`exec_return_pct is None`) are excluded from `exec_n` so they never
    trigger execution-based `SHADOW_ONLY` quarantine.
    """
    exec_rets: list[Decimal] = []
    exec_wins = 0
    gross_wins = Decimal("0")
    gross_losses = Decimal("0")
    for r in resolved_list:
        if r.get("exec_return_pct") is None:
            continue
        er = Decimal(str(r["exec_return_pct"]))
        eo = int(r["exec_outcome"]) if r.get("exec_outcome") is not None else (1 if er > Decimal("0") else 0)
        exec_rets.append(er)
        if eo == 1:
            exec_wins += 1
        if er > Decimal("0"):
            gross_wins += er
        elif er < Decimal("0"):
            gross_losses += abs(er)
    exec_n = len(exec_rets)
    if exec_n == 0:
        return 0, None, None, None
    exec_wr = ((Decimal(exec_wins) / Decimal(exec_n)) * Decimal("100")).quantize(
        Decimal("0.1"), rounding=ROUND_HALF_EVEN
    )
    avg_exec = (sum(exec_rets, Decimal("0")) / Decimal(exec_n)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_EVEN
    )
    pf: Decimal | None = None
    if gross_losses > Decimal("0"):
        pf = (gross_wins / gross_losses).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    elif gross_wins > Decimal("0"):
        pf = Decimal("9.99")
    return exec_n, exec_wr, avg_exec, pf


def compute_engine_attribution(
    commits: list[dict[str, Any]],
    resolutions: list[dict[str, Any]],
    *,
    prune_min_resolved: int = 15,
) -> list[EngineAttributionRow]:
    """Compute per-alpha-engine track record & auto-flag PROBATION / PRUNE when excess < 0 at n >= 15."""
    res_by_setup = {str(r["setup_id"]): r for r in resolutions if "setup_id" in r}
    all_engines = [
        SignalEngine.HL_WHALES.value,
        SignalEngine.FEE_BREAKOUTS.value,
        SignalEngine.GOV_CATALYSTS.value,
        SignalEngine.CEX_FLOWS.value,
        SignalEngine.MULTI_ENGINE.value,
    ]
    buckets: dict[str, dict[str, Any]] = {
        eng: {"total": 0, "resolved": [], "open": 0} for eng in all_engines
    }

    for c in commits:
        eng = str(c.get("primary_engine") or SignalEngine.HL_WHALES.value)
        if eng not in buckets:
            buckets[eng] = {"total": 0, "resolved": [], "open": 0}
        buckets[eng]["total"] += 1
        sid = str(c.get("setup_id") or "")
        if sid in res_by_setup:
            buckets[eng]["resolved"].append(res_by_setup[sid])
        else:
            buckets[eng]["open"] += 1

    # Also include any resolution whose commit wasn't passed separately
    seen_commit_ids = {str(c.get("setup_id") or "") for c in commits}
    for r in resolutions:
        sid = str(r.get("setup_id") or "")
        if sid and sid not in seen_commit_ids:
            eng = str(r.get("primary_engine") or SignalEngine.HL_WHALES.value)
            buckets.setdefault(eng, {"total": 0, "resolved": [], "open": 0})
            buckets[eng]["total"] += 1
            buckets[eng]["resolved"].append(r)

    rows: list[EngineAttributionRow] = []
    for eng, b in buckets.items():
        resolved_list: list[dict[str, Any]] = b["resolved"]
        n_res = len(resolved_list)
        if n_res == 0:
            rows.append(
                EngineAttributionRow(
                    engine=eng,
                    total_calls=int(b["total"]),
                    resolved_calls=0,
                    open_calls=int(b["open"]),
                    win_rate_pct=None,
                    avg_excess_vs_btc_pct=None,
                    avg_raw_return_pct=None,
                    status="CALIBRATING",
                )
            )
            continue

        wins = sum(1 for r in resolved_list if int(r.get("outcome", 0)) == 1)
        win_rate = ((Decimal(wins) / Decimal(n_res)) * Decimal("100")).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_EVEN
        )
        avg_excess = (
            sum((Decimal(str(r["excess_vs_btc_pct"])) for r in resolved_list), Decimal("0")) / Decimal(n_res)
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        avg_raw = (
            sum((Decimal(str(r["raw_return_pct"])) for r in resolved_list), Decimal("0")) / Decimal(n_res)
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

        exec_n, exec_wr, avg_exec, pf = _compute_execution_summary(resolved_list)
        quarantined = (
            exec_n >= 8
            and avg_exec is not None
            and avg_exec < Decimal("0")
            and exec_wr is not None
            and exec_wr < Decimal("45.0")
        ) or (n_res >= prune_min_resolved and avg_excess < Decimal("0"))
        if n_res >= prune_min_resolved and avg_excess < Decimal("0"):
            status = "PROBATION / PRUNE"
        elif quarantined:
            status = "SHADOW_ONLY"
        elif n_res >= 5:
            status = "ACTIVE"
        else:
            status = "CALIBRATING"

        rows.append(
            EngineAttributionRow(
                engine=eng,
                total_calls=int(b["total"]),
                resolved_calls=n_res,
                open_calls=int(b["open"]),
                win_rate_pct=win_rate,
                avg_excess_vs_btc_pct=avg_excess,
                avg_raw_return_pct=avg_raw,
                exec_win_rate_pct=exec_wr,
                avg_exec_return_pct=avg_exec,
                profit_factor=pf,
                quarantined=quarantined,
                status=status,
            )
        )
    return rows


def compute_engine_leg_attribution(
    commits: list[dict[str, Any]],
    resolutions: list[dict[str, Any]],
    *,
    quarantine_min_resolved: int = 8,
) -> list[EngineAttributionRow]:
    """Granular (engine, direction) attribution so bleeding legs (e.g. hl_whales SHORT) auto-quarantine."""
    res_by_setup = {str(r["setup_id"]): r for r in resolutions if "setup_id" in r}
    buckets: dict[tuple[str, str], dict[str, Any]] = {}

    def _norm_dir(raw: Any) -> str:
        s = str(raw or "LONG").upper()
        if "SHORT" in s:
            return "SHORT"
        if "WATCH" in s:
            return "WATCH"
        return "LONG"

    for c in commits:
        eng = str(c.get("primary_engine") or SignalEngine.HL_WHALES.value)
        d = _norm_dir(c.get("direction"))
        b = buckets.setdefault((eng, d), {"total": 0, "resolved": [], "open": 0})
        b["total"] += 1
        sid = str(c.get("setup_id") or "")
        if sid in res_by_setup:
            b["resolved"].append(res_by_setup[sid])
        else:
            b["open"] += 1

    seen_commit_ids = {str(c.get("setup_id") or "") for c in commits}
    for r in resolutions:
        sid = str(r.get("setup_id") or "")
        if sid and sid not in seen_commit_ids:
            eng = str(r.get("primary_engine") or SignalEngine.HL_WHALES.value)
            d = _norm_dir(r.get("direction"))
            b = buckets.setdefault((eng, d), {"total": 0, "resolved": [], "open": 0})
            b["total"] += 1
            b["resolved"].append(r)

    rows: list[EngineAttributionRow] = []
    for (eng, d), b in sorted(buckets.items()):
        resolved_list: list[dict[str, Any]] = b["resolved"]
        n_res = len(resolved_list)
        if n_res == 0:
            rows.append(
                EngineAttributionRow(
                    engine=eng,
                    direction=d,
                    total_calls=int(b["total"]),
                    resolved_calls=0,
                    open_calls=int(b["open"]),
                    status="CALIBRATING",
                )
            )
            continue
        wins = sum(1 for r in resolved_list if int(r.get("outcome", 0)) == 1)
        win_rate = ((Decimal(wins) / Decimal(n_res)) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
        avg_excess = (
            sum((Decimal(str(r["excess_vs_btc_pct"])) for r in resolved_list), Decimal("0")) / Decimal(n_res)
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        avg_raw = (
            sum((Decimal(str(r["raw_return_pct"])) for r in resolved_list), Decimal("0")) / Decimal(n_res)
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        exec_n, exec_wr, avg_exec, pf = _compute_execution_summary(resolved_list)
        quarantined = exec_n >= quarantine_min_resolved and avg_exec is not None and avg_exec < Decimal("0")
        status = "SHADOW_ONLY" if quarantined else ("ACTIVE" if n_res >= 5 else "CALIBRATING")
        rows.append(
            EngineAttributionRow(
                engine=eng,
                direction=d,
                total_calls=int(b["total"]),
                resolved_calls=n_res,
                open_calls=int(b["open"]),
                win_rate_pct=win_rate,
                avg_excess_vs_btc_pct=avg_excess,
                avg_raw_return_pct=avg_raw,
                exec_win_rate_pct=exec_wr,
                avg_exec_return_pct=avg_exec,
                profit_factor=pf,
                quarantined=quarantined,
                status=status,
            )
        )
    return rows
