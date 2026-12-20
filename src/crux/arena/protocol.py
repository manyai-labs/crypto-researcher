"""Arena Strategy Protocol & Immutable Config Hashing (CRUX-43).

Hard Invariants:
- `paradigm == "HFT_MAKER"` is hard-rejected (Crux v3 Arena evaluates taker swing & benchmarks only).
- `compute_config_sha256` deterministically hashes sorted canonical JSON so live cohort configs stay frozen.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from ..storage.factory import CruxStore
from .tape import SharedMarketTape

ALLOWED_ARENA_PARADIGMS: frozenset[str] = frozenset({"TAKER_SWING", "BENCHMARK"})


def validate_arena_paradigm(paradigm: str) -> str:
    norm = paradigm.strip().upper()
    if norm == "HFT_MAKER":
        raise ValueError(
            "HFT_MAKER passive quoting loops are hard-excluded from the Crux taker Paper Strategy Arena "
            "(prevents phantom mid-price fills and preserves Gate V3.1 zero-signing isolation)."
        )
    if norm not in ALLOWED_ARENA_PARADIGMS:
        raise ValueError(f"Unsupported Arena paradigm {paradigm!r}; allowed: {sorted(ALLOWED_ARENA_PARADIGMS)}")
    return norm


def compute_config_sha256(config: dict[str, Any]) -> str:
    canonical = json.dumps(config, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ArenaEntryOrder:
    """Normalized forward-only entry order emitted by an `ArenaStrategy`."""

    asset_symbol: str
    direction: str  # "LONG" | "SHORT"
    display_name: str
    setup_id: str | None = None
    protocol_slug: str | None = None
    primary_engine: str = "scanner"
    invalidation_condition: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    score: Decimal = Decimal("0")
    use_setup_levels: bool = True
    is_benchmark_hold: bool = False
    decision_meta: dict[str, Any] = field(default_factory=dict)


class ArenaStrategy(Protocol):
    """Shared train/serve execution interface for every Paper Strategy Arena cohort."""

    strategy_key: str
    paradigm: str

    def decide_entries(
        self,
        *,
        tape: SharedMarketTape,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
        store: CruxStore,
    ) -> list[ArenaEntryOrder]: ...

    def size_position(
        self,
        *,
        order: ArenaEntryOrder,
        tape: SharedMarketTape,
        equity_usd: Decimal,
        open_trades: list[dict[str, Any]],
        cohort_row: dict[str, Any],
    ) -> Decimal: ...

    def compute_exit_levels(
        self,
        *,
        order: ArenaEntryOrder,
        entry_price_usd: Decimal,
        tape: SharedMarketTape,
        cohort_row: dict[str, Any],
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        """Return `(stop_price_usd, tp1_price_usd, target_price_usd)` (None for buy-and-hold benchmarks)."""
        ...
