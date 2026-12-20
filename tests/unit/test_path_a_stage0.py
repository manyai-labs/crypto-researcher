"""Unit & contract tests for Path A Stage 0 (CRUX-37 / CRUX-38..CRUX-41).

Covers:
- Benjamini-Hochberg FDR q-values, 2D Kish N_eff (asset x 72h epoch), and Newey-West HAC paired daily alpha
- Backtester regime-label alignment (`RISK_ON_BULL` / `RISK_OFF_BEAR`), calendar-annualized Sharpe, and grid DSR warning
- Hourly Hyperliquid funding history persistence, Decimal accrual (LONG/SHORT sign + TP1 50% step-down), and paper close/open PnL
- 0.25% peak-write deadband on 5s ticks (while keeping stop-tightening & stage upgrades immediate)
- `SHADOW_ONLY` quarantine recovery via newer `source='arena'` LIVE policy
- 6h DB cache on DefiLlama token unlock cliffs (positive hit, clean miss, non-poisoning transport error)
- Retention pruning for `hl_funding_history` and `market_feature_snapshots`
- VPS backup (`pg_dump`) & container `mem_limit` hygiene
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crux.dashboard.context import build_journal_payload
from crux.opportunities.backtester import (
    BacktestTradeRecord,
    ScorerWeights,
    compute_split_metrics,
    run_deterministic_walk_forward,
    score_feature_snapshot,
)
from crux.opportunities.funding import (
    compute_accrued_funding_usd,
    compute_trade_accrued_funding_usd,
    record_hl_funding_snapshot_from_markets,
)
from crux.opportunities.paper_trader import (
    PEAK_WRITE_DEADBAND_PCT,
    evaluate_open_journal_triggers,
)
from crux.opportunities.universe import HyperliquidPerpMarket
from crux.opportunities.unlocks import fetch_unlock_cliff_for_asset
from crux.ratchet.stats_gate import (
    compute_2d_kish_n_eff,
    compute_bh_fdr_qvalues,
    evaluate_paired_daily_alpha,
)
from crux.storage.bitemporal import BiTemporalStore


def test_bh_fdr_qvalues_exact_monotonicity() -> None:
    pvals = {
        "c1": 0.005,
        "c2": 0.020,
        "c3": 0.040,
        "c4": 0.500,
    }
    q = compute_bh_fdr_qvalues(pvals)
    # m=4: raw p*m/rank = [0.02, 0.04, 0.053333, 0.50]
    assert q["c1"] == 0.02
    assert q["c2"] == 0.04
    assert q["c3"] == 0.053333
    assert q["c4"] == 0.5
    assert q["c1"] <= q["c2"] <= q["c3"] <= q["c4"]
    assert compute_bh_fdr_qvalues({}) == {}


def test_2d_kish_n_eff_defeats_correlated_epoch_cluster() -> None:
    t0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    # 30 simultaneous trades across 30 coins in the SAME 72h epoch -> only 1 effective macro draw
    same_epoch_obs = [(f"COIN{i}", t0 + timedelta(hours=1)) for i in range(30)]
    res = compute_2d_kish_n_eff(same_epoch_obs, epoch_hours=72)
    assert res["n_obs"] == Decimal("30")
    assert res["n_eff_asset"] == Decimal("30.00")
    assert res["n_eff_epoch"] == Decimal("1.00")
    assert res["n_eff_2d"] == Decimal("1.00")

    # 30 trades on 1 coin spread across 30 distinct 72h epochs -> 1 effective asset
    same_asset_obs = [("BTC", t0 + timedelta(hours=72 * i)) for i in range(30)]
    res2 = compute_2d_kish_n_eff(same_asset_obs, epoch_hours=72)
    assert res2["n_eff_asset"] == Decimal("1.00")
    assert res2["n_eff_epoch"] == Decimal("30.00")
    assert res2["n_eff_2d"] == Decimal("1.00")

    # Balanced 10 assets x 4 distinct epochs = 40 obs -> min(10, 4) = 4
    balanced = [
        (f"A{a}", t0 + timedelta(hours=72 * e))
        for e in range(4)
        for a in range(10)
    ]
    res3 = compute_2d_kish_n_eff(balanced, epoch_hours=72)
    assert res3["n_eff_asset"] == Decimal("10.00")
    assert res3["n_eff_epoch"] == Decimal("4.00")
    assert res3["n_eff_2d"] == Decimal("4.00")


def test_evaluate_paired_daily_alpha_hac_and_dsr_haircut() -> None:
    # 30 days of consistent positive alpha vs control with slight noise
    cand = [Decimal("0.60") if i % 3 != 0 else Decimal("0.20") for i in range(30)]
    ctrl = [Decimal("0.10") for _ in range(30)]
    res_1 = evaluate_paired_daily_alpha(challenger_daily_returns=cand, control_daily_returns=ctrl, n_trials=1)
    res_50 = evaluate_paired_daily_alpha(challenger_daily_returns=cand, control_daily_returns=ctrl, n_trials=50)

    assert res_1.n_days == 30
    assert res_1.mean_daily_diff_pct > Decimal("0")
    assert res_1.hac_t_stat > 0.0
    assert res_1.annualized_sharpe > Decimal("5")
    assert res_1.one_sided_p_value < 0.01
    assert res_1.dsr_probability >= res_50.dsr_probability

    # Insufficient days fails closed
    short = evaluate_paired_daily_alpha(
        challenger_daily_returns=[Decimal("0.5"), Decimal("0.2")],
        control_daily_returns=[Decimal("0"), Decimal("0")],
    )
    assert short.one_sided_p_value == 1.0
    assert short.dsr_probability == 0.0


def test_backtester_regime_labels_calendar_sharpe_and_grid_dsr() -> None:
    # Live RISK_ON_BULL / RISK_OFF_BEAR labels must align identically to legacy labels
    w = ScorerWeights(regime_align_bonus=Decimal("6.00"))
    base_snap = {"score": "75.0", "features": {"sub_scores": {}}}
    assert score_feature_snapshot({**base_snap, "direction": "LONG", "btc_regime": "RISK_ON_BULL"}, w) == Decimal("81.0")
    assert score_feature_snapshot({**base_snap, "direction": "LONG", "btc_regime": "UPTREND_RISK_ON"}, w) == Decimal("81.0")
    assert score_feature_snapshot({**base_snap, "direction": "SHORT", "btc_regime": "RISK_OFF_BEAR"}, w) == Decimal("81.0")
    assert score_feature_snapshot({**base_snap, "direction": "SHORT", "btc_regime": "DOWNTREND_RISK_OFF"}, w) == Decimal("81.0")
    assert score_feature_snapshot({**base_snap, "direction": "SHORT", "btc_regime": "RISK_ON_BULL"}, w) == Decimal("69.0")

    # Calendar Sharpe must NOT inflate with trade count on a single day
    same_day_trades = [
        BacktestTradeRecord(
            snapshot_id=f"S-{i}",
            captured_at_utc="2026-12-01T01:00:00+00:00",
            outcome_available_at_utc="2026-12-01T08:00:00+00:00",
            asset_symbol=f"TOK{i}",
            direction="LONG",
            primary_engine="hl_whales",
            btc_regime="RISK_ON_BULL",
            original_score=Decimal("78.0"),
            recomputed_score=Decimal("78.0"),
            entry_price_usd=Decimal("100"),
            exit_price_usd=Decimal("101") if i % 2 == 0 else Decimal("100.5"),
            exit_reason="HORIZON",
            net_exec_return_pct=Decimal("1.0") if i % 2 == 0 else Decimal("0.5"),
            exec_outcome=1,
            split="test",
        )
        for i in range(10)
    ]
    m_same_day = compute_split_metrics(same_day_trades)
    # mean=0.75, sample std ~= 0.2635 -> uninflated ratio ~2.85 (NOT *sqrt(10)=9.0)
    assert m_same_day.sharpe_proxy < Decimal("4.0")

    # Walk-forward calibration reports grid_trials_evaluated + calibration_dsr_prob when calibrated weights improve train
    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    snaps: list[dict[str, Any]] = []
    candles: dict[str, list[dict[str, Any]]] = {"WINCOIN": [], "LOSECOIN": []}
    for h in range(24 * 35):
        bar_t = int((t0 + timedelta(hours=h)).timestamp() * 1000)
        # WINCOIN trends up cleanly (hits target); LOSECOIN drops cleanly (hits stop)
        up_px = Decimal("100") + Decimal(h % 24) * Decimal("0.7")
        dn_px = Decimal("100") - Decimal(h % 24) * Decimal("0.5")
        candles["WINCOIN"].append(
            {
                "t": bar_t,
                "o": str(up_px),
                "h": str(up_px + Decimal("2.0")),
                "l": str(up_px - Decimal("0.5")),
                "c": str(up_px + Decimal("0.6")),
            }
        )
        candles["LOSECOIN"].append(
            {
                "t": bar_t,
                "o": str(dn_px),
                "h": str(dn_px + Decimal("0.4")),
                "l": str(dn_px - Decimal("2.0")),
                "c": str(dn_px - Decimal("0.5")),
            }
        )
    for d in range(20):
        cap_dt = t0 + timedelta(days=d + 1)
        is_bull = d % 2 == 0
        snaps.append(
            {
                "snapshot_id": f"SNAP-{d}",
                "captured_at_utc": cap_dt.isoformat(),
                "asset_symbol": "WINCOIN" if is_bull else "LOSECOIN",
                "direction": "LONG",
                "primary_engine": "hl_whales",
                "btc_regime": "RISK_ON_BULL" if is_bull else "RISK_OFF_BEAR",
                "score": "71.0",
                "reference_price_usd": "100.0",
                "invalidation_price_usd": "94.0",
                "target_price_usd": "112.0",
                "features": {"sub_scores": {"whale_skew_pts": "25", "fee_accel_pts": "15", "cex_flow_confirm_pts": "4"}},
            }
        )
    report = run_deterministic_walk_forward(
        snapshots=snaps,
        candles_by_symbol=candles,
        horizon_hours=24,
        cooldown_hours=12,
        now=t0 + timedelta(days=36),
    )
    assert report.grid_trials_evaluated > 1
    assert report.calibration_applied is True
    assert report.calibration_dsr_prob is not None
    assert Decimal("0") <= report.calibration_dsr_prob <= Decimal("1")


def test_hl_funding_history_accrual_tp1_stepdown_and_paper_close(tmp_path: Path) -> None:
    store = BiTemporalStore(tmp_path / "fund.db")
    t0 = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)

    # 1. Record snapshot via zero-HTTP helper from metaAndAssetCtxs market dict
    mkt = HyperliquidPerpMarket(
        coin="ETH",
        mark_price_usd=Decimal("3000"),
        prev_day_price_usd=Decimal("2950"),
        change_24h_pct=Decimal("1.69"),
        day_volume_usd=Decimal("100000000"),
        open_interest_usd=Decimal("50000000"),
        funding_8h_bps=Decimal("8.0"),  # -> 0.0001 per 1h
        max_leverage=50,
    )
    inserted = record_hl_funding_snapshot_from_markets(store, {"ETH": mkt}, now=t0 + timedelta(minutes=23))
    assert inserted == 1
    rows = store.list_hl_funding_history("ETH")
    assert len(rows) == 1
    assert Decimal(rows[0]["funding_1h_rate"]) == Decimal("0.0001000000")

    # 2. Pure Decimal accrual: positive HL rate -> LONG pays, SHORT receives, TP1 cuts notional in half
    bars = [
        {"ts_utc": (t0 + timedelta(hours=1)).isoformat(), "funding_1h_rate": "0.0010"},  # full $1000 -> -$1.00 LONG
        {"ts_utc": (t0 + timedelta(hours=2)).isoformat(), "funding_1h_rate": "0.0010"},  # full $1000 -> -$1.00 LONG
        {"ts_utc": (t0 + timedelta(hours=3)).isoformat(), "funding_1h_rate": "0.0010"},  # post-TP1 $500 -> -$0.50 LONG
        {"ts_utc": (t0 + timedelta(hours=3)).isoformat(), "funding_1h_rate": "0.0010"},  # duplicate hour ignored
        {"ts_utc": (t0 + timedelta(hours=4)).isoformat(), "funding_1h_rate": "-0.0020"}, # post-TP1 $500 -> +$1.00 LONG
    ]
    long_fund = compute_accrued_funding_usd(
        direction="LONG",
        size_usd=Decimal("1000"),
        opened_at_utc=t0,
        until_utc=t0 + timedelta(hours=4),
        funding_rows=bars,
        tp1_hit_at_utc=t0 + timedelta(hours=2, minutes=30),
        remaining_size_usd=Decimal("500"),
    )
    # -1.00 - 1.00 - 0.50 + 1.00 = -1.50
    assert long_fund == Decimal("-1.50")

    short_fund = compute_accrued_funding_usd(
        direction="SHORT",
        size_usd=Decimal("1000"),
        opened_at_utc=t0,
        until_utc=t0 + timedelta(hours=4),
        funding_rows=bars,
        tp1_hit_at_utc=t0 + timedelta(hours=2, minutes=30),
        remaining_size_usd=Decimal("500"),
    )
    assert short_fund == Decimal("1.50")

    # 3. End-to-end paper_trader close & dashboard live journal accrual
    store.upsert_hl_funding_history(
        [
            {"ts_utc": (t0 + timedelta(hours=1)).isoformat(), "coin": "SOL", "funding_1h_rate": "0.0020"},
            {"ts_utc": (t0 + timedelta(hours=2)).isoformat(), "coin": "SOL", "funding_1h_rate": "0.0020"},
        ]
    )
    trade = store.open_journal_trade(
        asset_symbol="SOL",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=Decimal("94"),
        target_price_usd=Decimal("112"),
        tp1_price_usd=Decimal("106"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        primary_engine="hl_whales",
        opened_at_utc=t0,
    )
    assert compute_trade_accrued_funding_usd(store=store, trade=trade, until_utc=t0 + timedelta(hours=2)) == Decimal("-4.00")

    # Live dashboard journal reflects accrued funding in unrealized PnL while OPEN
    payload = asyncio.run(
        build_journal_payload(
            store=store,
            status="OPEN",
            live_prices=True,
            mark_overrides={"SOL": Decimal("102")},  # +$20 price gain - $4 funding = +$16.00
        )
    )
    open_item = payload["trades"][0]
    assert open_item["accrued_funding_usd"] == "-4.00"
    assert open_item["unrealized_pnl_usd"] == "16.00"

    # Stop-hit close persists funding_usd=-4.00 and includes it in realized_pnl_usd
    res = asyncio.run(
        evaluate_open_journal_triggers(
            store=store,
            mark_prices={"SOL": Decimal("94")},  # -$60 price loss - $4 funding = -$64.00 (no fees)
            notify=False,
            include_execution_costs=False,
            now=t0 + timedelta(hours=2, minutes=5),
        )
    )
    assert res["auto_closed"] == 1
    closed = store.get_journal_trade(trade["trade_id"])
    assert closed is not None
    assert closed["funding_usd"] == "-4.00"
    assert closed["realized_pnl_usd"] == "-64.00"
    assert closed["realized_pnl_pct"] == "-6.40"


def test_peak_write_deadband_skips_micro_ticks_but_writes_stops_immediately(tmp_path: Path) -> None:
    assert PEAK_WRITE_DEADBAND_PCT == Decimal("0.25")
    store = BiTemporalStore(tmp_path / "deadband.db")
    t0 = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)
    trade = store.open_journal_trade(
        asset_symbol="BTC",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=Decimal("94"),  # 1R = $6 -> +0.70R = $104.20
        target_price_usd=Decimal("112"),
        tp1_price_usd=Decimal("106"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        primary_engine="hl_whales",
        opened_at_utc=t0,
    )
    # +0.10% micro-tick (< 0.25% deadband) -> skipped DB write
    r1 = asyncio.run(
        evaluate_open_journal_triggers(
            store=store,
            mark_prices={"BTC": Decimal("100.10")},
            notify=False,
            now=t0 + timedelta(minutes=1),
        )
    )
    assert r1["ratchet_updates"] == 0
    tr1 = store.get_journal_trade(trade["trade_id"])
    assert tr1 is not None and tr1["peak_favorable_price_usd"] == "100"

    # +0.40% tick (>= 0.25% deadband) -> persisted
    r2 = asyncio.run(
        evaluate_open_journal_triggers(
            store=store,
            mark_prices={"BTC": Decimal("100.40")},
            notify=False,
            now=t0 + timedelta(minutes=2),
        )
    )
    assert r2["ratchet_updates"] == 1
    tr2 = store.get_journal_trade(trade["trade_id"])
    assert tr2 is not None and tr2["peak_favorable_price_usd"] == "100.40"

    # Move peak to 104.10 (+0.70R is 104.20)
    asyncio.run(
        evaluate_open_journal_triggers(
            store=store,
            mark_prices={"BTC": Decimal("104.10")},
            notify=False,
            now=t0 + timedelta(minutes=3),
        )
    )
    # Tiny +0.10% tick from 104.10 -> 104.20 (< 0.25% deadband) CROSSES +0.70R -> MUST write immediately!
    r3 = asyncio.run(
        evaluate_open_journal_triggers(
            store=store,
            mark_prices={"BTC": Decimal("104.20")},
            notify=False,
            now=t0 + timedelta(minutes=4),
        )
    )
    assert r3["ratchet_updates"] == 1
    tr3 = store.get_journal_trade(trade["trade_id"])
    assert tr3 is not None
    assert tr3["stop_ratchet_stage"] == "BREAKEVEN"
    assert Decimal(str(tr3["invalidation_price_usd"])) == Decimal("100.25")


def test_shadow_only_quarantine_unblocked_by_newer_arena_live_policy(tmp_path: Path) -> None:
    store = BiTemporalStore(tmp_path / "quarantine.db")
    t0 = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)

    store.upsert_engine_leg_policy(
        engine="hl_whales",
        direction="SHORT",
        source="paper",
        mode="SHADOW_ONLY",
        resolved_n=10,
        avg_exec_return_pct=Decimal("-1.50"),
        win_rate_pct=Decimal("30.0"),
        reason="bleeding",
        updated_at_utc=t0,
    )
    assert store.is_engine_leg_shadow_only("hl_whales", "SHORT") is True

    # Arena LIVE policy with too few trades (<8) does NOT unblock
    store.upsert_engine_leg_policy(
        engine="hl_whales",
        direction="SHORT",
        source="arena",
        mode="LIVE",
        resolved_n=5,
        avg_exec_return_pct=Decimal("2.00"),
        win_rate_pct=Decimal("60.0"),
        reason="too few",
        updated_at_utc=t0 + timedelta(days=1),
    )
    assert store.is_engine_leg_shadow_only("hl_whales", "SHORT") is True

    # Arena LIVE policy older than SHADOW_ONLY does NOT unblock
    store.upsert_engine_leg_policy(
        engine="hl_whales",
        direction="SHORT",
        source="arena",
        mode="LIVE",
        resolved_n=12,
        avg_exec_return_pct=Decimal("2.00"),
        win_rate_pct=Decimal("60.0"),
        reason="stale",
        updated_at_utc=t0 - timedelta(hours=1),
    )
    assert store.is_engine_leg_shadow_only("hl_whales", "SHORT") is True

    # Newer Arena LIVE policy with resolved_n >= 8 DOES unblock the deadlock!
    store.upsert_engine_leg_policy(
        engine="hl_whales",
        direction="SHORT",
        source="arena",
        mode="LIVE",
        resolved_n=12,
        avg_exec_return_pct=Decimal("2.50"),
        win_rate_pct=Decimal("66.7"),
        reason="arena recovered",
        updated_at_utc=t0 + timedelta(days=2),
    )
    assert store.is_engine_leg_shadow_only("hl_whales", "SHORT") is False


def test_unlocks_6h_db_cache_hit_miss_and_error_safety(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = BiTemporalStore(tmp_path / "unlocks.db")
    t0 = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)
    future_ts = int((t0 + timedelta(days=5)).timestamp())
    calls: list[str] = []

    async def fake_get(url: str, **kwargs: Any) -> Any:
        calls.append(url)
        if url.endswith("/arbitrum"):
            return SimpleNamespace(
                status_code=200,
                data={
                    "metadata": {
                        "events": [{"timestamp": future_ts, "noOfTokens": [10_000_000], "category": "insiders"}],
                        "total": 200_000_000,
                    },
                    "supplyMetrics": {"adjustedSupply": 200_000_000},
                },
            )
        if url.endswith("/optimism"):
            return SimpleNamespace(status_code=404, data={})
        raise RuntimeError("transient timeout")

    monkeypatch.setattr("crux.opportunities.unlocks.proxy_aware_get", fake_get)

    # 1. Positive hit cached for 6h and recomputes USD with updated mark price
    s1, r1 = asyncio.run(
        fetch_unlock_cliff_for_asset(
            asset_symbol="ARB",
            reference_price_usd=Decimal("1.00"),
            now=t0,
            store=store,
        )
    )
    assert s1 is not None and r1 is not None
    assert s1.unlock_usd_30d == Decimal("10000000")
    assert len(calls) == 1

    s2, r2 = asyncio.run(
        fetch_unlock_cliff_for_asset(
            asset_symbol="ARB",
            reference_price_usd=Decimal("2.00"),
            now=t0 + timedelta(hours=2),
            store=store,
        )
    )
    assert s2 is not None and r2 is not None
    assert s2.unlock_usd_30d == Decimal("20000000")
    assert len(calls) == 1  # Zero extra HTTP calls within 6h!

    # 2. Clean 404 negative cache prevents repeated fetches for 6h
    m1, _ = asyncio.run(fetch_unlock_cliff_for_asset(asset_symbol="OP", now=t0, store=store))
    assert m1 is None
    calls_after_miss = len(calls)
    m2, _ = asyncio.run(fetch_unlock_cliff_for_asset(asset_symbol="OP", now=t0 + timedelta(hours=1), store=store))
    assert m2 is None
    assert len(calls) == calls_after_miss

    # 3. Transient transport error does NOT poison negative cache
    e1, _ = asyncio.run(fetch_unlock_cliff_for_asset(asset_symbol="SUI", now=t0, store=store))
    assert e1 is None
    calls_after_err = len(calls)
    e2, _ = asyncio.run(fetch_unlock_cliff_for_asset(asset_symbol="SUI", now=t0 + timedelta(minutes=5), store=store))
    assert e2 is None
    assert len(calls) > calls_after_err


def test_retention_pruning_and_vps_hardening_contracts(tmp_path: Path) -> None:
    store = BiTemporalStore(tmp_path / "prune.db")
    now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
    store.upsert_hl_funding_history(
        [
            {"ts_utc": (now - timedelta(days=120)).isoformat(), "coin": "BTC", "funding_1h_rate": "0.0001"},
            {"ts_utc": (now - timedelta(days=5)).isoformat(), "coin": "BTC", "funding_1h_rate": "0.0002"},
        ]
    )
    pruned = store.prune_old_runtime_rows(funding_retention_days=90, now=now)
    assert pruned["funding_history_pruned"] == 1
    assert len(store.list_hl_funding_history("BTC")) == 1

    # Verify Postgres store DDL parity & VPS script/compose hardening
    pg_src = Path("src/crux/storage/postgres.py").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS hl_funding_history" in pg_src
    assert "create_hypertable('hl_funding_history', 'ts_utc'" in pg_src
    assert "def upsert_hl_funding_history" in pg_src
    assert "def list_hl_funding_history" in pg_src

    backup_bytes = Path("scripts/vps/backup_crux_ledger.sh").read_bytes()
    assert b"\r\n" not in backup_bytes
    backup_txt = backup_bytes.decode("utf-8")
    assert "pg_dump" in backup_txt
    assert "crux_postgres.dump" in backup_txt

    compose_txt = Path("docker/docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "mem_limit: 1536m" in compose_txt
    assert "mem_limit: 768m" in compose_txt
    assert "mem_limit: 1024m" in compose_txt
    assert "mem_limit: 512m" in compose_txt
