"""System operations: ledger, MCP lock, baselines, watchdog, resolver, ratchet, Telegram webhook & worker health."""

from __future__ import annotations

import asyncio
import hmac
import os
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ...daemon.filter_pipeline import MaterialityFilterPipeline
from ...daemon.telegram_bot import handle_telegram_update
from ...daemon.watchers import execute_watch_sweep_with_actions
from ...ledger.resolver import resolve_open_opportunities, resolve_open_predictions
from ...ledger.store import HashChainLedger, LedgerTamperError
from ...ratchet.baselines import (
    fetch_deribit_implied_prob,
    fetch_kalshi_baseline,
    fetch_polymarket_baseline,
)
from ...ratchet.shadow_runner import ShadowRatchetStore, draft_meta_postmortem_pr
from ...ratchet.stats_gate import evaluate_candidate_promotion
from ...security.mcp_pin import inspect_mcp_lock_status
from ..analytics import fmt_prob_pct
from ..context import DashboardContext, RatchetProposeRequest, WatchdogToggleRequest


def build_system_router(ctx: DashboardContext) -> APIRouter:
    router = APIRouter(tags=["system"])

    @router.get("/api/worker/health")
    async def api_worker_health() -> dict[str, Any]:
        """Report dedicated `crux-worker` heartbeat, WebSocket stream health, and active DB backend."""
        return ctx.get_worker_health_snapshot()

    @router.get("/api/ledger")
    async def api_ledger() -> dict[str, Any]:
        ledger = HashChainLedger(ctx.ledger_path)
        try:
            commits, resolutions = ledger.list_commits_and_resolutions()
            enriched: list[dict[str, Any]] = []
            for c in list(reversed(commits))[:40]:
                c_copy = dict(c)
                preds = []
                for p in c.get("falsifiable_predictions") or []:
                    p_copy = dict(p)
                    p_copy["p_model_pct"] = fmt_prob_pct(p.get("p_model"), "1")
                    p_copy["p_baseline_pct"] = fmt_prob_pct(p.get("p_baseline"), "1")
                    preds.append(p_copy)
                c_copy["falsifiable_predictions"] = preds
                enriched.append(c_copy)
            return {"intact": True, "commits": enriched, "resolutions": resolutions}
        except LedgerTamperError as exc:
            return {"intact": False, "error": str(exc), "commits": [], "resolutions": []}

    @router.get("/api/mcp-status")
    async def api_mcp_status() -> dict[str, Any]:
        return inspect_mcp_lock_status()

    @router.get("/api/baselines")
    async def api_baselines(query: str = Query("bitcoin"), currency: str = Query("BTC")) -> list[dict[str, Any]]:
        results = await asyncio.gather(
            fetch_polymarket_baseline(query=query),
            fetch_kalshi_baseline(),
            fetch_deribit_implied_prob(currency=currency),
            return_exceptions=True,
        )
        out: list[dict[str, Any]] = []
        for res in results:
            if isinstance(res, BaseException) or res is None:
                continue
            out.append(
                {
                    "venue": res.venue,
                    "market_id": res.market_id,
                    "question": res.question,
                    "p_baseline": str(res.p_baseline),
                    "p_baseline_pct": fmt_prob_pct(res.p_baseline, "0.1"),
                    "liquidity_or_oi_usd": str(res.liquidity_or_oi_usd),
                    "receipt_id": res.receipt.receipt_id,
                    "metrics": res.receipt.extracted_metrics,
                }
            )
        return out

    @router.get("/api/watchdog/status")
    async def api_watchdog_status(limit: int = Query(20, ge=1, le=50)) -> dict[str, Any]:
        store = ctx.get_store()
        snap = ctx.watchdog_ctrl.snapshot(store, limit=limit)
        snap["worker"] = ctx.get_worker_health_snapshot()
        return snap

    @router.post("/api/actions/watchdog/toggle")
    async def api_watchdog_toggle(req: WatchdogToggleRequest) -> dict[str, Any]:
        if req.enabled and os.getenv("CRUX_EXTERNAL_WORKER", "").strip() == "1":
            raise HTTPException(
                status_code=409,
                detail="Dedicated crux-worker manages background sweeps when CRUX_EXTERNAL_WORKER=1; cannot start duplicate in-process watchdog.",
            )
        if req.enabled:
            await ctx.watchdog_ctrl.start(
                interval_sec=req.interval_sec,
                slugs=req.slugs,
                scope=req.scope,
                selected_slug=req.selected_slug,
                notify=req.notify,
            )
        else:
            await ctx.watchdog_ctrl.stop()
        store = ctx.get_store()
        return ctx.watchdog_ctrl.snapshot(store)

    @router.post("/api/actions/resolve")
    async def api_resolve_forecasts(dry_run: bool = Query(True)) -> dict[str, Any]:
        async with ctx.watchdog_ctrl.scan_lock:
            previews = await resolve_open_predictions(
                ledger_path=ctx.ledger_path,
                vault_dir=ctx.vault_dir,
                dry_run=dry_run,
            )
            opp_graded = await resolve_open_opportunities(
                ledger_path=ctx.ledger_path,
                db_path=ctx.db_path,
                database_url=ctx.database_url,
                dry_run=dry_run,
            )
        due_count = sum(1 for p in previews if p.due)
        committed_count = sum(1 for p in previews if p.due and p.outcome is not None and not dry_run)
        return {
            "status": "ok",
            "dry_run": dry_run,
            "checked": len(previews),
            "due_count": due_count,
            "committed_count": committed_count,
            "opportunities_graded": len(opp_graded),
            "opportunity_resolutions": opp_graded,
            "previews": [
                {
                    "contract_id": p.contract_id,
                    "pred_id": p.pred_id,
                    "protocol_slug": p.protocol_slug,
                    "due": p.due,
                    "resolve_at_utc": p.resolve_at_utc,
                    "outcome": p.outcome,
                    "receipt_id": p.receipt_id,
                    "note": p.note,
                }
                for p in previews[:30]
            ],
        }

    @router.post("/api/actions/ratchet/propose")
    async def api_ratchet_propose(req: RatchetProposeRequest | None = None) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        base_playbook = ctx.vault_dir / "playbooks" / "forensic-base.md"
        cand_dir = ctx.vault_dir / "playbooks" / "candidates"
        cand_dir.mkdir(parents=True, exist_ok=True)
        ratchet = ShadowRatchetStore(ctx.shadow_db_path)
        next_trial = ratchet.get_cumulative_n_trials() + 1
        cand_id = f"cand-{now.strftime('%Y%m%d-%H%M%S')}-t{next_trial}"
        cand_path = cand_dir / f"{cand_id}.md"
        base_text = base_playbook.read_text(encoding="utf-8") if base_playbook.exists() else "# Crux Forensic Playbook\n"
        custom_note = (req.note.strip() if req and req.note else "") or (
            "Prospective forward-only challenger candidate registered via Crux Console (Gate V5.1: zero back-replay)."
        )
        patch_block = (
            f"\n\n## Prospective Shadow Candidate (`{cand_id}` — HUMAN PR APPROVAL REQUIRED)\n"
            f"- **Created (UTC):** {now.strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
            f"- **Hypothesis / Refinement:** {custom_note}\n"
            "- **Anti-Leakage Invariant (Gate V5.1):** Strictly forward out-of-sample evaluation only.\n"
        )
        cand_path.write_text(base_text.rstrip() + patch_block, encoding="utf-8")
        cand = ratchet.register_candidate(
            candidate_id=cand_id,
            parent_playbook=str(base_playbook),
            candidate_path=cand_path,
            created_at_utc=now,
        )
        return {
            "status": "ok",
            "candidate_id": cand.candidate_id,
            "trial_number": cand.trial_number,
            "created_at_utc": cand.created_at_utc.isoformat(),
            "candidate_path": str(cand_path),
            "playbook_sha256": cand.playbook_sha256,
        }

    @router.post("/api/actions/ratchet/postmortem")
    async def api_ratchet_postmortem() -> dict[str, Any]:
        resolved_objs = ctx.collect_resolved_forecasts()
        ratchet = ShadowRatchetStore(ctx.shadow_db_path)
        cand, cand_path = draft_meta_postmortem_pr(
            resolved_forecasts=resolved_objs,
            base_playbook_path=ctx.vault_dir / "playbooks" / "forensic-base.md",
            candidates_dir=ctx.vault_dir / "playbooks" / "candidates",
            store=ratchet,
        )
        excerpt = "\n".join(cand_path.read_text(encoding="utf-8").splitlines()[-14:])
        return {
            "status": "ok",
            "candidate_id": cand.candidate_id,
            "trial_number": cand.trial_number,
            "resolved_analyzed": len(resolved_objs),
            "candidate_path": str(cand_path),
            "created_at_utc": cand.created_at_utc.isoformat(),
            "excerpt": excerpt,
        }

    @router.post("/api/actions/ratchet/evaluate/{candidate_id}")
    async def api_ratchet_evaluate(candidate_id: str) -> dict[str, Any]:
        ratchet = ShadowRatchetStore(ctx.shadow_db_path)
        try:
            cand = ratchet.get_candidate(candidate_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        pairs = ratchet.get_resolved_pairs(cand.candidate_id)
        dec = evaluate_candidate_promotion(
            candidate_id=cand.candidate_id,
            pairs=pairs,
            n_trials_cumulative=ratchet.get_cumulative_n_trials(),
        )
        return {
            "status": "ok",
            "candidate_id": dec.candidate_id,
            "approved_for_human_pr": dec.approved_for_human_pr,
            "n_resolved": dec.n_resolved,
            "n_trials_cumulative": dec.n_trials_cumulative,
            "kish_n_eff": str(dec.challenger_report.kish_n_eff),
            "challenger_bss": str(dec.challenger_report.brier_skill_score),
            "champion_bss": str(dec.champion_report.brier_skill_score),
            "challenger_ece": str(dec.challenger_report.ece_10bin),
            "dsr_probability": dec.dsr_probability,
            "blocking_reasons": dec.blocking_reasons,
        }

    @router.post("/api/actions/watch-once")
    async def api_watch_once(
        slugs: str | None = Query(None),
        dry_run: bool = Query(False),
    ) -> dict[str, Any]:
        store = ctx.get_store()
        pipe = MaterialityFilterPipeline(store)
        s_list = [s.strip() for s in slugs.split(",") if s.strip()] if slugs else None
        res = await execute_watch_sweep_with_actions(
            store=store,
            pipeline=pipe,
            vault_dir=ctx.vault_dir,
            slugs=s_list,
            llm_patch=False,
            dry_run=dry_run,
        )
        summary: dict[str, Any] = {
            "protocols": res.protocols,
            "seeded_claims": res.seeded_claims,
            "events_generated": res.events_generated,
            "admitted": res.admitted,
            "patches_committed": res.patches_committed,
            "alerts_sent": res.alerts_sent,
            "btc_delta_pct": res.btc_delta_pct,
        }
        ctx.watchdog_ctrl.record_cycle(summary, source="manual_sweep", slugs=s_list)
        return summary

    @router.post("/api/telegram/webhook")
    async def api_telegram_webhook(request: Request) -> JSONResponse:
        """Fail-closed Telegram Co-Pilot webhook verified by X-Telegram-Bot-Api-Secret-Token (CRUX-30)."""
        expected_secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
        provided_secret = request.headers.get("x-telegram-bot-api-secret-token", "").strip()
        if not expected_secret or not hmac.compare_digest(
            provided_secret.encode("utf-8"), expected_secret.encode("utf-8")
        ):
            return JSONResponse(status_code=403, content={"detail": "Invalid or unconfigured Telegram webhook secret."})
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Expected JSON object update")
        store = ctx.get_store()
        dry_run = os.getenv("CRUX_TELEGRAM_WEBHOOK_DRY_RUN", "0").strip() == "1"
        result = await handle_telegram_update(payload, store=store, dry_run=dry_run)
        return JSONResponse(result)

    return router
