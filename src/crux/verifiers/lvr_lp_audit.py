"""Deterministic DeFi AMM Loss-Versus-Rebalancing (LVR) & Net-LP-Yield Verifier (CRUX-47).

Implements exact closed-form pure-Decimal math from the LVR paper trilogy on 100% `$0` feeds:
- Milionis, Moallemi, Roughgarden, Zhang (`arXiv:2208.06046v6`): CPMM baseline `LVR_0 = sigma^2 / 8`
  and concentrated liquidity range amplification `m(rho) = 1 / (1 - rho^(-1/2))`.
- Milionis, Moallemi, Roughgarden (`arXiv:2305.14604v3`, Theorem 5, Corollary 5, Theorem 9):
  exact fee-tier (`gamma`), discrete Poisson block-time (`Delta t = 1/lambda`), and fixed gas threshold
  (`delta`) decomposition into external arbitrageur profits (`ARB`), external gas/validator leakage (`GAS`),
  and arbitrageur trading fees recaptured by LPs (`FEE_arb`), obeying `LVR^gamma = ARB + GAS + FEE_arb`.
- Singh et al. (`arXiv:2508.02971v1`, Theorem 7): closed-form expected first-exit time `tau_bar` and
  break-even fee APR for a concentrated-liquidity range `[S_l, S_u]` around spot.

Hard Invariants:
- 100% `decimal.Decimal` arithmetic (ZERO `float(...)` calls — enforced by `test_static_invariants.py`).
- Universal Gate D2: emits SHA-256 hashed `EvidenceReceipt` with replay command and truthful upstream
  fetch timestamp (`freshness_ttl_sec=21600`), strictly evaluates observed real `apyBase` trading fees
  (NEVER counting inflationary `apyReward` emissions or coercing missing `apyBase` to zero), and fails
  closed (`UNVERIFIED`, zero discrepancies) whenever required fee or realized volatility evidence is missing.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import weakref
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any

from ..opportunities.charts import fetch_asset_mini_chart
from ..proxy.clients.transport import proxy_aware_get
from ..registry import ProtocolEntry
from ..schemas.discrepancy import DiscrepancyRecord, DiscrepancySeverity, DiscrepancyStatus
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus

_SCRIPT_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest() if Path(__file__).exists() else "0" * 64

_ZERO = Decimal("0")
_ONE = Decimal("1")
_TWO = Decimal("2")
_FOUR = Decimal("4")
_EIGHT = Decimal("8")
_HUNDRED = Decimal("100")
_BPS_DIV = Decimal("10000")
_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")
_SEC_PER_YEAR = Decimal("31536000")  # 365 * 86400
_HOURS_PER_YEAR = Decimal("8760")  # 365 * 24
_DAYS_PER_YEAR = Decimal("365")

# Minimum pool TVL to avoid dust/abandoned pools distorting TVL-weighted protocol LVR
MIN_AUDIT_POOL_TVL_USD = Decimal("100000")
MAX_AUDITED_POOLS = 10
DEFAULT_CI_BAND_HALF_WIDTH_PCT = Decimal("15.0")
DEFAULT_RISK_FREE_RATE = Decimal("0.04")
LVR_BLEEDING_THRESHOLD_PCT = Decimal("-2.00")

# Receipt freshness TTL aligned with the 6-hour pools cache cadence
LVR_RECEIPT_FRESHNESS_TTL_SEC = 21600

# Protocol categories expected to operate multi-asset AMM/LP pools
LP_AUDIT_CATEGORIES: frozenset[str] = frozenset({"dex", "yield", "perp_dex", "dex_aggregator"})

# Mean interblock times Delta_t (seconds) per chain
CHAIN_BLOCK_TIME_SEC: dict[str, Decimal] = {
    "ethereum": Decimal("12.0"),
    "arbitrum": Decimal("0.25"),
    "base": Decimal("2.0"),
    "optimism": Decimal("2.0"),
    "solana": Decimal("0.40"),
    "polygon": Decimal("2.0"),
    "bsc": Decimal("3.0"),
    "avalanche": Decimal("2.0"),
    "hyperevm": Decimal("2.0"),
    "hyperliquid": Decimal("2.0"),
    "gnosis": Decimal("5.0"),
    "sonic": Decimal("1.0"),
    "fantom": Decimal("1.0"),
    "linea": Decimal("2.0"),
    "scroll": Decimal("2.0"),
    "zksync era": Decimal("2.0"),
    "blast": Decimal("2.0"),
    "mantle": Decimal("2.0"),
    "unichain": Decimal("1.0"),
    "sui": Decimal("0.50"),
    "aptos": Decimal("0.50"),
}

# Fixed gas mispricing threshold delta (in log-price fraction, calibrated per Milionis et al. Section K:
# Ethereum mainnet ~9 bps = 0.0009, L2 rollups ~1 bp = 0.0001, Solana ~0.5 bp = 0.00005).
CHAIN_GAS_DELTA_FRAC: dict[str, Decimal] = {
    "ethereum": Decimal("0.0009"),
    "arbitrum": Decimal("0.0001"),
    "base": Decimal("0.0001"),
    "optimism": Decimal("0.0001"),
    "solana": Decimal("0.00005"),
    "polygon": Decimal("0.00015"),
    "bsc": Decimal("0.0002"),
    "avalanche": Decimal("0.0002"),
    "hyperevm": Decimal("0.0001"),
    "hyperliquid": Decimal("0.0001"),
    "unichain": Decimal("0.0001"),
    "sui": Decimal("0.00005"),
    "aptos": Decimal("0.00005"),
}

_CHAIN_ID_TO_NAME: dict[str, str] = {
    "eip155:1": "ethereum",
    "eip155:42161": "arbitrum",
    "eip155:10": "optimism",
    "eip155:8453": "base",
    "eip155:137": "polygon",
    "solana:mainnet-beta": "solana",
    "hyperliquid:l1": "hyperliquid",
}

# Explicit DefiLlama yields `project` families (fail-closed, zero fuzzy substring guessing)
_DEFILLAMA_PROJECT_FAMILIES: dict[str, frozenset[str]] = {
    "uniswap": frozenset({"uniswap-v3", "uniswap-v2", "uniswap-v4", "uniswap"}),
    "aerodrome": frozenset({"aerodrome-slipstream", "aerodrome-v1", "aerodrome"}),
    "curve-dex": frozenset({"curve-dex"}),
    "balancer": frozenset({"balancer-v2", "balancer-v3", "balancer"}),
    "raydium": frozenset({"raydium-amm", "raydium-clmm", "raydium"}),
    "orca": frozenset({"orca-dex", "orca"}),
    "sushiswap": frozenset({"sushiswap", "sushiswap-v3"}),
    "pendle": frozenset({"pendle-v2", "pendle"}),
    "gmx": frozenset({"gmx-evm", "gmx-solana", "gmx-v2-perps", "gmx-v1", "gmx"}),
    "jupiter": frozenset({"jupiter-perpetual-exchange", "jupiter"}),
    "kamino": frozenset({"kamino-liquidity", "kamino"}),
    "fluid": frozenset({"fluid-dex", "fluid"}),
    "pancakeswap": frozenset({"pancakeswap-amm-v3", "pancakeswap-amm", "pancakeswap"}),
    "velodrome": frozenset({"velodrome-v2", "velodrome-slipstream", "velodrome"}),
    "camelot": frozenset({"camelot-v3", "camelot-v2", "camelot"}),
    "meteora": frozenset({"meteora-dlmm", "meteora-pools", "meteora"}),
}

_CLMM_PROJECT_MARKERS = ("-v3", "-v4", "clmm", "slipstream", "orca", "dlmm", "whirlpool", "concentrated")

_USD_STABLE_TOKENS: frozenset[str] = frozenset({
    "USDC", "USDT", "DAI", "USDS", "USDE", "SUSDE", "FRAX", "LUSD", "CRVUSD", "GHO",
    "PYUSD", "TUSD", "FDUSD", "USDBC", "USDC.E", "USDT.E", "USDCE", "EURC", "SDAI", "SFRAX",
    "DOLA", "MIM", "USD0", "RLUSD", "USDG", "USR", "AUSD",
})
_ETH_CORR_TOKENS: frozenset[str] = frozenset({
    "ETH", "WETH", "STETH", "WSTETH", "CBETH", "RETH", "WEETH", "EZETH", "RSETH", "FRXETH",
    "SFRXETH", "METH", "OETH", "SWETH", "ETHX", "OSETH", "ANKRETH", "PETH",
})
_BTC_CORR_TOKENS: frozenset[str] = frozenset({
    "BTC", "WBTC", "CBBTC", "TBTC", "LBTC", "SOLVBTC", "EBTC", "FBTC", "BTCB", "RENBTC", "SBTC",
    "WBTC.B", "BTC.B",
})
_SOL_CORR_TOKENS: frozenset[str] = frozenset({
    "SOL", "WSOL", "JITOSOL", "MSOL", "BSOL", "JUPSOL", "INF", "BNSOL", "DSOL", "HSOL",
})

_FEE_META_RE = re.compile(r"(?<!\d)(\d+(?:\.\d+)?)\s*%", re.IGNORECASE)
_FEE_BPS_RE = re.compile(r"(?<!\d)(\d+(?:\.\d+)?)\s*bps?\b", re.IGNORECASE)

# Process-level 6h monotonic TTL cache for slimmed `yields.llama.fi/pools` rows (~2-3 MB) + fetch UTC + SHA-256
_POOLS_CACHE_TTL_NS = LVR_RECEIPT_FRESHNESS_TTL_SEC * 1_000_000_000
_POOLS_CACHE: tuple[int, datetime, str, tuple[dict[str, Any], ...]] | None = None
_POOLS_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _parse_optional_dec(raw: Any) -> Decimal | None:
    """Parse finite Decimal strictly; reject None, empty string, bool, NaN, Inf, or malformed text."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = Decimal(text)
        return val if val.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _to_dec(raw: Any, default: Decimal = _ZERO) -> Decimal:
    parsed = _parse_optional_dec(raw)
    return parsed if parsed is not None else default


def _get_pools_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _POOLS_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _POOLS_LOCKS[loop] = lock
    return lock


def clear_lvr_pools_cache() -> None:
    """Clear the in-memory DefiLlama yields cache (used in tests and forced refreshes)."""
    global _POOLS_CACHE
    _POOLS_CACHE = None


@dataclass(frozen=True)
class MilionisLvrResult:
    """Exact pure-Decimal LVR decomposition per Milionis et al. (`arXiv:2208.06046v6` + `arXiv:2305.14604v3`)."""

    sigma_ann: Decimal
    block_time_sec: Decimal
    fee_tier_bps: Decimal
    gas_delta_bps: Decimal
    concentration_mult: Decimal
    p_trade: Decimal
    frictionless_lvr_apr_pct: Decimal
    arb_profit_apr_pct: Decimal
    gas_leakage_apr_pct: Decimal
    adjusted_lvr_apr_pct: Decimal  # External adverse-selection loss = ARB + GAS (scales with Delta_t & fee)
    arb_fee_recapture_apr_pct: Decimal  # LVR portion recaptured by LPs as arbitrageur swap fees
    total_lvr_apr_pct: Decimal  # Theorem 9 total LVR^gamma = ARB + GAS + FEE_arb


@dataclass(frozen=True)
class SinghCiRangeResult:
    """Exact pure-Decimal CI-option range metrics per Singh et al. (`arXiv:2508.02971v1`, Theorem 7)."""

    band_half_width_pct: Decimal
    lower_mult: Decimal
    upper_mult: Decimal
    concentration_mult: Decimal
    ci_breakeven_fee_apr_pct: Decimal
    ci_adjusted_leakage_apr_pct: Decimal
    ci_expected_exit_days: Decimal


def compute_milionis_lvr_components(
    *,
    sigma_ann: Decimal,
    block_time_sec: Decimal,
    fee_tier_frac: Decimal,
    gas_delta_frac: Decimal = Decimal("0"),
    concentration_mult: Decimal = _ONE,
) -> MilionisLvrResult:
    """Compute exact Corollary 5 (`arXiv:2305.14604v3`, p. 31) LVR split in pure `Decimal`.

    For a constant-product invariant with log-fee `gamma = -ln(1 - fee)`, Poisson block rate
    `lambda = 31536000 / block_time_sec` (per year), annualized vol `sigma_ann`, gas threshold `delta`,
    and effective concentration multiplier `m >= 1`:
      - `P_trade = 1 / (1 + eta + 0.5 * eta^2 * (1 - (gamma / (gamma + delta))^2))`, `eta = theta * (gamma + delta)`
      - `ARB/V = (sigma^2 / 8) * P_trade * (e^(gamma/2) / (1 - sigma^2/(8*lambda))) * (cosh(delta/2) + 2*theta*sinh(delta/2))`
      - `GAS/V = lambda * P_trade * e^(gamma/2) * (cosh(delta/2) - 1)`
      - `FEE/V = lambda * P_trade * ((e^(gamma/2) - e^(-gamma/2)) / 2) * (1 - e^(-delta/2) / (1 + 1/(2*theta)))`
    """
    sig = max(Decimal("0.005"), min(Decimal("4.0"), _to_dec(sigma_ann, Decimal("0.65"))))
    dt = max(Decimal("0.05"), min(Decimal("3600"), _to_dec(block_time_sec, Decimal("12.0"))))
    fee_f = max(_ZERO, min(Decimal("0.10"), _to_dec(fee_tier_frac, Decimal("0.0030"))))
    delta = max(_ZERO, min(Decimal("0.05"), _to_dec(gas_delta_frac, _ZERO)))
    mult = max(_ONE, _to_dec(concentration_mult, _ONE))

    with localcontext() as ctx:
        ctx.prec = 50
        gamma = -(_ONE - fee_f).ln() if fee_f > _ZERO else _ZERO
        lam_yr = _SEC_PER_YEAR / dt
        lvr0 = (sig * sig) / _EIGHT
        theta = (_TWO * lam_yr).sqrt() / sig
        gamma_bar = gamma + delta

        if gamma_bar > _ZERO:
            eta = theta * gamma_bar
            ratio = gamma / gamma_bar
            denom_p = _ONE + eta + (eta * eta / _TWO) * (_ONE - ratio * ratio)
            p_trade = _ONE / denom_p
        else:
            p_trade = _ONE

        exp_g2 = (gamma / _TWO).exp()
        exp_mg2 = (-gamma / _TWO).exp()
        exp_d2 = (delta / _TWO).exp()
        exp_md2 = (-delta / _TWO).exp()
        cosh_d2 = (exp_d2 + exp_md2) / _TWO
        sinh_d2 = (exp_d2 - exp_md2) / _TWO
        # Cancellation-free `cosh(delta/2) - 1 = 2 * sinh(delta/4)^2`
        exp_d4 = (delta / _FOUR).exp()
        exp_md4 = (-delta / _FOUR).exp()
        sinh_d4 = (exp_d4 - exp_md4) / _TWO
        cosh_d2_minus_1 = _TWO * sinh_d4 * sinh_d4

        # With dt <= 3600s and sig <= 4.0, lvr0 / lam_yr <= 2 / 8760 ~= 0.00023 << 1
        block_denom = _ONE - (lvr0 / lam_yr)

        arb_rate = lvr0 * p_trade * (exp_g2 / block_denom) * (cosh_d2 + _TWO * theta * sinh_d2)
        gas_rate = lam_yr * p_trade * exp_g2 * cosh_d2_minus_1
        fee_rate = (
            lam_yr
            * p_trade
            * ((exp_g2 - exp_mg2) / _TWO)
            * (_ONE - exp_md2 / (_ONE + _ONE / (_TWO * theta)))
        )

        # Scale all rates consistently by effective pool concentration multiplier
        frict_pct = (lvr0 * mult * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        arb_pct = (arb_rate * mult * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        gas_pct = (gas_rate * mult * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        adj_pct = ((arb_rate + gas_rate) * mult * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        recap_pct = (fee_rate * mult * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
        total_pct = ((arb_rate + gas_rate + fee_rate) * mult * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)

    return MilionisLvrResult(
        sigma_ann=sig.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        block_time_sec=dt.quantize(_Q2, rounding=ROUND_HALF_EVEN),
        fee_tier_bps=(fee_f * _BPS_DIV).quantize(_Q2, rounding=ROUND_HALF_EVEN),
        gas_delta_bps=(delta * _BPS_DIV).quantize(_Q2, rounding=ROUND_HALF_EVEN),
        concentration_mult=mult.quantize(_Q2, rounding=ROUND_HALF_EVEN),
        p_trade=p_trade.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        frictionless_lvr_apr_pct=frict_pct,
        arb_profit_apr_pct=arb_pct,
        gas_leakage_apr_pct=gas_pct,
        adjusted_lvr_apr_pct=adj_pct,
        arb_fee_recapture_apr_pct=recap_pct,
        total_lvr_apr_pct=total_pct,
    )


def compute_singh_ci_range_metrics(
    *,
    sigma_ann: Decimal,
    block_time_sec: Decimal,
    fee_tier_frac: Decimal,
    gas_delta_frac: Decimal = Decimal("0"),
    band_half_width_pct: Decimal = DEFAULT_CI_BAND_HALF_WIDTH_PCT,
    risk_free_rate: Decimal = DEFAULT_RISK_FREE_RATE,
) -> SinghCiRangeResult:
    """Compute Singh et al. (`arXiv:2508.02971v1`, Theorem 7) expected exit time & concentrated break-even APR.

    Uses log-symmetric range `[S_0 / rho, S_0 * rho]` where `rho = 1 + band_half_width_pct / 100`.
    In-range capital/LVR amplification is `m(rho) = 1 / (1 - rho^(-1/2))`.
    On log-symmetric bounds `L = ln(rho)`, Theorem 7 reduces identically to the overflow-free formula
    `tau_bar = (L / a) * tanh((a * L) / sigma^2)` (with `L^2 / sigma^2` limit as `a -> 0`).
    """
    sig = max(Decimal("0.005"), min(Decimal("4.0"), _to_dec(sigma_ann, Decimal("0.65"))))
    w_pct = max(Decimal("1.0"), min(Decimal("90.0"), _to_dec(band_half_width_pct, DEFAULT_CI_BAND_HALF_WIDTH_PCT)))
    r = max(Decimal("-0.20"), min(Decimal("1.00"), _to_dec(risk_free_rate, DEFAULT_RISK_FREE_RATE)))

    with localcontext() as ctx:
        ctx.prec = 50
        rho = _ONE + (w_pct / _HUNDRED)
        sl = _ONE / rho
        su = rho
        log_half = rho.ln()

        # Exact Uni v3 in-range concentration factor m(rho) = 1 / (1 - 1/sqrt(rho))
        conc_mult = _ONE / (_ONE - (_ONE / rho.sqrt()))

        # Overflow-free symmetric Theorem 7 closed-form GBM mean first-exit time tau_bar (in years)
        sig2 = sig * sig
        a = r - (sig2 / _TWO)
        if abs(a) < Decimal("1e-9"):
            tau_yr = (log_half * log_half) / sig2
        else:
            x = (a * log_half) / sig2
            if x > Decimal("60"):
                tanh_x = _ONE
            elif x < Decimal("-60"):
                tanh_x = -_ONE
            else:
                e_pos = x.exp()
                e_neg = (-x).exp()
                tanh_x = (e_pos - e_neg) / (e_pos + e_neg)
            tau_yr = (log_half / a) * tanh_x
        tau_days = max(Decimal("0.1"), tau_yr * _DAYS_PER_YEAR)

    cl_lvr = compute_milionis_lvr_components(
        sigma_ann=sig,
        block_time_sec=block_time_sec,
        fee_tier_frac=fee_tier_frac,
        gas_delta_frac=gas_delta_frac,
        concentration_mult=conc_mult,
    )

    return SinghCiRangeResult(
        band_half_width_pct=w_pct.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
        lower_mult=sl.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        upper_mult=su.quantize(_Q4, rounding=ROUND_HALF_EVEN),
        concentration_mult=conc_mult.quantize(_Q2, rounding=ROUND_HALF_EVEN),
        ci_breakeven_fee_apr_pct=cl_lvr.total_lvr_apr_pct,
        ci_adjusted_leakage_apr_pct=cl_lvr.adjusted_lvr_apr_pct,
        ci_expected_exit_days=tau_days.quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN),
    )


def estimate_annualized_vol_from_closes(closes: Sequence[Decimal]) -> Decimal | None:
    """Compute pure-Decimal annualized realized volatility from consecutive 1-hour close prices."""
    valid = [c for c in closes if isinstance(c, Decimal) and c.is_finite() and c > _ZERO]
    if len(valid) < 12:
        return None
    with localcontext() as ctx:
        ctx.prec = 40
        rets: list[Decimal] = []
        for idx in range(1, len(valid)):
            rets.append((valid[idx] / valid[idx - 1]).ln())
        n = len(rets)
        if n < 10:
            return None
        mean_r = sum(rets, _ZERO) / Decimal(n)
        var_1h = sum(((r - mean_r) * (r - mean_r) for r in rets), _ZERO) / Decimal(n - 1)
        if var_1h <= _ZERO:
            return Decimal("0.0100")
        sigma_ann = (var_1h * _HOURS_PER_YEAR).sqrt()
        clamped = max(Decimal("0.01"), min(Decimal("3.00"), sigma_ann))
        return clamped.quantize(_Q4, rounding=ROUND_HALF_EVEN)


def _normalize_chain_key(raw_chain: str | None, fallback_chain_id: str) -> str:
    if raw_chain:
        key = raw_chain.strip().lower()
        if key in CHAIN_BLOCK_TIME_SEC:
            return key
    return _CHAIN_ID_TO_NAME.get(fallback_chain_id, "ethereum")


def _parse_pool_fee_tier_frac(pool_meta: str | None, *, is_stable: bool, project: str) -> Decimal:
    """Extract pool swap fee tier fraction from DefiLlama `poolMeta` (e.g. '0.05%', '0.3%', '1%')."""
    if pool_meta:
        m_pct = _FEE_META_RE.search(pool_meta)
        if m_pct:
            pct = _to_dec(m_pct.group(1), _ZERO)
            if Decimal("0.001") <= pct <= Decimal("5.0"):
                return (pct / _HUNDRED).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
        m_bps = _FEE_BPS_RE.search(pool_meta)
        if m_bps:
            bps = _to_dec(m_bps.group(1), _ZERO)
            if Decimal("0.1") <= bps <= Decimal("500"):
                return (bps / _BPS_DIV).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
    if is_stable:
        return Decimal("0.0004") if "curve" in project else Decimal("0.0005")
    if "uniswap-v3" in project or "slipstream" in project:
        return Decimal("0.0005")
    return Decimal("0.0030")


def _extract_pool_legs(symbol: str) -> list[str]:
    clean = re.sub(r"\(.*?\)", "", symbol or "").strip().upper()
    return [p.strip() for p in re.split(r"[-/\s]+", clean) if p.strip()]


def _classify_pool_volatility_target(symbol: str, *, stablecoin_flag: bool) -> tuple[str, str | None]:
    """Classify pool pair as `stable`, `correlated`, or `volatile` + return HL lookup symbol when volatile."""
    if stablecoin_flag:
        return "stable", None
    legs = _extract_pool_legs(symbol)
    if len(legs) >= 2:
        if all(leg in _USD_STABLE_TOKENS for leg in legs):
            return "stable", None
        if all(leg in _ETH_CORR_TOKENS for leg in legs):
            return "correlated", None
        if all(leg in _BTC_CORR_TOKENS for leg in legs):
            return "correlated", None
        if all(leg in _SOL_CORR_TOKENS for leg in legs):
            return "correlated", None

    non_stables = [leg for leg in legs if leg not in _USD_STABLE_TOKENS]
    if not non_stables:
        return "stable", None

    # Map wrapped majors cleanly to canonical Hyperliquid perp symbols
    for leg in non_stables:
        if leg in _ETH_CORR_TOKENS:
            return "volatile", "ETH"
        if leg in _BTC_CORR_TOKENS:
            return "volatile", "BTC"
        if leg in _SOL_CORR_TOKENS:
            return "volatile", "SOL"
    return "volatile", non_stables[0]


def _project_family_slugs(entry: ProtocolEntry) -> frozenset[str]:
    slugs: set[str] = set()
    if entry.defillama_slug:
        base = entry.defillama_slug.strip().lower()
        slugs.add(base)
        if base in _DEFILLAMA_PROJECT_FAMILIES:
            slugs.update(_DEFILLAMA_PROJECT_FAMILIES[base])
    if entry.slug:
        s = entry.slug.strip().lower()
        slugs.add(s)
        if s in _DEFILLAMA_PROJECT_FAMILIES:
            slugs.update(_DEFILLAMA_PROJECT_FAMILIES[s])
    return frozenset(slugs)


def is_lp_auditable_protocol(entry: ProtocolEntry) -> bool:
    """Return True for registry protocols whose core economics include multi-asset AMM/LP pools."""
    cat = (entry.category or "").strip().lower()
    if cat in LP_AUDIT_CATEGORIES:
        return True
    dl = (entry.defillama_slug or "").strip().lower()
    return dl in _DEFILLAMA_PROJECT_FAMILIES


async def _fetch_cached_defillama_pools(
    *,
    use_cache: bool = True,
) -> tuple[list[dict[str, Any]] | None, str, datetime | None, str | None]:
    """Fetch slimmed `yields.llama.fi/pools` with 6h monotonic TTL cache, returning `(rows, sha, fetched_utc, err)`."""
    global _POOLS_CACHE
    now_mono = time.monotonic_ns()
    if use_cache and _POOLS_CACHE is not None:
        cached_mono, cached_utc, cached_sha, cached_rows = _POOLS_CACHE
        if (now_mono - cached_mono) < _POOLS_CACHE_TTL_NS:
            return [dict(r) for r in cached_rows], cached_sha, cached_utc, None

    async with _get_pools_lock():
        now_mono = time.monotonic_ns()
        if use_cache and _POOLS_CACHE is not None:
            cached_mono, cached_utc, cached_sha, cached_rows = _POOLS_CACHE
            if (now_mono - cached_mono) < _POOLS_CACHE_TTL_NS:
                return [dict(r) for r in cached_rows], cached_sha, cached_utc, None

        try:
            resp = await proxy_aware_get(
                "https://yields.llama.fi/pools",
                allow_hosts={"yields.llama.fi"},
                timeout_s=25.0,
            )
        except Exception as exc:
            return None, "", None, f"DefiLlama yields fetch error: {type(exc).__name__}: {exc}"

        if resp.status_code != 200 or not isinstance(resp.data, dict):
            return None, "", None, f"DefiLlama yields returned HTTP {resp.status_code}"

        raw_list = resp.data.get("data")
        if not isinstance(raw_list, list):
            return None, "", None, "DefiLlama yields response missing `data` pool list"

        fetched_mono = time.monotonic_ns()
        fetched_utc = datetime.now(timezone.utc)
        raw_sha = hashlib.sha256(resp.content or b"{}").hexdigest()
        slim_rows: list[dict[str, Any]] = []
        for row in raw_list:
            if not isinstance(row, dict):
                continue
            tvl = _parse_optional_dec(row.get("tvlUsd"))
            if tvl is None or tvl < MIN_AUDIT_POOL_TVL_USD:
                continue
            # Fail-closed validation: preserve explicit numeric 0, keep missing/invalid/negative as None
            apy_base_d = _parse_optional_dec(row.get("apyBase"))
            apy_base_str = (
                str(apy_base_d.quantize(_Q4, rounding=ROUND_HALF_EVEN))
                if (apy_base_d is not None and apy_base_d >= _ZERO)
                else None
            )
            apy_rew_d = _parse_optional_dec(row.get("apyReward"))
            apy_rew_str = (
                str(apy_rew_d.quantize(_Q4, rounding=ROUND_HALF_EVEN))
                if (apy_rew_d is not None and apy_rew_d >= _ZERO)
                else None
            )
            slim_rows.append({
                "pool": str(row.get("pool") or ""),
                "project": str(row.get("project") or "").strip().lower(),
                "chain": str(row.get("chain") or "").strip(),
                "symbol": str(row.get("symbol") or "").strip(),
                "tvlUsd": str(tvl.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
                "apyBase": apy_base_str,
                "apyReward": apy_rew_str,
                "poolMeta": str(row.get("poolMeta") or "") or None,
                "stablecoin": bool(row.get("stablecoin")),
                "ilRisk": str(row.get("ilRisk") or "").strip().lower(),
                "exposure": str(row.get("exposure") or "").strip().lower(),
            })

        frozen_rows = tuple(slim_rows)
        _POOLS_CACHE = (fetched_mono, fetched_utc, raw_sha, frozen_rows)
        return [dict(r) for r in frozen_rows], raw_sha, fetched_utc, None


async def _resolve_realized_vol_for_symbol(
    symbol: str,
    *,
    vol_override: dict[str, Decimal] | None,
    live_vol_cache: dict[str, tuple[Decimal | None, str | None]],
) -> tuple[Decimal | None, str | None, str]:
    """Resolve annualized 7d 1h realized volatility strictly from explicit overrides or live candles.

    Fail-closed (Gate D2): NEVER fabricates fallback volatility when candle evidence is unavailable.
    Returns `(sigma_ann | None, failure_reason | None, source_tag)`.
    """
    sym = symbol.strip().upper()
    if vol_override is not None and sym in vol_override:
        ov = _parse_optional_dec(vol_override[sym])
        if ov is not None and ov > _ZERO:
            return ov.quantize(_Q4, rounding=ROUND_HALF_EVEN), None, "override"
        return None, f"Invalid vol_override for {sym}", "override"

    if sym in live_vol_cache:
        val, err = live_vol_cache[sym]
        return val, err, "hyperliquid_1h_7d"

    try:
        chart = await fetch_asset_mini_chart(symbol=sym, hours=168, interval="1h", use_cache=True)
        candles = chart.get("candles") or []
        closes = [_to_dec(c.get("c"), _ZERO) for c in candles if isinstance(c, dict)]
        est = estimate_annualized_vol_from_closes(closes)
        if est is not None:
            live_vol_cache[sym] = (est, None)
            return est, None, "hyperliquid_1h_7d"
        err_msg = f"Insufficient 1h candles ({len(closes)} < 12) for {sym}"
    except Exception as exc:
        err_msg = f"Candle fetch failed for {sym}: {type(exc).__name__}"

    live_vol_cache[sym] = (None, err_msg)
    return None, err_msg, "hyperliquid_1h_7d"


def _is_multi_asset_amm_pool(pool: dict[str, Any]) -> bool:
    exposure = str(pool.get("exposure") or "").lower()
    il_risk = str(pool.get("ilRisk") or "").lower()
    sym = str(pool.get("symbol") or "")
    return exposure == "multi" or il_risk == "yes" or ("-" in sym)


def _pool_effective_concentration_mult(project: str) -> Decimal:
    """Pool-wide effective TVL concentration multiplier keeping `apyBase` and LVR on the same TVL denominator.

    Full-range CPMM pools use `1.0x`; CLMM protocols (Uni v3/v4, Slipstream, Raydium CLMM, Orca)
    use conservative `2.0x` pool-wide active-capital amplification.
    """
    proj = project.lower()
    if any(marker in proj for marker in _CLMM_PROJECT_MARKERS):
        return _TWO
    return _ONE


def _make_unverified_lvr_receipt(
    *,
    entry: ProtocolEntry,
    reason: str,
    payload_obj: dict[str, Any],
    observed_utc: datetime,
    replay_cmd: str,
) -> EvidenceReceipt:
    obs_iso = observed_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    payload_with_slug = {"protocol_slug": entry.slug, **payload_obj}
    raw_bytes = json.dumps(payload_with_slug, sort_keys=True).encode("utf-8")
    rid, psha = EvidenceReceipt.make_receipt_id(raw_bytes, "lvr_lp_audit.py", obs_iso)
    return EvidenceReceipt(
        receipt_id=rid,
        canonical_asset=entry.to_canonical_asset(),
        verifier_name="lvr_lp_audit.py",
        script_sha256=_SCRIPT_SHA,
        source_id="defillama_free:yields_lvr",
        block_or_bar_ts=obs_iso,
        observed_at_utc=observed_utc,
        freshness_ttl_sec=LVR_RECEIPT_FRESHNESS_TTL_SEC,
        status=EvidenceStatus.UNVERIFIED,
        failure_reason=reason,
        raw_payload_sha256=psha,
        replay_command=replay_cmd,
    )


async def run_lvr_lp_audit(
    entry: ProtocolEntry,
    *,
    force: bool = False,
    use_cache: bool = True,
    pools_override: list[dict[str, Any]] | None = None,
    vol_override: dict[str, Decimal] | None = None,
) -> tuple[EvidenceReceipt | None, list[DiscrepancyRecord]]:
    """Run deterministic Gate-D2 LVR Net-LP-Yield audit for an AMM/DeFi protocol.

    Returns `(None, [])` for non-LP protocols (e.g. L1 bridges, stablecoins, single-sided lending)
    unless `force=True` or multi-asset pools match the protocol's explicit DefiLlama project family.
    Fails closed (`UNVERIFIED`, zero discrepancies) when required `apyBase` fee data or realized
    volatility candle evidence is unavailable.
    """
    if not entry.defillama_slug and not force:
        return None, []

    auditable_category = is_lp_auditable_protocol(entry)
    if not auditable_category and not force and pools_override is None:
        return None, []

    asset = entry.to_canonical_asset()
    replay_cmd = f"curl -s https://yields.llama.fi/pools | jq '.data[] | select(.project | startswith(\"{entry.defillama_slug or entry.slug}\"))'"

    if pools_override is not None:
        all_pools = pools_override
        observed_utc = datetime.now(timezone.utc)
        upstream_sha = hashlib.sha256(json.dumps(pools_override, sort_keys=True).encode("utf-8")).hexdigest()
        fetch_err = None
    else:
        all_pools, upstream_sha, fetched_utc, fetch_err = await _fetch_cached_defillama_pools(use_cache=use_cache)
        observed_utc = fetched_utc or datetime.now(timezone.utc)

    if fetch_err or all_pools is None:
        if not auditable_category and not force:
            return None, []
        return (
            _make_unverified_lvr_receipt(
                entry=entry,
                reason=fetch_err or "DefiLlama yields feed unavailable",
                payload_obj={"error": fetch_err or "empty pools"},
                observed_utc=observed_utc,
                replay_cmd=replay_cmd,
            ),
            [],
        )

    family = _project_family_slugs(entry)
    matched = [
        p
        for p in all_pools
        if str(p.get("project") or "").strip().lower() in family
        and (_parse_optional_dec(p.get("tvlUsd")) or _ZERO) >= MIN_AUDIT_POOL_TVL_USD
        and _is_multi_asset_amm_pool(p)
    ]

    if not matched:
        if not force and (entry.category or "").strip().lower() != "dex":
            return None, []
        return (
            _make_unverified_lvr_receipt(
                entry=entry,
                reason=f"No multi-asset AMM pools >= $100K TVL matched projects {sorted(family)}",
                payload_obj={"upstream_sha256": upstream_sha, "projects_checked": sorted(family), "matched_pools": 0},
                observed_utc=observed_utc,
                replay_cmd=replay_cmd,
            ),
            [],
        )

    # Gate D2 fail-closed: ONLY pools with valid non-negative observed `apyBase` (preserving explicit 0.00)
    with_valid_base_fee: list[tuple[dict[str, Any], Decimal, Decimal]] = []
    for p in matched:
        tvl_d = _parse_optional_dec(p.get("tvlUsd"))
        apy_base_d = _parse_optional_dec(p.get("apyBase"))
        if tvl_d is None or tvl_d < MIN_AUDIT_POOL_TVL_USD:
            continue
        if apy_base_d is None or apy_base_d < _ZERO:
            continue
        with_valid_base_fee.append((p, tvl_d, apy_base_d))

    if not with_valid_base_fee:
        return (
            _make_unverified_lvr_receipt(
                entry=entry,
                reason=(
                    f"Matched {len(matched)} AMM pool(s) for {sorted(family)}, "
                    "but none reported valid non-null `apyBase` real fee data"
                ),
                payload_obj={
                    "upstream_sha256": upstream_sha,
                    "projects_checked": sorted(family),
                    "matched_pools": len(matched),
                    "valid_apy_base_pools": 0,
                },
                observed_utc=observed_utc,
                replay_cmd=replay_cmd,
            ),
            [],
        )

    with_valid_base_fee.sort(key=lambda item: item[1], reverse=True)

    live_vol_cache: dict[str, tuple[Decimal | None, str | None]] = {}
    total_tvl = _ZERO
    w_gross_fee = _ZERO
    w_reward_apy = _ZERO
    w_frict_lvr = _ZERO
    w_adj_lvr = _ZERO
    w_arb_recap = _ZERO
    w_total_lvr = _ZERO
    w_vol = _ZERO
    w_dt = _ZERO
    w_gas_bps = _ZERO
    w_fee_bps = _ZERO

    audited_pools: list[dict[str, Any]] = []
    skipped_vol_reasons: list[str] = []
    vol_sources_used: set[str] = set()
    top_volatile_for_ci: tuple[Decimal, Decimal, Decimal, Decimal, Decimal] | None = None
    top_pool_fee_bps = Decimal("30.00")

    for pool, tvl, gross_fee_pct in with_valid_base_fee:
        if len(audited_pools) >= MAX_AUDITED_POOLS:
            break
        proj = str(pool.get("project") or "").strip().lower()
        chain_key = _normalize_chain_key(pool.get("chain"), entry.chain_id)
        dt_sec = CHAIN_BLOCK_TIME_SEC.get(chain_key, Decimal("12.0"))
        gas_delta = CHAIN_GAS_DELTA_FRAC.get(chain_key, Decimal("0.0009"))

        pair_kind, vol_sym = _classify_pool_volatility_target(
            str(pool.get("symbol") or ""),
            stablecoin_flag=bool(pool.get("stablecoin")),
        )
        is_stable_or_corr = pair_kind in {"stable", "correlated"}
        fee_frac = _parse_pool_fee_tier_frac(pool.get("poolMeta"), is_stable=is_stable_or_corr, project=proj)

        if pair_kind == "stable":
            sigma_ann = Decimal("0.0200")
            vol_sources_used.add("pair_structural")
        elif pair_kind == "correlated":
            sigma_ann = Decimal("0.0600")
            vol_sources_used.add("pair_structural")
        else:
            est_vol, vol_err, v_src = await _resolve_realized_vol_for_symbol(
                vol_sym or "",
                vol_override=vol_override,
                live_vol_cache=live_vol_cache,
            )
            if est_vol is None:
                skipped_vol_reasons.append(vol_err or f"missing vol for {vol_sym}")
                continue
            sigma_ann = est_vol
            vol_sources_used.add(v_src)

        conc_mult = _pool_effective_concentration_mult(proj)
        lvr_res = compute_milionis_lvr_components(
            sigma_ann=sigma_ann,
            block_time_sec=dt_sec,
            fee_tier_frac=fee_frac,
            gas_delta_frac=gas_delta,
            concentration_mult=conc_mult,
        )

        # Strictly exclude inflationary rewards from real fee yield; parse optional reward for disclosure
        rew_d = _parse_optional_dec(pool.get("apyReward"))
        reward_pct = rew_d if (rew_d is not None and rew_d >= _ZERO) else _ZERO

        if not audited_pools:
            top_pool_fee_bps = lvr_res.fee_tier_bps
        if pair_kind == "volatile" and top_volatile_for_ci is None:
            top_volatile_for_ci = (sigma_ann, dt_sec, fee_frac, gas_delta, tvl)

        audited_pools.append(pool)
        total_tvl += tvl
        w_gross_fee += tvl * gross_fee_pct
        w_reward_apy += tvl * reward_pct
        w_frict_lvr += tvl * lvr_res.frictionless_lvr_apr_pct
        w_adj_lvr += tvl * lvr_res.adjusted_lvr_apr_pct
        w_arb_recap += tvl * lvr_res.arb_fee_recapture_apr_pct
        w_total_lvr += tvl * lvr_res.total_lvr_apr_pct
        w_vol += tvl * (sigma_ann * _HUNDRED)
        w_dt += tvl * dt_sec
        w_gas_bps += tvl * lvr_res.gas_delta_bps
        w_fee_bps += tvl * lvr_res.fee_tier_bps

    if not audited_pools or total_tvl <= _ZERO:
        reason_detail = "; ".join(dict.fromkeys(skipped_vol_reasons[:3])) or "No measurable realized volatility evidence"
        return (
            _make_unverified_lvr_receipt(
                entry=entry,
                reason=f"Volatility evidence unavailable for matched AMM pools: {reason_detail}",
                payload_obj={
                    "upstream_sha256": upstream_sha,
                    "projects_checked": sorted(family),
                    "valid_apy_base_pools": len(with_valid_base_fee),
                    "vol_errors": skipped_vol_reasons[:5],
                },
                observed_utc=observed_utc,
                replay_cmd=replay_cmd,
            ),
            [],
        )

    top_pool = audited_pools[0]
    gross_fee_apr_pct = (w_gross_fee / total_tvl).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    reward_apr_pct = (w_reward_apy / total_tvl).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    frict_lvr_apr_pct = (w_frict_lvr / total_tvl).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    adj_lvr_apr_pct = (w_adj_lvr / total_tvl).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    arb_recap_apr_pct = (w_arb_recap / total_tvl).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    total_lvr_apr_pct = (w_total_lvr / total_tvl).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    net_lp_yield_apr_pct = (gross_fee_apr_pct - total_lvr_apr_pct).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    realized_vol_pct = (w_vol / total_tvl).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    avg_block_sec = (w_dt / total_tvl).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    avg_gas_bps = (w_gas_bps / total_tvl).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    avg_fee_bps = (w_fee_bps / total_tvl).quantize(_Q2, rounding=ROUND_HALF_EVEN)

    # Singh et al. CI range metrics on top volatile pool (or TVL-weighted fallback when all pools are stable/corr)
    if top_volatile_for_ci is not None:
        ci_sig, ci_dt, ci_fee, ci_gas, _ = top_volatile_for_ci
    else:
        ci_sig = max(Decimal("0.02"), realized_vol_pct / _HUNDRED)
        ci_dt = avg_block_sec
        ci_fee = avg_fee_bps / _BPS_DIV
        ci_gas = avg_gas_bps / _BPS_DIV

    ci_res = compute_singh_ci_range_metrics(
        sigma_ann=ci_sig,
        block_time_sec=ci_dt,
        fee_tier_frac=ci_fee,
        gas_delta_frac=ci_gas,
        band_half_width_pct=DEFAULT_CI_BAND_HALF_WIDTH_PCT,
    )

    is_bleeding = net_lp_yield_apr_pct < LVR_BLEEDING_THRESHOLD_PCT
    emissions_masking = is_bleeding and (gross_fee_apr_pct + reward_apr_pct) > total_lvr_apr_pct
    obs_iso = observed_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    metrics: dict[str, str] = {
        "pool_count_audited": str(len(audited_pools)),
        "pools_skipped_missing_vol": str(len(skipped_vol_reasons)),
        "vol_source": "+".join(sorted(vol_sources_used)),
        "audited_tvl_usd": str(total_tvl.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
        "top_pool_symbol": str(top_pool.get("symbol") or "UNKNOWN"),
        "top_pool_chain": str(top_pool.get("chain") or _normalize_chain_key(None, entry.chain_id)),
        "top_pool_tvl_usd": str(_to_dec(top_pool.get("tvlUsd"), _ZERO).quantize(_Q2, rounding=ROUND_HALF_EVEN)),
        "top_pool_fee_tier_bps": str(top_pool_fee_bps),
        "chain_block_time_sec": str(avg_block_sec),
        "gas_delta_bps": str(avg_gas_bps),
        "avg_fee_tier_bps": str(avg_fee_bps),
        "realized_vol_ann_pct": str(realized_vol_pct),
        "gross_fee_apr_pct": str(gross_fee_apr_pct),
        "reward_emissions_apr_pct": str(reward_apr_pct),
        "frictionless_lvr_apr_pct": str(frict_lvr_apr_pct),
        "adjusted_lvr_apr_pct": str(adj_lvr_apr_pct),
        "arb_fee_recapture_apr_pct": str(arb_recap_apr_pct),
        "total_lvr_apr_pct": str(total_lvr_apr_pct),
        "net_lp_yield_apr_pct": str(net_lp_yield_apr_pct),
        "lvr_bleeding_flag": "true" if is_bleeding else "false",
        "emissions_masking_lvr_flag": "true" if emissions_masking else "false",
        "ci_band_half_width_pct": str(ci_res.band_half_width_pct),
        "ci_concentration_mult": str(ci_res.concentration_mult),
        "ci_breakeven_fee_apr_pct": str(ci_res.ci_breakeven_fee_apr_pct),
        "ci_expected_exit_days": str(ci_res.ci_expected_exit_days),
    }

    combined_payload = json.dumps(
        {
            "protocol_slug": entry.slug,
            "upstream_sha256": upstream_sha,
            "extracted_metrics": metrics,
        },
        sort_keys=True,
    ).encode("utf-8")
    rid, psha = EvidenceReceipt.make_receipt_id(combined_payload, "lvr_lp_audit.py", obs_iso)
    receipt = EvidenceReceipt(
        receipt_id=rid,
        canonical_asset=asset,
        verifier_name="lvr_lp_audit.py",
        script_sha256=_SCRIPT_SHA,
        source_id="defillama_free:yields_lvr",
        block_or_bar_ts=obs_iso,
        observed_at_utc=observed_utc,
        freshness_ttl_sec=LVR_RECEIPT_FRESHNESS_TTL_SEC,
        status=EvidenceStatus.VERIFIED,
        raw_payload_sha256=psha,
        replay_command=replay_cmd,
        extracted_metrics=metrics,
    )

    discrepancies: list[DiscrepancyRecord] = []
    if is_bleeding:
        sev = (
            DiscrepancySeverity.HIGH
            if (net_lp_yield_apr_pct <= Decimal("-10.00") or emissions_masking)
            else DiscrepancySeverity.MEDIUM
        )
        mask_note = (
            f" Inflationary token rewards ({reward_apr_pct}% APR) mask negative real LP fee yield."
            if emissions_masking
            else ""
        )
        discrepancies.append(
            DiscrepancyRecord(
                discrepancy_id=f"DISC-{entry.slug}-lvr-bleed",
                protocol_slug=entry.slug,
                domain="economics_lvr",
                narrative_claim="Headline AMM LP APY reflects sustainable real net yield to liquidity providers.",
                verified_reality=(
                    f"LVR_BLEEDING: Across {len(audited_pools)} top AMM pool(s) (audited TVL ${total_tvl.quantize(_Q2, rounding=ROUND_HALF_EVEN)}), "
                    f"real fee APR is {gross_fee_apr_pct}% vs {total_lvr_apr_pct}% total LVR ({adj_lvr_apr_pct}% external arb+gas "
                    f"leakage at {avg_block_sec}s blocks, {realized_vol_pct}% ann. vol) -> Net LP Yield "
                    f"{net_lp_yield_apr_pct}% APR.{mask_note} [{rid}]"
                ),
                status=DiscrepancyStatus.CONTRADICTION if emissions_masking else DiscrepancyStatus.WARN,
                severity=sev,
                receipt_ids=[rid],
            )
        )

    return receipt, discrepancies
