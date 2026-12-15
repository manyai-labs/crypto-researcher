"""Automatic Paper-Trading & Open-Journal Stop/Target Telegram Monitor.

Hard Invariants:
- 100% Decimal financial arithmetic (ZERO float calls).
- Forward-only entry integrity (Gate V5.1): never opens expired setups and never books retrospective PnL at an
  old locked price — uses live mark prices when available and rejects stale (>30m) setups without live marks.
- Universal Gate D2 fail-closed enforcement: every outgoing journal trigger alert builds a verified EvidenceReceipt
  and passes `lint_markdown_output` before delivery.
- Non-duplicating & deduplicated alerts: stop-hit and target-hit Telegram pings fire at most once per open trade.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

from ..daemon.notifier import deliver_delta_brief
from ..gates.citation_linter import lint_markdown_output
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from ..storage.bitemporal import BiTemporalStore, compute_trade_pnl_decimal
from .charts import fetch_live_hl_mark_prices, parse_invalidation_price_decimal
from .universe import make_canonical_asset_for_signal, to_decimal

DEFAULT_PAPER_SIZE_USD = Decimal("1000")
DEFAULT_PAPER_MIN_SCORE = Decimal("70")
DEFAULT_PAPER_MAX_OPEN = 12
DEFAULT_PAPER_ALERT_RESERVE = 6
ALERT_PRIORITY_MIN_SCORE = Decimal("80")
DEFAULT_FALLBACK_STOP_PCT = Decimal("8.0")
MAX_FALLBACK_REF_AGE_MINUTES = 30
_SCRIPT_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest() if Path(__file__).exists() else "0" * 64


def is_auto_paper_enabled() -> bool:
    """Return True when CRUX_AUTO_PAPER_TRADE=1 is enabled in the environment."""
    return os.getenv("CRUX_AUTO_PAPER_TRADE", "0").strip() == "1"


def get_paper_size_usd() -> Decimal:
    raw = os.getenv("CRUX_PAPER_SIZE_USD", "").strip()
    val = to_decimal(raw, default=DEFAULT_PAPER_SIZE_USD) if raw else DEFAULT_PAPER_SIZE_USD
    if not val.is_finite() or val <= Decimal("0") or val > Decimal("10000000"):
        return DEFAULT_PAPER_SIZE_USD
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def get_paper_min_score() -> Decimal:
    raw = os.getenv("CRUX_PAPER_MIN_SCORE", "").strip()
    val = to_decimal(raw, default=DEFAULT_PAPER_MIN_SCORE) if raw else DEFAULT_PAPER_MIN_SCORE
    if not val.is_finite() or val < Decimal("50") or val > Decimal("100"):
        return DEFAULT_PAPER_MIN_SCORE
    return val


def get_paper_max_open() -> int:
    raw = os.getenv("CRUX_PAPER_MAX_OPEN", "").strip()
    try:
        parsed = int(raw) if raw else DEFAULT_PAPER_MAX_OPEN
    except ValueError:
        parsed = DEFAULT_PAPER_MAX_OPEN
    return max(1, min(parsed, 30))


def get_paper_alert_reserve() -> int:
    """Extra paper-book slots reserved exclusively for Score >= 80 Telegram alert-grade setups."""
    raw = os.getenv("CRUX_PAPER_ALERT_RESERVE", "").strip()
    try:
        parsed = int(raw) if raw else DEFAULT_PAPER_ALERT_RESERVE
    except ValueError:
        parsed = DEFAULT_PAPER_ALERT_RESERVE
    return max(0, min(parsed, 15))


def _format_level_decimal(val: Decimal) -> Decimal:
    if val >= Decimal("100"):
        return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    if val >= Decimal("1"):
        return val.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
    if val >= Decimal("0.01"):
        return val.quantize(Decimal("0.00001"), rounding=ROUND_HALF_EVEN)
    return val.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_EVEN)


def compute_stop_and_target_for_setup(
    *,
    entry_price_usd: Decimal,
    direction: str,
    invalidation_condition: str | None = None,
    metrics: dict[str, Any] | None = None,
) -> tuple[Decimal, Decimal]:
    """Derive directionally valid Decimal stop & 2:1 R:R target prices for a setup."""
    norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
    fallback_frac = DEFAULT_FALLBACK_STOP_PCT / Decimal("100")

    parsed_stop_str = parse_invalidation_price_decimal(
        invalidation_condition,
        reference_price_usd=entry_price_usd,
    )
    stop_px = to_decimal(parsed_stop_str, default=Decimal("0")) if parsed_stop_str else Decimal("0")

    # Enforce strict directional separation so stop is always on the adverse side of entry (>= 1% away)
    min_sep = entry_price_usd * Decimal("0.01")
    if norm_dir == "SHORT":
        if stop_px <= entry_price_usd + min_sep:
            stop_px = entry_price_usd * (Decimal("1") + fallback_frac)
    else:
        if stop_px <= Decimal("0") or stop_px >= entry_price_usd - min_sep:
            stop_px = entry_price_usd * (Decimal("1") - fallback_frac)

    stop_px = _format_level_decimal(stop_px)

    # Prefer verified metric target if directionally valid, else compute clean 2:1 R:R target
    target_px = Decimal("0")
    if isinstance(metrics, dict) and metrics.get("target_price_usd"):
        cand = to_decimal(metrics.get("target_price_usd"), default=Decimal("0"))
        if norm_dir == "SHORT" and Decimal("0") < cand < entry_price_usd - min_sep:
            target_px = cand
        elif norm_dir == "LONG" and cand > entry_price_usd + min_sep:
            target_px = cand

    if target_px <= Decimal("0"):
        risk = abs(entry_price_usd - stop_px)
        if norm_dir == "SHORT":
            target_px = max(entry_price_usd * Decimal("0.10"), entry_price_usd - (risk * Decimal("2")))
        else:
            target_px = entry_price_usd + (risk * Decimal("2"))

    target_px = _format_level_decimal(target_px)
    return stop_px, target_px


def derive_optional_target_price_str(
    *,
    entry_price_usd: Decimal | None,
    invalidation_price_usd: str | None,
    direction: str,
    metrics: dict[str, Any] | None = None,
) -> str | None:
    """Return a clean Decimal target price string for UI display when entry & stop/metric are known."""
    if entry_price_usd is None or entry_price_usd <= Decimal("0"):
        return None
    norm_dir = "SHORT" if "SHORT" in direction.strip().upper() else "LONG"
    min_sep = entry_price_usd * Decimal("0.01")
    if isinstance(metrics, dict) and metrics.get("target_price_usd"):
        cand = to_decimal(metrics.get("target_price_usd"), default=Decimal("0"))
        if (norm_dir == "SHORT" and Decimal("0") < cand < entry_price_usd - min_sep) or (
            norm_dir == "LONG" and cand > entry_price_usd + min_sep
        ):
            return format(_format_level_decimal(cand), "f").rstrip("0").rstrip(".") or "0"
    if invalidation_price_usd:
        inv_d = to_decimal(invalidation_price_usd, default=Decimal("0"))
        valid_stop = (norm_dir == "SHORT" and inv_d > entry_price_usd + min_sep) or (
            norm_dir == "LONG" and Decimal("0") < inv_d < entry_price_usd - min_sep
        )
        if valid_stop:
            risk = abs(entry_price_usd - inv_d)
            tgt = (
                max(entry_price_usd * Decimal("0.10"), entry_price_usd - (risk * Decimal("2")))
                if norm_dir == "SHORT"
                else entry_price_usd + (risk * Decimal("2"))
            )
            return format(_format_level_decimal(tgt), "f").rstrip("0").rstrip(".") or "0"
    return None


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def auto_log_paper_trades(
    *,
    store: BiTemporalStore,
    setups: list[dict[str, Any]] | None = None,
    live_mark_prices: dict[str, Decimal] | None = None,
    min_score: Decimal | None = None,
    size_usd: Decimal | None = None,
    max_open: int | None = None,
    alert_reserve: int | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Automatically open forward-only paper trades for active actionable setups (zero retrospective PnL).

    Score >= 80 (Telegram alert-grade) setups are evaluated first and may use up to `alert_reserve`
    additional slots beyond `max_open` so lower-scoring 70-79 trades can never starve high-conviction alerts.
    """
    ref_now = now or datetime.now(timezone.utc)
    score_floor = min_score if min_score is not None else get_paper_min_score()
    pos_size = size_usd if size_usd is not None else get_paper_size_usd()
    open_cap = max_open if max_open is not None else get_paper_max_open()
    reserve = max(0, alert_reserve) if alert_reserve is not None else get_paper_alert_reserve()
    hard_cap = open_cap + reserve

    open_trades = store.list_journal_trades(status="OPEN", limit=0)
    open_paper_count = sum(1 for t in open_trades if t.get("trade_mode") == "paper_auto")
    if open_paper_count >= hard_cap:
        return []

    candidates = (
        list(setups)
        if setups is not None
        else store.list_opportunity_setups(status="OPEN", min_score=score_floor, limit=25)
    )
    candidates.sort(key=lambda s: to_decimal(s.get("score")), reverse=True)

    opened: list[dict[str, Any]] = []
    for setup in candidates:
        if open_paper_count >= hard_cap:
            break
        score_d = to_decimal(setup.get("score"))
        if score_d < score_floor:
            continue
        is_alert_grade = score_d >= ALERT_PRIORITY_MIN_SCORE
        if not is_alert_grade and open_paper_count >= open_cap:
            continue

        # Never admit already-expired setups into live paper trading
        resolve_dt = _parse_iso_utc(setup.get("resolve_at_utc"))
        if resolve_dt is not None and resolve_dt <= ref_now:
            continue

        setup_id = str(setup.get("setup_id") or "").strip()
        sym = str(setup.get("asset_symbol") or "").strip().upper()
        direction = str(setup.get("direction") or "LONG")
        if not sym:
            continue
        if setup_id and store.has_journal_trade_for_setup(setup_id):
            continue
        if store.has_open_journal_trade_for_symbol(sym, direction=direction):
            continue

        # Forward-only entry price: prefer live mark price; only use setup reference price if freshly minted (<=30m)
        live_px = live_mark_prices.get(sym) if live_mark_prices is not None else None
        if live_px is not None and live_px > Decimal("0"):
            entry_px = live_px
            use_setup_levels = False
            created_dt = _parse_iso_utc(setup.get("created_at_utc"))
            if created_dt is not None and (ref_now - created_dt) <= timedelta(minutes=MAX_FALLBACK_REF_AGE_MINUTES):
                use_setup_levels = True
        else:
            created_dt = _parse_iso_utc(setup.get("created_at_utc"))
            if created_dt is not None and (ref_now - created_dt) > timedelta(minutes=MAX_FALLBACK_REF_AGE_MINUTES):
                continue
            entry_px = to_decimal(setup.get("reference_price_usd"), default=Decimal("0"))
            use_setup_levels = True

        if entry_px <= Decimal("0"):
            continue

        inv_obj = setup.get("invalidation")
        inv_cond = str(inv_obj.get("condition") or "") if (use_setup_levels and isinstance(inv_obj, dict)) else None
        metrics = setup.get("metrics") if (use_setup_levels and isinstance(setup.get("metrics"), dict)) else None
        stop_px, target_px = compute_stop_and_target_for_setup(
            entry_price_usd=entry_px,
            direction=direction,
            invalidation_condition=inv_cond,
            metrics=metrics,
        )
        engine = str(setup.get("primary_engine") or "scanner")
        horizon = str(setup.get("horizon") or "3d")
        trade = store.open_journal_trade(
            asset_symbol=sym,
            direction=direction,
            entry_price_usd=entry_px,
            display_name=str(setup.get("display_name") or sym),
            setup_id=setup_id or None,
            protocol_slug=setup.get("protocol_slug"),
            invalidation_price_usd=stop_px,
            target_price_usd=target_px,
            size_usd=pos_size,
            trade_mode="paper_auto",
            notes=f"Auto-paper · {engine} · score {score_d} · {horizon}",
            opened_at_utc=ref_now,
        )
        opened.append(trade)
        open_paper_count += 1

    return opened


def _build_journal_trigger_receipt(
    *,
    trade: dict[str, Any],
    trigger_kind: str,
    live_price_usd: Decimal,
    trigger_level_usd: Decimal | None,
    pnl_pct: Decimal,
    pnl_usd: Decimal | None,
    now: datetime,
) -> EvidenceReceipt:
    sym = str(trade["asset_symbol"]).upper()
    slug = str(trade.get("protocol_slug") or sym.lower())
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    metrics: dict[str, str] = {
        "trade_id": str(trade["trade_id"]),
        "asset_symbol": sym,
        "direction": str(trade["direction"]).upper(),
        "trigger_kind": trigger_kind,
        "entry_price_usd": str(trade["entry_price_usd"]),
        "live_price_usd": str(live_price_usd),
        "pnl_pct": str(pnl_pct),
        "pnl_abs_pct": str(abs(pnl_pct)),
    }
    if trigger_level_usd is not None:
        metrics["trigger_level_usd"] = str(trigger_level_usd)
    if pnl_usd is not None:
        metrics["pnl_usd"] = str(pnl_usd)
        metrics["pnl_abs_usd"] = str(abs(pnl_usd))

    payload_bytes = json.dumps(metrics, sort_keys=True).encode("utf-8")
    rid, psha = EvidenceReceipt.make_receipt_id(payload_bytes, "paper_trader.py", now_iso)
    asset = make_canonical_asset_for_signal(
        entry=None,
        fallback_slug=slug,
        chain_id="perp:hyperliquid",
    )
    return EvidenceReceipt(
        receipt_id=rid,
        canonical_asset=asset,
        verifier_name="paper_trader.py",
        script_sha256=_SCRIPT_SHA,
        source_id=f"hyperliquid_allMids:{sym}:{trade['trade_id']}",
        block_or_bar_ts=now_iso,
        observed_at_utc=now,
        status=EvidenceStatus.VERIFIED,
        freshness_ttl_sec=600,
        raw_payload_sha256=psha,
        extracted_metrics=metrics,
    )


def _format_journal_trigger_brief(
    *,
    trade: dict[str, Any],
    trigger_kind: str,
    live_price_usd: Decimal,
    trigger_level_usd: Decimal | None,
    pnl_pct: Decimal,
    pnl_usd: Decimal | None,
    auto_closed: bool,
    receipt_id: str,
) -> str:
    mode_tag = "[AUTO-PAPER]" if trade.get("trade_mode") == "paper_auto" else "[YOUR TRADE]"
    sym = str(trade["asset_symbol"]).upper()
    side = str(trade["direction"]).upper()
    entry_str = str(trade["entry_price_usd"])
    sign = "+" if pnl_pct > Decimal("0") else ""
    usd_part = ""
    if pnl_usd is not None:
        u_sign = "+" if pnl_usd > Decimal("0") else "-" if pnl_usd < Decimal("0") else ""
        usd_part = f" ({u_sign}${abs(pnl_usd):,.2f})"

    if trigger_kind == "stop":
        header = f"🛑 CRUX STOP HIT {mode_tag} — {sym} {side}"
        lvl_line = f"Stop level: ${trigger_level_usd} · Live mark: ${live_price_usd} [{receipt_id}]"
    elif trigger_kind == "target":
        header = f"🎯 CRUX TARGET HIT {mode_tag} — {sym} {side}"
        lvl_line = f"Target level: ${trigger_level_usd} · Live mark: ${live_price_usd} [{receipt_id}]"
    else:
        header = f"⏱️ CRUX HORIZON CLOSED {mode_tag} — {sym} {side}"
        lvl_line = f"Setup horizon expired · Exit mark: ${live_price_usd} [{receipt_id}]"

    action_line = (
        "Action: Auto-closed paper trade in Journal."
        if auto_closed
        else "Action: Open manual trade — review & close on https://crux.aiglobe.tech."
    )
    return "\n".join(
        [
            header,
            f"Entry: ${entry_str} · PnL: {sign}{pnl_pct}%{usd_part} [{receipt_id}]",
            lvl_line,
            action_line,
        ]
    )


async def evaluate_open_journal_triggers(
    *,
    store: BiTemporalStore,
    mark_prices: dict[str, Decimal] | None = None,
    notify: bool = True,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Check all OPEN journal trades against live prices for stop hits, target hits, and paper horizon expiry."""
    ref_now = now or datetime.now(timezone.utc)
    open_trades = store.list_journal_trades(status="OPEN", limit=0)
    if not open_trades:
        return {"checked": 0, "alerts_sent": 0, "auto_closed": 0, "events": []}

    marks = mark_prices if mark_prices is not None else await fetch_live_hl_mark_prices(use_cache=False)
    alerts_sent = 0
    auto_closed = 0
    events: list[dict[str, Any]] = []

    for trade in open_trades:
        sym = str(trade["asset_symbol"]).upper()
        live_px = marks.get(sym)
        if live_px is None or live_px <= Decimal("0"):
            continue

        side = str(trade["direction"]).upper()
        entry_px = to_decimal(trade.get("entry_price_usd"), default=Decimal("0"))
        if entry_px <= Decimal("0"):
            continue
        inv_px = to_decimal(trade.get("invalidation_price_usd"), default=Decimal("0"))
        tgt_px = to_decimal(trade.get("target_price_usd"), default=Decimal("0"))
        size_d = to_decimal(trade.get("size_usd"), default=Decimal("0"))
        is_paper = trade.get("trade_mode") == "paper_auto"

        stop_hit = (
            inv_px > Decimal("0")
            and ((side == "LONG" and live_px <= inv_px) or (side == "SHORT" and live_px >= inv_px))
        )
        target_hit = (
            tgt_px > Decimal("0")
            and ((side == "LONG" and live_px >= tgt_px) or (side == "SHORT" and live_px <= tgt_px))
        )

        trigger_kind: str | None = None
        trigger_level: Decimal | None = None
        if stop_hit and not trade.get("stop_alert_sent_at_utc"):
            trigger_kind = "stop"
            trigger_level = inv_px
        elif target_hit and not trade.get("target_alert_sent_at_utc"):
            trigger_kind = "target"
            trigger_level = tgt_px
        elif is_paper and trade.get("setup_id"):
            setup_row = store.get_opportunity_setup_by_id(str(trade["setup_id"]))
            resolve_dt = _parse_iso_utc(setup_row.get("resolve_at_utc")) if setup_row else None
            if resolve_dt is not None and ref_now >= resolve_dt:
                trigger_kind = "horizon"

        if trigger_kind is None:
            continue

        pnl_pct, pnl_usd = compute_trade_pnl_decimal(
            direction=side,
            entry_price_usd=entry_px,
            exit_or_mark_price_usd=live_px,
            size_usd=size_d if size_d > Decimal("0") else None,
        )

        did_close = False
        if is_paper:
            prev_notes = str(trade.get("notes") or "").strip()
            reason_tag = (
                f"Auto-closed on STOP HIT @ ${live_px}"
                if trigger_kind == "stop"
                else (
                    f"Auto-closed on TARGET HIT @ ${live_px}"
                    if trigger_kind == "target"
                    else f"Auto-closed at horizon expiry @ ${live_px}"
                )
            )
            merged_notes = f"{prev_notes} | {reason_tag}" if prev_notes else reason_tag
            store.close_journal_trade(
                str(trade["trade_id"]),
                exit_price_usd=live_px,
                notes=merged_notes,
                closed_at_utc=ref_now,
            )
            did_close = True
            auto_closed += 1

        delivered = False
        rcpt_id: str | None = None
        if notify:
            rcpt = _build_journal_trigger_receipt(
                trade=trade,
                trigger_kind=trigger_kind,
                live_price_usd=live_px,
                trigger_level_usd=trigger_level,
                pnl_pct=pnl_pct,
                pnl_usd=pnl_usd,
                now=ref_now,
            )
            store.upsert_receipt(rcpt)
            rcpt_id = rcpt.receipt_id
            brief = _format_journal_trigger_brief(
                trade=trade,
                trigger_kind=trigger_kind,
                live_price_usd=live_px,
                trigger_level_usd=trigger_level,
                pnl_pct=pnl_pct,
                pnl_usd=pnl_usd,
                auto_closed=did_close,
                receipt_id=rcpt.receipt_id,
            )
            # Fail-closed Universal Gate D2 verification before any external Telegram/Discord delivery
            lint = lint_markdown_output(brief, {rcpt.receipt_id: rcpt}, now=ref_now)
            if lint.passed:
                res = await deliver_delta_brief(
                    protocol_slug=sym,
                    domain=f"journal_{trigger_kind}_alert",
                    brief_text=brief,
                    receipt_ids=[rcpt.receipt_id],
                    store=store,
                    dry_run=dry_run,
                )
                delivered = dry_run or bool(res.channels_sent)
                if delivered:
                    alerts_sent += 1

        if trigger_kind in {"stop", "target"} and (did_close or not notify or delivered):
            store.mark_journal_alert_sent(str(trade["trade_id"]), kind=trigger_kind, sent_at_utc=ref_now)

        events.append(
            {
                "trade_id": trade["trade_id"],
                "asset_symbol": sym,
                "direction": side,
                "trade_mode": trade.get("trade_mode"),
                "trigger": trigger_kind,
                "live_price_usd": str(live_px),
                "pnl_pct": str(pnl_pct),
                "pnl_usd": str(pnl_usd) if pnl_usd is not None else None,
                "auto_closed": did_close,
                "receipt_id": rcpt_id,
                "gate_d2_delivered": delivered,
            }
        )

    return {
        "checked": len(open_trades),
        "alerts_sent": alerts_sent,
        "auto_closed": auto_closed,
        "events": events,
    }
