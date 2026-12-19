"""Unit tests for Upgrade 1 (Smart Profit-Locking Exit Engine) & Upgrade 2 (Alpha Engine v2)."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from crux.opportunities.charts import classify_asset_trend_from_candles
from crux.opportunities.hl_whales import (
    aggregate_whale_positions_with_profiles,
    compute_hl_scaled_levels_decimal,
    evaluate_hl_whale_and_squeeze_signals,
)
from crux.opportunities.paper_trader import (
    auto_log_paper_trades,
    backfill_legacy_open_paper_trades,
    compute_profit_ratchet_levels,
    evaluate_open_journal_triggers,
)
from crux.opportunities.scorer import score_and_merge_signals
from crux.opportunities.universe import RegistryBridge, parse_hyperliquid_meta_and_ctxs
from crux.registry import load_registry
from crux.schemas.opportunity import (
    HorizonBucket,
    InvalidationRule,
    LinkageStatus,
    OpportunitySetup,
    OpportunitySignal,
    OpportunitySubScores,
    SetupDirection,
    SignalEngine,
)
from crux.schemas.receipts import CanonicalAsset, EvidenceReceipt, EvidenceStatus
from crux.storage.bitemporal import BiTemporalStore
from crux.storage.postgres import POSTGRES_DDL_STATEMENTS, PostgresStore


def _make_1h_candles(start_price: Decimal, step_pct: Decimal, count: int = 72) -> list[dict[str, str | int]]:
    candles: list[dict[str, str | int]] = []
    px = start_price
    t0 = 1765000000
    for i in range(count):
        nxt = (px * (Decimal("1") + (step_pct / Decimal("100")))).quantize(Decimal("0.0001"))
        hi = max(px, nxt) * Decimal("1.003")
        lo = min(px, nxt) * Decimal("0.997")
        candles.append(
            {
                "time": t0 + i * 3600,
                "o": str(px),
                "h": str(hi.quantize(Decimal("0.0001"))),
                "l": str(lo.quantize(Decimal("0.0001"))),
                "c": str(nxt),
                "v": "50000",
            }
        )
        px = nxt
    return candles


def test_sqlite_migration_monotonic_ratchet_and_postgres_ddl_parity(tmp_path: Path) -> None:
    db_path = tmp_path / "crux.db"
    store = BiTemporalStore(db_path)
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)

    # 1. Fresh LONG trade initializes initial_stop, peak_favorable, and INITIAL stage
    tr = store.open_journal_trade(
        asset_symbol="AAVE",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=Decimal("94"),
        tp1_price_usd=Decimal("106"),
        target_price_usd=Decimal("113.20"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        primary_engine="hl_whales",
        opened_at_utc=now,
    )
    assert tr["initial_stop_price_usd"] == "94"
    assert tr["peak_favorable_price_usd"] == "100"
    assert tr["stop_ratchet_stage"] == "INITIAL"

    # 2. Monotonic tightening succeeds; loosening or downgrading stage is rejected atomically
    up1, ok1, stg1 = store.update_journal_trailing_state(
        tr["trade_id"],
        peak_favorable_price_usd=Decimal("105"),
        new_stop_price_usd=Decimal("100.25"),
        stop_ratchet_stage="BREAKEVEN",
        note_append="Stop->BE @ $100.25",
    )
    assert ok1 is True and stg1 is True
    assert up1["invalidation_price_usd"] == "100.25"
    assert up1["initial_stop_price_usd"] == "94"
    assert up1["stop_ratchet_stage"] == "BREAKEVEN"

    up2, ok2, stg2 = store.update_journal_trailing_state(
        tr["trade_id"],
        peak_favorable_price_usd=Decimal("114"),
        new_stop_price_usd=Decimal("108.50"),
        stop_ratchet_stage="TRAILING",
    )
    assert ok2 is True and stg2 is True
    assert up2["invalidation_price_usd"] == "108.50"
    assert up2["stop_ratchet_stage"] == "TRAILING"

    # Attempt to loosen stop, lower peak, or downgrade stage -> must be ignored (applied=False, stage_upgraded=False)
    up3, ok3, stg3 = store.update_journal_trailing_state(
        tr["trade_id"],
        peak_favorable_price_usd=Decimal("110"),
        new_stop_price_usd=Decimal("104.00"),
        stop_ratchet_stage="BREAKEVEN",
    )
    assert ok3 is False and stg3 is False
    assert up3["invalidation_price_usd"] == "108.50"
    assert up3["peak_favorable_price_usd"] == "114"
    assert up3["stop_ratchet_stage"] == "TRAILING"

    # Concurrent delayed BE with slightly higher peak must NOT claim a stage upgrade
    up4, ok4, stg4 = store.update_journal_trailing_state(
        tr["trade_id"],
        peak_favorable_price_usd=Decimal("115"),
        new_stop_price_usd=Decimal("100.25"),
        stop_ratchet_stage="BREAKEVEN",
    )
    assert ok4 is True and stg4 is False
    assert up4["stop_ratchet_stage"] == "TRAILING"
    assert up4["invalidation_price_usd"] == "108.50"

    # 3. Verify SQLite migration adds columns on a legacy trade_journal table cleanly
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy_db)
    conn.execute(
        """
        CREATE TABLE trade_journal (
            trade_id TEXT PRIMARY KEY,
            setup_id TEXT,
            asset_symbol TEXT NOT NULL,
            protocol_slug TEXT,
            display_name TEXT NOT NULL,
            direction TEXT NOT NULL,
            entry_price_usd TEXT NOT NULL,
            invalidation_price_usd TEXT,
            target_price_usd TEXT,
            size_usd TEXT,
            trade_mode TEXT NOT NULL DEFAULT 'manual',
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'OPEN',
            opened_at_utc TEXT NOT NULL,
            closed_at_utc TEXT,
            exit_price_usd TEXT,
            realized_pnl_pct TEXT,
            realized_pnl_usd TEXT,
            stop_alert_sent_at_utc TEXT,
            target_alert_sent_at_utc TEXT
        )
        """
    )
    conn.execute(
        """
        INSERT INTO trade_journal (
            trade_id, asset_symbol, display_name, direction, entry_price_usd,
            invalidation_price_usd, target_price_usd, size_usd, trade_mode, status, opened_at_utc
        ) VALUES ('TRD-OLD-1', 'WLD', 'WLD', 'LONG', '0.22722', '0.19995', '0.28175', '1000', 'paper_auto', 'OPEN', '2026-12-17T00:00:00+00:00')
        """
    )
    conn.commit()
    conn.close()

    migrated = BiTemporalStore(legacy_db)
    old_row = migrated.get_journal_trade("TRD-OLD-1")
    assert old_row is not None
    assert old_row["initial_stop_price_usd"] == "0.19995"
    assert old_row["peak_favorable_price_usd"] == "0.22722"
    assert old_row["stop_ratchet_stage"] == "INITIAL"

    # 4. Postgres DDL & API parity check
    ddl_blob = "\n".join(POSTGRES_DDL_STATEMENTS)
    for col in ("initial_stop_price_usd", "peak_favorable_price_usd", "stop_ratchet_stage"):
        assert col in ddl_blob
    for method in (
        "update_journal_trailing_state",
        "backfill_open_journal_protection",
        "has_recent_stop_loss_for_symbol",
    ):
        assert callable(getattr(PostgresStore, method, None))


@pytest.mark.asyncio
async def test_three_stage_profit_ratchet_and_48h_stop_cooldown(tmp_path: Path) -> None:
    store = BiTemporalStore(tmp_path / "crux.db")
    t0 = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)

    # Open LONG paper trade: entry=100, stop=94 (risk=6), tp1=106 (+1.0R), tp2=113.2 (+2.2R)
    tr = store.open_journal_trade(
        asset_symbol="LINK",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=Decimal("94"),
        tp1_price_usd=Decimal("106"),
        target_price_usd=Decimal("113.20"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        primary_engine="hl_whales",
        opened_at_utc=t0,
    )
    tid = tr["trade_id"]

    # Tick 1 (+0.42R): below BE threshold -> updates peak only, stays INITIAL
    r1 = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"LINK": Decimal("102.50")},
        notify=True,
        dry_run=True,
        now=t0 + timedelta(minutes=15),
    )
    assert r1["ratchet_updates"] == 1
    assert r1["alerts_sent"] == 0
    row1 = store.get_journal_trade(tid)
    assert row1 is not None and row1["stop_ratchet_stage"] == "INITIAL"
    assert Decimal(row1["invalidation_price_usd"]) == Decimal("94")
    assert Decimal(row1["peak_favorable_price_usd"]) == Decimal("102.50")

    # Tick 2 (+0.75R = +4.5%): Stage 1 BE protection activates -> fee-covered stop $100.25 + Gate-D2 alert!
    r2 = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"LINK": Decimal("104.50")},
        notify=True,
        dry_run=True,
        now=t0 + timedelta(minutes=30),
    )
    assert r2["ratchet_updates"] == 1
    assert r2["alerts_sent"] == 1
    assert r2["events"][0]["trigger"] == "ratchet_be"
    assert r2["events"][0]["gate_d2_delivered"] is True
    row2 = store.get_journal_trade(tid)
    assert row2 is not None and row2["stop_ratchet_stage"] == "BREAKEVEN"
    assert Decimal(row2["invalidation_price_usd"]) == Decimal("100.25")

    # Tick 3 (+1.03R = $106.20): Stage 2 TP1 partial books 50%, moves stage to TRAILING, stop stays >= $100.25
    r3 = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"LINK": Decimal("106.20")},
        notify=True,
        dry_run=True,
        include_execution_costs=True,
        now=t0 + timedelta(hours=1),
    )
    assert r3["tp1_partials"] == 1
    row3 = store.get_journal_trade(tid)
    assert row3 is not None and row3["stop_ratchet_stage"] == "TRAILING"
    assert Decimal(row3["remaining_size_usd"]) == Decimal("500.00")
    assert Decimal(row3["invalidation_price_usd"]) == Decimal("100.25")

    # Tick 4 (+2.0R = $112.00): Stage 3 dynamic trailing stop locks 65% of gain ($107.80)
    r4 = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"LINK": Decimal("112.00")},
        notify=True,
        dry_run=True,
        now=t0 + timedelta(hours=2),
    )
    assert r4["ratchet_updates"] == 1
    assert r4["alerts_sent"] == 0  # already TRAILING, no spam alerts on incremental hikes!
    row4 = store.get_journal_trade(tid)
    assert row4 is not None
    assert Decimal(row4["invalidation_price_usd"]) == Decimal("107.80")

    # Tick 5 pullback to $107.50 -> closes remaining 50% with TRAILING_STOP_PROFIT!
    r5 = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"LINK": Decimal("107.50")},
        notify=True,
        dry_run=True,
        include_execution_costs=True,
        now=t0 + timedelta(hours=3),
    )
    assert r5["auto_closed"] == 1
    assert r5["events"][0]["exit_reason"] == "TRAILING_STOP_PROFIT"
    assert r5["events"][0]["gate_d2_delivered"] is True
    row5 = store.get_journal_trade(tid)
    assert row5 is not None and row5["status"] == "CLOSED"
    assert row5["exit_reason"] == "TRAILING_STOP_PROFIT"
    assert Decimal(row5["realized_pnl_usd"]) > Decimal("65.00")
    # Profitable trailing exit must NOT trigger 48h stop-loss cooldown
    assert store.has_recent_stop_loss_for_symbol("LINK", direction="LONG", within_hours=48, now=t0 + timedelta(hours=4)) is False

    # Genuine losing STOP_HIT on PUMP SHORT triggers 48h per-(symbol, direction) cooldown
    pump_tr = store.open_journal_trade(
        asset_symbol="PUMP",
        direction="SHORT",
        entry_price_usd=Decimal("1.00"),
        invalidation_price_usd=Decimal("1.06"),
        tp1_price_usd=Decimal("0.94"),
        target_price_usd=Decimal("0.868"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        primary_engine="hl_whales",
        opened_at_utc=t0,
    )
    r_stop = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"PUMP": Decimal("1.07")},
        notify=False,
        now=t0 + timedelta(hours=1),
    )
    assert r_stop["auto_closed"] == 1
    pump_closed = store.get_journal_trade(pump_tr["trade_id"])
    assert pump_closed is not None and pump_closed["exit_reason"] == "STOP_HIT"

    # Candidate setup on PUMP SHORT within 48h is blocked; PUMP LONG is allowed; PUMP SHORT after 49h is allowed
    def _mk_setup(sid: str, sym: str, direction: SetupDirection, ts: datetime) -> OpportunitySetup:
        return OpportunitySetup(
            setup_id=sid,
            asset_symbol=sym,
            protocol_slug=None,
            display_name=sym,
            linkage_status=LinkageStatus.PERP_ONLY_UNLINKED,
            direction=direction,
            primary_engine=SignalEngine.HL_WHALES,
            engines_fired=[SignalEngine.HL_WHALES],
            score=Decimal("82.0"),
            sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("55")),
            horizon=HorizonBucket.SQUEEZE_3D,
            reference_price_usd=Decimal("1.05"),
            btc_benchmark_price_usd=Decimal("95000"),
            why_now="Setup [E-0123456789ab].",
            invalidation=InvalidationRule(
                condition=f"Invalidated if {sym} closes {'above $1.11' if direction == SetupDirection.SHORT else 'below $0.99'}",
                metric="invalidation_stop_price_usd",
                threshold_value="6%",
                horizon_days=3,
            ),
            receipt_ids=["E-0123456789ab"],
            created_at_utc=ts,
            resolve_at_utc=ts + timedelta(days=3),
        )

    t_soon = t0 + timedelta(hours=6)
    s_short_blocked = _mk_setup("OPP-PUMP-S1", "PUMP", SetupDirection.SHORT, t_soon)
    s_long_ok = _mk_setup("OPP-PUMP-L1", "PUMP", SetupDirection.LONG, t_soon)
    store.upsert_opportunity_setup(s_short_blocked)
    store.upsert_opportunity_setup(s_long_ok)
    opened_soon = auto_log_paper_trades(
        store=store,
        stop_cooldown_hours=48,
        enforce_quarantine=False,
        now=t_soon,
    )
    assert [(x["asset_symbol"], x["direction"]) for x in opened_soon] == [("PUMP", "LONG")]

    t_after = t0 + timedelta(hours=50)
    s_short_after = _mk_setup("OPP-PUMP-S2", "PUMP", SetupDirection.SHORT, t_after)
    store.upsert_opportunity_setup(s_short_after)
    opened_after = auto_log_paper_trades(
        store=store,
        stop_cooldown_hours=48,
        enforce_quarantine=False,
        now=t_after,
    )
    assert [(x["asset_symbol"], x["direction"]) for x in opened_after] == [("PUMP", "SHORT")]


@pytest.mark.asyncio
async def test_short_breakeven_exit_and_legacy_open_trade_backfill(tmp_path: Path) -> None:
    store = BiTemporalStore(tmp_path / "crux.db")
    t0 = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    # 1. Verify SHORT Stage 1 BE ratchet + BREAKEVEN_STOP exit
    sol_short = store.open_journal_trade(
        asset_symbol="SOL",
        direction="SHORT",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=Decimal("106"),
        tp1_price_usd=Decimal("94"),
        target_price_usd=Decimal("86.80"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        primary_engine="hl_whales",
        opened_at_utc=t0,
    )
    r_be_arm = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"SOL": Decimal("95.20")},  # +4.8% = +0.80R -> BE lock at $99.75
        notify=False,
        now=t0 + timedelta(hours=1),
    )
    assert r_be_arm["ratchet_updates"] == 1
    sol_mid = store.get_journal_trade(sol_short["trade_id"])
    assert sol_mid is not None and sol_mid["stop_ratchet_stage"] == "BREAKEVEN"
    assert Decimal(sol_mid["invalidation_price_usd"]) == Decimal("99.75")

    r_be_exit = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"SOL": Decimal("99.80")},
        notify=False,
        now=t0 + timedelta(hours=2),
    )
    assert r_be_exit["auto_closed"] == 1
    sol_done = store.get_journal_trade(sol_short["trade_id"])
    assert sol_done is not None and sol_done["exit_reason"] == "BREAKEVEN_STOP"
    assert store.has_recent_stop_loss_for_symbol("SOL", direction="SHORT", within_hours=48, now=t0 + timedelta(hours=3)) is False

    # 2. Simulate the 4 legacy OPEN production trades (tp1_price_usd=None) and verify safe backfill
    wld = store.open_journal_trade(
        asset_symbol="WLD",
        direction="LONG",
        entry_price_usd=Decimal("0.22722"),
        invalidation_price_usd=Decimal("0.19995"),
        target_price_usd=Decimal("0.28175"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        primary_engine="hl_whales",
        opened_at_utc=t0,
    )
    aave = store.open_journal_trade(
        asset_symbol="AAVE",
        direction="LONG",
        entry_price_usd=Decimal("89.6475"),
        invalidation_price_usd=Decimal("82.4757"),
        target_price_usd=Decimal("103.99"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        primary_engine="hl_whales",
        opened_at_utc=t0,
    )
    eth = store.open_journal_trade(
        asset_symbol="ETH",
        direction="SHORT",
        entry_price_usd=Decimal("1495.60"),
        invalidation_price_usd=Decimal("1615.25"),
        target_price_usd=Decimal("1256.30"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        primary_engine="hl_whales",
        opened_at_utc=t0,
    )
    # Verify legacy trades have no tp1_price_usd yet
    assert wld["tp1_price_usd"] is None and aave["tp1_price_usd"] is None and eth["tp1_price_usd"] is None

    bf = await backfill_legacy_open_paper_trades(
        store=store,
        mark_prices={
            "WLD": Decimal("0.25535"),   # +12.38% (+1.03R) -> TP1 partial + BE + TRAILING
            "AAVE": Decimal("96.3745"),  # +7.50% (+0.94R) -> BE LOCKED
            "ETH": Decimal("1564.45"),   # -4.61% underwater -> stays INITIAL, gets TP1 populated
        },
        apply_live_triggers=True,
        notify=False,
        include_execution_costs=True,
        now=t0 + timedelta(days=2),
    )
    assert bf["backfilled"] == 3

    wld_after = store.get_journal_trade(wld["trade_id"])
    aave_after = store.get_journal_trade(aave["trade_id"])
    eth_after = store.get_journal_trade(eth["trade_id"])
    assert wld_after is not None and wld_after["status"] == "OPEN"
    assert wld_after["tp1_hit_at_utc"] is not None
    assert wld_after["stop_ratchet_stage"] == "TRAILING"
    assert Decimal(wld_after["invalidation_price_usd"]) > Decimal("0.22722")
    assert Decimal(wld_after["remaining_size_usd"]) == Decimal("500.00")

    assert aave_after is not None and aave_after["status"] == "OPEN"
    assert aave_after["stop_ratchet_stage"] == "BREAKEVEN"
    assert Decimal(aave_after["invalidation_price_usd"]) > Decimal("89.6475")
    assert Decimal(aave_after["tp1_price_usd"]) > Decimal("96.5")

    assert eth_after is not None and eth_after["status"] == "OPEN"
    assert eth_after["stop_ratchet_stage"] == "INITIAL"
    assert Decimal(eth_after["invalidation_price_usd"]) == Decimal("1615.25")
    assert Decimal(eth_after["tp1_price_usd"]) < Decimal("1400")

    # Verify compute_profit_ratchet_levels never jumps stop past live mark
    guard = compute_profit_ratchet_levels(
        direction="LONG",
        entry_price_usd=Decimal("100"),
        initial_stop_price_usd=Decimal("94"),
        current_stop_price_usd=Decimal("94"),
        live_price_usd=Decimal("99"),
        peak_favorable_price_usd=Decimal("115"),
        current_stage="INITIAL",
    )
    assert guard["next_stop_price_usd"] < Decimal("99")


def test_classify_asset_trend_from_candles_all_five_states() -> None:
    strong_up = classify_asset_trend_from_candles(_make_1h_candles(Decimal("100"), Decimal("0.30"), 72))
    mild_up = classify_asset_trend_from_candles(_make_1h_candles(Decimal("100"), Decimal("0.11"), 72))
    strong_dn = classify_asset_trend_from_candles(_make_1h_candles(Decimal("100"), Decimal("-0.30"), 72))
    mild_dn = classify_asset_trend_from_candles(_make_1h_candles(Decimal("100"), Decimal("-0.11"), 72))

    # Flat oscillating range -> NEUTRAL
    flat_candles: list[dict[str, str | int]] = []
    t0 = 1765000000
    for i in range(72):
        c = Decimal("100.10") if i % 2 == 0 else Decimal("99.90")
        flat_candles.append({"time": t0 + i * 3600, "o": "100", "h": "100.30", "l": "99.70", "c": str(c), "v": "10000"})
    neutral = classify_asset_trend_from_candles(flat_candles)

    assert strong_up["trend_state"] == "STRONG_UPTREND"
    assert mild_up["trend_state"] == "UPTREND"
    assert neutral["trend_state"] == "NEUTRAL"
    assert mild_dn["trend_state"] == "DOWNTREND"
    assert strong_dn["trend_state"] == "STRONG_DOWNTREND"
    assert Decimal(strong_up["slope_12h_pct"]) > Decimal("2.0")
    assert Decimal(strong_dn["slope_12h_pct"]) < Decimal("-2.0")


def test_alpha_v2_basis_short_dampener_trend_filter_and_scorer_rebalance() -> None:
    # 1. Tighter ATR-adaptive stops (3.0%-7.5%) and +1.0R / +2.2R targets
    buf, stop_px, tp1_px, tp2_px = compute_hl_scaled_levels_decimal(
        mark_price_usd=Decimal("100"),
        change_24h_pct=Decimal("2.0"),
        direction=SetupDirection.LONG,
        atr_1h_pct=Decimal("1.50"),
    )
    assert buf == Decimal("4.8")
    assert stop_px == Decimal("95.200")
    assert tp1_px == Decimal("104.800")
    assert tp2_px == Decimal("110.5600")

    # Clamping bounds check
    buf_lo, _, _, _ = compute_hl_scaled_levels_decimal(
        mark_price_usd=Decimal("100"), change_24h_pct=Decimal("0.5"), direction=SetupDirection.LONG, atr_1h_pct=Decimal("0.5")
    )
    buf_hi, _, _, _ = compute_hl_scaled_levels_decimal(
        mark_price_usd=Decimal("100"), change_24h_pct=Decimal("15.0"), direction=SetupDirection.SHORT, atr_1h_pct=Decimal("4.0")
    )
    assert buf_lo == Decimal("3.0")
    assert buf_hi == Decimal("7.5")

    # 2. Basis-trade static short dampener (-12) + counter-trend shorting penalty (-14) vs trend-aligned fresh short (+10 +6)
    reg = load_registry(Path("crux-vault"))
    bridge = RegistryBridge.from_registry(reg)
    _, liq_mkts, btc_px = parse_hyperliquid_meta_and_ctxs(
        [
            {"universe": [{"name": "PUMP", "maxLeverage": 5}, {"name": "ARB", "maxLeverage": 10}, {"name": "TAO", "maxLeverage": 5}]},
            [
                {"markPx": "1.0", "prevDayPx": "0.95", "dayNtlVlm": "40000000", "openInterest": "12000000", "funding": "0.00001"},
                {"markPx": "1.0", "prevDayPx": "1.06", "dayNtlVlm": "60000000", "openInterest": "18000000", "funding": "0.000065"},
                {"markPx": "150", "prevDayPx": "142", "dayNtlVlm": "60000000", "openInterest": "120000", "funding": "-0.0002"},
            ],
        ]
    )
    aggs, _ = aggregate_whale_positions_with_profiles(
        [
            {"user": "0x1", "assetPositions": [{"position": {"coin": "PUMP", "szi": "-2000000", "positionValue": "2000000"}}]},
            {"user": "0x2", "assetPositions": [{"position": {"coin": "PUMP", "szi": "-2000000", "positionValue": "2000000"}}]},
            {"user": "0x3", "assetPositions": [{"position": {"coin": "PUMP", "szi": "-2000000", "positionValue": "2000000"}}]},
            {"user": "0x4", "assetPositions": [{"position": {"coin": "ARB", "szi": "-2000000", "positionValue": "2000000"}}]},
            {"user": "0x5", "assetPositions": [{"position": {"coin": "ARB", "szi": "-2000000", "positionValue": "2000000"}}]},
            {"user": "0x6", "assetPositions": [{"position": {"coin": "ARB", "szi": "-2000000", "positionValue": "2000000"}}]},
            {"user": "0x7", "assetPositions": [{"position": {"coin": "TAO", "szi": "15000", "positionValue": "2250000"}}]},
            {"user": "0x8", "assetPositions": [{"position": {"coin": "TAO", "szi": "15000", "positionValue": "2250000"}}]},
            {"user": "0x9", "assetPositions": [{"position": {"coin": "TAO", "szi": "15000", "positionValue": "2250000"}}]},
        ]
    )
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    sigs = evaluate_hl_whale_and_squeeze_signals(
        liquid_markets=liq_mkts,
        whale_aggs=aggs,
        depth_by_coin={"PUMP": Decimal("1200000"), "ARB": Decimal("1200000"), "TAO": Decimal("1200000")},
        bridge=bridge,
        traders_polled=50,
        delta_by_coin={
            "PUMP": (Decimal("0"), Decimal("0")),             # static basis-hedged short!
            "ARB": (Decimal("-2000000"), Decimal("-5000000")), # fresh whale short selling!
            "TAO": (Decimal("2000000"), Decimal("4500000")),   # fresh whale long inflow!
        },
        trend_by_coin={
            "PUMP": {"trend_state": "STRONG_UPTREND", "slope_12h_pct": "5.20"},
            "ARB": {"trend_state": "STRONG_DOWNTREND", "slope_12h_pct": "-4.80"},
            "TAO": {"trend_state": "STRONG_UPTREND", "slope_12h_pct": "4.10"},
        },
        btc_regime="CHOP_NEUTRAL",
        now=now,
    )
    setups = score_and_merge_signals(signals=sigs, btc_benchmark_price_usd=btc_px, vault_dir=Path("crux-vault"), now=now)
    by_sym = {s.asset_symbol: s for s in setups}

    # PUMP static counter-trend unlinked SHORT gets crushed far below 70 (-12 basis -14 trend -8 unlinked)
    assert by_sym["PUMP"].metrics["static_short_hedge_penalty"] == "-12.0"
    assert by_sym["PUMP"].metrics["trend_adj_pts"] == "-14.0"
    assert by_sym["PUMP"].score < Decimal("55.0")

    # ARB fresh trend-aligned crowded-funding SHORT + TAO fresh trend-aligned LONG both score >= 80!
    assert by_sym["ARB"].sub_scores.whale_flow_delta_pts == Decimal("10.0")
    assert by_sym["ARB"].sub_scores.regime_adj_pts == Decimal("6.0")
    assert by_sym["ARB"].score >= Decimal("80.0")
    assert by_sym["TAO"].sub_scores.regime_adj_pts == Decimal("6.0")
    assert by_sym["TAO"].score >= Decimal("80.0")

    # 3. Verify FEE_BREAKOUTS 0.84 multiplier + +15 multi-engine confluence bonus in scorer.py
    rcpt = EvidenceReceipt(
        receipt_id="E-aabbccddeeff",
        canonical_asset=CanonicalAsset(protocol_slug="aave", chain_id="eip155:1", token_address="0x" + "a" * 40),
        verifier_name="fee_breakouts.py",
        script_sha256="0" * 64,
        source_id="defillama_fees:aave",
        block_or_bar_ts="2026-12-19T12:00:00Z",
        status=EvidenceStatus.VERIFIED,
        freshness_ttl_sec=3600,
        raw_payload_sha256="1" * 64,
        extracted_metrics={"fees_7d_usd": "8000000"},
    )
    fee_sig = OpportunitySignal(
        signal_id="SIG-FEE-1",
        engine=SignalEngine.FEE_BREAKOUTS,
        asset_symbol="AAVE",
        protocol_slug="aave",
        display_name="Aave",
        linkage_status=LinkageStatus.REGISTRY_VERIFIED,
        direction=SetupDirection.LONG,
        horizon=HorizonBucket.SWING_14D,
        raw_strength=Decimal("80.0"),
        reference_price_usd=Decimal("95.0"),
        day_volume_usd=Decimal("60000000"),
        depth_2pct_usd=Decimal("1200000"),
        summary="Fee breakout [E-aabbccddeeff].",
        metrics={},
        receipt=rcpt,
        invalidation=InvalidationRule(condition="below $89", metric="price", threshold_value="< $89", horizon_days=14),
        venue_links={},
        observed_at_utc=now,
    )
    gov_sig = fee_sig.model_copy(
        update={
            "signal_id": "SIG-GOV-1",
            "engine": SignalEngine.GOV_CATALYSTS,
            "raw_strength": Decimal("75.0"),
            "summary": "Fee switch vote [E-aabbccddeeff].",
        }
    )
    merged = score_and_merge_signals(signals=[fee_sig, gov_sig], btc_benchmark_price_usd=btc_px, vault_dir=Path("crux-vault"), now=now)
    assert len(merged) == 1
    assert merged[0].sub_scores.fee_accel_pts == Decimal("67.2")  # 80 * 0.84
    assert merged[0].sub_scores.gov_catalyst_pts == Decimal("63.0")  # 75 * 0.84
    assert merged[0].sub_scores.confluence_pts == Decimal("15.0")


@pytest.mark.asyncio
async def test_coderabbit_regressions_stop_serialization_backfill_scope_gap_fill_d2_and_precision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression suite covering critical CodeRabbit PR #24 edge cases."""
    store = BiTemporalStore(tmp_path / "crux.db")
    t0 = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)

    # 1. Integer stop Decimal("110") MUST stay "110" (never "11") during record_journal_tp1_partial (Finding #23)
    tr_int = store.open_journal_trade(
        asset_symbol="BTC",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=Decimal("110"),  # already tighter integer stop
        tp1_price_usd=Decimal("106"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        opened_at_utc=t0,
    )
    tp1_row, applied = store.record_journal_tp1_partial(tr_int["trade_id"], tp1_fill_price_usd=Decimal("112"))
    assert applied is True
    assert Decimal(tp1_row["invalidation_price_usd"]) == Decimal("110")

    # 2. Unrounded Decimal check: 104.18 on entry=100, stop=94 is 0.6966R < 0.70R -> must NOT trigger BE (Finding #3)
    exact_check = compute_profit_ratchet_levels(
        direction="LONG",
        entry_price_usd=Decimal("100"),
        initial_stop_price_usd=Decimal("94"),
        current_stop_price_usd=Decimal("94"),
        live_price_usd=Decimal("104.18"),
        current_stage="INITIAL",
    )
    assert exact_check["next_stage"] == "INITIAL"
    assert exact_check["next_stop_price_usd"] == Decimal("94")

    # 3. Backfill must NOT swallow unrelated manual stop alerts, MUST populate missing active stop,
    #    MUST NOT tighten underwater trade via stale stored peak, and reports backfilled=0 on second run (#1,#2,#6,#10)
    manual_tr = store.open_journal_trade(
        asset_symbol="ETH",
        direction="LONG",
        entry_price_usd=Decimal("3000"),
        invalidation_price_usd=Decimal("2850"),
        size_usd=Decimal("2000"),
        trade_mode="manual",
        opened_at_utc=t0,
    )
    no_stop_paper = store.open_journal_trade(
        asset_symbol="ARB",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=None,
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        opened_at_utc=t0,
    )
    # Seed a stale higher peak (108) on an underwater trade (current mark 99)
    stale_peak_tr = store.open_journal_trade(
        asset_symbol="AVAX",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=Decimal("94"),
        tp1_price_usd=Decimal("106"),
        target_price_usd=Decimal("113.20"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        opened_at_utc=t0,
    )
    store.update_journal_trailing_state(stale_peak_tr["trade_id"], peak_favorable_price_usd=Decimal("108"))

    bf1 = await backfill_legacy_open_paper_trades(
        store=store,
        mark_prices={"ETH": Decimal("2800"), "ARB": Decimal("99"), "AVAX": Decimal("99")},
        apply_live_triggers=True,
        notify=False,
        now=t0 + timedelta(hours=1),
    )
    assert bf1["inspected"] == 3  # tr_int, no_stop_paper, stale_peak_tr (manual_tr excluded)
    # Manual ETH stop alert MUST still be pending (None)!
    manual_after = store.get_journal_trade(manual_tr["trade_id"])
    assert manual_after is not None and manual_after["stop_alert_sent_at_utc"] is None
    # ARB missing active stop was populated to 94 (6% fallback)!
    arb_after = store.get_journal_trade(no_stop_paper["trade_id"])
    assert arb_after is not None and Decimal(arb_after["invalidation_price_usd"]) == Decimal("94")
    # Underwater AVAX with stale stored peak 108 stayed at stop 94 (NOT tightened to 98.505)!
    avax_after = store.get_journal_trade(stale_peak_tr["trade_id"])
    assert avax_after is not None and Decimal(avax_after["invalidation_price_usd"]) == Decimal("94")
    # Second idempotent run with apply_live_triggers=False reports backfilled == 0!
    bf2 = await backfill_legacy_open_paper_trades(
        store=store,
        mark_prices={"ARB": Decimal("99"), "AVAX": Decimal("99")},
        apply_live_triggers=False,
        now=t0 + timedelta(hours=2),
    )
    assert bf2["backfilled"] == 0

    # 4. Adverse gap fill on a BREAKEVEN trade is classified STOP_HIT (loss) and triggers 48h cooldown (#17, #8, #25)
    gap_tr = store.open_journal_trade(
        asset_symbol="UNI",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=Decimal("94"),
        tp1_price_usd=Decimal("106"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        opened_at_utc=t0,
    )
    store.update_journal_trailing_state(
        gap_tr["trade_id"],
        peak_favorable_price_usd=Decimal("105"),
        new_stop_price_usd=Decimal("100.25"),
        stop_ratchet_stage="BREAKEVEN",
    )
    await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"UNI": Decimal("90.00")},  # gaps far below BE stop!
        notify=False,
        trade_ids={gap_tr["trade_id"]},
        now=t0 + timedelta(hours=2),
    )
    gap_done = store.get_journal_trade(gap_tr["trade_id"])
    assert gap_done is not None and gap_done["exit_reason"] == "STOP_HIT"
    assert store.has_recent_stop_loss_for_symbol("UNI", direction="LONG", within_hours=48, now=t0 + timedelta(hours=3)) is True
    # As-of query BEFORE the close (t0 + 1h) must NOT see the future close at t0 + 2h (#25)
    assert store.has_recent_stop_loss_for_symbol("UNI", direction="LONG", within_hours=48, now=t0 + timedelta(hours=1)) is False

    # 5. Gate D2 fail-closed live transport test for ratchet_be: denied lint NEVER calls deliver_delta_brief (#26)
    d2_tr = store.open_journal_trade(
        asset_symbol="OP",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=Decimal("94"),
        tp1_price_usd=Decimal("106"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        opened_at_utc=t0,
    )
    deliver_calls = 0

    async def _fail_if_called(*args: object, **kwargs: object) -> object:
        nonlocal deliver_calls
        deliver_calls += 1
        raise AssertionError("deliver_delta_brief must never be called when Gate D2 rejects!")

    class _DeniedLint:
        passed = False

    monkeypatch.setattr("crux.opportunities.paper_trader.lint_markdown_output", lambda *a, **kw: _DeniedLint())
    monkeypatch.setattr("crux.opportunities.paper_trader.deliver_delta_brief", _fail_if_called)
    r_d2 = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"OP": Decimal("104.50")},
        notify=True,
        dry_run=False,
        trade_ids={d2_tr["trade_id"]},
        now=t0 + timedelta(hours=1),
    )
    assert deliver_calls == 0
    assert r_d2["alerts_sent"] == 0
    assert r_d2["events"][0]["gate_d2_delivered"] is False

    # 6. Micro-cap flat candles stay NEUTRAL (unrounded EMA/VWAP) and missing 12h timestamp returns empty slope (#13, #16)
    micro_flat = [
        {"time": 1765000000 + i * 3600, "o": "0.000000014", "h": "0.000000014", "l": "0.000000014", "c": "0.000000014", "v": "10000"}
        for i in range(60)
    ]
    assert classify_asset_trend_from_candles(micro_flat)["trend_state"] == "NEUTRAL"

    gap_candles = _make_1h_candles(Decimal("100"), Decimal("0.30"), 30)
    # Remove the exact 12h-prior candle (index -13) so timestamp gap exists
    del gap_candles[-13]
    gap_trend = classify_asset_trend_from_candles(gap_candles)
    assert gap_trend["slope_12h_pct"] == ""
    assert gap_trend["trend_state"] != "STRONG_UPTREND"

    # 7. PostgresStore._row_to_journal_dict preserves explicit NULL initial_stop_price_usd (#28)
    pg_mapped = PostgresStore._row_to_journal_dict(
        {
            "trade_id": "TRD-PG-1",
            "setup_id": None,
            "asset_symbol": "ETH",
            "protocol_slug": None,
            "display_name": "ETH",
            "direction": "LONG",
            "entry_price_usd": "100",
            "invalidation_price_usd": "95",
            "initial_stop_price_usd": None,
            "size_usd": "1000",
            "notes": "",
            "status": "OPEN",
            "opened_at_utc": t0.isoformat(),
            "closed_at_utc": None,
            "exit_price_usd": None,
            "realized_pnl_pct": None,
            "realized_pnl_usd": None,
        }
    )
    assert pg_mapped["initial_stop_price_usd"] is None
    assert pg_mapped["invalidation_price_usd"] == "95"

