"""Tier-0 $0-LLM Filter Pipeline (CRUX-12, Gate V6.4).

Enforces:
1. Explicit CEX/custodian internal-transfer suppression (Coinbase Prime / Fireblocks / exchange hot-cold sweeps).
2. 15-minute event coalescing per (protocol_slug, domain).
3. Macro-beta suppression for market/TVL swings explained by BTC beta.
4. Materiality Z-score threshold (materiality_z >= 3.0) + daily cap (<= 5/day normal regime),
   while letting security-critical control-plane mutations bypass normal throttles.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field

from ..schemas.receipts import EvidenceReceipt
from ..storage.factory import CruxStore

_CUSTODIAN_TOKENS = (
    "coinbase prime",
    "coinbase custody",
    "fireblocks",
    "binance hot",
    "binance cold",
    "okx hot",
    "okx cold",
    "bybit hot",
    "bybit cold",
    "kraken",
    "bitgo",
    "anchorage",
    "copper.co",
    "internal_sweep",
    "exchange_rebalance",
)


class WatchEvent(BaseModel):
    """Deterministic Tier-0 anomaly event generated at $0 LLM cost."""

    model_config = ConfigDict(extra="forbid")

    event_id: str
    protocol_slug: str
    domain: str  # admin_proxy | solana_mint | economics_tvl | exit_liquidity | github_gov | supply_flow
    claim_key: str
    old_value: str | None = None
    new_value: str
    severity: str = "MEDIUM"  # LOW | MEDIUM | HIGH | CRITICAL
    materiality_z: float = 0.0
    is_security_critical: bool = False
    trigger_crux_court: bool = False
    receipt: EvidenceReceipt
    btc_delta_pct: float | None = None
    asset_delta_pct: float | None = None
    beta_to_btc: float = 1.2
    from_label: str | None = None
    to_label: str | None = None
    observed_at_utc: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True)
class FilterDecision:
    admitted: bool
    disposition: str  # ADMITTED | SUPPRESSED
    reason: str
    escalate_to_court: bool = False


def is_cex_internal_sweep(from_label: str | None, to_label: str | None) -> bool:
    """Return True when both endpoints belong to known CEX/custodian hot-cold sweep infrastructure."""
    if not from_label or not to_label:
        return False
    fl = from_label.lower()
    tl = to_label.lower()
    from_is_cust = any(tok in fl for tok in _CUSTODIAN_TOKENS)
    to_is_cust = any(tok in tl for tok in _CUSTODIAN_TOKENS)
    return from_is_cust and to_is_cust


class MaterialityFilterPipeline:
    """Stateful $0-LLM gatekeeper targeting >97% event suppression and <10% false positives."""

    def __init__(
        self,
        store: CruxStore,
        *,
        coalesce_window_sec: int = 900,
        min_materiality_z: float = 3.0,
        min_idiosyncratic_pct: float = 5.0,
        daily_alert_cap: int = 5,
    ) -> None:
        self.store = store
        self.coalesce_window_sec = coalesce_window_sec
        self.min_materiality_z = min_materiality_z
        self.min_idiosyncratic_pct = min_idiosyncratic_pct
        self.daily_alert_cap = daily_alert_cap
        self._last_admitted: dict[tuple[str, str], datetime] = {}

    def evaluate(self, event: WatchEvent, *, now: datetime | None = None) -> FilterDecision:
        ref = now or event.observed_at_utc

        # 1. CEX/custodian internal sweep suppression (Gate V6.4)
        if event.domain == "supply_flow" and is_cex_internal_sweep(event.from_label, event.to_label):
            return self._record(event, False, "CEX_CUSTODIAN_INTERNAL_SWEEP")

        # 2. 15-minute coalescing per (protocol_slug, domain)
        key = (event.protocol_slug, event.domain)
        last_ts = self._last_admitted.get(key)
        if last_ts is not None and not event.is_security_critical:
            if (ref - last_ts).total_seconds() < self.coalesce_window_sec:
                return self._record(event, False, f"COALESCED_WITHIN_{self.coalesce_window_sec}S")

        # 3. Security-critical control-plane changes bypass beta & daily caps
        if event.is_security_critical:
            self._last_admitted[key] = ref
            return self._record(event, True, "SECURITY_CRITICAL_BYPASS", escalate=True)

        # 4. Macro-beta suppression for market/TVL domains
        if (
            event.domain in {"economics_tvl", "exit_liquidity"}
            and event.btc_delta_pct is not None
            and event.asset_delta_pct is not None
        ):
            idiosyncratic = abs(event.asset_delta_pct - (event.beta_to_btc * event.btc_delta_pct))
            if idiosyncratic < self.min_idiosyncratic_pct:
                return self._record(
                    event,
                    False,
                    f"MACRO_BETA_EXPLAINED (excess={idiosyncratic:.2f}% < {self.min_idiosyncratic_pct}%)",
                )

        # 5. Materiality Z-score threshold
        if event.materiality_z < self.min_materiality_z:
            return self._record(
                event,
                False,
                f"BELOW_MATERIALITY_Z ({event.materiality_z:.2f} < {self.min_materiality_z:.2f})",
            )

        # 6. Normal-regime daily alert cap (<= 5/day)
        recent = self.store.count_recent_alerts(hours=24, now=ref)
        if recent >= self.daily_alert_cap:
            return self._record(event, False, f"DAILY_ALERT_CAP_REACHED ({recent}/{self.daily_alert_cap})")

        self._last_admitted[key] = ref
        escalate = event.trigger_crux_court or event.materiality_z >= 5.0
        return self._record(event, True, "ADMITTED_MATERIAL_DELTA", escalate=escalate)

    def _record(
        self,
        event: WatchEvent,
        admitted: bool,
        reason: str,
        *,
        escalate: bool = False,
    ) -> FilterDecision:
        disposition = "ADMITTED" if admitted else "SUPPRESSED"
        self.store.log_event(
            event_id=event.event_id,
            protocol_slug=event.protocol_slug,
            domain=event.domain,
            severity=event.severity,
            materiality_z=event.materiality_z,
            disposition=disposition,
            suppression_reason=None if admitted else reason,
            receipt_id=event.receipt.receipt_id,
            observed_at_utc=event.observed_at_utc,
            payload={
                "claim_key": event.claim_key,
                "old_value": event.old_value,
                "new_value": event.new_value,
                "from_label": event.from_label,
                "to_label": event.to_label,
            },
        )
        return FilterDecision(admitted=admitted, disposition=disposition, reason=reason, escalate_to_court=escalate)
