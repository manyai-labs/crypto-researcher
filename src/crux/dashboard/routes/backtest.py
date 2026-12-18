"""Walk-Forward Backtester & Empirical Weight Calibration routes (CRUX-35, Gate V5.1)."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from ...ledger.store import HashChainLedger, LedgerTamperError
from ...opportunities.backtester import (
    execute_walk_forward_backtest_from_store,
    load_saved_backtest_report,
    run_deterministic_walk_forward,
)
from ..context import DashboardContext


class BacktestRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fetch_candles: bool = False
    train_ratio: float = Field(default=0.60, ge=0.50, le=0.80)
    min_score_threshold: float = Field(default=70.0, ge=40.0, le=95.0)
    horizon_hours: int = Field(default=72, ge=12, le=720)
    cooldown_hours: int = Field(default=24, ge=1, le=168)


def build_backtest_router(ctx: DashboardContext) -> APIRouter:
    router = APIRouter(tags=["backtest"])

    @router.get("/api/backtest")
    def api_backtest_status() -> dict[str, Any]:
        store = ctx.get_store()
        snaps = store.list_market_feature_snapshots(limit=2000)
        commits: list[dict[str, Any]] = []
        resolutions: list[dict[str, Any]] = []
        try:
            ledger = HashChainLedger(ctx.ledger_path)
            commits, resolutions = ledger.list_opportunity_commits_and_resolutions()
        except LedgerTamperError:
            commits, resolutions = [], []
        # Compute actual calibration readiness after deduplication, split, and label purge (requires >=4 train rows)
        probe = run_deterministic_walk_forward(
            snapshots=[],
            ledger_commits=commits,
            ledger_resolutions=resolutions,
            train_ratio=Decimal("0.60"),
        )
        eligible_train_n = max(
            0,
            int(Decimal(probe.evaluable_trades) * Decimal("0.60")) - probe.purged_train_count,
        )
        latest = load_saved_backtest_report(db_path=ctx.db_path, database_url=ctx.database_url)
        return {
            "gate_v5_1_zero_llm_replay": True,
            "feature_snapshot_count": len(snaps),
            "resolved_ledger_count": len(resolutions),
            "eligible_purged_train_count": eligible_train_n,
            "ready_for_calibration": eligible_train_n >= 4,
            "latest_report": latest,
        }

    @router.post("/api/backtest/run")
    async def api_backtest_run(req: BacktestRunRequest | None = None) -> dict[str, Any]:
        cfg = req or BacktestRunRequest()
        async with ctx.watchdog_ctrl.scan_lock:
            report = await execute_walk_forward_backtest_from_store(
                db_path=ctx.db_path,
                ledger_path=ctx.ledger_path,
                database_url=ctx.database_url,
                fetch_candles=cfg.fetch_candles,
                train_ratio=Decimal(str(cfg.train_ratio)),
                min_score_threshold=Decimal(str(cfg.min_score_threshold)),
                horizon_hours=cfg.horizon_hours,
                cooldown_hours=cfg.cooldown_hours,
            )
        return {"status": "ok", "report": json.loads(report.model_dump_json())}

    return router
