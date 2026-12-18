"""Opportunities feed, live scan, alpha attribution & interactive OHLCV charts router (CRUX-32)."""

from __future__ import annotations

import json
import os
import re
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query

from ...daemon.notifier import MAX_DAILY_OPPORTUNITY_ALERTS
from ...ledger.scoring import compute_engine_attribution, compute_engine_leg_attribution
from ...ledger.store import HashChainLedger, LedgerTamperError
from ...opportunities.charts import (
    compute_chart_directional_move_decimal,
    fetch_asset_mini_chart,
    parse_invalidation_price_decimal,
    resolve_chart_hours,
)
from ...opportunities.scorer import run_opportunity_scan
from ...opportunities.universe import RegistryBridge, to_decimal
from ...registry import load_registry
from ..context import DashboardContext, enrich_setup_invalidation


def build_opportunities_router(ctx: DashboardContext) -> APIRouter:
    router = APIRouter(tags=["opportunities"])

    @router.get("/api/opportunities")
    def api_opportunities(
        min_score: float = Query(0.0, ge=0.0, le=100.0),
        engine: str | None = Query(None),
        horizon: str | None = Query(None),
        status: str = Query("OPEN"),
        limit: int = Query(30, ge=1, le=100),
    ) -> dict[str, Any]:
        store = ctx.get_store()
        min_dec = Decimal(str(min_score)) if min_score > 0 else None
        all_matching = store.list_opportunity_setups(
            status=status if status != "ALL" else None,
            min_score=min_dec,
            engine=engine or None,
            horizon=horizon or None,
            limit=0,
        )
        returned_raw = all_matching[:limit]
        top_70_raw: list[dict[str, Any]] = []
        actionable_count = 0
        alert_grade_count = 0
        locked_count = 0
        for s in all_matching:
            sc = Decimal(str(s["score"]))
            if sc >= Decimal("70"):
                actionable_count += 1
                if len(top_70_raw) < 5:
                    top_70_raw.append(s)
            if sc >= Decimal("80"):
                alert_grade_count += 1
            if s.get("locked_in_ledger"):
                locked_count += 1
        top_raw = top_70_raw if top_70_raw else returned_raw[:5]

        enriched_by_id: dict[str, dict[str, Any]] = {}

        def _get_enriched(row: dict[str, Any]) -> dict[str, Any]:
            sid = str(row.get("setup_id") or "")
            if sid and sid in enriched_by_id:
                return enriched_by_id[sid]
            item = enrich_setup_invalidation(row)
            if sid:
                enriched_by_id[sid] = item
            return item

        returned = [_get_enriched(s) for s in returned_raw]
        top_setups = [_get_enriched(s) for s in top_raw]
        return {
            "last_scan_utc": store.get_state("last_opportunity_scan_utc"),
            "public_readonly": os.getenv("CRUX_PUBLIC_READONLY", "").strip() == "1",
            "daily_alerts_used": store.count_opportunity_alerts_today(include_dry_run=False),
            "daily_alerts_cap": MAX_DAILY_OPPORTUNITY_ALERTS,
            "total_setups": len(all_matching),
            "returned_setups": len(returned),
            "actionable_count": actionable_count,
            "alert_grade_count": alert_grade_count,
            "locked_count": locked_count,
            "top_setups": top_setups,
            "setups": returned,
        }

    @router.post("/api/actions/scan")
    async def api_run_opportunity_scan(
        notify: bool = Query(False),
        use_llm: bool = Query(True),
        use_cache: bool = Query(True),
    ) -> dict[str, Any]:
        async with ctx.watchdog_ctrl.scan_lock:
            res = await run_opportunity_scan(
                vault_dir=ctx.vault_dir,
                ledger_path=ctx.ledger_path,
                db_path=ctx.db_path,
                database_url=ctx.database_url,
                use_llm_bear=use_llm,
                notify=notify,
                dry_run_notify=not notify,
                use_whale_cache=use_cache,
            )
        return {
            "status": "ok",
            "scanned_at_utc": res.scanned_at_utc,
            "btc_benchmark_price_usd": str(res.btc_benchmark_price_usd) if res.btc_benchmark_price_usd else None,
            "total_setups": len(res.setups),
            "locked_new_count": res.locked_new_count,
            "alerts_sent_count": res.alerts_sent_count,
            "alerts_suppressed": res.alerts_suppressed,
            "engine_meta": res.engine_meta,
            "top_setups": [enrich_setup_invalidation(json.loads(s.model_dump_json())) for s in res.top_setups],
        }

    @router.get("/api/engine-performance")
    def api_engine_performance() -> dict[str, Any]:
        ledger = HashChainLedger(ctx.ledger_path)
        store = ctx.get_store()
        intact = True
        commits: list[dict[str, Any]] = []
        resolutions: list[dict[str, Any]] = []
        try:
            commits, resolutions = ledger.list_opportunity_commits_and_resolutions()
        except LedgerTamperError:
            intact = False
        rows = compute_engine_attribution(commits, resolutions)
        leg_rows = compute_engine_leg_attribution(commits, resolutions)
        return {
            "ledger_intact": intact,
            "total_locked_setups": len(commits),
            "total_resolved_setups": len(resolutions),
            "engines": [json.loads(r.model_dump_json()) for r in rows],
            "engine_legs": [json.loads(r.model_dump_json()) for r in leg_rows],
            "leg_policies": store.list_engine_leg_policies(),
            "recent_resolutions": list(reversed(resolutions[-20:])),
        }

    @router.get("/api/charts/{symbol}")
    async def api_asset_chart(
        symbol: str,
        hours: int | None = Query(None, ge=12, le=336),
        interval: Literal["15m", "1h", "4h"] = Query("1h"),
        ref_price: str | None = Query(None),
        direction: str | None = Query(None),
        invalidation_text: str | None = Query(None, max_length=400),
    ) -> dict[str, Any]:
        sym = symbol.strip().upper()
        if not re.fullmatch(r"[A-Z0-9._-]{1,24}", sym):
            raise HTTPException(status_code=400, detail="Invalid symbol format")
        resolved_hours = resolve_chart_hours(interval, hours)
        defillama_coin_key: str | None = None
        try:
            reg = load_registry(ctx.vault_dir)
            bridge = RegistryBridge.from_registry(reg)
            ent, _ = bridge.match_hl_coin(sym)
            if ent is not None:
                if ent.chain_id == "eip155:1" and ent.token_address.startswith("0x"):
                    defillama_coin_key = f"ethereum:{ent.token_address}"
                elif ent.chain_id == "eip155:42161" and ent.token_address.startswith("0x"):
                    defillama_coin_key = f"arbitrum:{ent.token_address}"
                elif ent.chain_id == "eip155:8453" and ent.token_address.startswith("0x"):
                    defillama_coin_key = f"base:{ent.token_address}"
                elif ent.chain_id == "solana:mainnet-beta" and not ent.token_address.startswith("native:"):
                    defillama_coin_key = f"solana:{ent.token_address}"
                elif ent.defillama_slug:
                    defillama_coin_key = f"coingecko:{ent.defillama_slug}"
        except Exception:
            defillama_coin_key = None

        chart = dict(
            await fetch_asset_mini_chart(
                symbol=sym,
                hours=resolved_hours,
                interval=interval,
                defillama_coin_key=defillama_coin_key,
            )
        )
        chart.setdefault("hours", resolved_hours)
        ref_dec = to_decimal(ref_price, default=Decimal("0")) if ref_price else Decimal("0")
        latest_dec = to_decimal(chart.get("latest_price"), default=Decimal("0"))
        chart["change_since_ref_pct"] = (
            compute_chart_directional_move_decimal(
                latest_price_usd=latest_dec,
                reference_price_usd=ref_dec,
                direction=direction,
            )
            if ref_dec > Decimal("0") and latest_dec > Decimal("0")
            else None
        )
        if ref_dec > Decimal("0"):
            chart["invalidation_price_usd"] = parse_invalidation_price_decimal(
                invalidation_text,
                reference_price_usd=ref_dec,
            )
        else:
            low_dec = to_decimal(chart.get("low_period"), default=Decimal("0"))
            high_dec = to_decimal(chart.get("high_period"), default=Decimal("0"))
            chart["invalidation_price_usd"] = parse_invalidation_price_decimal(
                invalidation_text,
                min_price_usd=low_dec if low_dec > Decimal("0") else None,
                max_price_usd=high_dec if high_dec > Decimal("0") else None,
            )
        return chart

    return router
