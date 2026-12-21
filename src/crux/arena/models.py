"""Pure-Decimal Quantitative Primitives Extracted from Audited Research Papers (CRUX-44 / Stage 3 Wave 2).

Modules:
1. `fit_le_ou_funding_model` — Nam Anh Le (`arXiv:2605.06405v1`):
   Gaussian Ornstein–Uhlenbeck transition MLE + Bernoulli–Normal jump-shock posterior on hourly HL funding.
2. `compute_feys_varclock_size` — Frank M. V. Feys (`arXiv:2606.01477v1`):
   Equity-scaled multi-asset variance-clock risk budgeting (`Phi_t = (gamma / 2) * Sigma_t`) + CE risk haircut.
3. `compute_mmhp_washburst_score` — Fabre & Muni Toke (`arXiv:2502.04027v1`) + El Karmi (`arXiv:2510.08085v1` Prop. 5.2):
   Lightweight online zero-return trade-cluster & recursive Hawkes burst anomaly detector over bounded HL `trades` tape.
4. `compute_glft_liquidity_cap` & `compute_fodra_drift_exit_levels` — Guéant–Lehalle–Fernandez-Tapia (`arXiv:1105.3115v5`)
   + Fodra & Labadie (`arXiv:1206.4810v1`): L2 depth/vol position scaling, adverse-selection cap & causal drift-tilted exits.
5. `compute_amsa_regime_allocation` — Raheman et al. (`arXiv:2204.13265`):
   3-environment shadow-vs-active regime meta-allocator strictly gated by forward soak days and minimum leg sample size.

Hard Invariant: 100% `decimal.Decimal` arithmetic (ZERO `float` calls).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Mapping, Sequence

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


def _normalize_return_map(
    raw: Mapping[str, Decimal] | Sequence[Decimal] | None,
) -> dict[str, Decimal]:
    if raw is None:
        return {}
    if isinstance(raw, Mapping):
        return {
            str(k): v
            for k, v in raw.items()
            if isinstance(v, Decimal) and v.is_finite()
        }
    return {
        f"__seq_{idx:04d}": v
        for idx, v in enumerate(raw)
        if isinstance(v, Decimal) and v.is_finite()
    }


def _build_joint_psd_covariance(
    *,
    assets: Sequence[str],
    vols_by_asset: Mapping[str, Decimal],
    return_maps_by_asset: Mapping[str, dict[str, Decimal]],
    shrinkage_lambda: Decimal = Decimal("0.35"),
    factor_corr_prior: Decimal = Decimal("0.45"),
) -> dict[tuple[str, str], Decimal]:
    """Construct a mathematically guaranteed strictly positive-definite joint daily covariance matrix.

    Decomposition:
      Sigma = (1 - lambda) * blkdiag(Sigma_gram_A, diag(sigma_U^2)) + lambda * Sigma_factor
    where:
      - `A` is the subset of assets sharing >= 6 common UTC return timestamps, so `Sigma_gram_A = (24/(T-1)) R^T R`
        is an exact Gram matrix (guaranteed PSD).
      - `U = assets \\ A` has diagonal variances `sigma_i^2` (strictly PD).
      - `Sigma_factor = rho_prior * v v^T + (1 - rho_prior) * diag(sigma^2)` (strictly PD for all `q != 0`).
    Therefore `q^T Sigma q > 0` holds for EVERY non-zero portfolio vector `q` and every missing-history pattern.
    """
    unique_assets = list(dict.fromkeys(assets))
    lam = max(Decimal("0.05"), min(Decimal("0.95"), shrinkage_lambda))
    one_minus_lam = _ONE - lam
    rho = max(_ZERO, min(Decimal("0.90"), factor_corr_prior))

    # Determine aligned block A sharing >= 6 exact common timestamps
    candidates_with_hist = [a for a in unique_assets if len(return_maps_by_asset.get(a, {})) >= 6]
    aligned_assets: list[str] = []
    common_ts: list[str] = []
    if candidates_with_hist:
        ts_sets = [set(return_maps_by_asset[a].keys()) for a in candidates_with_hist]
        shared = set.intersection(*ts_sets)
        if len(shared) >= 6:
            aligned_assets = candidates_with_hist
            common_ts = sorted(shared)

    # Exact daily Gram covariance on aligned block A
    gram_cov: dict[tuple[str, str], Decimal] = {}
    if aligned_assets and len(common_ts) >= 6:
        t_count = len(common_ts)
        t_dec = Decimal(t_count)
        denom = Decimal(t_count - 1)
        scale_daily = Decimal("24")
        centered: dict[str, list[Decimal]] = {}
        for a in aligned_assets:
            rmap = return_maps_by_asset[a]
            vals = [rmap[ts] for ts in common_ts]
            mu = sum(vals, _ZERO) / t_dec
            centered[a] = [v - mu for v in vals]
        for a in aligned_assets:
            ca = centered[a]
            for b in aligned_assets:
                cb = centered[b]
                gram_cov[(a, b)] = (sum((ca[i] * cb[i] for i in range(t_count)), _ZERO) / denom) * scale_daily

    aligned_set = set(aligned_assets)
    joint_cov: dict[tuple[str, str], Decimal] = {}
    for a in unique_assets:
        va = vols_by_asset[a]
        for b in unique_assets:
            vb = vols_by_asset[b]
            # Component 1: PSD Gram on aligned block A, diagonal sigma^2 on U, zero cross-block
            if a in aligned_set and b in aligned_set:
                comp1 = gram_cov[(a, b)]
            elif a == b:
                comp1 = va * va
            else:
                comp1 = _ZERO
            # Component 2: Strictly PD single-factor covariance across full universe A U U
            comp2 = (va * va) if a == b else (rho * va * vb)
            joint_cov[(a, b)] = (one_minus_lam * comp1) + (lam * comp2)

    return joint_cov


def compute_feys_varclock_size(
    *,
    candidate_symbol: str,
    candidate_direction: str,
    equity_usd: Decimal,
    open_trades: Sequence[dict[str, Any]],
    hourly_returns_by_coin: Mapping[str, Mapping[str, Decimal] | Sequence[Decimal]],
    fallback_daily_vol_by_coin: dict[str, Decimal] | None = None,
    gamma: Decimal = Decimal("2.5"),
    target_vol_budget: Decimal = Decimal("0.0055"),  # ~0.55% daily equity risk target per trade
    min_weight: Decimal = Decimal("0.03"),
    max_weight: Decimal = Decimal("0.15"),
    max_portfolio_qv_ratio: Decimal = Decimal("0.018"),  # Max 1.8% of equity in CE quadratic-variation penalty
    horizon_days: Decimal = Decimal("3"),
) -> FeysVarClockResult:
    """Compute Feys variance-clock position size & certainty-equivalent risk haircut (`arXiv:2606.01477v1`).

    Uses a jointly strictly positive-definite covariance matrix over common-timestamp returns + single-factor prior
    so `q^T Sigma q >= 0` holds unconditionally even when return histories are missing or misaligned.
    """
    eq = max(Decimal("100.00"), equity_usd)
    sym = candidate_symbol.strip().upper()
    cand_sign = Decimal("-1") if "SHORT" in candidate_direction.strip().upper() else _ONE
    sqrt24 = Decimal("24").sqrt()

    norm_returns: dict[str, dict[str, Decimal]] = {
        k.strip().upper(): _normalize_return_map(v) for k, v in hourly_returns_by_coin.items()
    }

    def _daily_vol(coin: str) -> Decimal:
        rmap = norm_returns.get(coin)
        if rmap and len(rmap) >= 6:
            h_std = _sample_std_decimal(list(rmap.values()))
            if h_std > Decimal("0.0005"):
                return max(Decimal("0.015"), min(Decimal("0.25"), h_std * sqrt24))
        if fallback_daily_vol_by_coin and coin in fallback_daily_vol_by_coin:
            fb = fallback_daily_vol_by_coin[coin]
            if fb > Decimal("0"):
                return max(Decimal("0.015"), min(Decimal("0.25"), fb))
        return Decimal("0.055")  # 5.5% realistic daily alt perp vol fallback

    # Signed notional vector q_k for currently open positions
    open_vec: list[tuple[str, Decimal]] = []  # (coin, signed_notional_usd)
    all_assets: list[str] = [sym]
    for tr in open_trades:
        o_sym = str(tr.get("asset_symbol") or "").strip().upper()
        o_sz = Decimal(str(tr.get("remaining_size_usd") or tr.get("size_usd") or "0"))
        if not o_sym or o_sz <= _ZERO:
            continue
        o_sign = Decimal("-1") if "SHORT" in str(tr.get("direction") or "").upper() else _ONE
        open_vec.append((o_sym, o_sign * o_sz))
        if o_sym not in all_assets:
            all_assets.append(o_sym)

    vols_by_asset = {a: _daily_vol(a) for a in all_assets}
    cov_matrix = _build_joint_psd_covariance(
        assets=all_assets,
        vols_by_asset=vols_by_asset,
        return_maps_by_asset=norm_returns,
    )
    sigma_i = cov_matrix[(sym, sym)].sqrt() if cov_matrix[(sym, sym)] > _ZERO else vols_by_asset[sym]

    # Portfolio daily variance before adding candidate: q^T Sigma q (guaranteed >= 0)
    port_var_before = _ZERO
    for ca, qa in open_vec:
        for cb, qb in open_vec:
            port_var_before += qa * qb * cov_matrix[(ca, cb)]

    # Effective correlation of candidate directional exposure with existing book
    cand_book_cov = _ZERO
    for cb, qb in open_vec:
        cand_book_cov += cand_sign * qb * cov_matrix[(sym, cb)]
    if port_var_before > _ZERO and sigma_i > _ZERO:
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

    def _ce_haircut_usd(port_var_usd2: Decimal) -> Decimal:
        return ((gamma / _TWO) * (port_var_usd2 / eq) * horizon_days).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

    cand_var = cov_matrix[(sym, sym)]

    def _var_with_size(cand_sz: Decimal) -> Decimal:
        return port_var_before + (cand_sz * cand_sz * cand_var) + (_TWO * cand_sz * cand_book_cov)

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


def _to_finite_decimal(val: Any, *, default: Decimal = _ZERO) -> Decimal:
    if isinstance(val, Decimal):
        return val if val.is_finite() else default
    if val is None or isinstance(val, bool):
        return default
    try:
        parsed = Decimal(str(val).strip())
        return parsed if parsed.is_finite() else default
    except Exception:
        return default


def _parse_iso_dt_utc(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


@dataclass(frozen=True)
class MmhpWashBurstResult:
    """Online zero-return wash-burst & Hawkes self-excitation diagnostic (`arXiv:2502.04027v1`)."""

    status: str  # "evaluated" | "insufficient_trades" | "insufficient_span"
    sample_trades: int
    window_sec: Decimal
    zero_return_ratio: Decimal
    burst_intensity_ratio: Decimal
    peak_hawkes_r: Decimal
    net_return_bps: Decimal
    price_efficiency: Decimal
    wash_burst_score: Decimal
    is_elevated: bool
    is_wash_burst: bool

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "sample_trades": self.sample_trades,
            "window_sec": str(self.window_sec),
            "zero_return_ratio": str(self.zero_return_ratio),
            "burst_intensity_ratio": str(self.burst_intensity_ratio),
            "peak_hawkes_r": str(self.peak_hawkes_r),
            "net_return_bps": str(self.net_return_bps),
            "price_efficiency": str(self.price_efficiency),
            "wash_burst_score": str(self.wash_burst_score),
            "is_elevated": self.is_elevated,
            "is_wash_burst": self.is_wash_burst,
        }


def compute_mmhp_washburst_score(
    trades: Sequence[Mapping[str, Any]],
    *,
    min_trades: int = 20,
    min_span_sec: int = 60,
    hawkes_beta_per_sec: Decimal = Decimal("0.20"),
    burst_window_sec: int = 10,
    dampen_score_threshold: Decimal = Decimal("50.0"),
    veto_score_threshold: Decimal = Decimal("70.0"),
) -> MmhpWashBurstResult:
    """Detect zero-return trade bursts & high-intensity low-displacement anomalies strictly in Decimal.

    Grounded in Fabre & Muni Toke (`arXiv:2502.04027v1` Sec. 4.2.2: zero-return trade clustering) and
    El Karmi (`arXiv:2510.08085v1` Prop. 5.2: O(n) recursive exponential Hawkes accumulator).
    Fails open (`insufficient_trades` / `insufficient_span`) when fewer than `min_trades` trades exist
    or the observed time span is shorter than `min_span_sec` (prevents short warmup / high-throughput
    windows from fabricating inflated burst ratios).
    """
    clean: list[tuple[int, int, Decimal, Decimal]] = []
    for idx, tr in enumerate(trades):
        px = _to_finite_decimal(tr.get("px"), default=_ZERO)
        sz = _to_finite_decimal(tr.get("sz"), default=_ZERO)
        raw_ts = tr.get("ts_ms") if tr.get("ts_ms") is not None else tr.get("time")
        try:
            ts_ms = int(raw_ts) if raw_ts is not None else 0
        except (TypeError, ValueError):
            ts_ms = 0
        if px <= _ZERO or sz <= _ZERO or ts_ms <= 0:
            continue
        raw_tid = tr.get("tid")
        try:
            tid_key = int(raw_tid) if raw_tid is not None else idx
        except (TypeError, ValueError):
            tid_key = idx
        clean.append((ts_ms, tid_key, px, sz))

    if len(clean) < max(5, int(min_trades)):
        return MmhpWashBurstResult(
            status="insufficient_trades",
            sample_trades=len(clean),
            window_sec=Decimal("0.0"),
            zero_return_ratio=Decimal("0.0000"),
            burst_intensity_ratio=Decimal("0.00"),
            peak_hawkes_r=Decimal("0.00"),
            net_return_bps=Decimal("0.00"),
            price_efficiency=Decimal("1.0000"),
            wash_burst_score=Decimal("0.0"),
            is_elevated=False,
            is_wash_burst=False,
        )

    clean.sort(key=lambda row: (row[0], row[1]))
    n = len(clean)
    span_ms = max(0, clean[-1][0] - clean[0][0])
    span_sec_raw = min(Decimal("864000"), Decimal(span_ms) / Decimal("1000"))
    span_sec = span_sec_raw.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
    req_span_sec = Decimal(max(1, int(min_span_sec)))
    if span_sec_raw < req_span_sec:
        return MmhpWashBurstResult(
            status="insufficient_span",
            sample_trades=n,
            window_sec=span_sec,
            zero_return_ratio=Decimal("0.0000"),
            burst_intensity_ratio=Decimal("0.00"),
            peak_hawkes_r=Decimal("0.00"),
            net_return_bps=Decimal("0.00"),
            price_efficiency=Decimal("1.0000"),
            wash_burst_score=Decimal("0.0"),
            is_elevated=False,
            is_wash_burst=False,
        )
    eff_baseline_sec = span_sec_raw

    # 1. Zero-price-return clustering + price-path efficiency
    zero_ret_count = 0
    zero_ret_times_ms: list[int] = []
    path_abs = _ZERO
    for i in range(1, n):
        d_px = abs(clean[i][2] - clean[i - 1][2])
        path_abs += d_px
        if d_px == _ZERO:
            zero_ret_count += 1
            zero_ret_times_ms.append(clean[i][0])

    zero_ret_ratio = Decimal(zero_ret_count) / Decimal(n - 1)
    net_abs = abs(clean[-1][2] - clean[0][2])
    net_ret_bps = min(Decimal("999999.99"), ((net_abs / clean[0][2]) * Decimal("10000"))) if clean[0][2] > _ZERO else _ZERO
    price_eff = (net_abs / path_abs) if path_abs > _ZERO else _ZERO

    # 2. Short sliding-window burst arrival ratio (max events in burst_window_sec vs baseline rate)
    burst_ms = max(1, int(burst_window_sec)) * 1000
    left = 0
    max_burst_cnt = 1
    for right in range(n):
        while clean[right][0] - clean[left][0] > burst_ms:
            left += 1
        cnt = right - left + 1
        if cnt > max_burst_cnt:
            max_burst_cnt = cnt
    short_rate = Decimal(max_burst_cnt) / Decimal(max(1, int(burst_window_sec)))
    base_rate = Decimal(n) / eff_baseline_sec
    burst_ratio = min(Decimal("50.00"), (short_rate / base_rate) if base_rate > _ZERO else _ONE)

    # 3. Recursive O(n) exponential Hawkes self-excitation intensity on zero-return trades
    beta = max(Decimal("0.01"), min(Decimal("5.00"), hawkes_beta_per_sec))
    hawkes_r = _ZERO
    peak_hawkes_r = _ZERO
    for k in range(1, len(zero_ret_times_ms)):
        dt_sec = max(_ZERO, Decimal(zero_ret_times_ms[k] - zero_ret_times_ms[k - 1]) / Decimal("1000"))
        exp_arg = -(beta * dt_sec)
        decay = _ZERO if exp_arg < Decimal("-40") else exp_arg.exp()
        hawkes_r = decay * (_ONE + hawkes_r)
        if hawkes_r > peak_hawkes_r:
            peak_hawkes_r = hawkes_r

    # 4. Composite 0-100 Wash-Burst score with calm-market safeguard
    def _ramp(val: Decimal, lo: Decimal, hi: Decimal, max_pts: Decimal) -> Decimal:
        if val <= lo:
            return _ZERO
        if val >= hi:
            return max_pts
        return ((val - lo) / (hi - lo)) * max_pts

    zero_pts = _ramp(zero_ret_ratio, Decimal("0.35"), Decimal("0.85"), Decimal("40"))
    burst_pts = _ramp(burst_ratio, Decimal("1.50"), Decimal("6.00"), Decimal("25")) + _ramp(
        peak_hawkes_r, Decimal("3.00"), Decimal("15.00"), Decimal("10")
    )
    stagnation_pts = _ramp(Decimal("35") - net_ret_bps, _ZERO, Decimal("30"), Decimal("15")) + _ramp(
        Decimal("0.55") - price_eff, _ZERO, Decimal("0.40"), Decimal("10")
    )
    raw_score = min(Decimal("100.0"), zero_pts + burst_pts + stagnation_pts)

    # Hard safeguard: require BOTH elevated zero-return clustering AND true burst arrival before flagging >= 50
    if zero_ret_ratio < Decimal("0.45") or burst_ratio < Decimal("2.00"):
        raw_score = min(raw_score, Decimal("45.0"))

    score_q = raw_score.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
    return MmhpWashBurstResult(
        status="evaluated",
        sample_trades=n,
        window_sec=span_sec,
        zero_return_ratio=zero_ret_ratio.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        burst_intensity_ratio=burst_ratio.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN),
        peak_hawkes_r=peak_hawkes_r.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN),
        net_return_bps=net_ret_bps.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN),
        price_efficiency=price_eff.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        wash_burst_score=score_q,
        is_elevated=score_q >= dampen_score_threshold,
        is_wash_burst=score_q >= veto_score_threshold,
    )


@dataclass(frozen=True)
class GlftLiquidityResult:
    """GLFT liquidity-scaled exposure cap & adverse-selection L2 slippage estimate (`arXiv:1105.3115v5`)."""

    size_usd: Decimal
    vetoed: bool
    veto_reason: str | None
    est_slippage_bps: Decimal
    depth_factor: Decimal
    vol_factor: Decimal
    l2_verified: bool


def compute_glft_liquidity_cap(
    *,
    base_size_usd: Decimal,
    depth_2pct_usd: Decimal | None,
    day_volume_usd: Decimal | None,
    sigma_daily: Decimal,
    min_size_usd: Decimal = Decimal("350.00"),
    max_size_usd: Decimal = Decimal("1400.00"),
    ref_depth_usd: Decimal = Decimal("500000"),
    ref_vol_daily: Decimal = Decimal("0.045"),
    min_depth_veto_usd: Decimal = Decimal("150000"),
    max_slippage_bps: Decimal = Decimal("20.0"),
) -> GlftLiquidityResult:
    """Scale position notional by GLFT sqrt(k*A)/sigma & gate adverse L2 taker slippage strictly in Decimal."""
    base_clean = _to_finite_decimal(base_size_usd, default=Decimal("1000.00"))
    base = max(Decimal("100.00"), base_clean)
    min_sz = max(Decimal("1.00"), _to_finite_decimal(min_size_usd, default=Decimal("350.00")))
    max_sz = max(min_sz, _to_finite_decimal(max_size_usd, default=Decimal("1400.00")))
    ref_depth = max(Decimal("1"), _to_finite_decimal(ref_depth_usd, default=Decimal("500000")))
    ref_vol = max(Decimal("0.005"), _to_finite_decimal(ref_vol_daily, default=Decimal("0.045")))
    min_depth_floor = max(_ZERO, _to_finite_decimal(min_depth_veto_usd, default=Decimal("150000")))
    slip_cap = max(Decimal("1.0"), _to_finite_decimal(max_slippage_bps, default=Decimal("20.0")))

    sigma_clean = _to_finite_decimal(sigma_daily, default=Decimal("0.055"))
    sigma = max(Decimal("0.015"), min(Decimal("0.25"), sigma_clean if sigma_clean > _ZERO else Decimal("0.055")))
    vol_factor = max(Decimal("0.55"), min(Decimal("1.40"), ref_vol / sigma))

    depth_clean = _to_finite_decimal(depth_2pct_usd, default=_ZERO) if depth_2pct_usd is not None else _ZERO
    day_vol_clean = _to_finite_decimal(day_volume_usd, default=_ZERO) if day_volume_usd is not None else _ZERO

    if depth_clean > _ZERO:
        if depth_clean < min_depth_floor:
            raw_slip = min(Decimal("99999.99"), (min_sz * Decimal("400")) / depth_clean)
            est_slip = raw_slip.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
            return GlftLiquidityResult(
                size_usd=Decimal("0.00"),
                vetoed=True,
                veto_reason="depth_below_glft_floor",
                est_slippage_bps=est_slip,
                depth_factor=Decimal("0.0000"),
                vol_factor=vol_factor.quantize(_Q4, rounding=ROUND_HALF_EVEN),
                l2_verified=True,
            )
        depth_ratio = depth_clean / ref_depth
        depth_factor = max(Decimal("0.50"), min(Decimal("1.50"), depth_ratio.sqrt()))
        raw_sz = base * depth_factor * vol_factor
        sized = max(min_sz, min(max_sz, raw_sz)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        # One-sided L2 depth ≈ depth_2pct_usd / 2 over a 200 bps band -> linear impact ≈ 400 * size / depth_2pct_usd bps
        raw_slip = min(Decimal("99999.99"), (sized * Decimal("400")) / depth_clean)
        est_slip = raw_slip.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        if _ZERO < day_vol_clean < Decimal("5000000"):
            est_slip = min(Decimal("99999.99"), est_slip + Decimal("4.00")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_EVEN
            )
        if est_slip > slip_cap:
            return GlftLiquidityResult(
                size_usd=Decimal("0.00"),
                vetoed=True,
                veto_reason="glft_slippage_exceeds_cap",
                est_slippage_bps=est_slip,
                depth_factor=depth_factor.quantize(_Q4, rounding=ROUND_HALF_EVEN),
                vol_factor=vol_factor.quantize(_Q4, rounding=ROUND_HALF_EVEN),
                l2_verified=True,
            )
        return GlftLiquidityResult(
            size_usd=sized,
            vetoed=False,
            veto_reason=None,
            est_slippage_bps=est_slip,
            depth_factor=depth_factor.quantize(_Q4, rounding=ROUND_HALF_EVEN),
            vol_factor=vol_factor.quantize(_Q4, rounding=ROUND_HALF_EVEN),
            l2_verified=True,
        )

    # Fallback when L2 depth was not probed: scale conservatively via 24h volume proxy A, honoring [min_sz, min(base, max_sz)]
    if day_vol_clean > _ZERO:
        vol_depth_proxy = (day_vol_clean / Decimal("25000000")).sqrt()
        depth_factor = max(Decimal("0.55"), min(_ONE, vol_depth_proxy))
    else:
        depth_factor = Decimal("0.75")
    fb_upper = max(min_sz, min(base, max_sz))
    sized = max(min_sz, min(fb_upper, base * depth_factor * vol_factor)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_EVEN
    )
    return GlftLiquidityResult(
        size_usd=sized,
        vetoed=False,
        veto_reason=None,
        est_slippage_bps=Decimal("5.00"),
        depth_factor=depth_factor.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        vol_factor=vol_factor.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        l2_verified=False,
    )


@dataclass(frozen=True)
class FodraDriftExitResult:
    """Fodra–Labadie causal drift-tilted asymmetric stop/TP1/TP2 exit levels (`arXiv:1206.4810v1`)."""

    stop_price_usd: Decimal
    tp1_price_usd: Decimal
    target_price_usd: Decimal
    drift_tilt: Decimal
    stop_r_mult: Decimal
    tp1_r_mult: Decimal
    tp2_r_mult: Decimal


def compute_fodra_drift_exit_levels(
    *,
    direction: str,
    entry_price_usd: Decimal,
    base_stop_px: Decimal,
    trend_state: str | None = None,
    slope_12h_pct: Decimal | None = None,
    whale_flow_delta_pts: Decimal | None = None,
    btc_regime: str = "CHOP_NEUTRAL",
) -> FodraDriftExitResult:
    """Shift reservation-target R multiples asymmetrically by causal directional drift (`arXiv:1206.4810v1`).

    Aligned drift widens TP1/TP2 to let winners run; opposing drift tightens TP1/TP2 and slightly trims stop width
    (never widening stop beyond base 1.0R).
    """
    norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
    dir_sign = Decimal("-1") if norm_dir == "SHORT" else _ONE
    base_risk = abs(entry_price_usd - base_stop_px)
    if base_risk <= _ZERO:
        base_risk = entry_price_usd * Decimal("0.06")

    trend_norm = str(trend_state or "NEUTRAL").strip().upper()
    trend_raw_map = {
        "STRONG_UPTREND": Decimal("0.50"),
        "UPTREND": Decimal("0.25"),
        "NEUTRAL": _ZERO,
        "DOWNTREND": Decimal("-0.25"),
        "STRONG_DOWNTREND": Decimal("-0.50"),
    }
    tilt = trend_raw_map.get(trend_norm, _ZERO) * dir_sign

    if slope_12h_pct is not None and slope_12h_pct.is_finite():
        signed_slope = (slope_12h_pct * dir_sign) / Decimal("6.0")
        tilt += max(Decimal("-0.30"), min(Decimal("0.30"), signed_slope))

    if whale_flow_delta_pts is not None and whale_flow_delta_pts.is_finite():
        if whale_flow_delta_pts >= Decimal("6.0"):
            tilt += Decimal("0.20")
        elif whale_flow_delta_pts <= Decimal("-6.0"):
            tilt -= Decimal("0.20")

    reg = str(btc_regime or "CHOP_NEUTRAL").strip().upper()
    if (reg == "RISK_ON_BULL" and norm_dir == "LONG") or (reg == "RISK_OFF_BEAR" and norm_dir == "SHORT"):
        tilt += Decimal("0.10")
    elif (reg == "RISK_ON_BULL" and norm_dir == "SHORT") or (reg == "RISK_OFF_BEAR" and norm_dir == "LONG"):
        tilt -= Decimal("0.10")

    drift_tilt = max(Decimal("-1.00"), min(Decimal("1.00"), tilt)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    # Never widen stop past 1.0R; trim up to 12% on counter-trend fades
    stop_mult = (_ONE + (min(_ZERO, drift_tilt) * Decimal("0.12"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    tp1_mult = (_ONE + (drift_tilt * Decimal("0.15"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    tp2_mult = (Decimal("2.20") + (drift_tilt * Decimal("0.60"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

    stop_dist = base_risk * stop_mult
    tp1_dist = base_risk * tp1_mult
    tp2_dist = base_risk * tp2_mult

    if norm_dir == "SHORT":
        stop_px = entry_price_usd + stop_dist
        tp1_px = max(entry_price_usd * Decimal("0.15"), entry_price_usd - tp1_dist)
        tp2_px = max(entry_price_usd * Decimal("0.08"), entry_price_usd - tp2_dist)
        if tp2_px >= tp1_px:
            tp2_px = max(entry_price_usd * Decimal("0.05"), tp1_px * Decimal("0.92"))
    else:
        stop_px = max(entry_price_usd * Decimal("0.05"), entry_price_usd - stop_dist)
        tp1_px = entry_price_usd + tp1_dist
        tp2_px = entry_price_usd + tp2_dist
        if tp2_px <= tp1_px:
            tp2_px = tp1_px * Decimal("1.08")

    return FodraDriftExitResult(
        stop_price_usd=stop_px,
        tp1_price_usd=tp1_px,
        target_price_usd=tp2_px,
        drift_tilt=drift_tilt,
        stop_r_mult=stop_mult,
        tp1_r_mult=tp1_mult,
        tp2_r_mult=tp2_mult,
    )


@dataclass(frozen=True)
class AmsaAllocationDecision:
    """Statistically gated 3-environment AMSA regime meta-allocation decision (`arXiv:2204.13265`)."""

    gate_status: str  # "WARMUP_NEUTRAL" | "ACTIVE_INSUFFICIENT_LEG_N" | "ACTIVE_ALLOCATING"
    leg_action: str  # "NEUTRAL" | "PROMOTED" | "REDUCED" | "BENCHED"
    scope: str  # "warmup" | "regime_specific" | "engine_direction_global"
    soak_days: int
    min_soak_days: int
    sample_n: int
    win_rate_pct: Decimal | None
    mean_return_pct: Decimal | None
    excess_vs_btc_pct: Decimal | None
    size_multiplier: Decimal
    score_adj_pts: Decimal


def compute_amsa_regime_allocation(
    *,
    engine: str,
    direction: str,
    btc_regime: str,
    soak_days: int,
    closed_reference_trades: Sequence[Mapping[str, Any]],
    btc_regime_benchmark_avg_pct: Decimal = _ZERO,
    min_soak_days: int = 30,
    min_leg_trades: int = 12,
    bench_win_rate_pct: Decimal = Decimal("40.0"),
    bench_avg_return_pct: Decimal = Decimal("-0.50"),
    as_of_utc: datetime | None = None,
) -> AmsaAllocationDecision:
    """Evaluate AMSA 3-env leg allocation strictly from causal past closed Arena trades (`arXiv:2204.13265`).

    Enforces a hard `soak_days >= min_soak_days` (default 30d) warmup guardrail so the meta-allocator
    never overfits or whipsaws during early soak.
    """
    soak = max(0, int(soak_days))
    req_soak = max(1, int(min_soak_days))
    req_n = max(3, int(min_leg_trades))

    if soak < req_soak:
        return AmsaAllocationDecision(
            gate_status="WARMUP_NEUTRAL",
            leg_action="NEUTRAL",
            scope="warmup",
            soak_days=soak,
            min_soak_days=req_soak,
            sample_n=0,
            win_rate_pct=None,
            mean_return_pct=None,
            excess_vs_btc_pct=None,
            size_multiplier=Decimal("1.00"),
            score_adj_pts=Decimal("0.0"),
        )

    norm_eng = engine.strip().lower()
    norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
    norm_reg = btc_regime.strip().upper() or "CHOP_NEUTRAL"
    ref_cutoff = as_of_utc.astimezone(timezone.utc) if as_of_utc is not None else None

    regime_rets: list[Decimal] = []
    global_rets: list[Decimal] = []
    for tr in closed_reference_trades:
        if str(tr.get("status") or "CLOSED").upper() != "CLOSED":
            continue
        if ref_cutoff is not None:
            closed_dt = _parse_iso_dt_utc(tr.get("closed_at_utc"))
            if closed_dt is None or closed_dt >= ref_cutoff:
                continue  # Strict Gate V5.1 causal boundary (zero lookahead)
        tr_eng = str(tr.get("primary_engine") or "").strip().lower()
        tr_dir = "SHORT" if "SHORT" in str(tr.get("direction") or "").upper() else "LONG"
        if tr_eng != norm_eng or tr_dir != norm_dir:
            continue
        ret_pct = _to_finite_decimal(tr.get("realized_pnl_pct"), default=Decimal("NaN"))
        if not ret_pct.is_finite():
            continue
        global_rets.append(ret_pct)
        tr_reg = str(tr.get("btc_regime_at_entry") or "CHOP_NEUTRAL").strip().upper()
        if tr_reg == norm_reg:
            regime_rets.append(ret_pct)

    if len(regime_rets) >= req_n:
        sample = regime_rets
        scope = "regime_specific"
    elif len(global_rets) >= req_n:
        sample = global_rets
        scope = "engine_direction_global"
    else:
        return AmsaAllocationDecision(
            gate_status="ACTIVE_INSUFFICIENT_LEG_N",
            leg_action="NEUTRAL",
            scope="engine_direction_global",
            soak_days=soak,
            min_soak_days=req_soak,
            sample_n=len(global_rets),
            win_rate_pct=None,
            mean_return_pct=None,
            excess_vs_btc_pct=None,
            size_multiplier=Decimal("1.00"),
            score_adj_pts=Decimal("0.0"),
        )

    n = len(sample)
    wins = sum(1 for r in sample if r > _ZERO)
    wr_pct = ((Decimal(wins) / Decimal(n)) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
    mean_ret = (sum(sample, _ZERO) / Decimal(n)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    std_ret = _sample_std_decimal(sample)
    btc_bench = _to_finite_decimal(btc_regime_benchmark_avg_pct, default=_ZERO)
    excess_btc = (mean_ret - btc_bench).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

    if mean_ret <= bench_avg_return_pct and wr_pct < bench_win_rate_pct and excess_btc < _ZERO:
        return AmsaAllocationDecision(
            gate_status="ACTIVE_ALLOCATING",
            leg_action="BENCHED",
            scope=scope,
            soak_days=soak,
            min_soak_days=req_soak,
            sample_n=n,
            win_rate_pct=wr_pct,
            mean_return_pct=mean_ret,
            excess_vs_btc_pct=excess_btc,
            size_multiplier=Decimal("0.00"),
            score_adj_pts=Decimal("0.0"),
        )

    if mean_ret > Decimal("0.50") and excess_btc > _ZERO and wr_pct >= Decimal("50.0"):
        denom = max(Decimal("1.50"), std_ret)
        z_score = mean_ret / denom
        mult = max(Decimal("1.05"), min(Decimal("1.45"), _ONE + (z_score * Decimal("0.30")))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_EVEN
        )
        return AmsaAllocationDecision(
            gate_status="ACTIVE_ALLOCATING",
            leg_action="PROMOTED",
            scope=scope,
            soak_days=soak,
            min_soak_days=req_soak,
            sample_n=n,
            win_rate_pct=wr_pct,
            mean_return_pct=mean_ret,
            excess_vs_btc_pct=excess_btc,
            size_multiplier=mult,
            score_adj_pts=Decimal("3.0"),
        )

    if mean_ret < _ZERO:
        return AmsaAllocationDecision(
            gate_status="ACTIVE_ALLOCATING",
            leg_action="REDUCED",
            scope=scope,
            soak_days=soak,
            min_soak_days=req_soak,
            sample_n=n,
            win_rate_pct=wr_pct,
            mean_return_pct=mean_ret,
            excess_vs_btc_pct=excess_btc,
            size_multiplier=Decimal("0.70"),
            score_adj_pts=Decimal("-3.0"),
        )

    return AmsaAllocationDecision(
        gate_status="ACTIVE_ALLOCATING",
        leg_action="NEUTRAL",
        scope=scope,
        soak_days=soak,
        min_soak_days=req_soak,
        sample_n=n,
        win_rate_pct=wr_pct,
        mean_return_pct=mean_ret,
        excess_vs_btc_pct=excess_btc,
        size_multiplier=Decimal("1.00"),
        score_adj_pts=Decimal("0.0"),
    )
