"""FastAPI router for Paper Strategy Arena (CRUX-45).

Public-read safe (`GET /api/arena/*`) under `CRUX_PUBLIC_READONLY=1` because Arena cohorts are purely
forward-only public paper research strategies with zero user wallet or private manual trade data.
Mutations (`POST /api/arena/sync`, `PATCH /api/arena/cohorts/{id}/status`) remain protected by the
existing `public_readonly_guard` admin Bearer token middleware.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ...arena.metrics import build_arena_cohort_detail_payload, build_arena_overview_payload
from ...arena.runner import ensure_wave1_cohorts_registered, snapshot_arena_daily_nav
from ..context import DashboardContext, resolve_live_marks_for_dashboard


class CohortStatusUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(..., pattern=r"^(SHADOW_ACTIVE|PAUSED|RETIRED|PROMOTED)$")


def build_arena_router(ctx: DashboardContext) -> APIRouter:
    router = APIRouter()

    @router.get("/api/arena/overview")
    async def api_arena_overview() -> dict[str, Any]:
        store = ctx.get_store()
        ensure_wave1_cohorts_registered(store)
        open_trades = store.list_arena_trades(status="OPEN", limit=0)
        open_syms = {str(t["asset_symbol"]).upper() for t in open_trades}
        marks = await resolve_live_marks_for_dashboard(
            store,
            use_rest_fallback=True,
            required_symbols=open_syms if open_syms else {"BTC"},
        )
        return build_arena_overview_payload(store, mark_prices=marks)

    @router.get("/api/arena/cohorts/{cohort_id}")
    async def api_arena_cohort_detail(cohort_id: str) -> dict[str, Any]:
        store = ctx.get_store()
        ensure_wave1_cohorts_registered(store)
        open_trades = store.list_arena_trades(cohort_id=cohort_id, status="OPEN", limit=0)
        open_syms = {str(t["asset_symbol"]).upper() for t in open_trades}
        marks = await resolve_live_marks_for_dashboard(
            store,
            use_rest_fallback=True,
            required_symbols=open_syms if open_syms else {"BTC"},
        )
        detail = build_arena_cohort_detail_payload(store, cohort_id, mark_prices=marks)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Arena cohort '{cohort_id}' not found")
        return detail

    @router.post("/api/arena/sync")
    async def api_arena_sync() -> dict[str, Any]:
        store = ctx.get_store()
        ensure_wave1_cohorts_registered(store)
        open_trades = store.list_arena_trades(status="OPEN", limit=0)
        open_syms = {str(t["asset_symbol"]).upper() for t in open_trades} | {"BTC"}
        marks = await resolve_live_marks_for_dashboard(
            store,
            use_rest_fallback=True,
            use_rest_cache=False,
            required_symbols=open_syms,
        )
        snap = snapshot_arena_daily_nav(store, mark_prices=marks)
        return {"status": "ok", **snap}

    @router.patch("/api/arena/cohorts/{cohort_id}/status")
    async def api_arena_update_cohort_status(cohort_id: str, req: CohortStatusUpdateRequest) -> dict[str, Any]:
        store = ctx.get_store()
        try:
            updated = store.update_strategy_cohort_status(cohort_id, req.status)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "ok", "cohort": updated}

    return router
