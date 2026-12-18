"""Portfolio holdings, read-only multi-chain wallet sync & daily morning brief routes (CRUX-32, CRUX-36)."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from ...daemon.briefing import analyze_portfolio, run_daily_autopilot
from ...portfolio.wallet_sync import (
    compute_portfolio_risk_summary,
    extract_held_symbols,
    sync_all_wallets,
    validate_wallet_address,
)
from ...registry import load_registry
from ...storage.factory import CruxStore
from ..context import DashboardContext, PortfolioItemRequest


class WalletCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(..., min_length=1, max_length=80)
    chain_type: Literal["hyperliquid", "evm", "solana"]
    address: str = Field(..., min_length=20, max_length=120)
    sync_now: bool = True


def _compute_wallet_risk_sync(
    ctx: DashboardContext,
    store: CruxStore,
    wallets: list[dict[str, Any]],
) -> dict[str, Any]:
    held_syms = extract_held_symbols(wallets)
    unlock_setups = store.list_open_unlock_setups_for_symbols(held_syms, max_days_away=30)
    pinned = [str(p["protocol_slug"]) for p in store.list_portfolio()]
    return compute_portfolio_risk_summary(
        wallets=wallets,
        vault_dir=ctx.vault_dir,
        active_setups=unlock_setups,
        pinned_slugs=pinned,
    )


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

    # --- Read-Only Multi-Chain Wallet Sync & Portfolio Risk OS (CRUX-36) ---
    @router.get("/api/wallets")
    def api_wallets_list() -> dict[str, Any]:
        store = ctx.get_store()
        wallets = store.list_wallet_links()
        risk = _compute_wallet_risk_sync(ctx, store, wallets)
        return {
            "read_only_only": True,
            "wallets": wallets,
            "risk_summary": risk,
        }

    @router.post("/api/wallets")
    async def api_wallets_create(req: WalletCreateRequest) -> dict[str, Any]:
        try:
            canonical_addr = validate_wallet_address(req.chain_type, req.address)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        store = ctx.get_store()
        wallet = await asyncio.to_thread(
            store.upsert_wallet_link,
            label=req.label,
            chain_type=req.chain_type,
            address=canonical_addr,
        )
        sync_errors: list[str] = []
        if req.sync_now:
            wallets, sync_errors = await sync_all_wallets(
                store=store,
                vault_dir=ctx.vault_dir,
                wallet_id=wallet["wallet_id"],
            )
            wallet = next((w for w in wallets if w["wallet_id"] == wallet["wallet_id"]), wallet)
        else:
            wallets = await asyncio.to_thread(store.list_wallet_links)

        risk = await asyncio.to_thread(_compute_wallet_risk_sync, ctx, store, wallets)
        return {
            "status": "ok",
            "wallet": wallet,
            "sync_errors": sync_errors,
            "wallets": wallets,
            "risk_summary": risk,
        }

    @router.delete("/api/wallets/{wallet_id}")
    async def api_wallets_delete(wallet_id: str) -> dict[str, Any]:
        store = ctx.get_store()
        removed = await asyncio.to_thread(store.delete_wallet_link, wallet_id)
        if not removed:
            raise HTTPException(status_code=404, detail=f"Wallet '{wallet_id}' not found")
        wallets = await asyncio.to_thread(store.list_wallet_links)
        risk = await asyncio.to_thread(_compute_wallet_risk_sync, ctx, store, wallets)
        return {"status": "ok", "removed": True, "wallets": wallets, "risk_summary": risk}

    @router.post("/api/wallets/sync")
    async def api_wallets_sync(wallet_id: str | None = Query(None)) -> dict[str, Any]:
        store = ctx.get_store()
        target_id: str | None = None
        if wallet_id is not None:
            cleaned = wallet_id.strip()
            if not cleaned:
                raise HTTPException(status_code=400, detail="wallet_id cannot be blank when provided")
            existing = await asyncio.to_thread(store.get_wallet_link, cleaned)
            if existing is None:
                raise HTTPException(status_code=404, detail=f"Wallet '{cleaned}' not found")
            target_id = cleaned

        wallets, sync_errors = await sync_all_wallets(
            store=store,
            vault_dir=ctx.vault_dir,
            wallet_id=target_id,
        )
        risk = await asyncio.to_thread(_compute_wallet_risk_sync, ctx, store, wallets)
        return {
            "status": "ok",
            "sync_errors": sync_errors,
            "wallets": wallets,
            "risk_summary": risk,
        }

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
