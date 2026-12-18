"""Typed Pydantic v2 schemas for the Crux Opportunities Engine (100% Decimal financial precision)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .receipts import EvidenceReceipt


class SignalEngine(StrEnum):
    HL_WHALES = "hl_whales"
    FEE_BREAKOUTS = "fee_breakouts"
    GOV_CATALYSTS = "gov_catalysts"
    CEX_FLOWS = "cex_flows"
    MULTI_ENGINE = "multi_engine"


class SetupDirection(StrEnum):
    LONG = "LONG SETUP"
    SHORT = "SHORT / FADE"
    WATCH = "CATALYST WATCH"


class HorizonBucket(StrEnum):
    SQUEEZE_3D = "3d"
    SWING_14D = "14d"
    SWING_30D = "30d"

    @property
    def days(self) -> int:
        return {"3d": 3, "14d": 14, "30d": 30}[self.value]


class LinkageStatus(StrEnum):
    REGISTRY_VERIFIED = "REGISTRY_VERIFIED"
    PERP_ONLY_UNLINKED = "PERP_ONLY_UNLINKED"
    DEFI_ONLY_UNLINKED = "DEFI_ONLY_UNLINKED"


class InvalidationRule(BaseModel):
    """Concrete, observable condition that invalidates a setup thesis."""

    model_config = ConfigDict(extra="forbid")

    condition: str = Field(..., min_length=5, max_length=280)
    metric: str = Field(..., min_length=2, max_length=80)
    threshold_value: str = Field(..., min_length=1, max_length=80)
    horizon_days: int = Field(..., ge=1, le=90)


class OpportunitySubScores(BaseModel):
    """Individual Decimal sub-score features persisted for empirical re-weighting (Gap #2)."""

    model_config = ConfigDict(extra="forbid")

    whale_skew_pts: Decimal = Decimal("0")
    squeeze_pts: Decimal = Decimal("0")
    fee_accel_pts: Decimal = Decimal("0")
    gov_catalyst_pts: Decimal = Decimal("0")
    liquidity_pts: Decimal = Decimal("0")
    confluence_pts: Decimal = Decimal("0")
    trap_penalty_pts: Decimal = Decimal("0")
    cex_flow_confirm_pts: Decimal = Decimal("0")
    unlock_penalty_pts: Decimal = Decimal("0")
    whale_flow_delta_pts: Decimal = Decimal("0")
    regime_adj_pts: Decimal = Decimal("0")


class OpportunitySignal(BaseModel):
    """Candidate alpha signal produced by a single deterministic $0 engine."""

    model_config = ConfigDict(extra="forbid")

    signal_id: str = Field(..., min_length=6, max_length=64)
    engine: SignalEngine
    asset_symbol: str = Field(..., min_length=1, max_length=32)
    protocol_slug: str | None = None
    display_name: str = Field(..., min_length=1, max_length=120)
    linkage_status: LinkageStatus
    direction: SetupDirection
    horizon: HorizonBucket
    raw_strength: Decimal = Field(..., ge=Decimal("0"), le=Decimal("100"))
    reference_price_usd: Decimal | None = None
    day_volume_usd: Decimal | None = None
    depth_2pct_usd: Decimal | None = None
    summary: str = Field(..., min_length=8, max_length=500)
    metrics: dict[str, str] = Field(default_factory=dict)
    receipt: EvidenceReceipt
    invalidation: InvalidationRule
    venue_links: dict[str, str] = Field(default_factory=dict)
    observed_at_utc: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("observed_at_utc")
    @classmethod
    def _ensure_tz(cls, v: datetime) -> datetime:
        return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v


class OpportunitySetup(BaseModel):
    """Scored, trap-screened, Blind-Bear-checked Setup Card ready for Ledger Lock & UI."""

    model_config = ConfigDict(extra="forbid")

    setup_id: str = Field(..., min_length=8, max_length=64)
    asset_symbol: str = Field(..., min_length=1, max_length=32)
    protocol_slug: str | None = None
    display_name: str = Field(..., min_length=1, max_length=120)
    linkage_status: LinkageStatus
    direction: SetupDirection
    primary_engine: SignalEngine
    engines_fired: list[SignalEngine] = Field(..., min_length=1)
    score: Decimal = Field(..., ge=Decimal("0"), le=Decimal("100"))
    sub_scores: OpportunitySubScores
    horizon: HorizonBucket
    reference_price_usd: Decimal | None = None
    btc_benchmark_price_usd: Decimal | None = None
    day_volume_usd: Decimal | None = None
    depth_2pct_usd: Decimal | None = None
    why_now: str = Field(..., min_length=8, max_length=700)
    invalidation: InvalidationRule
    bear_risk: str | None = None
    bear_gate_d2_passed: bool = False
    cex_flow_shadow_note: str | None = None
    unlock_warning: str | None = None
    unlock_days_away: int | None = None
    unlock_pct_supply: Decimal | None = None
    receipt_ids: list[str] = Field(..., min_length=1)
    metrics: dict[str, str] = Field(default_factory=dict)
    venue_links: dict[str, str] = Field(default_factory=dict)
    traps_detected: list[str] = Field(default_factory=list)
    locked_in_ledger: bool = False
    ledger_commit_hash: str | None = None
    created_at_utc: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    resolve_at_utc: datetime

    @field_validator("created_at_utc", "resolve_at_utc")
    @classmethod
    def _ensure_tz(cls, v: datetime) -> datetime:
        return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v


class EngineAttributionRow(BaseModel):
    """Per-engine live performance stats (execution-realistic net return + BTC-relative excess + quarantine gate)."""

    model_config = ConfigDict(extra="forbid")

    engine: str
    direction: str | None = None
    total_calls: int
    resolved_calls: int
    open_calls: int
    win_rate_pct: Decimal | None = None
    avg_excess_vs_btc_pct: Decimal | None = None
    avg_raw_return_pct: Decimal | None = None
    exec_win_rate_pct: Decimal | None = None
    avg_exec_return_pct: Decimal | None = None
    profit_factor: Decimal | None = None
    quarantined: bool = False
    status: str = Field(..., description="ACTIVE | CALIBRATING | PROBATION / PRUNE | SHADOW_ONLY")
