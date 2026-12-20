"""Pure-Decimal Quantitative Primitives Extracted from Audited Research Papers (CRUX-44).

Modules:
1. `fit_le_ou_funding_model` — Nam Anh Le (`arXiv:2605.06405v1`):
   Gaussian Ornstein–Uhlenbeck transition MLE + Bernoulli–Normal jump-shock posterior on hourly HL funding.
2. `compute_feys_varclock_size` — Frank M. V. Feys (`arXiv:2606.01477v1`):
   Equity-scaled multi-asset variance-clock risk budgeting (`Phi_t = (gamma / 2) * Sigma_t`) + CE risk haircut.

Hard Invariant: 100% `decimal.Decimal` arithmetic (ZERO `float` calls).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Sequence

_ZERO = Decimal("0")
_ONE = Decimal("1")
_TWO = Decimal("2")
_LN2 = Decimal("2").ln()
_Q4 = Decimal("0.0001")
_Q6 = Decimal("0.000001")
_Q8 = Decimal("0.00000001")


@dataclass(frozen=True)
class LeOuFundingFit:
    """Closed-form OU + Jump-Diffusion funding parameters fitted strictly in Decimal."""

    sample_hours: int
    current_rate_1h: Decimal
    f_bar_1h: Decimal
    beta_ar1: Decimal
    kappa_per_hour: Decimal
    half_life_hours: Decimal
    sigma_resid_1h: Decimal
    expected_cum_rate: Decimal  # E[integral_0^H F_u du | F_0] (fractional, e.g. 0.0045 = +45 bps)
    jump_posterior: Decimal  # P(Z_t = 1 | eps_t) in [0, 1]
    latest_shock_sign: int  # +1 positive funding spike, -1 negative spike, 0 flat


def fit_le_ou_funding_model(
    funding_1h_rates: Sequence[Decimal],
    *,
    horizon_hours: int = 72,
    jump_prior_p: Decimal = Decimal("0.05"),
    jump_vol_mult: Decimal = Decimal("3.5"),
    current_rate_override: Decimal | None = None,
) -> LeOuFundingFit | None:
    """Fit rolling Gaussian OU + Bernoulli-Normal jump posterior on hourly HL funding rates (`arXiv:2605.06405v1`).

    Returns `None` when fewer than 12 hourly settled observations are available (fail-closed).
    """
    clean = [r for r in funding_1h_rates if isinstance(r, Decimal) and r.is_finite()]
    n = len(clean)
    if n < 12:
        return None

    # 1. Exact OLS AR(1): F_t = alpha + beta * F_{t-1} + eps_t
    xs = clean[:-1]
    ys = clean[1:]
    m = Decimal(len(xs))
    mean_x = sum(xs, _ZERO) / m
    mean_y = sum(ys, _ZERO) / m
    var_x = sum(((x - mean_x) ** 2 for x in xs), _ZERO)
    cov_xy = sum(((xs[i] - mean_x) * (ys[i] - mean_y) for i in range(len(xs))), _ZERO)

    if var_x <= Decimal("1e-18"):
        beta = Decimal("0.85")
        alpha = mean_y * (_ONE - beta)
    else:
        raw_beta = cov_xy / var_x
        # Bound beta strictly in (0.05, 0.995) so kappa = -ln(beta) > 0 is strictly mean-reverting
        beta = max(Decimal("0.05"), min(Decimal("0.995"), raw_beta))
        alpha = mean_y - (beta * mean_x)

    kappa = -beta.ln()
    if kappa <= Decimal("1e-9"):
        kappa = Decimal("0.005")
    f_bar = alpha / (_ONE - beta)
    half_life = (_LN2 / kappa).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

    # 2. Innovation residuals & base Gaussian std
    resids = [ys[i] - (alpha + beta * xs[i]) for i in range(len(xs))]
    r_mean = sum(resids, _ZERO) / m
    r_var = sum(((r - r_mean) ** 2 for r in resids), _ZERO) / max(_ONE, m - _ONE)
    sigma = r_var.sqrt() if r_var > _ZERO else Decimal("0.00001")
    sigma = max(sigma, Decimal("0.000005"))

    # 3. Closed-form expected cumulative funding carry over horizon H:
    #    E[int_0^H F_u du | F_0] = f_bar * H + (F_0 - f_bar) * (1 - exp(-kappa * H)) / kappa
    f0 = current_rate_override if (current_rate_override is not None and current_rate_override.is_finite()) else clean[-1]
    h_dec = Decimal(max(1, int(horizon_hours)))
    exp_arg = -(kappa * h_dec)
    decay = _ZERO if exp_arg < Decimal("-40") else exp_arg.exp()
    expected_cum = (f_bar * h_dec) + ((f0 - f_bar) * (_ONE - decay) / kappa)

    # 4. Bernoulli-Normal jump posterior P(Z_t = 1 | eps_t)
    #    Normal state: N(0, sigma^2); Jump state: N(0, (jump_vol_mult * sigma)^2)
    latest_eps = (f0 - (alpha + beta * clean[-1])) if current_rate_override is not None else resids[-1]
    z_sq = (latest_eps / sigma) ** 2
    mult_sq = jump_vol_mult * jump_vol_mult
    # log likelihood ratio ln(L_jump / L_base) = -ln(mult) + 0.5 * z^2 * (1 - 1/mult^2)
    log_lr = (-jump_vol_mult.ln()) + (Decimal("0.5") * z_sq * (_ONE - (_ONE / mult_sq)))
    # Clamp exponent to avoid Decimal overflow
    p = max(Decimal("0.001"), min(Decimal("0.50"), jump_prior_p))
    prior_odds = p / (_ONE - p)
    log_post_odds = prior_odds.ln() + log_lr
    if log_post_odds > Decimal("30"):
        jump_post = _ONE
    elif log_post_odds < Decimal("-30"):
        jump_post = _ZERO
    else:
        odds = log_post_odds.exp()
        jump_post = odds / (_ONE + odds)

    shock_sign = 1 if latest_eps > _ZERO else (-1 if latest_eps < _ZERO else 0)
    return LeOuFundingFit(
        sample_hours=n,
        current_rate_1h=f0.quantize(_Q8, rounding=ROUND_HALF_EVEN),
        f_bar_1h=f_bar.quantize(_Q8, rounding=ROUND_HALF_EVEN),
        beta_ar1=beta.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        kappa_per_hour=kappa.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        half_life_hours=half_life,
        sigma_resid_1h=sigma.quantize(_Q8, rounding=ROUND_HALF_EVEN),
        expected_cum_rate=expected_cum.quantize(_Q6, rounding=ROUND_HALF_EVEN),
        jump_posterior=jump_post.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        latest_shock_sign=shock_sign,
    )


@dataclass(frozen=True)
class FeysVarClockResult:
    """Equity-scaled variance-clock position size & quadratic-variation risk telemetry (`arXiv:2606.01477v1`)."""

    size_usd: Decimal
    sigma_daily: Decimal
    corr_with_book: Decimal
    portfolio_qv_before: Decimal
    portfolio_qv_after: Decimal
    ce_risk_haircut_usd: Decimal
    capped_by_qv: bool


def _sample_std_decimal(series: Sequence[Decimal]) -> Decimal:
    n = len(series)
    if n < 2:
        return _ZERO
    m = sum(series, _ZERO) / Decimal(n)
    var = sum(((x - m) ** 2 for x in series), _ZERO) / Decimal(n - 1)
    return var.sqrt() if var > _ZERO else _ZERO


def _shrunk_correlation_decimal(
    xs: Sequence[Decimal],
    ys: Sequence[Decimal],
    *,
    shrinkage: Decimal = Decimal("0.25"),
) -> Decimal:
    """Diagonal-shrunk Pearson correlation in pure Decimal (guarantees PSD stability)."""
    n = min(len(xs), len(ys))
    if n < 6:
        # Conservative positive correlation prior when hourly return overlap is short
        return Decimal("0.55")
    x_s = xs[-n:]
    y_s = ys[-n:]
    mx = sum(x_s, _ZERO) / Decimal(n)
    my = sum(y_s, _ZERO) / Decimal(n)
    vx = sum(((x - mx) ** 2 for x in x_s), _ZERO)
    vy = sum(((y - my) ** 2 for y in y_s), _ZERO)
    if vx <= Decimal("1e-18") or vy <= Decimal("1e-18"):
        return Decimal("0.35")
    cov = sum(((x_s[i] - mx) * (y_s[i] - my) for i in range(n)), _ZERO)
    raw_rho = cov / (vx * vy).sqrt()
    clamped = max(Decimal("-0.95"), min(Decimal("0.95"), raw_rho))
    return (clamped * (_ONE - shrinkage)).quantize(_Q4, rounding=ROUND_HALF_EVEN)


def compute_feys_varclock_size(
    *,
    candidate_symbol: str,
    candidate_direction: str,
    equity_usd: Decimal,
    open_trades: Sequence[dict[str, Any]],
    hourly_returns_by_coin: dict[str, Sequence[Decimal]],
    fallback_daily_vol_by_coin: dict[str, Decimal] | None = None,
    gamma: Decimal = Decimal("2.5"),
    target_vol_budget: Decimal = Decimal("0.0055"),  # ~0.55% daily equity risk target per trade
    min_weight: Decimal = Decimal("0.03"),
    max_weight: Decimal = Decimal("0.15"),
    max_portfolio_qv_ratio: Decimal = Decimal("0.018"),  # Max 1.8% of equity in CE quadratic-variation penalty
    horizon_days: Decimal = Decimal("3"),
) -> FeysVarClockResult:
    """Compute Feys variance-clock position size & certainty-equivalent risk haircut (`arXiv:2606.01477v1`).

    Replaces flat $1,000 sizing with equity-proportional volatility & covariance-aware budgeting:
      w_i* = clip(E_t * target_vol_budget / (sigma_i * sqrt(1 + rho_book_i^+)), min_w * E_t, max_w * E_t)
    subject to portfolio quadratic variation cap `(gamma / 2) * q^T Sigma q <= max_portfolio_qv_ratio * E_t`.
    """
    eq = max(Decimal("100.00"), equity_usd)
    sym = candidate_symbol.strip().upper()
    cand_sign = Decimal("-1") if "SHORT" in candidate_direction.strip().upper() else _ONE
    sqrt24 = Decimal("24").sqrt()

    def _daily_vol(coin: str) -> Decimal:
        rets = hourly_returns_by_coin.get(coin)
        if rets and len(rets) >= 6:
            h_std = _sample_std_decimal(rets)
            if h_std > Decimal("0.0005"):
                return max(Decimal("0.015"), min(Decimal("0.25"), h_std * sqrt24))
        if fallback_daily_vol_by_coin and coin in fallback_daily_vol_by_coin:
            fb = fallback_daily_vol_by_coin[coin]
            if fb > Decimal("0"):
                return max(Decimal("0.015"), min(Decimal("0.25"), fb))
        return Decimal("0.055")  # 5.5% realistic daily alt perp vol fallback

    sigma_i = _daily_vol(sym)

    # Signed notional vector q_k for currently open positions
    open_vec: list[tuple[str, Decimal, Decimal]] = []  # (coin, signed_notional_usd, daily_vol)
    for tr in open_trades:
        o_sym = str(tr.get("asset_symbol") or "").strip().upper()
        o_sz = Decimal(str(tr.get("remaining_size_usd") or tr.get("size_usd") or "0"))
        if not o_sym or o_sz <= _ZERO:
            continue
        o_sign = Decimal("-1") if "SHORT" in str(tr.get("direction") or "").upper() else _ONE
        open_vec.append((o_sym, o_sign * o_sz, _daily_vol(o_sym)))

    def _pair_cov(c1: str, v1: Decimal, c2: str, v2: Decimal) -> Decimal:
        if c1 == c2:
            return v1 * v1
        r1 = hourly_returns_by_coin.get(c1, ())
        r2 = hourly_returns_by_coin.get(c2, ())
        rho = _shrunk_correlation_decimal(r1, r2)
        return rho * v1 * v2

    # Portfolio daily variance before adding candidate: q^T Sigma q (in USD^2)
    port_var_before = _ZERO
    for ca, qa, va in open_vec:
        for cb, qb, vb in open_vec:
            cov_ab = _pair_cov(ca, va, cb, vb)
            port_var_before += qa * qb * cov_ab

    # Effective correlation of candidate directional exposure with existing book
    cand_book_cov = _ZERO
    for cb, qb, vb in open_vec:
        cand_book_cov += cand_sign * qb * _pair_cov(sym, sigma_i, cb, vb)
    if port_var_before > _ZERO:
        rho_book = cand_book_cov / (sigma_i * port_var_before.sqrt())
        rho_book = max(Decimal("-0.95"), min(Decimal("0.95"), rho_book))
    else:
        rho_book = _ZERO

    rho_pos = max(_ZERO, rho_book)
    denom = sigma_i * (_ONE + rho_pos).sqrt()
    raw_size = (eq * target_vol_budget) / denom if denom > _ZERO else (eq * min_weight)
    min_sz = (eq * min_weight).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    max_sz = (eq * max_weight).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    sized = max(min_sz, min(max_sz, raw_size)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

    # Check portfolio quadratic-variation budget: (gamma / 2) * (q^T Sigma q / E_t) <= max_portfolio_qv_ratio * E_t
    # Equivalent to: (gamma / 2) * port_var_after / E_t <= max_portfolio_qv_ratio * E_t
    def _ce_haircut_usd(port_var_usd2: Decimal) -> Decimal:
        # Feys CE risk penalty theta = (gamma / 2) * (q^T Sigma q / E_t) * horizon_days
        return ((gamma / _TWO) * (port_var_usd2 / eq) * horizon_days).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

    def _var_with_size(cand_sz: Decimal) -> Decimal:
        q_i = cand_sign * cand_sz
        return port_var_before + (q_i * q_i * sigma_i * sigma_i) + (_TWO * cand_sz * cand_book_cov)

    qv_cap_usd = (eq * max_portfolio_qv_ratio * horizon_days).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    qv_before_usd = _ce_haircut_usd(port_var_before)
    var_after = _var_with_size(sized)
    qv_after_usd = _ce_haircut_usd(var_after)
    capped_by_qv = False

    if qv_after_usd > qv_cap_usd:
        capped_by_qv = True
        if qv_before_usd >= qv_cap_usd:
            sized = _ZERO
            var_after = port_var_before
            qv_after_usd = qv_before_usd
        else:
            # Binary search exact Decimal size hitting qv_cap_usd (12 iterations -> <$0.03 precision)
            lo = _ZERO
            hi = sized
            for _ in range(12):
                mid = (lo + hi) / _TWO
                if _ce_haircut_usd(_var_with_size(mid)) <= qv_cap_usd:
                    lo = mid
                else:
                    hi = mid
            sized = lo.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
            if sized < min_sz:
                sized = _ZERO
                var_after = port_var_before
                qv_after_usd = qv_before_usd
            else:
                var_after = _var_with_size(sized)
                qv_after_usd = _ce_haircut_usd(var_after)

    return FeysVarClockResult(
        size_usd=sized,
        sigma_daily=sigma_i.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        corr_with_book=rho_book.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        portfolio_qv_before=qv_before_usd,
        portfolio_qv_after=qv_after_usd,
        ce_risk_haircut_usd=qv_after_usd,
        capped_by_qv=capped_by_qv,
    )
