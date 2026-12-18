"""Portfolio holdings & daily morning brief autopilot routes (CRUX-32)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from ...daemon.briefing import analyze_portfolio, run_daily_autopilot
from ...registry import load_registry
from ..context import DashboardContext, PortfolioItemRequest


def build_portfolio_router(ctx: DashboardContext) -> APIRouter:
    router = APIRouter(tags=["portfolio"])

    @router.get("/api/portfolio")
    def api_portfolio() -> dict[str, Any]:
        return analyze_portfolio(vault_dir=ctx.vault_dir, db_path=ctx.db_path, database_url=ctx.database_url)

    @router.put("/api/portfolio/{slug}")
    async def api_portfolio_upsert(slug: str, req: PortfolioItemRequest) -> dict[str, Any]:
        reg = load_registry(ctx.vault_dir)
        if slug not in reg:
            raise HTTPException(status_code=404, detail=f"Unknown protocol: {slug}")
        store = ctx.get_store()
        item = store.upsert_portfolio_item(protocol_slug=slug, status=req.status, notes=req.notes)
        return {"status": "ok", "item": item}

    @router.delete("/api/portfolio/{slug}")
    async def api_portfolio_delete(slug: str) -> dict[str, Any]:
        store = ctx.get_store()
        removed = store.remove_portfolio_item(slug)
        return {"status": "ok", "removed": removed}

    @router.post("/api/actions/daily-brief")
    async def api_daily_brief(send_telegram: bool = Query(False)) -> dict[str, Any]:
        if send_telegram:
            async with ctx.watchdog_ctrl.scan_lock:
                return await run_daily_autopilot(
                    vault_dir=ctx.vault_dir,
                    ledger_path=ctx.ledger_path,
                    db_path=ctx.db_path,
                    shadow_db_path=ctx.shadow_db_path,
                    database_url=ctx.database_url,
                    send_telegram=True,
                    commit_resolutions=True,
                )
        return await run_daily_autopilot(
            vault_dir=ctx.vault_dir,
            ledger_path=ctx.ledger_path,
            db_path=ctx.db_path,
            shadow_db_path=ctx.shadow_db_path,
            database_url=ctx.database_url,
            send_telegram=False,
            commit_resolutions=False,
        )

    return router
