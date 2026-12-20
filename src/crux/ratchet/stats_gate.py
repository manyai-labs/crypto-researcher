"""Multiple-Testing Statistical Gate: N_trials, Deflated Sharpe Ratio (DSR) & rta-bench-1 Ablation (CRUX-22, V5.2/V5.3)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Mapping, Sequence

from ..ledger.scoring import CalibrationReport, ResolvedForecast, compute_calibration_report
from .shadow_runner import PairedShadowObservation

_EULER_GAMMA = 0.5772156649015329


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _inv_norm_approx(p: float) -> float:
    """Acklam-grade rational approximation of standard normal inverse CDF (zero scipy dependency)."""
    if not (0.0 < p < 1.0):
        raise ValueError(f"Probability must be in (0, 1), got {p}")
    # Beasley-Springer-Moro approximation accurate to ~1e-9
    a = [-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02, 1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00]
    b = [-5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02, 6.680131188771972e01, -1.328068155288572e01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00, -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00, 3.754408661907416e00]
    plow, phigh = 0.02425, 1.0 - 0.02425
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5]) / ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1.0)
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5]) / ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1.0)
    q = p - 0.5
    r = q * q
    return (((((a[0]*r + a[1])*r + a[2])*r + a[3])*r + a[4])*r + a[5]) * q / (((((b[0]*r + b[1])*r + b[2])*r + b[3])*r + b[4])*r + 1.0)


def compute_deflated_sharpe_prob(
    *,
    diffs: Sequence[float | Decimal],
    n_trials: int,
    trial_std_estimate: float = 0.25,
) -> float:
    """Compute Bailey & Lopez de Prado Deflated Sharpe Ratio probability P(true skill > max-of-N noise)."""
    n = len(diffs)
    if n < 5:
        return 0.0
    vals = [float(x) for x in diffs]
    mean = sum(vals) / n
    var = sum((x - mean) ** 2 for x in vals) / (n - 1)
    if var <= 1e-12:
        return 1.0 if mean > 0 else 0.0
    std = math.sqrt(var)
    sr_obs = mean / std

    # Skewness & excess kurtosis of paired improvements
    skew = sum(((x - mean) / std) ** 3 for x in vals) / n
    kurt = sum(((x - mean) / std) ** 4 for x in vals) / n

    # Expected max SR under N_trials independent noise trials (False Strategy Theorem)
    if n_trials <= 1:
        sr_star = 0.0
    else:
        z1 = _inv_norm_approx(1.0 - 1.0 / n_trials)
        z2 = _inv_norm_approx(1.0 - 1.0 / (n_trials * math.e))
        sr_star = trial_std_estimate * ((1.0 - _EULER_GAMMA) * z1 + _EULER_GAMMA * z2)

    denom_inner = 1.0 - skew * sr_obs + ((kurt - 1.0) / 4.0) * (sr_obs ** 2)
    denom = math.sqrt(max(1e-9, denom_inner))
    z_stat = (sr_obs - sr_star) * math.sqrt(n - 1) / denom
    return round(_norm_cdf(z_stat), 4)


@dataclass(frozen=True)
class FactorBetaAudit:
    """rta-bench-1 inspired factor-beta decomposition & headline-ablation check (Gate V5.2)."""

    n_periods: int
    beta_to_btc: float
    alpha_per_period: float
    beta_variance_share: float
    headline_ablation_delta_bss: float
    passes_alpha_check: bool


def run_factor_beta_ablation(
    *,
    strategy_returns: list[float],
    btc_returns: list[float],
    full_bss: float,
    headline_ablated_bss: float,
    max_beta_share: float = 0.60,
) -> FactorBetaAudit:
    """Decompose realized returns into BTC beta vs. idiosyncratic alpha + headline-ablation sensitivity."""
    n = min(len(strategy_returns), len(btc_returns))
    if n < 5:
        return FactorBetaAudit(n, 0.0, 0.0, 1.0, round(full_bss - headline_ablated_bss, 4), False)

    s = strategy_returns[:n]
    b = btc_returns[:n]
    ms = sum(s) / n
    mb = sum(b) / n
    var_b = sum((x - mb) ** 2 for x in b) / (n - 1)
    var_s = sum((x - ms) ** 2 for x in s) / (n - 1)
    cov = sum((s[i] - ms) * (b[i] - mb) for i in range(n)) / (n - 1)

    beta = cov / var_b if var_b > 1e-12 else 0.0
    alpha = ms - beta * mb
    r_sq = (cov * cov) / (var_b * var_s) if (var_b > 1e-12 and var_s > 1e-12) else 0.0
    ablation_delta = full_bss - headline_ablated_bss
    # Pass only if positive alpha, BTC beta accounts for <60% of variance (vs ~78% in rta-bench-1),
    # and stripping headlines does not reveal pure headline-memorization reliance.
    passes = (alpha > 0.0) and (r_sq <= max_beta_share) and (headline_ablated_bss > 0.0)
    return FactorBetaAudit(
        n_periods=n,
        beta_to_btc=round(beta, 4),
        alpha_per_period=round(alpha, 6),
        beta_variance_share=round(r_sq, 4),
        headline_ablation_delta_bss=round(ablation_delta, 4),
        passes_alpha_check=passes,
    )


@dataclass(frozen=True)
class PromotionDecision:
    candidate_id: str
    approved_for_human_pr: bool
    n_resolved: int
    n_trials_cumulative: int
    champion_report: CalibrationReport
    challenger_report: CalibrationReport
    dsr_probability: float
    blocking_reasons: list[str]
    factor_beta_audit: FactorBetaAudit | None = None


def evaluate_candidate_promotion(
    *,
    candidate_id: str,
    pairs: list[PairedShadowObservation],
    n_trials_cumulative: int,
    min_kish_n_eff: Decimal = Decimal("40"),
    min_bss: Decimal = Decimal("0.08"),
    max_ece: Decimal = Decimal("0.05"),
    min_dsr_prob: float = 0.95,
    factor_beta_audit: FactorBetaAudit | None = None,
) -> PromotionDecision:
    """Enforce Phase 3 statistical promotion gates before allowing a human PR merge."""
    champ_f = [
        ResolvedForecast(p.obs_id, "P1", p.protocol_slug, p.p_champion, p.p_baseline, int(p.outcome))
        for p in pairs
        if p.outcome is not None
    ]
    chall_f = [
        ResolvedForecast(p.obs_id, "P1", p.protocol_slug, p.p_challenger, p.p_baseline, int(p.outcome))
        for p in pairs
        if p.outcome is not None
    ]
    champ_rep = compute_calibration_report(champ_f)
    chall_rep = compute_calibration_report(chall_f)

    # Positive diff means challenger beat champion on squared Brier error for observation i
    brier_gains = [
        float((p.p_champion - Decimal(int(p.outcome))) ** 2 - (p.p_challenger - Decimal(int(p.outcome))) ** 2)
        for p in pairs
        if p.outcome is not None
    ]
    dsr = compute_deflated_sharpe_prob(diffs=brier_gains, n_trials=max(1, n_trials_cumulative))

    reasons: list[str] = []
    if chall_rep.kish_n_eff < min_kish_n_eff:
        reasons.append(f"Insufficient independent sample size: Kish N_eff={chall_rep.kish_n_eff} < {min_kish_n_eff}")
    if chall_rep.brier_skill_score <= min_bss:
        reasons.append(f"Challenger BSS={chall_rep.brier_skill_score} <= required +{min_bss}")
    if chall_rep.ece_10bin >= max_ece:
        reasons.append(f"Challenger ECE={chall_rep.ece_10bin} >= max {max_ece}")
    if chall_rep.brier_skill_score <= champ_rep.brier_skill_score:
        reasons.append(
            f"Challenger BSS ({chall_rep.brier_skill_score}) does not beat champion ({champ_rep.brier_skill_score})"
        )
    if dsr < min_dsr_prob:
        reasons.append(
            f"Multiple-testing DSR probability={dsr} < {min_dsr_prob} (N_trials={n_trials_cumulative})"
        )
    if factor_beta_audit is not None and not factor_beta_audit.passes_alpha_check:
        reasons.append(
            f"Factor-beta / headline-ablation failed (Gate V5.2): beta_share={factor_beta_audit.beta_variance_share}, "
            f"alpha={factor_beta_audit.alpha_per_period}, ablated_delta_bss={factor_beta_audit.headline_ablation_delta_bss}"
        )

    return PromotionDecision(
        candidate_id=candidate_id,
        approved_for_human_pr=len(reasons) == 0,
        n_resolved=len(chall_f),
        n_trials_cumulative=n_trials_cumulative,
        champion_report=champ_rep,
        challenger_report=chall_rep,
        dsr_probability=dsr,
        blocking_reasons=reasons,
        factor_beta_audit=factor_beta_audit,
    )


def compute_bh_fdr_qvalues(p_values: Mapping[str, Decimal | float]) -> dict[str, Decimal]:
    """Benjamini–Hochberg step-up FDR adjusted q-values strictly in exact Decimal."""
    if not p_values:
        return {}
    zero = Decimal("0")
    one = Decimal("1")
    q6 = Decimal("0.000001")
    cleaned: list[tuple[str, Decimal]] = []
    for k, raw_p in p_values.items():
        try:
            d = raw_p if isinstance(raw_p, Decimal) else Decimal(str(raw_p))
            p = one if (not d.is_finite()) else max(zero, min(one, d))
        except Exception:
            p = one
        cleaned.append((k, p))
    m = len(cleaned)
    m_dec = Decimal(m)
    cleaned.sort(key=lambda kv: (kv[1], kv[0]))

    raw_q: list[Decimal] = [zero] * m
    for idx, (_k, p) in enumerate(cleaned):
        rank = Decimal(idx + 1)
        raw_q[idx] = min(one, (p * m_dec) / rank)

    # Enforce monotonic right-to-left cumulative minimum
    adj_q: list[Decimal] = [zero] * m
    running_min = one
    for idx in range(m - 1, -1, -1):
        running_min = min(running_min, raw_q[idx])
        adj_q[idx] = max(zero, min(one, running_min)).quantize(q6, rounding=ROUND_HALF_EVEN)

    return {cleaned[idx][0]: adj_q[idx] for idx in range(m)}


def _kish_n_eff_from_counts(counts: dict[Any, int]) -> Decimal:
    total = sum(counts.values())
    if total <= 0:
        return Decimal("0.00")
    sum_sq = sum(c * c for c in counts.values())
    if sum_sq <= 0:
        return Decimal("0.00")
    return (Decimal(total * total) / Decimal(sum_sq)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def compute_2d_kish_n_eff(
    observations: list[tuple[str, datetime]],
    *,
    epoch_hours: int = 72,
) -> dict[str, Decimal]:
    """Compute 2D Kish effective sample size clustered across BOTH assets and non-overlapping time epochs.

    Prevents simultaneous correlated alt trades during one BTC move from inflating independent sample counts.
    """
    if not observations:
        return {
            "n_obs": Decimal("0"),
            "n_eff_asset": Decimal("0.00"),
            "n_eff_epoch": Decimal("0.00"),
            "n_eff_2d": Decimal("0.00"),
        }
    epoch_sec = max(3600, int(epoch_hours) * 3600)
    asset_counts: dict[str, int] = {}
    epoch_counts: dict[int, int] = {}
    for asset_key, ts in observations:
        norm_asset = str(asset_key or "UNKNOWN").strip().upper()
        asset_counts[norm_asset] = asset_counts.get(norm_asset, 0) + 1
        bucket = int(ts.timestamp()) // epoch_sec
        epoch_counts[bucket] = epoch_counts.get(bucket, 0) + 1

    n_eff_asset = _kish_n_eff_from_counts(asset_counts)
    n_eff_epoch = _kish_n_eff_from_counts(epoch_counts)
    return {
        "n_obs": Decimal(len(observations)),
        "n_eff_asset": n_eff_asset,
        "n_eff_epoch": n_eff_epoch,
        "n_eff_2d": min(n_eff_asset, n_eff_epoch),
    }


@dataclass(frozen=True)
class PairedDailyAlphaResult:
    """Overlap-safe paired daily return comparison between a challenger cohort and Control v3."""

    n_days: int
    mean_daily_diff_pct: Decimal
    annualized_sharpe: Decimal
    hac_t_stat: Decimal
    one_sided_p_value: Decimal
    dsr_probability: Decimal
    hac_lags_used: int


def evaluate_paired_daily_alpha(
    *,
    challenger_daily_returns: list[Decimal],
    control_daily_returns: list[Decimal],
    n_trials: int = 1,
    max_lag: int | None = None,
) -> PairedDailyAlphaResult:
    """Evaluate paired daily return differences using pure-Decimal Newey–West HAC SE, annualized Sharpe, and DSR."""
    n = min(len(challenger_daily_returns), len(control_daily_returns))
    zero = Decimal("0")
    one = Decimal("1")
    if n < 5:
        return PairedDailyAlphaResult(
            n_days=n,
            mean_daily_diff_pct=Decimal("0.0000"),
            annualized_sharpe=Decimal("0.00"),
            hac_t_stat=Decimal("0.0000"),
            one_sided_p_value=Decimal("1.000000"),
            dsr_probability=Decimal("0.0000"),
            hac_lags_used=0,
        )

    n_dec = Decimal(n)
    diffs_dec = [challenger_daily_returns[i] - control_daily_returns[i] for i in range(n)]
    mean_dec = sum(diffs_dec, zero) / n_dec

    # Annualized calendar Sharpe of challenger daily return stream (sqrt(365))
    chal_slice = challenger_daily_returns[:n]
    chal_mean = sum(chal_slice, zero) / n_dec
    chal_var = sum(((x - chal_mean) ** 2 for x in chal_slice), zero) / Decimal(n - 1)
    if chal_var > zero:
        ann_sharpe = ((chal_mean / chal_var.sqrt()) * Decimal("365").sqrt()).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_EVEN
        )
    else:
        ann_sharpe = Decimal("0.00")

    # Pure-Decimal Newey–West HAC variance with Bartlett kernel weights
    lags = (
        max(0, min(n - 1, int(max_lag)))
        if max_lag is not None
        else min(n - 1, max(1, int(4.0 * ((n / 100.0) ** (2.0 / 9.0)))))
    )
    centered = [x - mean_dec for x in diffs_dec]
    gamma0 = sum((c * c for c in centered), zero) / n_dec
    lrv = gamma0
    lag_denom = Decimal(lags + 1)
    two = Decimal("2")
    for ell in range(1, lags + 1):
        weight = one - (Decimal(ell) / lag_denom)
        gamma_l = sum((centered[t] * centered[t - ell] for t in range(ell, n)), zero) / n_dec
        lrv += two * weight * gamma_l
    # Protect against small-sample non-PSD HAC estimate by flooring at plain sample variance / 4
    lrv = max(lrv, gamma0 * Decimal("0.25"))

    # Handle genuinely zero variance separately; any positive variance uses exact Decimal SE
    if lrv <= zero:
        t_stat_dec = Decimal("6.0000") if mean_dec > zero else (Decimal("-6.0000") if mean_dec < zero else Decimal("0.0000"))
    else:
        se_dec = (lrv / n_dec).sqrt()
        t_stat_dec = mean_dec / se_dec

    # One-sided H0: E[delta_r] <= 0 -> small p-value means challenger significantly outperforms control
    p_val_raw = max(0.0, min(1.0, 1.0 - _norm_cdf(float(t_stat_dec))))
    p_val_dec = Decimal(f"{p_val_raw:.6f}").quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
    dsr_raw = compute_deflated_sharpe_prob(diffs=diffs_dec, n_trials=max(1, n_trials))
    dsr_dec = Decimal(f"{dsr_raw:.4f}").quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)

    return PairedDailyAlphaResult(
        n_days=n,
        mean_daily_diff_pct=mean_dec.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN),
        annualized_sharpe=ann_sharpe,
        hac_t_stat=t_stat_dec.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN),
        one_sided_p_value=p_val_dec,
        dsr_probability=dsr_dec,
        hac_lags_used=lags,
    )
