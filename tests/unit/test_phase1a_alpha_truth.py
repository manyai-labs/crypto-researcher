"""Unit tests for Phase 1A (CRUX-26 & CRUX-27): Execution-Realistic Alpha Truth & Whale Flow Deltas."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from crux.ledger.resolver import resolve_open_opportunities
from crux.ledger.scoring import (
    compute_engine_leg_attribution,
    compute_opportunity_return_metrics,
    evaluate_candle_path_execution,
)
from crux.ledger.store import HashChainLedger
from crux.opportunities.hl_whales import (
    aggregate_whale_positions_with_profiles,
    classify_btc_macro_regime,
    classify_whale_wallet,
    compute_atr_pct_from_candles,
    compute_hl_scaled_levels_decimal,
    evaluate_hl_whale_and_squeeze_signals,
)
from crux.opportunities.paper_trader import (
    auto_log_paper_trades,
    evaluate_open_journal_triggers,
    sync_journal_leg_quarantine,
)
from crux.opportunities.scorer import score_and_merge_signals
from crux.opportunities.universe import RegistryBridge, parse_hyperliquid_meta_and_ctxs
from crux.registry import load_registry
from crux.schemas.opportunity import (
    HorizonBucket,
    InvalidationRule,
    LinkageStatus,
    OpportunitySetup,
    OpportunitySubScores,
    SetupDirection,
    SignalEngine,
)
from crux.storage.bitemporal import BiTemporalStore


def test_short_losing_trade_never_graded_win_when_btc_drops_more() -> None:
    """CRUX-26 anti-illusion invariant: SHORT losing -3% while BTC drops -5% MUST be outcome=0."""
    raw, excess, outcome = compute_opportunity_return_metrics(
        direction="SHORT / FADE",
        entry_price_usd=Decimal("100"),
        exit_price_usd=Decimal("103"),  # SHORT lost -3%
        btc_entry_price_usd=Decimal("100000"),
        btc_exit_price_usd=Decimal("95000"),  # BTC dropped -5%
    )
    assert raw == Decimal("-3.00")
    assert excess == Decimal("2.00")
    assert outcome == 0  # Losing money is NEVER a win!


def test_candle_path_execution_stop_tiebreak_tp1_breakeven_and_fees() -> None:
    """Verify conservative intra-bar stop tie-breaking, TP1 50%+BE trail, and fee/funding deductions."""
    # 1. Stop hit intra-bar even though candle later recovers above TP -> STOP_HIT!
    stop_res = evaluate_candle_path_execution(
        direction="LONG SETUP",
        entry_price_usd=Decimal("100"),
        stop_price_usd=Decimal("92"),
        tp1_price_usd=Decimal("108"),
        tp2_price_usd=Decimal("120"),
        candles=[
            {"h": "110", "l": "91", "c": "109"},  # both stop (92) and TP1 (108) inside same bar -> conservative STOP!
        ],
        funding_8h_bps=Decimal("0"),
    )
    assert stop_res.exit_reason == "STOP_HIT"
    assert stop_res.net_exec_return_pct == Decimal("-8.12")  # -8.00% - 0.12% fee+slip
    assert stop_res.exec_outcome == 0

    # 2. TP1 hit on bar 1 (locks 50% @ +8%), then pulls back to entry (100) on bar 2 -> TP1_THEN_BREAKEVEN!
    tp1_be_res = evaluate_candle_path_execution(
        direction="LONG SETUP",
        entry_price_usd=Decimal("100"),
        stop_price_usd=Decimal("92"),
        tp1_price_usd=Decimal("108"),
        tp2_price_usd=Decimal("120"),
        candles=[
            {"h": "109", "l": "99", "c": "107"},  # hits TP1=108, stop moves to 100
            {"h": "106", "l": "99.5", "c": "101"},  # hits breakeven stop 100
        ],
        funding_8h_bps=Decimal("0"),
    )
    assert tp1_be_res.tp1_hit is True
    assert tp1_be_res.exit_reason == "TP1_THEN_BREAKEVEN"
    assert tp1_be_res.gross_return_pct == Decimal("4.00")
    assert tp1_be_res.net_exec_return_pct == Decimal("3.88")
    assert tp1_be_res.exec_outcome == 1

    # 3. SHORT hits TP1 (+8%) then TP2 (+20%) while receiving positive funding (+8 bps/8h over 8 bars)
    tp2_res = evaluate_candle_path_execution(
        direction="SHORT / FADE",
        entry_price_usd=Decimal("100"),
        stop_price_usd=Decimal("108"),
        tp1_price_usd=Decimal("92"),
        tp2_price_usd=Decimal("80"),
        candles=[
            {"h": "102", "l": "91", "c": "93"},  # hits TP1
            *[{"h": "94", "l": "85", "c": "88"} for _ in range(6)],
            {"h": "89", "l": "79", "c": "81"},  # hits TP2 on bar 8 (8h = 1 funding interval)
        ],
        funding_8h_bps=Decimal("8.0"),
    )
    assert tp2_res.exit_reason == "TP2_HIT"
    assert tp2_res.gross_return_pct == Decimal("14.00")  # 0.5*8 + 0.5*20
    # Bar 1 held 100% notional (1h), bars 2-8 held 50% notional (7*0.5 = 3.5h) -> 4.5/8 * 0.08 = 0.045 -> 0.04%
    assert tp2_res.funding_pnl_pct == Decimal("0.04")
    assert tp2_res.net_exec_return_pct == Decimal("13.92")  # 14.00 - 0.12 + 0.04
    assert tp2_res.exec_outcome == 1


def test_whale_archetype_filtering_excludes_mm_and_funding_arb_hedges() -> None:
    """CRUX-27: Delta-neutral MMs & funding-arb wallets must be excluded from directional whale skew."""
    # Wallet 1: 4-coin hedged MM (long 10M BTC/SOL, short 10M ETH/WLD -> symmetry = 0.00 -> MM_HEDGED)
    mm_wallet = {
        "user": "0x" + "a" * 40,
        "assetPositions": [
            {"position": {"coin": "BTC", "szi": "100", "positionValue": "5000000"}},
            {"position": {"coin": "SOL", "szi": "50000", "positionValue": "5000000"}},
            {"position": {"coin": "ETH", "szi": "-2000", "positionValue": "5000000"}},
            {"position": {"coin": "WLD", "szi": "-5000000", "positionValue": "5000000"}},
        ],
    }
    # Wallet 2: 2-coin funding arb (long 2M BTC, short 2M WLD -> symmetry 0 -> FUNDING_ARB)
    arb_wallet = {
        "user": "0x" + "b" * 40,
        "assetPositions": [
            {"position": {"coin": "BTC", "szi": "20", "positionValue": "2000000"}},
            {"position": {"coin": "WLD", "szi": "-2000000", "positionValue": "2000000"}},
        ],
    }
    # Wallets 3-5: Genuine directional whales LONG WLD ($1.5M each)
    dir_wallets = [
        {"user": f"0x{i}" + "c" * 39, "assetPositions": [{"position": {"coin": "WLD", "szi": "1500000", "positionValue": "1500000"}}]}
        for i in range(3)
    ]

    assert classify_whale_wallet(mm_wallet).archetype == "MM_HEDGED"
    assert classify_whale_wallet(arb_wallet).archetype == "FUNDING_ARB"
    assert classify_whale_wallet(dir_wallets[0]).archetype == "DIRECTIONAL"

    aggs, profiles = aggregate_whale_positions_with_profiles([mm_wallet, arb_wallet, *dir_wallets])
    assert len(profiles) == 5
    wld = aggs["WLD"]
    # Without filtering, WLD would have looked heavily NET SHORT ($7M short vs $4.5M long)!
    # With MM/arb excluded, WLD is cleanly 100% NET LONG ($4.5M across 3 directional whales)!
    assert wld.skew_pct == Decimal("100.0")
    assert wld.long_notional_usd == Decimal("4500000.00")
    assert wld.short_notional_usd == Decimal("0.00")
    assert wld.excluded_mm_count == 2
    assert wld.excluded_mm_notional_usd == Decimal("7000000.00")


def test_whale_flow_deltas_atr_stops_and_btc_regime_gate(tmp_path: Path) -> None:
    """Verify 4h/24h whale flow deltas, ATR stop calibration, and BTC macro regime conditioning."""
    store = BiTemporalStore(tmp_path / "crux.db")
    t0 = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
    t4 = t0 + timedelta(hours=4)

    store.save_whale_position_snapshots(
        [
            {
                "coin": "TAO",
                "directional_long_usd": "3000000",
                "directional_short_usd": "500000",
                "directional_net_usd": "2500000",
                "directional_gross_usd": "3500000",
                "directional_skew_pct": "71.4",
                "directional_long_cnt": 4,
                "directional_short_cnt": 1,
            }
        ],
        snapshot_ts_utc=t0,
    )
    delta_4h = store.get_whale_position_delta("TAO", current_net_usd=Decimal("5500000"), lookback_hours=4, now=t4)
    assert delta_4h == Decimal("3000000.00")

    # ATR% from synthetic 1h candles with ~2% bar range -> ATR% ~ 2.0% -> buffer = 6.4% (3.2x ATR, TP1=+1R, TP2=+2.2R)
    candles_1h = [{"time": 1700000000 + i * 3600, "o": "100", "h": "101", "l": "99", "c": "100", "v": "1000"} for i in range(20)]
    atr_pct = compute_atr_pct_from_candles(candles_1h)
    assert atr_pct == Decimal("2.00")
    buf, stop_px, tp1_px, tp2_px = compute_hl_scaled_levels_decimal(
        mark_price_usd=Decimal("100"),
        change_24h_pct=Decimal("1.0"),
        direction=SetupDirection.LONG,
        atr_1h_pct=atr_pct,
    )
    assert buf == Decimal("6.4")
    assert stop_px == Decimal("93.600")
    assert tp1_px == Decimal("106.400")
    assert tp2_px == Decimal("114.0800")

    # BTC bull regime check
    assert classify_btc_macro_regime(btc_change_24h_pct=Decimal("4.2")) == "RISK_ON_BULL"
    assert classify_btc_macro_regime(btc_change_24h_pct=Decimal("-4.5")) == "RISK_OFF_BEAR"

    # Counter-trend SHORT in RISK_ON_BULL gets -10.0 regime penalty; aligned fresh-inflow LONG gets +10 flow +3 regime
    reg = load_registry(Path("crux-vault"))
    bridge = RegistryBridge.from_registry(reg)
    _, liq_mkts, btc_px = parse_hyperliquid_meta_and_ctxs(
        [
            {"universe": [{"name": "BTC", "maxLeverage": 40}, {"name": "TAO", "maxLeverage": 5}, {"name": "WLD", "maxLeverage": 5}]},
            [
                {"markPx": "100000", "prevDayPx": "96000", "dayNtlVlm": "900000000", "openInterest": "4000", "funding": "0.00001"},
                {"markPx": "150", "prevDayPx": "148", "dayNtlVlm": "40000000", "openInterest": "120000", "funding": "-0.0002"},
                {"markPx": "1.0", "prevDayPx": "0.98", "dayNtlVlm": "40000000", "openInterest": "12000000", "funding": "0.00001"},
            ],
        ]
    )
    aggs, _ = aggregate_whale_positions_with_profiles(
        [
            {"user": "0x1", "assetPositions": [{"position": {"coin": "TAO", "szi": "15000", "positionValue": "2250000"}}]},
            {"user": "0x2", "assetPositions": [{"position": {"coin": "TAO", "szi": "15000", "positionValue": "2250000"}}]},
            {"user": "0x3", "assetPositions": [{"position": {"coin": "TAO", "szi": "15000", "positionValue": "2250000"}}]},
            {"user": "0x4", "assetPositions": [{"position": {"coin": "WLD", "szi": "-2000000", "positionValue": "2000000"}}]},
            {"user": "0x5", "assetPositions": [{"position": {"coin": "WLD", "szi": "-2000000", "positionValue": "2000000"}}]},
            {"user": "0x6", "assetPositions": [{"position": {"coin": "WLD", "szi": "-2000000", "positionValue": "2000000"}}]},
        ]
    )
    sigs = evaluate_hl_whale_and_squeeze_signals(
        liquid_markets=liq_mkts,
        whale_aggs=aggs,
        depth_by_coin={"TAO": Decimal("1200000"), "WLD": Decimal("1200000")},
        bridge=bridge,
        traders_polled=50,
        delta_by_coin={"TAO": (Decimal("3000000"), Decimal("5000000")), "WLD": (Decimal("0"), Decimal("0"))},
        atr_by_coin={"TAO": Decimal("2.0"), "WLD": Decimal("2.0")},
        btc_regime="RISK_ON_BULL",
        now=t4,
    )
    setups = score_and_merge_signals(signals=sigs, btc_benchmark_price_usd=btc_px, vault_dir=Path("crux-vault"), now=t4)
    tao = next(s for s in setups if s.asset_symbol == "TAO")
    wld = next(s for s in setups if s.asset_symbol == "WLD")
    assert tao.sub_scores.whale_flow_delta_pts == Decimal("10.0")
    assert tao.sub_scores.regime_adj_pts == Decimal("3.0")
    assert wld.sub_scores.regime_adj_pts == Decimal("-10.0")
    assert tao.score > wld.score


@pytest.mark.asyncio
async def test_paper_trader_directional_cap_tp1_partial_and_auto_leg_quarantine(tmp_path: Path) -> None:
    """CRUX-26: Verify directional cap, TP1 50%+BE trail, fee deduction, and SHADOW_ONLY leg quarantine."""
    store = BiTemporalStore(tmp_path / "crux.db")
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)

    # 1. Seed 8 closed losing hl_whales SHORT paper trades -> sync_journal_leg_quarantine flips leg to SHADOW_ONLY
    for i in range(8):
        tr = store.open_journal_trade(
            asset_symbol=f"SHT{i}",
            direction="SHORT",
            entry_price_usd=Decimal("100"),
            size_usd=Decimal("1000"),
            trade_mode="paper_auto",
            primary_engine="hl_whales",
            notes="Auto-paper · hl_whales · score 76.0 · 3d",
            opened_at_utc=now - timedelta(days=3),
        )
        store.close_journal_trade(
            tr["trade_id"],
            exit_price_usd=Decimal("108") if i < 6 else Decimal("98"),  # 2/8 wins (25% WR), big net loss
            closed_at_utc=now - timedelta(hours=2),
        )

    sync_journal_leg_quarantine(store, now=now)
    assert store.is_engine_leg_shadow_only("hl_whales", "SHORT") is True
    assert store.is_engine_leg_shadow_only("hl_whales", "LONG") is False

    # 2. Candidate SHORT on hl_whales must be BLOCKED by SHADOW_ONLY; LONG setups capped by max_same_direction=2
    def _mk(sid: str, sym: str, direction: SetupDirection, score: str = "78.0") -> OpportunitySetup:
        return OpportunitySetup(
            setup_id=sid,
            asset_symbol=sym,
            protocol_slug=None,
            display_name=sym,
            linkage_status=LinkageStatus.PERP_ONLY_UNLINKED,
            direction=direction,
            primary_engine=SignalEngine.HL_WHALES,
            engines_fired=[SignalEngine.HL_WHALES],
            score=Decimal(score),
            sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("50")),
            horizon=HorizonBucket.SQUEEZE_3D,
            reference_price_usd=Decimal("100"),
            btc_benchmark_price_usd=Decimal("95000"),
            why_now="Whale flow setup [E-0123456789ab].",
            invalidation=InvalidationRule(
                condition=f"Invalidated if {sym} closes {'above $108' if direction == SetupDirection.SHORT else 'below $92'}",
                metric="invalidation_stop_price_usd",
                threshold_value="8%",
                horizon_days=3,
            ),
            bear_risk="Reversal risk [E-0123456789ab].",
            bear_gate_d2_passed=True,
            receipt_ids=["E-0123456789ab"],
            metrics={"tp1_price_usd": "108", "target_price_usd": "120"},
            venue_links={},
            created_at_utc=now,
            resolve_at_utc=now + timedelta(days=3),
        )

    for s in (
        _mk("OPP-Q-SHORT", "WLD", SetupDirection.SHORT, "85.0"),
        _mk("OPP-LONG-1", "TAO", SetupDirection.LONG, "78.0"),
        _mk("OPP-LONG-2", "SOL", SetupDirection.LONG, "77.0"),
        _mk("OPP-LONG-3", "AVAX", SetupDirection.LONG, "76.0"),
    ):
        store.upsert_opportunity_setup(s)

    opened = auto_log_paper_trades(
        store=store,
        max_open=10,
        max_same_direction=2,
        enforce_quarantine=True,
        now=now,
    )
    assert [t["asset_symbol"] for t in opened] == ["TAO", "SOL"]  # WLD SHORT quarantined; AVAX capped at 2 LONGs!

    # 3. TAO hits TP1 ($108) -> books 50% (+$40 - $0.60 fee = +$39.40), moves stop to breakeven ($100)
    tao_id = opened[0]["trade_id"]
    res_tp1 = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"TAO": Decimal("108.00"), "SOL": Decimal("101.00")},
        notify=True,
        dry_run=True,
        include_execution_costs=True,
        now=now + timedelta(hours=3),
    )
    assert res_tp1["tp1_partials"] == 1
    assert res_tp1["auto_closed"] == 0
    tao_mid = store.get_journal_trade(tao_id)
    assert tao_mid is not None and tao_mid["status"] == "OPEN"
    assert Decimal(tao_mid["invalidation_price_usd"]) == Decimal("100.25")  # moved to fee-covered breakeven!
    assert Decimal(tao_mid["remaining_size_usd"]) == Decimal("500.00")
    assert Decimal(tao_mid["tp1_realized_usd"]) == Decimal("39.40")

    # 4. TAO pulls back to fee-covered breakeven ($100.25) -> closes remaining 50% near BE -> net +$40.05 profit!
    res_be = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"TAO": Decimal("100.00")},
        notify=True,
        dry_run=True,
        include_execution_costs=True,
        now=now + timedelta(hours=5),
    )
    assert res_be["auto_closed"] == 1
    tao_done = store.get_journal_trade(tao_id)
    assert tao_done is not None and tao_done["status"] == "CLOSED"
    assert tao_done["exit_reason"] == "TP1_THEN_BREAKEVEN"
    assert Decimal(tao_done["realized_pnl_usd"]) == Decimal("38.80")


@pytest.mark.asyncio
async def test_resolver_records_candle_execution_path_and_syncs_leg_policy(tmp_path: Path) -> None:
    """Verify resolve_open_opportunities uses candle path grading and writes exec_return_pct to ledger."""
    db_path = tmp_path / "crux.db"
    ledger_path = tmp_path / "ledger.jsonl"
    store = BiTemporalStore(db_path)
    ledger = HashChainLedger(ledger_path)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)

    setup = OpportunitySetup(
        setup_id="OPP-EXEC-001",
        asset_symbol="TAO",
        protocol_slug=None,
        display_name="TAO Perp",
        linkage_status=LinkageStatus.PERP_ONLY_UNLINKED,
        direction=SetupDirection.SHORT,
        primary_engine=SignalEngine.HL_WHALES,
        engines_fired=[SignalEngine.HL_WHALES],
        score=Decimal("82.0"),
        sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("52")),
        horizon=HorizonBucket.SQUEEZE_3D,
        reference_price_usd=Decimal("100"),
        btc_benchmark_price_usd=Decimal("100000"),
        why_now="Short setup [E-0123456789ab].",
        invalidation=InvalidationRule(condition="Invalidated if TAO closes above $108 (8.0% stop)", metric="price", threshold_value="> $108", horizon_days=3),
        bear_risk="Squeeze risk [E-0123456789ab].",
        bear_gate_d2_passed=True,
        receipt_ids=["E-0123456789ab"],
        metrics={"hl_funding_8h_bps": "0"},
        venue_links={},
        locked_in_ledger=True,
        created_at_utc=now - timedelta(days=3, hours=1),
        resolve_at_utc=now - timedelta(hours=1),
    )
    ledger.commit_opportunity_setup(setup)
    store.upsert_opportunity_setup(setup)

    # Terminal price is $95 (looks like +5% SHORT win), BUT intra-window spiked to $109 -> STOP_HIT (-8.12%)!
    graded = await resolve_open_opportunities(
        ledger_path=ledger_path,
        db_path=db_path,
        now=now,
        price_overrides={"TAO": Decimal("95"), "BTC": Decimal("100000")},
        candles_overrides={"TAO": [{"h": "109", "l": "99", "c": "106"}, {"h": "105", "l": "94", "c": "95"}]},
    )
    assert len(graded) == 1
    assert graded[0]["exit_reason"] == "STOP_HIT"
    assert graded[0]["exec_return_pct"] == "-8.12"
    assert graded[0]["exec_outcome"] == 0

    commits, resolutions = ledger.list_opportunity_commits_and_resolutions()
    legs = compute_engine_leg_attribution(commits, resolutions)
    assert len(legs) == 1
    assert legs[0].direction == "SHORT"
    assert legs[0].avg_exec_return_pct == Decimal("-8.12")


@pytest.mark.asyncio
async def test_coderabbit_phase1a_execution_and_policy_hardening(tmp_path: Path) -> None:
    """Regression suite for CodeRabbit Phase 1A audit findings (#04,#07,#09,#12,#13,#15,#18,#20,#22,#33,#34,#35,#36)."""
    # 1. NaN candles skipped (#18), misordered TP1 >= TP2 cleared (#35), boundary filtering (#12)
    t0 = 1_700_000_000_000
    res = evaluate_candle_path_execution(
        direction="LONG SETUP",
        entry_price_usd=Decimal("100"),
        stop_price_usd=Decimal("92"),
        tp1_price_usd=Decimal("125"),  # misordered: beyond TP2=115 -> must be cleared!
        tp2_price_usd=Decimal("115"),
        candles=[
            {"t": t0 - 3_600_000, "T": t0 - 1, "h": "101", "l": "80", "c": "99"},  # pre-entry -> excluded!
            {"t": t0, "T": t0 + 3_600_000, "h": "NaN", "l": "98", "c": "102"},  # NaN -> skipped safely!
            {"t": t0 + 3_600_000, "T": t0 + 7_200_000, "h": "116", "l": "100", "c": "115"},  # hits TP2 directly!
            {"t": t0 + 10_800_000, "T": t0 + 14_400_000, "h": "115", "l": "80", "c": "81"},  # post-end -> excluded!
        ],
        start_ms=t0,
        end_ms=t0 + 10_000_000,
    )
    assert res.exit_reason == "TP2_HIT"
    assert res.tp1_hit is False
    assert res.gross_return_pct == Decimal("15.00")

    # 2. Legacy spot-only rows (exec_return_pct is None) NEVER trigger execution SHADOW_ONLY quarantine (#09)
    legacy_resolutions = [
        {
            "setup_id": f"OPP-LEG-{i}",
            "primary_engine": "hl_whales",
            "direction": "SHORT / FADE",
            "raw_return_pct": "-5.00",
            "excess_vs_btc_pct": "-6.00",
            "outcome": 0,
        }
        for i in range(10)
    ]
    legs_legacy = compute_engine_leg_attribution([], legacy_resolutions)
    assert len(legs_legacy) == 1
    assert legs_legacy[0].quarantined is False
    assert legs_legacy[0].avg_exec_return_pct is None

    # 3. Missing candles in resolver leaves exec_return_pct=None / UNVERIFIED_NO_CANDLES (#04) + lock immutability (#15)
    db_path = tmp_path / "crux.db"
    ledger_path = tmp_path / "ledger.jsonl"
    store = BiTemporalStore(db_path)
    ledger = HashChainLedger(ledger_path)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    locked = OpportunitySetup(
        setup_id="OPP-NOCANDLE-1",
        asset_symbol="SOL",
        protocol_slug=None,
        display_name="SOL Perp",
        linkage_status=LinkageStatus.PERP_ONLY_UNLINKED,
        direction=SetupDirection.LONG,
        primary_engine=SignalEngine.HL_WHALES,
        engines_fired=[SignalEngine.HL_WHALES],
        score=Decimal("80.0"),
        sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("50")),
        horizon=HorizonBucket.SQUEEZE_3D,
        reference_price_usd=Decimal("100"),
        btc_benchmark_price_usd=Decimal("100000"),
        why_now="Test [E-0123456789ab].",
        invalidation=InvalidationRule(condition="Closes below $92 (8% stop)", metric="price", threshold_value="< $92", horizon_days=3),
        bear_risk="Test [E-0123456789ab].",
        bear_gate_d2_passed=True,
        receipt_ids=["E-0123456789ab"],
        metrics={"tp1_price_usd": "108", "target_price_usd": "120"},
        venue_links={},
        locked_in_ledger=True,
        created_at_utc=now - timedelta(days=3, hours=1),
        resolve_at_utc=now - timedelta(hours=1),
    )
    ledger.commit_opportunity_setup(locked)
    store.upsert_opportunity_setup(locked)
    # Rescan attempting to mutate invalidation/metrics on locked setup MUST NOT overwrite locked levels (#15)
    mutated = locked.model_copy(
        update={
            "invalidation": InvalidationRule(condition="Closes below $50 (50% stop)", metric="price", threshold_value="< $50", horizon_days=3),
            "metrics": {"tp1_price_usd": "150", "target_price_usd": "200"},
        }
    )
    store.upsert_opportunity_setup(mutated)
    stored_locked = store.get_opportunity_setup_by_id("OPP-NOCANDLE-1")
    assert stored_locked is not None
    assert stored_locked["invalidation"]["condition"] == "Closes below $92 (8% stop)"
    assert stored_locked["metrics"]["tp1_price_usd"] == "108"

    graded_nc = await resolve_open_opportunities(
        ledger_path=ledger_path,
        db_path=db_path,
        now=now,
        price_overrides={"SOL": Decimal("110"), "BTC": Decimal("100000")},
        candles_overrides={"SOL": []},
    )
    assert len(graded_nc) == 1
    assert graded_nc[0]["exit_reason"] == "UNVERIFIED_NO_CANDLES"
    assert graded_nc[0]["exec_return_pct"] is None
    assert graded_nc[0]["exec_outcome"] is None

    # 4. Ledger SHADOW_ONLY policy cannot be cleared by healthy paper policy sync (#33)
    store.upsert_engine_leg_policy(
        engine="hl_whales",
        direction="SHORT",
        source="ledger",
        mode="SHADOW_ONLY",
        resolved_n=10,
        avg_exec_return_pct=Decimal("-4.20"),
        win_rate_pct=Decimal("30.0"),
        reason="Ledger quarantine",
        updated_at_utc=now,
    )
    store.upsert_engine_leg_policy(
        engine="hl_whales",
        direction="SHORT",
        source="paper",
        mode="LIVE",
        resolved_n=10,
        avg_exec_return_pct=Decimal("2.50"),
        win_rate_pct=Decimal("60.0"),
        reason="Paper healthy",
        updated_at_utc=now,
    )
    assert store.is_engine_leg_shadow_only("hl_whales", "SHORT") is True

    # 5. Attached `user` preferred over mismatched positional `addresses` (#13) & poll coverage guard (#34)
    _, profs = aggregate_whale_positions_with_profiles(
        [{"user": "0x" + "b" * 40, "assetPositions": [{"position": {"coin": "TAO", "szi": "100", "positionValue": "500000"}}]}],
        addresses=["0x" + "a" * 40, "0x" + "b" * 40],
    )
    assert profs[0].wallet_address == "0x" + "b" * 40

    store.save_whale_position_snapshots(
        [{"coin": "TAO", "directional_long_usd": "10000000", "directional_short_usd": "0", "directional_net_usd": "10000000", "directional_gross_usd": "10000000", "directional_skew_pct": "100.0"}],
        snapshot_ts_utc=now - timedelta(hours=4),
        traders_polled=50,
    )
    # Coverage dropped to 20/50 (40% < 80%) -> must suppress phantom unwind delta!
    assert store.get_whale_position_delta("TAO", current_net_usd=Decimal("4000000"), lookback_hours=4, current_traders_polled=20, now=now) is None
    assert store.get_whale_position_delta("TAO", current_net_usd=Decimal("12000000"), lookback_hours=4, current_traders_polled=48, now=now) == Decimal("2000000.00")

    # 6. Expired paper trade closes at horizon instead of booking late TP1 (#22), and duplicate TP1 returns applied=False (#07, #20)
    exp_setup = locked.model_copy(
        update={
            "setup_id": "OPP-EXP-TP1",
            "asset_symbol": "ARB",
            "created_at_utc": now - timedelta(days=3),
            "resolve_at_utc": now - timedelta(minutes=5),
        }
    )
    store.upsert_opportunity_setup(exp_setup)
    exp_tr = store.open_journal_trade(
        asset_symbol="ARB",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        setup_id="OPP-EXP-TP1",
        invalidation_price_usd=Decimal("92"),
        tp1_price_usd=Decimal("108"),
        target_price_usd=Decimal("120"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        opened_at_utc=now - timedelta(days=3),
    )
    res_exp = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"ARB": Decimal("110.00")},  # above TP1=108, below TP2=120, BUT horizon already expired!
        notify=True,
        dry_run_notify=True,
        include_execution_costs=True,
        now=now,
    )
    assert res_exp["auto_closed"] == 1 and res_exp["tp1_partials"] == 0
    arb_after = store.get_journal_trade(exp_tr["trade_id"])
    assert arb_after is not None and arb_after["status"] == "CLOSED" and arb_after["exit_reason"] == "HORIZON_EXPIRED"

    # Non-expired trade TP1 partial returns applied=True once, applied=False on retry, and reports booked partial PnL (#07,#20)
    live_tr = store.open_journal_trade(
        asset_symbol="OP",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=Decimal("92"),
        tp1_price_usd=Decimal("108"),
        target_price_usd=Decimal("120"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        opened_at_utc=now,
    )
    res_op = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"OP": Decimal("108.00")},
        notify=True,
        dry_run_notify=True,
        include_execution_costs=True,
        now=now + timedelta(hours=1),
    )
    assert res_op["tp1_partials"] == 1
    assert res_op["events"][0]["pnl_usd"] == "39.40"  # Booked 50% partial net PnL ($40 - $0.60 fee), NOT $80!
    _, second_applied = store.record_journal_tp1_partial(live_tr["trade_id"], tp1_fill_price_usd=Decimal("108.00"))
    assert second_applied is False
