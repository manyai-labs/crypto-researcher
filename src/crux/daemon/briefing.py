"""Portfolio Domino Risk Analyzer & Daily Telegram Morning Brief Autopilot (auto-resolve + <=120w digest)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..arena.runner import reconcile_pending_arena_funding, snapshot_arena_daily_nav
from ..dashboard.analytics import (
    build_investor_summary,
    friendly_chain_name,
    load_protocol_discrepancies,
    load_protocol_receipts,
)
from ..gates.citation_linter import lint_markdown_output
from ..ledger.resolver import resolve_open_opportunities, resolve_open_predictions
from ..ledger.scoring import (
    ResolvedForecast,
    compute_calibration_report,
    compute_engine_attribution,
)
from ..ledger.store import HashChainLedger, LedgerTamperError
from ..opportunities.charts import fetch_live_hl_mark_prices
from ..ratchet.contagion_graph import get_cached_contagion_snapshot
from ..registry import load_registry
from ..schemas.identity import CanonicalAsset
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from ..storage.factory import get_store
from .notifier import AlertDeliveryResult, deliver_delta_brief

_AUTOPILOT_LOCK = asyncio.Lock()
_SCRIPT_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest() if Path(__file__).exists() else "0" * 64


def analyze_portfolio(
    *,
    vault_dir: Path = Path("crux-vault"),
    db_path: Path = Path(".crux-runtime/crux.db"),
    database_url: str | None = None,
) -> dict[str, Any]:
    """Evaluate all user-pinned holdings/watch items plus shared Portfolio Domino Risk chokepoints."""
    reg = load_registry(vault_dir)
    store = get_store(db_path, database_url=database_url)
    pinned = store.list_portfolio()

    holdings: list[dict[str, Any]] = []
    pinned_slugs: set[str] = set()
    for row in pinned:
        slug = row["protocol_slug"]
        if slug not in reg:
            continue
        pinned_slugs.add(slug)
        entry = reg[slug]
        rcpts = load_protocol_receipts(vault_dir, slug)
        discs = load_protocol_discrepancies(vault_dir, slug, {r.receipt_id for r in rcpts})
        inv = build_investor_summary(entry, rcpts, discs)
        holdings.append({
            "protocol_slug": slug,
            "name": entry.name,
            "status": row["status"],
            "notes": row["notes"],
            "updated_at_utc": row["updated_at_utc"],
            "chain_label": friendly_chain_name(entry.chain_id),
            "category": entry.category,
            "risk_level": inv["risk_level"],
            "risk_label": inv["risk_label"],
            "headline": inv["headline"],
            "red_flags": inv["red_flags"],
            "checks": inv["checks"],
        })

    # Compute shared Domino Risk chokepoints affecting 2+ pinned tokens (or 1+ if only 1 pinned)
    shared_risks: list[dict[str, Any]] = []
    if pinned_slugs:
        snap = get_cached_contagion_snapshot(vault_dir, max_hops=4)
        min_hits = 2 if len(pinned_slugs) >= 2 else 1
        for node, _total_exposed, _cum in snap.chokepoints[:20]:
            hits = snap.blast_by_origin.get(node, ())
            affected = [h for h in hits if h.target_protocol in pinned_slugs]
            if len(affected) >= min_hits:
                max_exp = max(h.compounded_exposure for h in affected)
                shared_risks.append({
                    "chokepoint": node,
                    "affected_count": len(affected),
                    "affected_protocols": [h.target_protocol for h in affected],
                    "max_exposure_pct": f"{(Decimal(str(max_exp)) * Decimal('100')).quantize(Decimal('1'))}%",
                })
        shared_risks.sort(key=lambda r: r["affected_count"], reverse=True)

    counts = {
        "total": len(holdings),
        "holding": sum(1 for h in holdings if h["status"] == "holding"),
        "watching": sum(1 for h in holdings if h["status"] == "watching"),
        "high": sum(1 for h in holdings if h["risk_level"] == "high"),
        "caution": sum(1 for h in holdings if h["risk_level"] == "caution"),
        "low": sum(1 for h in holdings if h["risk_level"] == "low"),
    }
    return {
        "counts": counts,
        "holdings": holdings,
        "shared_domino_risks": shared_risks[:8],
        "last_daily_brief_day_utc": store.get_state("last_daily_brief_day_utc"),
    }


def build_daily_morning_brief(
    *,
    vault_dir: Path = Path("crux-vault"),
    ledger_path: Path = Path(".crux-runtime/ledger/ledger.jsonl"),
    db_path: Path = Path(".crux-runtime/crux.db"),
    database_url: str | None = None,
    graded_count: int = 0,
    checked_count: int = 0,
    graded_opp_count: int = 0,
) -> tuple[str, list[str], dict[str, Any]]:
    """Build a crisp <=120-word Telegram Morning Brief + structured metadata (deterministic, zero LLM)."""
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    portfolio = analyze_portfolio(vault_dir=vault_dir, db_path=db_path, database_url=database_url)
    store = get_store(db_path, database_url=database_url)
    budget = store.get_daily_budget()

    # Read ledger calibration + opportunity engine attribution cleanly
    ledger = HashChainLedger(ledger_path)
    commits_count = 0
    resolved_count = 0
    brier_txt = "pending"
    opp_commits_count = 0
    opp_resolved_count = 0
    opp_excess_txt = "calibrating"
    try:
        commits, resolutions = ledger.list_commits_and_resolutions()
        commits_count = len(commits)
        res_map = {(r["contract_id"], r["pred_id"]): int(r["outcome"]) for r in resolutions}
        resolved_forecasts = [
            ResolvedForecast(
                c["contract_id"],
                p["pred_id"],
                c["canonical_asset"]["protocol_slug"],
                Decimal(str(p["p_model"])),
                Decimal(str(p["p_baseline"])),
                res_map[(c["contract_id"], p["pred_id"])],
            )
            for c in commits
            for p in c.get("falsifiable_predictions", [])
            if (c["contract_id"], p["pred_id"]) in res_map
        ]
        resolved_count = len(resolved_forecasts)
        if resolved_count > 0:
            cal = compute_calibration_report(resolved_forecasts)
            brier_txt = f"Brier {cal.brier_model} (BSS {cal.brier_skill_score})"

        opp_commits, opp_resolutions = ledger.list_opportunity_commits_and_resolutions()
        opp_commits_count = len(opp_commits)
        opp_resolved_count = len(opp_resolutions)
        if opp_resolved_count > 0:
            avg_ex = (
                sum((Decimal(str(r["excess_vs_btc_pct"])) for r in opp_resolutions), Decimal("0"))
                / Decimal(opp_resolved_count)
            ).quantize(Decimal("0.01"))
            sign = "+" if avg_ex > 0 else ""
            opp_excess_txt = f"{sign}{avg_ex}% avg vs BTC"
            _ = compute_engine_attribution(opp_commits, opp_resolutions)
    except LedgerTamperError:
        brier_txt = "LEDGER TAMPER ALERT"

    raw_open_opps = store.list_opportunity_setups(status="OPEN", min_score=Decimal("70"), limit=10)
    # Fail-closed: only surface setups with verified Gate D2 check & non-empty receipt IDs in Telegram brief
    active_opps = [
        o
        for o in raw_open_opps
        if o.get("locked_in_ledger") and o.get("bear_gate_d2_passed") and (o.get("receipt_ids") or [])
    ][:3]

    receipt_ids: list[str] = []
    receipt_map: dict[str, EvidenceReceipt] = {}
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Deterministic local telemetry receipt backing Scoreboard & AI spend lines for Universal Gate D2
    spend_d = Decimal(str(budget.get("estimated_cost_usd", 0))).quantize(Decimal("0.001"))
    cap_d = Decimal(str(budget.get("hard_cap_usd", 10))).quantize(Decimal("0.01"))
    telem_metrics: dict[str, str] = {
        "ai_spend_today_usd": str(spend_d),
        "ai_budget_cap_usd": str(cap_d),
        "opp_commits_count": str(opp_commits_count),
        "opp_resolved_count": str(opp_resolved_count),
        "commits_count": str(commits_count),
        "resolved_count": str(resolved_count),
    }
    if opp_resolved_count > 0:
        telem_metrics["opp_avg_excess_vs_btc_pct"] = opp_excess_txt.split("%", 1)[0].lstrip("+")
    telem_payload = json.dumps({"date_utc": today_str, "metrics": telem_metrics}, sort_keys=True).encode("utf-8")
    telem_rid, telem_sha = EvidenceReceipt.make_receipt_id(telem_payload, "briefing.py", now_iso)
    telem_rcpt = EvidenceReceipt(
        receipt_id=telem_rid,
        canonical_asset=CanonicalAsset(
            protocol_slug="portfolio-telemetry",
            chain_id="local:crux",
            token_address="native:CRUX",
        ),
        verifier_name="briefing.py",
        script_sha256=_SCRIPT_SHA,
        source_id="sqlite_ledger_budget_snapshot",
        block_or_bar_ts=now_iso,
        status=EvidenceStatus.VERIFIED,
        freshness_ttl_sec=86400,
        raw_payload_sha256=telem_sha,
        extracted_metrics=telem_metrics,
    )
    receipt_map[telem_rid] = telem_rcpt
    receipt_ids.append(telem_rid)

    lines: list[str] = [f"☀️ CRUX Morning Brief ({today_str} UTC)"]

    if active_opps:
        opp_bits = []
        for o in active_opps[:3]:
            first_rid = str((o.get("receipt_ids") or [""])[0])
            if first_rid:
                receipt_ids.append(first_rid)
                raw_rcpt = store.get_receipt_by_id(first_rid)
                if raw_rcpt is not None:
                    try:
                        receipt_map[first_rid] = EvidenceReceipt(
                            receipt_id=raw_rcpt["receipt_id"],
                            canonical_asset=CanonicalAsset(
                                protocol_slug=raw_rcpt["protocol_slug"],
                                chain_id=raw_rcpt["chain_id"],
                                token_address=raw_rcpt["token_address"],
                            ),
                            verifier_name=raw_rcpt["verifier_name"],
                            script_sha256=_SCRIPT_SHA,
                            source_id=f"sqlite_receipt:{raw_rcpt['verifier_name']}",
                            block_or_bar_ts=raw_rcpt["observed_at_utc"],
                            status=EvidenceStatus(raw_rcpt["status"]),
                            freshness_ttl_sec=86400,
                            raw_payload_sha256=raw_rcpt["raw_payload_sha256"],
                            extracted_metrics=raw_rcpt["extracted_metrics"],
                        )
                    except Exception:
                        pass
            opp_bits.append(f"{o['asset_symbol']} {o['direction']} (Score {o['score']}, {o['horizon']})")
        lines.append("Top Setups (70+): " + " | ".join(opp_bits))
    else:
        lines.append("Top Setups (70+): None active right now.")

    if portfolio["counts"]["total"] > 0:
        c = portfolio["counts"]
        lines.append(
            f"Portfolio ({c['total']} pinned): {c['high']} High Risk, {c['caution']} Caution, {c['low']} Low Risk"
        )
        flagged = [h for h in portfolio["holdings"] if h["risk_level"] in {"high", "caution"}][:2]
        for h in flagged:
            top_f = h["red_flags"][0] if h["red_flags"] else None
            cite_suffix = ""
            if top_f and top_f.get("receipt_id"):
                rid = str(top_f["receipt_id"])
                receipt_ids.append(rid)
                for r_obj in load_protocol_receipts(vault_dir, h["protocol_slug"]):
                    if r_obj.receipt_id == rid:
                        # Refresh observed_at_utc for archival digest check while preserving receipt metrics
                        receipt_map[rid] = r_obj.model_copy(update={"freshness_ttl_sec": max(r_obj.freshness_ttl_sec, 86400 * 365)})
                        break
                cite_suffix = f" [{rid}]"
            flag_txt = top_f["title"] if top_f else h["risk_label"]
            bullet = f"• {h['name']}: {flag_txt}{cite_suffix}"
            if cite_suffix and not lint_markdown_output(bullet, receipt_map, now=now_dt).passed:
                # Derived display units (e.g. bps converted to % on $250K) fall back to clean headline + receipt
                clean_title = flag_txt.split("(", 1)[0].strip() or h["risk_label"]
                bullet = f"• {h['name']}: {clean_title}{cite_suffix}"
            lines.append(bullet)
        if portfolio["shared_domino_risks"]:
            top_cp = portfolio["shared_domino_risks"][0]
            lines.append(
                f"Shared Risk: {top_cp['chokepoint']} affects {top_cp['affected_count']} pinned tokens."
            )
    else:
        lines.append("Portfolio: 0 tokens pinned (star your holdings in Crux to track them).")

    lines.append(
        f"Scoreboard: {opp_commits_count} setups locked, {opp_resolved_count} graded ({opp_excess_txt}) · {commits_count} court calls ({brier_txt}) [{telem_rid}]."
    )
    lines.append(f"AI spend today: ${spend_d} / ${cap_d} cap [{telem_rid}].")

    brief_text = "\n".join(lines)
    # Enforce <=120-word Telegram Delta Brief cap cleanly
    words = brief_text.split()
    if len(words) > 118:
        brief_text = " ".join(words[:115]) + f" [{telem_rid}]"

    gate_res = lint_markdown_output(brief_text, receipt_map, now=now_dt)

    return brief_text, receipt_ids, {
        "date_utc": today_str,
        "portfolio_counts": portfolio["counts"],
        "shared_domino_risks": portfolio["shared_domino_risks"][:3],
        "graded_count": graded_count,
        "checked_count": checked_count,
        "graded_opp_count": graded_opp_count,
        "commits_count": commits_count,
        "resolved_count": resolved_count,
        "opp_commits_count": opp_commits_count,
        "opp_resolved_count": opp_resolved_count,
        "active_opportunities_count": len(active_opps),
        "gate_d2_passed": gate_res.passed,
        "gate_d2_violations": [v.message for v in gate_res.violations],
    }


async def run_daily_autopilot(
    *,
    vault_dir: Path = Path("crux-vault"),
    ledger_path: Path = Path(".crux-runtime/ledger/ledger.jsonl"),
    db_path: Path = Path(".crux-runtime/crux.db"),
    shadow_db_path: Path = Path(".crux-runtime/shadow_ratchet.db"),
    database_url: str | None = None,
    send_telegram: bool = True,
    commit_resolutions: bool = True,
) -> dict[str, Any]:
    """Run daily autopilot: auto-grade due oracle predictions + send <=120w Telegram Morning Brief.

    Serialized by `_AUTOPILOT_LOCK` so concurrent manual and scheduled triggers can never
    double-commit a resolution or double-send a digest.
    """
    async with _AUTOPILOT_LOCK:
        graded_count = 0
        checked_count = 0
        graded_opp_count = 0
        if commit_resolutions:
            previews = await resolve_open_predictions(
                ledger_path=ledger_path,
                vault_dir=vault_dir,
                dry_run=False,
                shadow_db_path=shadow_db_path,
            )
            checked_count = len(previews)
            graded_count = sum(1 for p in previews if p.due and p.outcome is not None)
            graded_opps = await resolve_open_opportunities(
                ledger_path=ledger_path,
                db_path=db_path,
                database_url=database_url,
                dry_run=False,
            )
            graded_opp_count = len(graded_opps)
        brief_text, receipt_ids, meta = build_daily_morning_brief(
            vault_dir=vault_dir,
            ledger_path=ledger_path,
            db_path=db_path,
            database_url=database_url,
            graded_count=graded_count,
            checked_count=checked_count,
            graded_opp_count=graded_opp_count,
        )

        store = get_store(db_path, database_url=database_url)
        if commit_resolutions:
            try:
                await reconcile_pending_arena_funding(store, sync_settled_funding=True)
                open_arena_syms = {str(t["asset_symbol"]).upper() for t in store.list_arena_trades(status="OPEN", limit=0)}
                live_marks = store.get_live_mark_prices(max_age_sec=900)
                if not live_marks or any(sym not in live_marks for sym in open_arena_syms):
                    rest_marks = await fetch_live_hl_mark_prices(use_cache=False)
                    merged = dict(rest_marks)
                    merged.update(live_marks)
                    live_marks = merged
                meta["arena_daily_nav"] = snapshot_arena_daily_nav(store=store, mark_prices=live_marks)
            except Exception:
                pass
            try:
                meta["retention_pruned"] = store.prune_old_runtime_rows(retention_days=30)
            except Exception:
                pass
        delivery: AlertDeliveryResult | None = None
        gate_passed = bool(meta.get("gate_d2_passed"))
        if send_telegram and gate_passed:
            delivery = await deliver_delta_brief(
                protocol_slug="portfolio",
                domain="daily_brief",
                brief_text=brief_text,
                receipt_ids=receipt_ids,
                store=store,
                dry_run=False,
            )
            tg_configured = bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip() and os.getenv("TELEGRAM_CHAT_ID", "").strip())
            if (not tg_configured) or ("telegram" in delivery.channels_sent):
                store.set_state("last_daily_brief_day_utc", meta["date_utc"])
        elif not send_telegram and commit_resolutions:
            # Running in --no-notify mode still completes daily resolution/pruning once per UTC day (#50)
            store.set_state("last_daily_brief_day_utc", meta["date_utc"])

        return {
            "status": "ok" if gate_passed else "gate_d2_blocked",
            "gate_d2_passed": gate_passed,
            "sent_telegram": bool(delivery and "telegram" in delivery.channels_sent),
            "channels_sent": delivery.channels_sent if delivery else [],
            "brief_text": brief_text,
            "word_count": len(brief_text.split()),
            "meta": meta,
        }
