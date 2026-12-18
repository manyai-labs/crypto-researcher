"""Deterministic Walk-Forward Backtester & Empirical Scorer Weight Calibration (CRUX-35, Gate V5.1).

Hard Invariants:
- STRICT Gate V5.1 compliance: ZERO LLM calls, ZERO historical LLM replay.
- 100% `decimal.Decimal` arithmetic (ZERO `float` calls in scoring, calibration, or equity math).
- Strict chronological Train/Test walk-forward split (ZERO shuffling, ZERO future lookahead).
- Cooldown deduplication (`cooldown_hours=24`) prevents 15-minute scans from inflating trade counts.
- Uses `evaluate_candle_path_execution` for conservative intra-bar stop/TP1/TP2 + taker fee + slippage + funding.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..ledger.scoring import (
    DEFAULT_ROUNDTRIP_SLIPPAGE_BPS,
    DEFAULT_ROUNDTRIP_TAKER_FEE_BPS,
    evaluate_candle_path_execution,
)
from ..ledger.store import HashChainLedger, LedgerTamperError
from ..storage.factory import get_store
from .charts import fetch_asset_mini_chart

_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")
_ZERO = Decimal("0")
_ONE = Decimal("1")
_HUNDRED = Decimal("100")


def _d(raw: Any, default: Decimal = _ZERO) -> Decimal:
    if raw is None:
        return default
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else default
    try:
        v = Decimal(str(raw).strip())
        return v if v.is_finite() else default
    except (InvalidOperation, ValueError, TypeError):
        return default


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


class ScorerWeights(BaseModel):
    """Parameter vector for deterministic opportunity score recomputation (100% Decimal)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    whale_mult: Decimal = Field(default=Decimal("1.00"), ge=Decimal("0.25"), le=Decimal("2.00"))
    fee_mult: Decimal = Field(default=Decimal("1.00"), ge=Decimal("0.25"), le=Decimal("2.00"))
    gov_mult: Decimal = Field(default=Decimal("1.00"), ge=Decimal("0.25"), le=Decimal("2.00"))
    cex_mult: Decimal = Field(default=Decimal("1.00"), ge=Decimal("0.00"), le=Decimal("2.00"))
    regime_align_bonus: Decimal = Field(default=Decimal("0.00"), ge=Decimal("-10.00"), le=Decimal("15.00"))
    min_score_threshold: Decimal = Field(default=Decimal("70.0"), ge=Decimal("40.0"), le=Decimal("95.0"))


class BacktestTradeRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_id: str
    captured_at_utc: str
    asset_symbol: str
    direction: str
    primary_engine: str
    btc_regime: str
    original_score: Decimal
    recomputed_score: Decimal
    entry_price_usd: Decimal
    exit_price_usd: Decimal
    exit_reason: str
    net_exec_return_pct: Decimal
    exec_outcome: int
    split: str  # "train" | "test"


class SplitMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    n_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_pct: Decimal = _ZERO
    avg_exec_return_pct: Decimal = _ZERO
    median_exec_return_pct: Decimal = _ZERO
    cumulative_return_pct: Decimal = _ZERO
    profit_factor: Decimal | None = None
    max_drawdown_pct: Decimal = _ZERO
    sharpe_proxy: Decimal = _ZERO


class FeatureICRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_name: str
    sample_n: int
    spearman_ic: Decimal
    top_half_avg_return_pct: Decimal
    bottom_half_avg_return_pct: Decimal
    monotonic_spread_pct: Decimal


class EngineBacktestSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    engine: str
    n_trades: int
    win_rate_pct: Decimal
    avg_exec_return_pct: Decimal
    profit_factor: Decimal | None = None


class WalkForwardBacktestReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    ran_at_utc: str
    gate_v5_1_zero_llm_replay: bool = True
    data_source: str  # "feature_snapshots_candles" | "ledger_resolutions" | "insufficient_data"
    snapshots_scanned: int
    evaluable_trades: int
    train_ratio_pct: Decimal
    horizon_hours: int
    cooldown_hours: int
    baseline_weights: ScorerWeights
    calibrated_weights: ScorerWeights
    train_baseline_metrics: SplitMetrics
    train_calibrated_metrics: SplitMetrics
    oos_baseline_metrics: SplitMetrics
    oos_calibrated_metrics: SplitMetrics
    oos_return_delta_pct: Decimal
    calibration_applied: bool
    feature_ics: list[FeatureICRow] = Field(default_factory=list)
    by_engine_oos: list[EngineBacktestSummary] = Field(default_factory=list)
    sample_trades: list[BacktestTradeRecord] = Field(default_factory=list)


def score_feature_snapshot(snapshot: dict[str, Any], weights: ScorerWeights) -> Decimal:
    """Recompute deterministic 0-100 score purely from stored numerical sub-scores & BTC regime."""
    raw_features = snapshot.get("features")
    features: dict[str, Any] = raw_features if isinstance(raw_features, dict) else {}
    raw_sub = features.get("sub_scores")
    sub: dict[str, Any] = raw_sub if isinstance(raw_sub, dict) else {}

    whale_pts = _d(sub.get("whale_skew_pts"))
    fee_pts = _d(sub.get("fee_accel_pts"))
    gov_pts = _d(sub.get("gov_catalyst_pts"))
    cex_pts = _d(sub.get("cex_flow_confirm_pts"))
    multi_pts = _d(sub.get("multi_engine_bonus_pts"))
    link_pts = _d(sub.get("linkage_bonus_pts"))
    unlock_pen = _d(sub.get("unlock_penalty_pts"))
    trap_pen = _d(sub.get("trap_penalty_pts"))

    has_sub_scores = any(
        val != _ZERO for val in (whale_pts, fee_pts, gov_pts, cex_pts, multi_pts, link_pts)
    )
    if not has_sub_scores:
        base_score = _d(snapshot.get("score"))
    else:
        base_score = (
            whale_pts * weights.whale_mult
            + fee_pts * weights.fee_mult
            + gov_pts * weights.gov_mult
            + cex_pts * weights.cex_mult
            + multi_pts
            + link_pts
            - unlock_pen
            - trap_pen
        )

    regime = str(snapshot.get("btc_regime") or "CHOP_NEUTRAL").upper()
    direction = str(snapshot.get("direction") or "LONG").upper()
    is_short = "SHORT" in direction
    if (regime == "UPTREND_RISK_ON" and not is_short) or (regime == "DOWNTREND_RISK_OFF" and is_short):
        base_score += weights.regime_align_bonus
    elif (regime == "DOWNTREND_RISK_OFF" and not is_short) or (regime == "UPTREND_RISK_ON" and is_short):
        base_score -= weights.regime_align_bonus

    clamped = max(_ZERO, min(_HUNDRED, base_score))
    return clamped.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)


def compute_split_metrics(trades: list[BacktestTradeRecord]) -> SplitMetrics:
    """Compute exact-Decimal portfolio performance statistics over a chronological trade sequence."""
    if not trades:
        return SplitMetrics()

    returns = [t.net_exec_return_pct for t in trades]
    n = len(returns)
    n_dec = Decimal(n)
    wins = sum(1 for r in returns if r > _ZERO)
    losses = n - wins
    win_rate = (Decimal(wins) / n_dec * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    avg_ret = (sum(returns, _ZERO) / n_dec).quantize(_Q2, rounding=ROUND_HALF_EVEN)

    sorted_r = sorted(returns)
    mid = n // 2
    if n % 2 == 1:
        median_ret = sorted_r[mid]
    else:
        median_ret = (sorted_r[mid - 1] + sorted_r[mid]) / Decimal("2")
    median_ret = median_ret.quantize(_Q2, rounding=ROUND_HALF_EVEN)

    # Compounded equity curve starting at 1.0000 for exact cumulative return & max drawdown
    equity = _ONE
    peak = _ONE
    max_dd = _ZERO
    gross_wins = _ZERO
    gross_losses = _ZERO
    for r in returns:
        if r > _ZERO:
            gross_wins += r
        elif r < _ZERO:
            gross_losses += abs(r)
        step_factor = max(Decimal("0.01"), _ONE + (r / _HUNDRED))
        equity = equity * step_factor
        if equity > peak:
            peak = equity
        if peak > _ZERO:
            dd = ((peak - equity) / peak) * _HUNDRED
            if dd > max_dd:
                max_dd = dd

    cum_ret = ((equity - _ONE) * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    max_dd_q = max_dd.quantize(_Q2, rounding=ROUND_HALF_EVEN)

    profit_factor: Decimal | None = None
    if gross_losses > _ZERO:
        profit_factor = (gross_wins / gross_losses).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    elif gross_wins > _ZERO:
        profit_factor = Decimal("99.99")

    sharpe = _ZERO
    if n >= 2:
        mean_exact = sum(returns, _ZERO) / n_dec
        var = sum(((r - mean_exact) ** 2 for r in returns), _ZERO) / Decimal(n - 1)
        if var > _ZERO:
            std = var.sqrt()
            if std > _ZERO:
                sharpe = ((mean_exact / std) * n_dec.sqrt()).quantize(_Q2, rounding=ROUND_HALF_EVEN)

    return SplitMetrics(
        n_trades=n,
        wins=wins,
        losses=losses,
        win_rate_pct=win_rate,
        avg_exec_return_pct=avg_ret,
        median_exec_return_pct=median_ret,
        cumulative_return_pct=cum_ret,
        profit_factor=profit_factor,
        max_drawdown_pct=max_dd_q,
        sharpe_proxy=sharpe,
    )


def _rank_average(values: list[Decimal]) -> list[Decimal]:
    indexed = sorted(enumerate(values), key=lambda kv: kv[1])
    ranks = [_ZERO] * len(values)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = (Decimal(i + 1) + Decimal(j + 1)) / Decimal("2")
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks


def _spearman_decimal(xs: list[Decimal], ys: list[Decimal]) -> Decimal:
    n = len(xs)
    if n < 3 or len(ys) != n:
        return _ZERO
    rx = _rank_average(xs)
    ry = _rank_average(ys)
    n_dec = Decimal(n)
    mx = sum(rx, _ZERO) / n_dec
    my = sum(ry, _ZERO) / n_dec
    cov = sum(((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True)), _ZERO)
    vx = sum(((a - mx) ** 2 for a in rx), _ZERO)
    vy = sum(((b - my) ** 2 for b in ry), _ZERO)
    denom = (vx * vy).sqrt() if (vx > _ZERO and vy > _ZERO) else _ZERO
    if denom <= _ZERO:
        return _ZERO
    return (cov / denom).quantize(_Q4, rounding=ROUND_HALF_EVEN)


def compute_feature_ics(
    evaluable_rows: list[tuple[dict[str, Any], BacktestTradeRecord]],
) -> list[FeatureICRow]:
    """Compute Spearman rank IC and top-vs-bottom-half return spread for core numeric features."""
    feature_specs: list[tuple[str, Any]] = [
        ("original_score", lambda s: _d(s.get("score"))),
        ("whale_skew_pts", lambda s: _d(((s.get("features") or {}).get("sub_scores") or {}).get("whale_skew_pts"))),
        ("fee_accel_pts", lambda s: _d(((s.get("features") or {}).get("sub_scores") or {}).get("fee_accel_pts"))),
        ("cex_flow_confirm_pts", lambda s: _d(((s.get("features") or {}).get("sub_scores") or {}).get("cex_flow_confirm_pts"))),
        ("hl_funding_8h_bps", lambda s: _d(((s.get("features") or {}).get("metrics") or {}).get("hl_funding_8h_bps"))),
        ("traps_count", lambda s: _d((s.get("features") or {}).get("traps_count"))),
    ]
    out: list[FeatureICRow] = []
    for fname, extractor in feature_specs:
        pairs: list[tuple[Decimal, Decimal]] = []
        for snap, tr in evaluable_rows:
            val = extractor(snap)
            pairs.append((val, tr.net_exec_return_pct))
        if len(pairs) < 4:
            continue
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        # Skip completely constant features
        if len(set(xs)) < 2:
            continue
        ic = _spearman_decimal(xs, ys)
        ordered = sorted(pairs, key=lambda p: p[0])
        half = max(1, len(ordered) // 2)
        bottom = ordered[:half]
        top = ordered[-half:]
        top_avg = (sum((p[1] for p in top), _ZERO) / Decimal(len(top))).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        bot_avg = (sum((p[1] for p in bottom), _ZERO) / Decimal(len(bottom))).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        out.append(
            FeatureICRow(
                feature_name=fname,
                sample_n=len(pairs),
                spearman_ic=ic,
                top_half_avg_return_pct=top_avg,
                bottom_half_avg_return_pct=bot_avg,
                monotonic_spread_pct=(top_avg - bot_avg).quantize(_Q2, rounding=ROUND_HALF_EVEN),
            )
        )
    out.sort(key=lambda r: abs(r.spearman_ic), reverse=True)
    return out


def _evaluate_snapshot_with_candles(
    snapshot: dict[str, Any],
    *,
    candles: list[dict[str, Any]],
    horizon_hours: int,
    fee_bps_roundtrip: Decimal,
    slippage_bps_roundtrip: Decimal,
) -> BacktestTradeRecord | None:
    dt = _parse_iso_utc(snapshot.get("captured_at_utc"))
    entry_px = _d(snapshot.get("reference_price_usd"))
    if dt is None or entry_px <= _ZERO or not candles:
        return None

    start_ms = int(dt.timestamp() * 1000)
    end_ms = start_ms + horizon_hours * 3600 * 1000
    window_bars = [
        b
        for b in candles
        if isinstance(b, dict)
        and b.get("t") is not None
        and start_ms <= int(b["t"]) <= end_ms
    ]
    if not window_bars:
        return None

    direction = str(snapshot.get("direction") or "LONG")
    is_short = "SHORT" in direction.upper()
    raw_features = snapshot.get("features")
    features: dict[str, Any] = raw_features if isinstance(raw_features, dict) else {}
    raw_metrics = features.get("metrics")
    metrics: dict[str, Any] = raw_metrics if isinstance(raw_metrics, dict) else {}

    stop_px = _d(metrics.get("invalidation_stop_price_usd"), _ZERO)
    if stop_px <= _ZERO:
        stop_px = (
            entry_px * Decimal("1.075") if is_short else entry_px * Decimal("0.925")
        ).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
    tp1_px = _d(metrics.get("tp1_price_usd"), _ZERO) or None
    tp2_px = _d(metrics.get("target_price_usd"), _ZERO) or None
    funding_bps = _d(metrics.get("hl_funding_8h_bps"), _ZERO)

    exec_res = evaluate_candle_path_execution(
        direction=direction,
        entry_price_usd=entry_px,
        candles=window_bars,
        stop_price_usd=stop_px,
        tp1_price_usd=tp1_px,
        tp2_price_usd=tp2_px,
        funding_8h_bps=funding_bps,
        fee_bps_roundtrip=fee_bps_roundtrip,
        slippage_bps_roundtrip=slippage_bps_roundtrip,
        horizon_hours=horizon_hours,
        start_ms=start_ms,
        end_ms=end_ms,
    )
    orig_score = _d(snapshot.get("score"))
    return BacktestTradeRecord(
        snapshot_id=str(snapshot["snapshot_id"]),
        captured_at_utc=dt.isoformat(),
        asset_symbol=str(snapshot["asset_symbol"]).upper(),
        direction=direction,
        primary_engine=str(snapshot.get("primary_engine") or "hl_whales"),
        btc_regime=str(snapshot.get("btc_regime") or "CHOP_NEUTRAL"),
        original_score=orig_score,
        recomputed_score=orig_score,
        entry_price_usd=entry_px,
        exit_price_usd=exec_res.exit_price_usd,
        exit_reason=exec_res.exit_reason,
        net_exec_return_pct=exec_res.net_exec_return_pct,
        exec_outcome=exec_res.exec_outcome,
        split="train",
    )


def _dedupe_chronological_snapshots(
    snapshots: list[dict[str, Any]],
    *,
    cooldown_hours: int,
) -> list[dict[str, Any]]:
    """Enforce chronological ordering and per-(symbol, direction) cooldown deduplication."""
    ordered: list[tuple[datetime, dict[str, Any]]] = []
    for s in snapshots:
        dt = _parse_iso_utc(s.get("captured_at_utc"))
        if dt is not None:
            ordered.append((dt, s))
    ordered.sort(key=lambda pair: pair[0])

    kept: list[dict[str, Any]] = []
    last_seen: dict[tuple[str, str], datetime] = {}
    cooldown = timedelta(hours=max(1, cooldown_hours))
    for dt, snap in ordered:
        sym = str(snap.get("asset_symbol") or "").upper()
        norm_dir = "SHORT" if "SHORT" in str(snap.get("direction") or "").upper() else "LONG"
        key = (sym, norm_dir)
        prev = last_seen.get(key)
        if prev is not None and (dt - prev) < cooldown:
            continue
        last_seen[key] = dt
        kept.append(snap)
    return kept


def _grid_calibrate_weights_on_train(
    train_pairs: list[tuple[dict[str, Any], BacktestTradeRecord]],
    baseline: ScorerWeights,
) -> tuple[ScorerWeights, bool]:
    """Deterministically grid-search ScorerWeights STRICTLY on the chronological training fold."""
    if len(train_pairs) < 4:
        return baseline, False

    min_required_trades = max(3, len(train_pairs) // 4)
    best_weights = baseline
    best_objective = Decimal("-999999")
    improved = False

    def _score_candidate(w: ScorerWeights) -> tuple[Decimal, int]:
        admitted: list[BacktestTradeRecord] = []
        for snap, tr in train_pairs:
            sc = score_feature_snapshot(snap, w)
            if sc >= w.min_score_threshold:
                admitted.append(tr.model_copy(update={"recomputed_score": sc}))
        if len(admitted) < min_required_trades:
            return Decimal("-999999"), len(admitted)
        m = compute_split_metrics(admitted)
        # Regularized objective: Sharpe proxy + 0.25 * avg_return - 0.10 * max_drawdown
        obj = m.sharpe_proxy + (m.avg_exec_return_pct * Decimal("0.25")) - (m.max_drawdown_pct * Decimal("0.10"))
        return obj, len(admitted)

    baseline_obj, _ = _score_candidate(baseline)
    best_objective = baseline_obj

    for whale_m in (Decimal("0.85"), Decimal("1.00"), Decimal("1.15")):
        for fee_m in (Decimal("0.85"), Decimal("1.00"), Decimal("1.15")):
            for cex_m in (Decimal("0.50"), Decimal("1.00"), Decimal("1.50")):
                for regime_b in (Decimal("0.00"), Decimal("4.00"), Decimal("8.00")):
                    for thresh in (baseline.min_score_threshold, min(Decimal("85.0"), baseline.min_score_threshold + Decimal("5.0"))):
                        cand = ScorerWeights(
                            whale_mult=whale_m,
                            fee_mult=fee_m,
                            gov_mult=baseline.gov_mult,
                            cex_mult=cex_m,
                            regime_align_bonus=regime_b,
                            min_score_threshold=thresh,
                        )
                        obj, _ = _score_candidate(cand)
                        if obj > best_objective + Decimal("0.15"):
                            best_objective = obj
                            best_weights = cand
                            improved = True

    return best_weights, improved


def run_deterministic_walk_forward(
    *,
    snapshots: list[dict[str, Any]],
    candles_by_symbol: dict[str, list[dict[str, Any]]] | None = None,
    ledger_commits: list[dict[str, Any]] | None = None,
    ledger_resolutions: list[dict[str, Any]] | None = None,
    baseline_weights: ScorerWeights | None = None,
    train_ratio: Decimal = Decimal("0.60"),
    horizon_hours: int = 72,
    cooldown_hours: int = 24,
    fee_bps_roundtrip: Decimal = DEFAULT_ROUNDTRIP_TAKER_FEE_BPS,
    slippage_bps_roundtrip: Decimal = DEFAULT_ROUNDTRIP_SLIPPAGE_BPS,
    now: datetime | None = None,
) -> WalkForwardBacktestReport:
    """Execute pure-Decimal chronological walk-forward evaluation & calibration (ZERO LLM replay)."""
    ref_now = now or datetime.now(timezone.utc)
    base_w = baseline_weights or ScorerWeights()
    clamped_ratio = max(Decimal("0.50"), min(Decimal("0.80"), train_ratio))
    run_id = f"BT-{ref_now.strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(3)}"

    deduped = _dedupe_chronological_snapshots(snapshots, cooldown_hours=cooldown_hours)
    evaluable: list[tuple[dict[str, Any], BacktestTradeRecord]] = []
    data_source = "feature_snapshots_candles"

    # 1. Primary path: replay numerical feature snapshots over chronological OHLCV candles
    if candles_by_symbol:
        for snap in deduped:
            sym = str(snap.get("asset_symbol") or "").upper()
            sym_candles = candles_by_symbol.get(sym) or []
            rec = _evaluate_snapshot_with_candles(
                snap,
                candles=sym_candles,
                horizon_hours=horizon_hours,
                fee_bps_roundtrip=fee_bps_roundtrip,
                slippage_bps_roundtrip=slippage_bps_roundtrip,
            )
            if rec is not None:
                evaluable.append((snap, rec))

    # 2. Fallback path: replay resolved immutable ledger setups if candle-backed snapshots < 2
    if len(evaluable) < 2 and ledger_commits and ledger_resolutions:
        data_source = "ledger_resolutions"
        commit_by_id = {str(c.get("setup_id")): c for c in ledger_commits if c.get("setup_id")}
        res_rows: list[tuple[datetime, dict[str, Any], BacktestTradeRecord]] = []
        for r in ledger_resolutions:
            sid = str(r.get("setup_id") or "")
            c = commit_by_id.get(sid)
            if c is None:
                continue
            dt = _parse_iso_utc(c.get("created_at_utc")) or ref_now
            entry_px = _d(r.get("entry_price_usd"), _ONE)
            exit_px = _d(r.get("exit_price_usd"), entry_px)
            ret_pct = _d(r.get("exec_return_pct") if r.get("exec_return_pct") is not None else r.get("raw_return_pct"))
            raw_exec_out = r.get("exec_outcome")
            outcome = int(raw_exec_out) if raw_exec_out is not None else (1 if ret_pct > _ZERO else 0)
            orig_score = _d(c.get("score"), Decimal("70"))
            snap_proxy: dict[str, Any] = {
                "snapshot_id": sid,
                "captured_at_utc": dt.isoformat(),
                "asset_symbol": str(r.get("asset_symbol") or c.get("asset_symbol") or "").upper(),
                "direction": str(r.get("direction") or c.get("direction") or "LONG"),
                "primary_engine": str(r.get("primary_engine") or c.get("primary_engine") or "hl_whales"),
                "score": str(orig_score),
                "btc_regime": str((c.get("metrics") or {}).get("btc_regime") or "CHOP_NEUTRAL"),
                "reference_price_usd": str(entry_px),
                "features": {
                    "sub_scores": c.get("sub_scores") or {},
                    "metrics": c.get("metrics") or {},
                    "traps_count": len(c.get("traps_detected") or []),
                },
            }
            tr = BacktestTradeRecord(
                snapshot_id=sid,
                captured_at_utc=dt.isoformat(),
                asset_symbol=snap_proxy["asset_symbol"],
                direction=snap_proxy["direction"],
                primary_engine=snap_proxy["primary_engine"],
                btc_regime=snap_proxy["btc_regime"],
                original_score=orig_score,
                recomputed_score=orig_score,
                entry_price_usd=entry_px,
                exit_price_usd=exit_px,
                exit_reason=str(r.get("exit_reason") or "HORIZON_EXPIRED"),
                net_exec_return_pct=ret_pct.quantize(_Q2, rounding=ROUND_HALF_EVEN),
                exec_outcome=1 if outcome == 1 else 0,
                split="train",
            )
            res_rows.append((dt, snap_proxy, tr))
        res_rows.sort(key=lambda tup: tup[0])
        evaluable = [(snap_p, tr) for _, snap_p, tr in res_rows]

    if len(evaluable) < 2:
        return WalkForwardBacktestReport(
            run_id=run_id,
            ran_at_utc=ref_now.isoformat(),
            gate_v5_1_zero_llm_replay=True,
            data_source="insufficient_data",
            snapshots_scanned=len(snapshots),
            evaluable_trades=len(evaluable),
            train_ratio_pct=(clamped_ratio * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN),
            horizon_hours=horizon_hours,
            cooldown_hours=cooldown_hours,
            baseline_weights=base_w,
            calibrated_weights=base_w,
            train_baseline_metrics=SplitMetrics(),
            train_calibrated_metrics=SplitMetrics(),
            oos_baseline_metrics=SplitMetrics(),
            oos_calibrated_metrics=SplitMetrics(),
            oos_return_delta_pct=_ZERO,
            calibration_applied=False,
        )

    split_idx = max(1, min(len(evaluable) - 1, int(Decimal(len(evaluable)) * clamped_ratio)))
    train_pairs = [(s, tr.model_copy(update={"split": "train"})) for s, tr in evaluable[:split_idx]]
    test_pairs = [(s, tr.model_copy(update={"split": "test"})) for s, tr in evaluable[split_idx:]]

    calibrated_w, cal_applied = _grid_calibrate_weights_on_train(train_pairs, base_w)

    def _apply_weights(pairs: list[tuple[dict[str, Any], BacktestTradeRecord]], w: ScorerWeights) -> list[BacktestTradeRecord]:
        admitted: list[BacktestTradeRecord] = []
        for snap, tr in pairs:
            sc = score_feature_snapshot(snap, w)
            if sc >= w.min_score_threshold:
                admitted.append(tr.model_copy(update={"recomputed_score": sc}))
        return admitted

    train_base_trades = _apply_weights(train_pairs, base_w)
    train_cal_trades = _apply_weights(train_pairs, calibrated_w)
    oos_base_trades = _apply_weights(test_pairs, base_w)
    oos_cal_trades = _apply_weights(test_pairs, calibrated_w)

    train_base_m = compute_split_metrics(train_base_trades)
    train_cal_m = compute_split_metrics(train_cal_trades)
    oos_base_m = compute_split_metrics(oos_base_trades)
    oos_cal_m = compute_split_metrics(oos_cal_trades)

    by_engine_map: dict[str, list[BacktestTradeRecord]] = {}
    for tr in oos_cal_trades:
        by_engine_map.setdefault(tr.primary_engine, []).append(tr)
    by_engine_oos = [
        EngineBacktestSummary(
            engine=eng,
            n_trades=m.n_trades,
            win_rate_pct=m.win_rate_pct,
            avg_exec_return_pct=m.avg_exec_return_pct,
            profit_factor=m.profit_factor,
        )
        for eng, rows in sorted(by_engine_map.items())
        for m in (compute_split_metrics(rows),)
    ]

    ics = compute_feature_ics(evaluable)
    sample_trades = (train_cal_trades + oos_cal_trades)[-40:]

    return WalkForwardBacktestReport(
        run_id=run_id,
        ran_at_utc=ref_now.isoformat(),
        gate_v5_1_zero_llm_replay=True,
        data_source=data_source,
        snapshots_scanned=len(snapshots),
        evaluable_trades=len(evaluable),
        train_ratio_pct=(clamped_ratio * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN),
        horizon_hours=horizon_hours,
        cooldown_hours=cooldown_hours,
        baseline_weights=base_w,
        calibrated_weights=calibrated_w,
        train_baseline_metrics=train_base_m,
        train_calibrated_metrics=train_cal_m,
        oos_baseline_metrics=oos_base_m,
        oos_calibrated_metrics=oos_cal_m,
        oos_return_delta_pct=(oos_cal_m.avg_exec_return_pct - oos_base_m.avg_exec_return_pct).quantize(_Q2, rounding=ROUND_HALF_EVEN),
        calibration_applied=cal_applied,
        feature_ics=ics,
        by_engine_oos=by_engine_oos,
        sample_trades=sample_trades,
    )


async def execute_walk_forward_backtest_from_store(
    *,
    db_path: Path,
    ledger_path: Path,
    database_url: str | None = None,
    fetch_candles: bool = False,
    train_ratio: Decimal = Decimal("0.60"),
    min_score_threshold: Decimal = Decimal("70.0"),
    horizon_hours: int = 72,
    cooldown_hours: int = 24,
) -> WalkForwardBacktestReport:
    """Load persisted numerical snapshots + ledger resolutions, optionally fetch 1h candles, and persist report."""
    store = get_store(db_path, database_url=database_url)
    snapshots = store.list_market_feature_snapshots(limit=2000)

    commits: list[dict[str, Any]] = []
    resolutions: list[dict[str, Any]] = []
    try:
        ledger = HashChainLedger(ledger_path)
        commits, resolutions = ledger.list_opportunity_commits_and_resolutions()
    except LedgerTamperError:
        commits, resolutions = [], []

    candles_by_symbol: dict[str, list[dict[str, Any]]] = {}
    if fetch_candles and snapshots:
        unique_syms = sorted({str(s["asset_symbol"]).upper() for s in snapshots if s.get("asset_symbol")})[:25]
        sem = asyncio.Semaphore(5)

        async def _fetch_one(sym: str) -> tuple[str, list[dict[str, Any]]]:
            async with sem:
                try:
                    chart = await fetch_asset_mini_chart(symbol=sym, hours=336, interval="1h")
                    return sym, list(chart.get("candles") or [])
                except Exception:
                    return sym, []

        fetched = await asyncio.gather(*(_fetch_one(sym) for sym in unique_syms))
        candles_by_symbol = {sym: bars for sym, bars in fetched if bars}

    report = run_deterministic_walk_forward(
        snapshots=snapshots,
        candles_by_symbol=candles_by_symbol if candles_by_symbol else None,
        ledger_commits=commits,
        ledger_resolutions=resolutions,
        baseline_weights=ScorerWeights(min_score_threshold=min_score_threshold),
        train_ratio=train_ratio,
        horizon_hours=horizon_hours,
        cooldown_hours=cooldown_hours,
    )
    store.set_state("last_walk_forward_backtest_json", report.model_dump_json())
    return report


def load_saved_backtest_report(
    *,
    db_path: Path,
    database_url: str | None = None,
) -> dict[str, Any] | None:
    store = get_store(db_path, database_url=database_url)
    raw = store.get_state("last_walk_forward_backtest_json")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None
