"""Vault protocols, forensics, radar, comparison, contagion, audit/court & receipt routes (CRUX-32)."""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import ValidationError

from ...agents.crux_court import run_crux_court
from ...cli import _run_audit_async
from ...gates.citation_linter import lint_markdown_output
from ...ledger.scoring import ResolvedForecast, compute_calibration_report
from ...ledger.store import HashChainLedger, LedgerTamperError
from ...ratchet.contagion_graph import get_cached_contagion_snapshot
from ...ratchet.shadow_runner import ShadowRatchetStore
from ...ratchet.simulator import run_mechanism_stress_simulation
from ...registry import ProtocolEntry, append_protocol_to_registry, load_registry
from ...schemas.discrepancy import DiscrepancyRecord
from ...schemas.identity import build_tradoor_deep_link
from ...schemas.receipts import EvidenceReceipt, EvidenceStatus
from ...security.mcp_pin import inspect_mcp_lock_status
from ...security.prior_masker import mask_user_query
from ...security.quarantine import QuarantinedNarrative
from ...verifiers.lvr_lp_audit import is_lp_auditable_protocol, run_lvr_lp_audit
from ..analytics import (
    build_comparison_matrix,
    build_investor_summary,
    build_lvr_audit_summary,
    build_market_radar,
    fmt_bps_display,
    friendly_chain_name,
    latest_metric,
    load_protocol_discrepancies,
    load_protocol_receipts,
)
from ..auth import is_auth_enabled
from ..context import AddProtocolRequest, DashboardContext, _dossier_eval_timestamp

logger = logging.getLogger(__name__)


def _atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 text via same-directory temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def build_vault_router(ctx: DashboardContext) -> APIRouter:
    router = APIRouter(tags=["vault-and-forensics"])

    @router.get("/api/overview")
    def api_overview() -> dict[str, Any]:
        now_mono = time.monotonic()
        with ctx.vault_overview_lock:
            cached_stats = ctx.vault_overview_cache.get("stats")
            cache_valid = cached_stats is not None and now_mono < float(ctx.vault_overview_cache["expires_at"])
        if cache_valid and cached_stats is not None:
            protocols_total, dossiers_passed, total_receipts, verified_receipts, court_verdicts = cached_stats
        else:
            reg = load_registry(ctx.vault_dir)
            dossiers_passed = 0
            total_receipts = 0
            verified_receipts = 0
            court_verdicts = 0
            for slug in reg:
                rcpts = load_protocol_receipts(ctx.vault_dir, slug)
                total_receipts += len(rcpts)
                verified_receipts += sum(1 for r in rcpts if r.status == EvidenceStatus.VERIFIED)
                dossier = ctx.vault_dir / "protocols" / slug / "dossier.md"
                if dossier.exists():
                    md_text = dossier.read_text(encoding="utf-8")
                    rmap = {r.receipt_id: r for r in rcpts}
                    if lint_markdown_output(md_text, rmap, now=_dossier_eval_timestamp(md_text)).passed:
                        dossiers_passed += 1
                if (ctx.vault_dir / "protocols" / slug / "court_verdict.md").exists():
                    court_verdicts += 1
            protocols_total = len(reg)
            with ctx.vault_overview_lock:
                ctx.vault_overview_cache["stats"] = (
                    protocols_total,
                    dossiers_passed,
                    total_receipts,
                    verified_receipts,
                    court_verdicts,
                )
                ctx.vault_overview_cache["expires_at"] = now_mono + 30.0

        ledger = HashChainLedger(ctx.ledger_path)
        ledger_intact = True
        commits: list[dict[str, Any]] = []
        resolutions: list[dict[str, Any]] = []
        try:
            commits, resolutions = ledger.list_commits_and_resolutions()
        except LedgerTamperError:
            ledger_intact = False

        res_map = {(r["contract_id"], r["pred_id"]): int(r["outcome"]) for r in resolutions}
        resolved_objs = [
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
        cal = compute_calibration_report(resolved_objs)
        store = ctx.get_store()
        tel = store.get_telemetry()
        ratchet = ShadowRatchetStore(ctx.shadow_db_path)

        return {
            "auth_enabled": is_auth_enabled(),
            "storage_backend": store.backend_name,
            "protocols_total": protocols_total,
            "gate_d2_passed": dossiers_passed,
            "court_verdicts_count": court_verdicts,
            "total_receipts": total_receipts,
            "verified_receipts": verified_receipts,
            "ledger": {
                "intact": ledger_intact,
                "commits": len(commits),
                "resolved": cal.n_total,
                "kish_n_eff": str(cal.kish_n_eff),
                "brier_model": str(cal.brier_model),
                "brier_baseline": str(cal.brier_baseline),
                "bss": str(cal.brier_skill_score),
                "ece": str(cal.ece_10bin),
                "murphy_reliability": str(cal.murphy_reliability),
                "murphy_resolution": str(cal.murphy_resolution),
                "murphy_uncertainty": str(cal.murphy_uncertainty),
            },
            "budget": store.get_daily_budget(),
            "mcp_lock": inspect_mcp_lock_status(),
            "watchdog": {
                "total_events": tel.total_events,
                "filtered_zero_llm": tel.filtered_zero_llm,
                "zero_llm_filter_pct": tel.zero_llm_filter_pct,
                "emitted_alerts": tel.emitted_alerts,
                "false_positive_pct": tel.false_positive_pct,
            },
            "ratchet": {
                "n_trials_cumulative": ratchet.get_cumulative_n_trials(),
                "candidates": [
                    {
                        "candidate_id": c.candidate_id,
                        "trial_number": c.trial_number,
                        "status": c.status,
                        "created_at_utc": c.created_at_utc.isoformat(),
                        "resolved_pairs": len(ratchet.get_resolved_pairs(c.candidate_id)),
                    }
                    for c in ratchet.list_candidates()
                ],
            },
        }

    @router.get("/api/protocols")
    def api_protocols() -> list[dict[str, Any]]:
        reg = load_registry(ctx.vault_dir)
        store = ctx.get_store()
        portfolio_map = {item["protocol_slug"]: item["status"] for item in store.list_portfolio()}
        items: list[dict[str, Any]] = []
        for slug, entry in reg.items():
            rcpts = load_protocol_receipts(ctx.vault_dir, slug)
            ver = sum(1 for r in rcpts if r.status == EvidenceStatus.VERIFIED)
            dossier_exists = (ctx.vault_dir / "protocols" / slug / "dossier.md").exists()
            court_exists = (ctx.vault_dir / "protocols" / slug / "court_verdict.md").exists()
            claims = store.list_active_claims(slug)
            discs = load_protocol_discrepancies(ctx.vault_dir, slug, {r.receipt_id for r in rcpts})
            inv_sum = build_investor_summary(entry, rcpts, discs)
            r_lvl = inv_sum["risk_level"]
            health = "critical" if r_lvl == "high" else ("warn" if r_lvl == "caution" else "verified")
            risk_label = "High Risk" if r_lvl == "high" else ("Caution" if r_lvl == "caution" else "Low Risk")
            slip_250k = latest_metric(rcpts, "sell_impact_250k_bps")
            lvr_sum = build_lvr_audit_summary(rcpts)
            items.append(
                {
                    "slug": slug,
                    "name": entry.name,
                    "category": entry.category,
                    "tier": entry.tier,
                    "chain_id": entry.chain_id,
                    "chain_label": friendly_chain_name(entry.chain_id),
                    "token_address": entry.token_address,
                    "tradoor_deep_link": build_tradoor_deep_link(entry.tradoor_market),
                    "receipts_verified": ver,
                    "receipts_total": len(rcpts),
                    "has_dossier": dossier_exists,
                    "has_court": court_exists,
                    "active_claims": len(claims),
                    "net_tvl_usd": latest_metric(rcpts, "net_deduplicated_tvl_usd"),
                    "annualized_fees_usd": latest_metric(rcpts, "annualized_fees_usd"),
                    "sell_impact_250k_bps": slip_250k,
                    "net_lp_yield_apr_pct": lvr_sum["net_lp_yield_apr_pct"] if lvr_sum else None,
                    "lvr_bleeding_flag": bool(lvr_sum["lvr_bleeding_flag"]) if lvr_sum else False,
                    "health": health,
                    "risk_label": risk_label,
                    "portfolio_status": portfolio_map.get(slug),
                }
            )
        return items

    @router.get("/api/protocols/{slug}")
    def api_protocol_detail(slug: str, monthly_unlock_usd: str = Query("5000000")) -> dict[str, Any]:
        reg = load_registry(ctx.vault_dir)
        if slug not in reg:
            raise HTTPException(status_code=404, detail=f"Unknown protocol: {slug}")
        entry = reg[slug]
        proto_dir = ctx.vault_dir / "protocols" / slug
        rcpts = load_protocol_receipts(ctx.vault_dir, slug)
        dossier_md = (proto_dir / "dossier.md").read_text(encoding="utf-8") if (proto_dir / "dossier.md").exists() else ""
        court_md = (proto_dir / "court_verdict.md").read_text(encoding="utf-8") if (proto_dir / "court_verdict.md").exists() else ""
        rmap = {r.receipt_id: r for r in rcpts}
        dossier_gate_passed = (
            lint_markdown_output(dossier_md, rmap, now=_dossier_eval_timestamp(dossier_md)).passed
            if dossier_md
            else False
        )
        receipts_fresh_now = lint_markdown_output(dossier_md, rmap).passed if dossier_md else False

        store = ctx.get_store()
        claims = [c.model_dump(mode="json") for c in store.list_active_claims(slug)]
        portfolio_item = next((p for p in store.list_portfolio() if p["protocol_slug"] == slug), None)
        discs = load_protocol_discrepancies(ctx.vault_dir, slug, {r.receipt_id for r in rcpts})
        investor_summary = build_investor_summary(entry, rcpts, discs)
        lvr_audit = build_lvr_audit_summary(rcpts)

        sim_data: dict[str, Any] | None = None
        if any(r.status == EvidenceStatus.VERIFIED for r in rcpts):
            scenarios, calc_rcpt = run_mechanism_stress_simulation(
                protocol_slug=slug,
                receipts=rcpts,
                monthly_unlock_usd=monthly_unlock_usd,
                horizon_days=90,
            )
            sim_data = {
                "calc_receipt_id": calc_rcpt.calc_receipt_id,
                "scenarios": [
                    {
                        "scenario_name": s.scenario_name,
                        "projected_net_fees_usd": str(s.projected_net_fees_usd),
                        "projected_unlock_sell_usd": str(s.projected_unlock_sell_usd),
                        "net_flow_balance_usd": str(s.net_flow_balance_usd),
                        "projected_tvl_usd": str(s.projected_tvl_usd),
                        "estimated_exit_slippage_bps": str(s.estimated_exit_slippage_bps),
                        "estimated_exit_slippage_display": fmt_bps_display(str(s.estimated_exit_slippage_bps)),
                        "solvency_flag": s.solvency_flag,
                    }
                    for s in scenarios
                ],
            }

        return {
            "protocol": entry.model_dump(mode="json"),
            "tradoor_deep_link": build_tradoor_deep_link(entry.tradoor_market),
            "portfolio_status": portfolio_item["status"] if portfolio_item else None,
            "investor_summary": investor_summary,
            "lvr_audit": lvr_audit,
            "lvr_auditable": is_lp_auditable_protocol(entry),
            "kpis": {
                "gross_tvl_usd": latest_metric(rcpts, "gross_tvl_usd"),
                "net_tvl_usd": latest_metric(rcpts, "net_deduplicated_tvl_usd"),
                "excluded_tvl_pct": latest_metric(rcpts, "excluded_tvl_pct"),
                "annualized_fees_usd": latest_metric(rcpts, "annualized_fees_usd"),
                "fees_30d_usd": latest_metric(rcpts, "fees_30d_usd"),
                "revenue_30d_usd": latest_metric(rcpts, "revenue_30d_usd"),
                "revenue_to_fees_pct": latest_metric(rcpts, "revenue_to_fees_pct"),
                "fdv_usd": latest_metric(rcpts, "fdv_usd"),
                "mid_price_usd": latest_metric(rcpts, "mid_price_usd"),
                "depth_2pct_usd": latest_metric(rcpts, "cex_depth_plus_minus_2pct_usd"),
                "sell_impact_250k_bps": latest_metric(rcpts, "sell_impact_250k_bps"),
                "dex_sell_impact_50k_bps": latest_metric(rcpts, "dex_sell_impact_50k_bps"),
                "elr_250k": latest_metric(rcpts, "executable_liquidity_ratio_250k"),
                "proxy_standard": latest_metric(rcpts, "proxy_standard"),
                "is_token_2022": latest_metric(rcpts, "is_token_2022"),
                "mint_authority_active": latest_metric(rcpts, "mint_authority_active"),
                "program_upgradeable": latest_metric(rcpts, "program_upgradeable"),
                "extension_count": latest_metric(rcpts, "extension_count"),
                "commits_90d_substantive": latest_metric(rcpts, "commits_90d_substantive"),
                "snapshot_top3_voter_pct": latest_metric(rcpts, "snapshot_top3_voter_pct"),
                "snapshot_nakamoto_coeff": latest_metric(rcpts, "snapshot_nakamoto_coeff"),
                "gross_fee_apr_pct": lvr_audit["gross_fee_apr_pct"] if lvr_audit else None,
                "adjusted_lvr_apr_pct": lvr_audit["adjusted_lvr_apr_pct"] if lvr_audit else None,
                "total_lvr_apr_pct": lvr_audit["total_lvr_apr_pct"] if lvr_audit else None,
                "net_lp_yield_apr_pct": lvr_audit["net_lp_yield_apr_pct"] if lvr_audit else None,
                "ci_breakeven_fee_apr_pct": lvr_audit["ci_breakeven_fee_apr_pct"] if lvr_audit else None,
                "ci_expected_exit_days": lvr_audit["ci_expected_exit_days"] if lvr_audit else None,
            },
            "dossier_markdown": dossier_md,
            "dossier_gate_d2_passed": dossier_gate_passed,
            "receipts_fresh_now": receipts_fresh_now,
            "court_markdown": court_md,
            "receipts": [r.model_dump(mode="json") for r in rcpts],
            "active_claims": claims,
            "simulation": sim_data,
        }

    @router.get("/api/radar")
    def api_radar() -> dict[str, Any]:
        return build_market_radar(ctx.vault_dir)

    @router.get("/api/compare")
    def api_compare(slugs: str = Query("aave,compound,morpho")) -> dict[str, Any]:
        slug_list = [s.strip().lower() for s in slugs.split(",") if s.strip()]
        try:
            return build_comparison_matrix(slug_list, ctx.vault_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/contagion")
    def api_contagion(origin: str = Query("oracle:chainlink")) -> dict[str, Any]:
        t0 = time.perf_counter()
        snap = get_cached_contagion_snapshot(ctx.vault_dir, max_hops=4)
        hits = snap.blast_by_origin.get(origin, ())
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "origin": origin,
            "elapsed_ms": elapsed_ms,
            "hits": [
                {
                    "target_protocol": h.target_protocol,
                    "hop_depth": h.hop_depth,
                    "compounded_exposure": h.compounded_exposure,
                    "dependency_path": h.dependency_path,
                    "dependency_types": h.dependency_types,
                }
                for h in hits
            ],
            "chokepoints": [{"node": c[0], "exposed_count": c[1], "cumulative_exposure": c[2]} for c in snap.chokepoints[:10]],
            "edges": [dict(e) for e in snap.edges],
        }

    @router.post("/api/actions/lvr-audit/{slug}")
    async def api_run_lvr_audit(slug: str) -> dict[str, Any]:
        reg = load_registry(ctx.vault_dir)
        if slug not in reg:
            raise HTTPException(status_code=404, detail=f"Unknown protocol: {slug}")
        entry = reg[slug]
        proto_dir = ctx.vault_dir / "protocols" / slug
        disc_path = proto_dir / "discrepancies.jsonl"

        # Fail-closed: validate existing discrepancies.jsonl BEFORE mutating any file (matches api_run_court)
        existing: list[DiscrepancyRecord] = []
        if disc_path.exists():
            for line_no, raw_line in enumerate(disc_path.read_text(encoding="utf-8").splitlines(), start=1):
                if raw_line.strip():
                    try:
                        existing.append(DiscrepancyRecord.model_validate_json(raw_line))
                    except Exception as exc:
                        logger.warning("Corrupted discrepancy record in %s line %d: %s", disc_path, line_no, exc)
                        raise HTTPException(
                            status_code=409,
                            detail=f"Fail-closed: corrupted discrepancy record in {disc_path.name} line {line_no}",
                        ) from exc

        rcpt, discs = await run_lvr_lp_audit(entry, force=True, use_cache=False)
        rcpt_dir = proto_dir / "receipts"
        if rcpt is not None:
            _atomic_write_text(rcpt_dir / f"{rcpt.receipt_id}.json", rcpt.model_dump_json(indent=2))

        if rcpt is not None and rcpt.status == EvidenceStatus.VERIFIED:
            by_id = {d.discrepancy_id: d for d in existing}
            lvr_disc_id = f"DISC-{slug}-lvr-bleed"
            if discs:
                for d in discs:
                    by_id[d.discrepancy_id] = d
            else:
                by_id.pop(lvr_disc_id, None)
            new_disc_text = (
                "\n".join(d.model_dump_json() for d in by_id.values()) + "\n"
                if by_id
                else ""
            )
            if disc_path.exists() or by_id:
                _atomic_write_text(disc_path, new_disc_text)

        with ctx.vault_overview_lock:
            ctx.vault_overview_cache["expires_at"] = 0.0
        refreshed_rcpts = load_protocol_receipts(ctx.vault_dir, slug)
        return {
            "status": "ok",
            "receipt_id": rcpt.receipt_id if rcpt else None,
            "receipt_status": rcpt.status.value if rcpt else "SKIPPED",
            "failure_reason": rcpt.failure_reason if rcpt else None,
            "lvr_audit": build_lvr_audit_summary(refreshed_rcpts),
        }

    @router.post("/api/actions/audit/{slug}")
    async def api_run_audit(slug: str, llm: bool = Query(True)) -> dict[str, Any]:
        reg = load_registry(ctx.vault_dir)
        if slug not in reg:
            raise HTTPException(status_code=404, detail=f"Unknown protocol: {slug}")
        path, rcpts, discs, used_model = await _run_audit_async(
            reg[slug],
            vault_dir=ctx.vault_dir,
            ledger_path=ctx.ledger_path,
            raw_query=None,
            commit_forecast=True,
            enable_llm=llm,
        )
        with ctx.vault_overview_lock:
            ctx.vault_overview_cache["expires_at"] = 0.0
        return {
            "status": "ok",
            "dossier": str(path),
            "receipts_verified": sum(1 for r in rcpts if r.status == EvidenceStatus.VERIFIED),
            "receipts_total": len(rcpts),
            "flags": len(discs),
            "model": used_model,
        }

    @router.post("/api/actions/court/{slug}")
    async def api_run_court(slug: str) -> dict[str, Any]:
        reg = load_registry(ctx.vault_dir)
        if slug not in reg:
            raise HTTPException(status_code=404, detail=f"Unknown protocol: {slug}")
        entry = reg[slug]
        proto_dir = ctx.vault_dir / "protocols" / slug
        rcpts = load_protocol_receipts(ctx.vault_dir, slug)
        if not rcpts:
            _, rcpts, _, _ = await _run_audit_async(
                entry,
                vault_dir=ctx.vault_dir,
                ledger_path=ctx.ledger_path,
                raw_query=None,
                commit_forecast=False,
            )

        latest_by_source: dict[tuple[str, str], EvidenceReceipt] = {}
        for r in rcpts:
            key = (r.verifier_name, r.source_id)
            prev = latest_by_source.get(key)
            if prev is None or (prev.status != EvidenceStatus.VERIFIED and r.status == EvidenceStatus.VERIFIED):
                latest_by_source[key] = r
        selected_rcpts = list(latest_by_source.values())
        selected_ids = {r.receipt_id for r in selected_rcpts}

        discs: list[DiscrepancyRecord] = []
        disc_file = proto_dir / "discrepancies.jsonl"
        if disc_file.exists():
            for line_no, line in enumerate(disc_file.read_text(encoding="utf-8").splitlines(), start=1):
                if line.strip():
                    try:
                        d_obj = DiscrepancyRecord.model_validate_json(line)
                        if not d_obj.receipt_ids or any(rid in selected_ids for rid in d_obj.receipt_ids):
                            discs.append(d_obj)
                    except Exception as exc:
                        logger.error("Corrupted discrepancy record in %s line %d: %s", disc_file, line_no, exc)
                        raise HTTPException(
                            status_code=409,
                            detail=f"Fail-closed: corrupted discrepancy record in {disc_file.name} line {line_no}",
                        ) from exc
        narratives: list[QuarantinedNarrative] = []
        narr_file = proto_dir / "narratives.json"
        if narr_file.exists():
            try:
                narratives = [
                    QuarantinedNarrative.model_validate(item)
                    for item in json.loads(narr_file.read_text(encoding="utf-8"))
                ]
            except Exception as exc:
                logger.error("Corrupted narratives bundle in %s: %s", narr_file, exc)
                raise HTTPException(
                    status_code=409,
                    detail=f"Fail-closed: corrupted narratives file {narr_file.name}",
                ) from exc

        masked = mask_user_query(protocol_slug=slug, canonical_asset=entry.to_canonical_asset())
        res = await run_crux_court(
            entry=entry,
            masked=masked,
            receipts=selected_rcpts,
            discrepancies=discs,
            narratives=narratives,
        )
        ledger_committed = False
        shadow_recorded = False
        if res.passed_gate_d2:
            (proto_dir / "court_verdict.md").write_text(res.full_report_markdown, encoding="utf-8")
            with ctx.vault_overview_lock:
                ctx.vault_overview_cache["expires_at"] = 0.0
            if res.forecast_contract is not None:
                cdir = proto_dir / "contracts"
                cdir.mkdir(parents=True, exist_ok=True)
                (cdir / f"{res.forecast_contract.contract_id}.json").write_text(
                    res.forecast_contract.model_dump_json(indent=2),
                    encoding="utf-8",
                )
                ledger = HashChainLedger(ctx.ledger_path)
                ledger.commit_contract(res.forecast_contract)
                ledger_committed = True
                try:
                    shadow = ShadowRatchetStore(ctx.shadow_db_path)
                    for pred in res.forecast_contract.falsifiable_predictions:
                        shadow.record_live_shadow_forecast_for_active_candidates(
                            forecast_key=f"{res.forecast_contract.contract_id}:{pred.pred_id}",
                            protocol_slug=slug,
                            observed_at_utc=res.forecast_contract.created_at_utc,
                            p_champion=pred.p_model,
                            p_baseline=pred.p_baseline,
                        )
                    shadow_recorded = True
                except Exception:
                    logger.exception("Shadow Ratchet recording failed for contract %s", res.forecast_contract.contract_id)
        return {
            "status": "ok",
            "blue_d1": res.blue.passed_gate_d1,
            "red_d1": res.red.passed_gate_d1,
            "judge_model": res.judge_model,
            "judge_d2": res.passed_gate_d2,
            "ledger_committed": ledger_committed,
            "shadow_recorded": shadow_recorded,
            "elapsed_sec": res.elapsed_sec,
            "estimated_cost_usd": res.estimated_cost_usd,
            "quant_calc_id": res.quant_calc_receipt.calc_receipt_id if res.quant_calc_receipt else None,
            "contract_id": res.forecast_contract.contract_id if res.forecast_contract else None,
            "cruxes_count": len(res.unresolved_cruxes),
        }

    @router.post("/api/protocols")
    async def api_add_protocol(req: AddProtocolRequest) -> dict[str, Any]:
        def _clean_opt(val: str | None) -> str | None:
            return val.strip() if isinstance(val, str) and val.strip() else None

        try:
            entry = ProtocolEntry(
                slug=req.slug.strip().lower(),
                name=req.name.strip(),
                category=req.category.strip().lower(),
                tier=req.tier.strip().lower(),
                chain_id=req.chain_id.strip(),
                token_address=req.token_address.strip(),
                defillama_slug=_clean_opt(req.defillama_slug),
                github_repo=_clean_opt(req.github_repo),
                snapshot_space=_clean_opt(req.snapshot_space),
                cex_symbol=_clean_opt(req.cex_symbol),
                tradoor_market=_clean_opt(req.tradoor_market),
                hyperliquid_coin=_clean_opt(req.hyperliquid_coin),
                expected_decimals=req.expected_decimals,
            )
            saved = append_protocol_to_registry(entry, vault_dir=ctx.vault_dir)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ValueError as exc:
            msg = str(exc)
            code = 409 if "already" in msg.lower() else 400
            raise HTTPException(status_code=code, detail=msg) from exc

        with ctx.vault_overview_lock:
            ctx.vault_overview_cache["expires_at"] = 0.0
        audit_summary: dict[str, Any] | None = None
        if req.run_audit:
            path, rcpts, discs, used_model = await _run_audit_async(
                saved,
                vault_dir=ctx.vault_dir,
                ledger_path=ctx.ledger_path,
                raw_query=None,
                commit_forecast=True,
                enable_llm=True,
            )
            audit_summary = {
                "dossier": str(path),
                "receipts_verified": sum(1 for r in rcpts if r.status == EvidenceStatus.VERIFIED),
                "receipts_total": len(rcpts),
                "flags": len(discs),
                "model": used_model,
            }

        return {
            "status": "ok",
            "protocol": saved.model_dump(mode="json"),
            "tradoor_deep_link": build_tradoor_deep_link(saved.tradoor_market),
            "audit": audit_summary,
        }

    @router.get("/api/receipts/{receipt_id}")
    def api_get_receipt(receipt_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"E-[a-f0-9]{12}", receipt_id):
            raise HTTPException(status_code=400, detail="Invalid receipt_id format")
        store = ctx.get_store()
        rcpt = store.get_receipt_by_id(receipt_id)
        if rcpt is not None:
            return rcpt
        for p in ctx.vault_dir.glob(f"protocols/*/receipts/{receipt_id}.json"):
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
        raise HTTPException(status_code=404, detail=f"Receipt {receipt_id} not found")

    return router
