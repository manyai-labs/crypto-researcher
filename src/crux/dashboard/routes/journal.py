"""Trade Journal & Auto-Paper execution router (CRUX-32)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query

from ...opportunities.charts import parse_invalidation_price_decimal
from ...opportunities.paper_trader import auto_log_paper_trades
from ...opportunities.universe import to_decimal
from ..context import (
    _MAX_JOURNAL_USD,
    DashboardContext,
    JournalCloseRequest,
    JournalOpenRequest,
    build_journal_payload,
    parse_optional_positive_decimal,
    resolve_live_marks_for_dashboard,
)


def build_journal_router(ctx: DashboardContext) -> APIRouter:
    router = APIRouter(tags=["journal"])

    @router.get("/api/journal")
    async def api_list_journal(
        status: Literal["ALL", "OPEN", "CLOSED"] = Query("ALL"),
        live_prices: bool = Query(True),
    ) -> dict[str, Any]:
        store = ctx.get_store()
        return await build_journal_payload(store=store, status=status, live_prices=live_prices)

    @router.post("/api/journal")
    async def api_open_journal_trade(req: JournalOpenRequest) -> dict[str, Any]:
        store = ctx.get_store()
        setup_row: dict[str, Any] | None = None
        if req.setup_id:
            setup_row = store.get_opportunity_setup_by_id(req.setup_id)
            if setup_row is None:
                raise HTTPException(status_code=404, detail=f"Setup '{req.setup_id}' not found")

        sym = (req.asset_symbol or (setup_row["asset_symbol"] if setup_row else "")).strip().upper()
        if not sym:
            raise HTTPException(status_code=400, detail="asset_symbol or valid setup_id is required")
        direction = req.direction or (str(setup_row["direction"]) if setup_row else "LONG")
        disp_name = req.display_name or (str(setup_row["display_name"]) if setup_row else sym)
        proto_slug = req.protocol_slug or (setup_row.get("protocol_slug") if setup_row else None)

        explicit_entry = parse_optional_positive_decimal(req.entry_price_usd, field_name="entry_price_usd")
        if explicit_entry is not None:
            entry_px = explicit_entry
        else:
            raw_setup_px = str(setup_row["reference_price_usd"]) if (setup_row and setup_row.get("reference_price_usd")) else None
            entry_px = to_decimal(raw_setup_px)
            if entry_px <= Decimal("0"):
                live_map = await resolve_live_marks_for_dashboard(store)
                entry_px = live_map.get(sym, Decimal("0"))
        if entry_px <= Decimal("0") or entry_px > _MAX_JOURNAL_USD:
            raise HTTPException(status_code=400, detail="Valid positive entry_price_usd is required")

        inv_px = parse_optional_positive_decimal(req.invalidation_price_usd, field_name="invalidation_price_usd")
        if inv_px is None and setup_row is not None:
            inv_obj = setup_row.get("invalidation")
            inv_cond = str(inv_obj.get("condition") or "") if isinstance(inv_obj, dict) else ""
            parsed_inv = parse_invalidation_price_decimal(inv_cond, reference_price_usd=entry_px)
            if parsed_inv:
                cand_inv = to_decimal(parsed_inv, default=Decimal("0"))
                is_short = "SHORT" in direction.strip().upper()
                if (is_short and cand_inv > entry_px) or (not is_short and Decimal("0") < cand_inv < entry_px):
                    inv_px = cand_inv
        tp1_px = parse_optional_positive_decimal(req.tp1_price_usd, field_name="tp1_price_usd")
        tgt_px = parse_optional_positive_decimal(req.target_price_usd, field_name="target_price_usd")
        if tp1_px is None and inv_px is not None:
            is_short = "SHORT" in direction.strip().upper()
            if (is_short and inv_px > entry_px) or (not is_short and Decimal("0") < inv_px < entry_px):
                risk = abs(entry_px - inv_px)
                tp1_px = max(entry_px * Decimal("0.15"), entry_px - risk) if is_short else (entry_px + risk)
        size_d = parse_optional_positive_decimal(req.size_usd, field_name="size_usd")
        trade = store.open_journal_trade(
            asset_symbol=sym,
            direction=direction,
            entry_price_usd=entry_px,
            display_name=disp_name,
            setup_id=req.setup_id,
            protocol_slug=proto_slug,
            invalidation_price_usd=inv_px,
            tp1_price_usd=tp1_px,
            target_price_usd=tgt_px,
            size_usd=size_d,
            trade_mode=req.trade_mode,
            notes=req.notes,
        )
        return {"status": "ok", "trade": trade}

    @router.post("/api/journal/auto-paper")
    async def api_auto_paper_sync(
        size_usd: str | None = Query(None),
        min_score: float | None = Query(None, ge=50.0, le=100.0),
        max_open: int | None = Query(None, ge=1, le=30),
    ) -> dict[str, Any]:
        parsed_size = parse_optional_positive_decimal(size_usd, field_name="size_usd")
        parsed_score = Decimal(str(min_score)) if min_score is not None else None
        store = ctx.get_store()
        live_marks = await resolve_live_marks_for_dashboard(store, use_rest_fallback=True)
        async with ctx.watchdog_ctrl.scan_lock:
            opened = auto_log_paper_trades(
                store=store,
                live_mark_prices=live_marks,
                min_score=parsed_score,
                size_usd=parsed_size,
                max_open=max_open,
            )
        return {
            "status": "ok",
            "opened_count": len(opened),
            "opened_trades": opened,
        }

    @router.post("/api/journal/{trade_id}/close")
    async def api_close_journal_trade(trade_id: str, req: JournalCloseRequest | None = None) -> dict[str, Any]:
        store = ctx.get_store()
        existing = store.get_journal_trade(trade_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Trade '{trade_id}' not found")
        if existing["status"] == "CLOSED":
            return {"status": "ok", "trade": existing}
        explicit_exit = parse_optional_positive_decimal(
            req.exit_price_usd if req else None,
            field_name="exit_price_usd",
        )
        if explicit_exit is not None:
            exit_px = explicit_exit
        else:
            sym_upper = str(existing["asset_symbol"]).upper()
            # Demand fresh marks (<=15s worker WS or uncached REST) so trade closes never book against stale marks
            live_map = await resolve_live_marks_for_dashboard(
                store,
                use_rest_fallback=True,
                use_rest_cache=False,
                max_age_sec=15,
                required_symbols={sym_upper},
            )
            exit_px = live_map.get(sym_upper, Decimal("0"))
        if exit_px <= Decimal("0") or exit_px > _MAX_JOURNAL_USD:
            raise HTTPException(status_code=400, detail="Could not fetch live exit price; pass explicit exit_price_usd")
        try:
            closed = store.close_journal_trade(
                trade_id,
                exit_price_usd=exit_px,
                notes=req.notes if req else None,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"status": "ok", "trade": closed}

    @router.delete("/api/journal/{trade_id}")
    async def api_delete_journal_trade(trade_id: str) -> dict[str, Any]:
        store = ctx.get_store()
        deleted = store.delete_journal_trade(trade_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Trade '{trade_id}' not found")
        return {"status": "ok", "trade_id": trade_id}

    return router
