"""Crux v3 Paper Strategy Arena — Isolated Multi-Cohort Shadow Paper Competition (CRUX-42..45).

Hard Invariants:
- 100% `decimal.Decimal` arithmetic (ZERO `float` calls).
- Zero contamination of `trade_journal`, live Alpha HUD PnL, or Telegram alerts.
- `execution_class == "HFT_MAKER"` hard-rejected at registration (taker swing & benchmarks only).
- O(1) Hyperliquid API footprint via `SharedMarketTape` built once per 15m scan.
- Gate V5.1 forward-only clock & immutable `config_sha256` / `N_trials` accounting.
"""

from .metrics import build_arena_cohort_detail_payload, build_arena_overview_payload
from .models import (
    AmsaAllocationDecision,
    FeysVarClockResult,
    FodraDriftExitResult,
    GlftLiquidityResult,
    LeOuFundingFit,
    MmhpWashBurstResult,
    compute_amsa_regime_allocation,
    compute_feys_varclock_size,
    compute_fodra_drift_exit_levels,
    compute_glft_liquidity_cap,
    compute_mmhp_washburst_score,
    fit_le_ou_funding_model,
)
from .protocol import ArenaEntryOrder, ArenaStrategy, compute_config_sha256
from .runner import (
    ensure_wave1_cohorts_registered,
    evaluate_open_arena_triggers,
    run_arena_scan_pass,
    snapshot_arena_daily_nav,
    sync_arena_quarantine_recovery,
)
from .strategies import WAVE1_COHORT_SPECS, get_strategy_for_key
from .tape import SharedMarketTape, build_shared_market_tape

__all__ = [
    "AmsaAllocationDecision",
    "ArenaEntryOrder",
    "ArenaStrategy",
    "FeysVarClockResult",
    "FodraDriftExitResult",
    "GlftLiquidityResult",
    "LeOuFundingFit",
    "MmhpWashBurstResult",
    "SharedMarketTape",
    "WAVE1_COHORT_SPECS",
    "build_arena_cohort_detail_payload",
    "build_arena_overview_payload",
    "build_shared_market_tape",
    "compute_amsa_regime_allocation",
    "compute_config_sha256",
    "compute_feys_varclock_size",
    "compute_fodra_drift_exit_levels",
    "compute_glft_liquidity_cap",
    "compute_mmhp_washburst_score",
    "ensure_wave1_cohorts_registered",
    "evaluate_open_arena_triggers",
    "fit_le_ou_funding_model",
    "get_strategy_for_key",
    "run_arena_scan_pass",
    "snapshot_arena_daily_nav",
    "sync_arena_quarantine_recovery",
]
