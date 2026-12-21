"""Comprehensive Unit & Integration Tests for Path A Stage 3 — Wave 2 Challengers (C5, C6, C7).

Covers:
1. `C5: c5-mmhp-washburst-veto` (`arXiv:2502.04027v1`):
   - Hyperliquid `trades` WebSocket parser, bounded ring buffer (`max_coins`, `maxlen`, `tid` dedup, window TTL).
   - Pure-Decimal MMHP zero-return clustering + recursive Hawkes burst score: calm tape passes clean,
     wash-burst tape triggers hard veto (>=70) or dampener (50-69), <20 trades fails open safely.
2. `C6: c6-drift-liquidity-overlay` (`arXiv:1206.4810v1` + `arXiv:1105.3115v5`):
   - GLFT L2 depth/vol scaling & thin-book / high-slippage veto.
   - Fodra–Labadie causal drift-tilted asymmetric stop/TP1/TP2 exits (aligned drift widens TP2;
     counter-trend drift tightens TP1/TP2 & trims stop width; never widens stop beyond 1.0R).
3. `C7: c7-amsa-gated-allocator` (`arXiv:2204.13265`):
   - Hard 30-day forward soak warmup guardrail (`WARMUP_NEUTRAL` until `soak_days >= 30`).
   - Post-warmup causal 3-env rotation: promotes winning legs (`1.05x..1.45x` + `+3` pts), benches losing
     legs (`BENCHED` -> vetoed to `idle_env`), and strictly rejects future closed trades (Gate V5.1 zero lookahead).
4. Arena Overview API `wave2_telemetry` & immutable Wave 1 cohort config parity (`11` cohorts, `N_trials == 8`).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from crux.arena.metrics import build_arena_overview_payload
from crux.arena.models import (
    compute_amsa_regime_allocation,
    compute_fodra_drift_exit_levels,
    compute_glft_liquidity_cap,
    compute_mmhp_washburst_score,
)
from crux.arena.runner import ensure_wave1_cohorts_registered, run_arena_scan_pass
from crux.arena.tape import build_shared_market_tape
from crux.opportunities.universe import HyperliquidPerpMarket
from crux.storage.bitemporal import BiTemporalStore
from crux.worker.hl_ws import HyperliquidTradeRingBuffer, parse_trades_message


def _mk_market(coin: str, px: str, *, vol: str = "50000000", chg: str = "2.5") -> HyperliquidPerpMarket:
    return HyperliquidPerpMarket(
        coin=coin,
        mark_price_usd=Decimal(px),
        prev_day_price_usd=Decimal(px),
        change_24h_pct=Decimal(chg),
        day_volume_usd=Decimal(vol),
        open_interest_usd=Decimal("25000000"),
        funding_8h_bps=Decimal("1.0"),
        max_leverage=25,
    )


def test_hl_trades_parser_bounded_ring_buffer_and_mmhp_washburst_model() -> None:
    t_base_ms = 1_797_856_000_000

    # 1. Parser validates Hyperliquid `trades` frame into exact positive Decimals & ignores garbage
    raw_frame = json.dumps(
        {
            "channel": "trades",
            "data": [
                {"coin": "BTC", "side": "B", "px": "90000.5", "sz": "0.12", "time": t_base_ms, "tid": 1001},
                {"coin": "BTC", "side": "A", "px": "-1", "sz": "0.5", "time": t_base_ms + 10, "tid": 1002},
                {"coin": "@107", "side": "B", "px": "1.0", "sz": "10", "time": t_base_ms + 20, "tid": 1003},
            ],
        }
    )
    parsed = parse_trades_message(raw_frame)
    assert len(parsed) == 1
    assert parsed[0]["coin"] == "BTC"
    assert parsed[0]["px"] == Decimal("90000.5")
    assert parsed[0]["tid"] == 1001

    # 2. Bounded ring buffer enforces max_coins, exact LRU eviction, max_trades_per_coin, window TTL, retain_coins & set_trade_coins
    buf = HyperliquidTradeRingBuffer(max_coins=2, max_trades_per_coin=35, window_sec=900)
    assert buf.record_trades(parsed) == 1
    assert buf.record_trades(parsed) == 0  # Exact tid dedup!
    buf.record_trades([{"coin": "ETH", "side": "B", "px": Decimal("3000"), "sz": Decimal("1"), "ts_ms": t_base_ms + 500, "tid": 1}])
    buf.record_trades([{"coin": "SOL", "side": "B", "px": Decimal("150"), "sz": Decimal("5"), "ts_ms": t_base_ms + 900, "tid": 2}])
    assert buf.snapshot_stats()["coins_buffered"] == 2
    snap_now = datetime.fromtimestamp((t_base_ms + 2000) / 1000, tz=timezone.utc)
    snap_evicted = buf.snapshot_washburst_scores(now=snap_now)
    assert set(snap_evicted.keys()) == {"ETH", "SOL"}  # Exactly BTC (oldest) evicted, ETH & SOL survived
    assert snap_evicted["ETH"]["status"] == "insufficient_trades"

    # Overflow past max_trades_per_coin (35) caps strictly at 35 trades
    many_sol = [
        {"coin": "SOL", "side": "B", "px": Decimal("150") + Decimal(i) * Decimal("0.01"), "sz": Decimal("1"), "ts_ms": t_base_ms + 2000 + (i * 5000), "tid": 500 + i}
        for i in range(50)
    ]
    buf.record_trades(many_sol)
    assert len(buf._buffers["SOL"]) == 35

    # Window TTL expiry drops trades older than window_sec (900s)
    far_future = datetime.fromtimestamp((t_base_ms + 2_000_000) / 1000, tz=timezone.utc)
    assert buf.snapshot_washburst_scores(now=far_future) == {}

    # retain_coins drops unsubscribed coins cleanly; set_trade_coins caps & retains
    buf.retain_coins(["SOL"])
    assert set(buf._buffers.keys()) == {"SOL"}
    from crux.worker.hl_ws import HyperliquidMarkStream

    ws_client = HyperliquidMarkStream(max_trade_coins=2)
    assert ws_client.set_trade_coins(["btc", "ETH", "SOL", "BTC"]) == ["BTC", "ETH"]
    assert ws_client._desired_trade_coins == {"BTC", "ETH"}

    # ts_ms <= 0 coin initializes _last_updated_ms cleanly without raising on eviction
    buf_zero = HyperliquidTradeRingBuffer(max_coins=1, max_trades_per_coin=30)
    buf_zero.record_trades([{"coin": "ZERO", "side": "B", "px": Decimal("1"), "sz": Decimal("1"), "ts_ms": 0, "tid": 1}])
    buf_zero.record_trades([{"coin": "LIVE", "side": "B", "px": Decimal("1"), "sz": Decimal("1"), "ts_ms": t_base_ms, "tid": 2}])
    assert set(buf_zero._buffers.keys()) == {"LIVE"}

    # 3. <20 trades fails open cleanly (`insufficient_trades`)
    sparse = [{"px": Decimal("100"), "sz": Decimal("1"), "ts_ms": t_base_ms + i * 1000, "tid": i} for i in range(12)]
    res_sparse = compute_mmhp_washburst_score(sparse)
    assert res_sparse.status == "insufficient_trades"
    assert res_sparse.is_wash_burst is False
    assert res_sparse.wash_burst_score == Decimal("0.0")

    # 3b. CodeRabbit Finding #2 regression: 100 uniform equal-price trades over 9.9s MUST fail open (`insufficient_span`),
    #     and 120 uniform equal-price trades over 120s MUST NOT fabricate a burst (constant arrival rate -> burst_ratio ~ 1)
    short_uniform = [
        {"px": Decimal("50000"), "sz": Decimal("0.1"), "ts_ms": t_base_ms + (i * 100), "tid": i}
        for i in range(100)
    ]
    res_short = compute_mmhp_washburst_score(short_uniform)
    assert res_short.status == "insufficient_span"
    assert res_short.is_wash_burst is False
    assert res_short.wash_burst_score == Decimal("0.0")

    steady_uniform = [
        {"px": Decimal("50000"), "sz": Decimal("0.1"), "ts_ms": t_base_ms + (i * 1000), "tid": i}
        for i in range(120)
    ]
    res_steady = compute_mmhp_washburst_score(steady_uniform)
    assert res_steady.status == "evaluated"
    assert res_steady.burst_intensity_ratio < Decimal("2.00")
    assert res_steady.is_wash_burst is False
    assert res_steady.wash_burst_score < Decimal("50.0")

    # 4. Normal organic trending/moving order flow across 10 minutes stays CLEAN (<50)
    organic = [
        {
            "px": Decimal("100") + (Decimal(i) * Decimal("0.05")),
            "sz": Decimal("2"),
            "ts_ms": t_base_ms + (i * 15_000),  # Steady 1 trade / 15s over 10m
            "tid": i,
        }
        for i in range(40)
    ]
    res_clean = compute_mmhp_washburst_score(organic)
    assert res_clean.status == "evaluated"
    assert res_clean.is_elevated is False
    assert res_clean.is_wash_burst is False
    assert res_clean.wash_burst_score < Decimal("50.0")

    # 5. Wash-trading burst: sparse normal baseline followed by 35 zero-return trades hammered within 4 seconds!
    wash_trades = [
        {"px": Decimal("10.00") + Decimal(i % 2) * Decimal("0.001"), "sz": Decimal("10"), "ts_ms": t_base_ms + (i * 45_000), "tid": i}
        for i in range(10)
    ]
    burst_start = t_base_ms + 500_000
    for j in range(35):
        wash_trades.append(
            {"px": Decimal("10.00"), "sz": Decimal("50"), "ts_ms": burst_start + (j * 100), "tid": 100 + j}
        )
    res_wash = compute_mmhp_washburst_score(wash_trades)
    assert res_wash.status == "evaluated"
    assert res_wash.zero_return_ratio >= Decimal("0.70")
    assert res_wash.burst_intensity_ratio >= Decimal("3.00")
    assert res_wash.peak_hawkes_r >= Decimal("10.00")
    assert res_wash.is_wash_burst is True
    assert res_wash.wash_burst_score >= Decimal("70.0")


def test_glft_liquidity_cap_and_fodra_drift_exit_levels_decimal_math() -> None:
    # 1. GLFT thin-book veto (<$150K) vs deep liquid scaling
    thin = compute_glft_liquidity_cap(
        base_size_usd=Decimal("1000"),
        depth_2pct_usd=Decimal("90000"),
        day_volume_usd=Decimal("8000000"),
        sigma_daily=Decimal("0.06"),
    )
    assert thin.vetoed is True
    assert thin.veto_reason == "depth_below_glft_floor"
    assert thin.size_usd == Decimal("0.00")

    deep = compute_glft_liquidity_cap(
        base_size_usd=Decimal("1000"),
        depth_2pct_usd=Decimal("1800000"),
        day_volume_usd=Decimal("250000000"),
        sigma_daily=Decimal("0.035"),
    )
    mid_vol = compute_glft_liquidity_cap(
        base_size_usd=Decimal("1000"),
        depth_2pct_usd=Decimal("250000"),
        day_volume_usd=Decimal("20000000"),
        sigma_daily=Decimal("0.095"),
    )
    assert deep.vetoed is False and mid_vol.vetoed is False
    assert Decimal("350.00") <= mid_vol.size_usd < deep.size_usd <= Decimal("1400.00")
    assert deep.l2_verified is True

    # CodeRabbit Finding #4 regression: fallback sizing (no L2 depth) MUST honor max_size_usd & non-finite Decimal inputs
    fb_capped = compute_glft_liquidity_cap(
        base_size_usd=Decimal("1000"),
        depth_2pct_usd=None,
        day_volume_usd=Decimal("25000000"),
        sigma_daily=Decimal("0.045"),
        min_size_usd=Decimal("350"),
        max_size_usd=Decimal("500"),
    )
    assert fb_capped.vetoed is False
    assert fb_capped.size_usd == Decimal("500.00")
    fb_nan = compute_glft_liquidity_cap(
        base_size_usd=Decimal("NaN"),
        depth_2pct_usd=Decimal("NaN"),
        day_volume_usd=Decimal("Infinity"),
        sigma_daily=Decimal("NaN"),
    )
    assert fb_nan.size_usd > Decimal("0")

    # 2. Fodra-Labadie drift-tilted exits: aligned uptrend widens TP1/TP2; opposing downtrend tightens TP1/TP2 & trims stop
    aligned_long = compute_fodra_drift_exit_levels(
        direction="LONG",
        entry_price_usd=Decimal("100"),
        base_stop_px=Decimal("94"),  # 1R = $6
        trend_state="STRONG_UPTREND",
        slope_12h_pct=Decimal("5.5"),
        whale_flow_delta_pts=Decimal("10.0"),
        btc_regime="RISK_ON_BULL",
    )
    counter_long = compute_fodra_drift_exit_levels(
        direction="LONG",
        entry_price_usd=Decimal("100"),
        base_stop_px=Decimal("94"),
        trend_state="STRONG_DOWNTREND",
        slope_12h_pct=Decimal("-6.0"),
        whale_flow_delta_pts=Decimal("-10.0"),
        btc_regime="RISK_OFF_BEAR",
    )
    assert aligned_long.drift_tilt > Decimal("0.70")
    assert aligned_long.stop_r_mult == Decimal("1.00")  # Never widens stop past 1.0R
    assert aligned_long.target_price_usd > Decimal("115")  # Widened TP2 > 2.2R ($113.20)

    assert counter_long.drift_tilt < Decimal("-0.70")
    assert counter_long.stop_r_mult < Decimal("1.00")  # Trimmed stop distance on counter-trend fade
    assert counter_long.stop_price_usd > Decimal("94")  # Tighter LONG stop
    assert counter_long.tp1_price_usd < Decimal("106")
    assert counter_long.target_price_usd < Decimal("113")


def test_amsa_statistically_gated_allocator_warmup_causal_cutoff_and_rotation() -> None:
    t_now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    winning_trades = [
        {
            "status": "CLOSED",
            "primary_engine": "fee_breakouts",
            "direction": "LONG",
            "btc_regime_at_entry": "RISK_ON_BULL",
            "realized_pnl_pct": "4.20",
            "closed_at_utc": (t_now - timedelta(hours=i + 1)).isoformat(),
        }
        for i in range(14)
    ]
    losing_trades = [
        {
            "status": "CLOSED",
            "primary_engine": "hl_whales",
            "direction": "SHORT",
            "btc_regime_at_entry": "RISK_ON_BULL",
            "realized_pnl_pct": "-3.50" if i < 11 else "1.00",  # 21.4% WR, negative mean
            "closed_at_utc": (t_now - timedelta(hours=i + 1)).isoformat(),
        }
        for i in range(14)
    ]
    future_leak_trades = [
        {
            "status": "CLOSED",
            "primary_engine": "gov_catalysts",
            "direction": "LONG",
            "btc_regime_at_entry": "RISK_ON_BULL",
            "realized_pnl_pct": "12.00",
            "closed_at_utc": (t_now + timedelta(hours=i + 1)).isoformat(),  # Strictly in future!
        }
        for i in range(15)
    ]
    all_ref = winning_trades + losing_trades + future_leak_trades

    # 1. Before 30d forward soak -> strictly locked in WARMUP_NEUTRAL even with 14 losing trades
    warm = compute_amsa_regime_allocation(
        engine="hl_whales",
        direction="SHORT",
        btc_regime="RISK_ON_BULL",
        soak_days=10,
        closed_reference_trades=all_ref,
        as_of_utc=t_now,
    )
    assert warm.gate_status == "WARMUP_NEUTRAL"
    assert warm.leg_action == "NEUTRAL"
    assert warm.size_multiplier == Decimal("1.00")

    # 2. After 30d soak: losing leg is BENCHED (idle_env), winning leg is PROMOTED (real_env)
    benched = compute_amsa_regime_allocation(
        engine="hl_whales",
        direction="SHORT",
        btc_regime="RISK_ON_BULL",
        soak_days=31,
        closed_reference_trades=all_ref,
        btc_regime_benchmark_avg_pct=Decimal("0.50"),
        as_of_utc=t_now,
    )
    assert benched.gate_status == "ACTIVE_ALLOCATING"
    assert benched.leg_action == "BENCHED"
    assert benched.size_multiplier == Decimal("0.00")

    promoted = compute_amsa_regime_allocation(
        engine="fee_breakouts",
        direction="LONG",
        btc_regime="RISK_ON_BULL",
        soak_days=31,
        closed_reference_trades=all_ref,
        btc_regime_benchmark_avg_pct=Decimal("0.50"),
        as_of_utc=t_now,
    )
    assert promoted.gate_status == "ACTIVE_ALLOCATING"
    assert promoted.leg_action == "PROMOTED"
    assert Decimal("1.05") <= promoted.size_multiplier <= Decimal("1.45")
    assert promoted.score_adj_pts == Decimal("3.0")

    # 3. Gate V5.1 zero lookahead: future-closed trades are strictly excluded
    future_only = compute_amsa_regime_allocation(
        engine="gov_catalysts",
        direction="LONG",
        btc_regime="RISK_ON_BULL",
        soak_days=35,
        closed_reference_trades=all_ref,
        as_of_utc=t_now,
    )
    assert future_only.gate_status == "ACTIVE_INSUFFICIENT_LEG_N"
    assert future_only.sample_n == 0


def test_stage3_wave2_arena_scan_end_to_end_isolation_and_telemetry(tmp_path: Path) -> None:
    store = BiTemporalStore(tmp_path / "arena_stage3.db")
    t0 = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)
    cohorts = ensure_wave1_cohorts_registered(store, now=t0)
    assert len(cohorts) == 11
    assert store.get_arena_cumulative_trials() == 8  # C0..C7 TAKER_SWING; B0..B2 BENCHMARK

    # Seed 32 days of causal C0 NAV + 14 losing hl_whales SHORT closes so C7 AMSA activates cleanly
    for d in range(1, 33):
        day_dt = t0 - timedelta(days=33 - d)
        store.upsert_arena_daily_nav(
            cohort_id="control-v3",
            day_utc=day_dt.strftime("%Y-%m-%d"),
            equity_usd=Decimal("10000.00"),
            daily_return_pct=Decimal("0.00"),
            realized_pnl_usd=Decimal("0.00"),
            unrealized_pnl_usd=Decimal("0.00"),
            btc_regime="RISK_ON_BULL",
        )
    for i in range(14):
        tr = store.open_arena_trade(
            cohort_id="control-v3",
            asset_symbol=f"LOSE{i}",
            direction="SHORT",
            entry_price_usd=Decimal("100"),
            size_usd=Decimal("1000"),
            primary_engine="hl_whales",
            btc_regime_at_entry="RISK_ON_BULL",
            opened_at_utc=t0 - timedelta(days=20 - (i // 2), hours=4),
        )
        store.close_arena_trade_with_status(
            tr["trade_id"],
            exit_price_usd=Decimal("105"),  # -5% loss on SHORT
            fee_usd=Decimal("1.20"),
            exit_reason="STOP_HIT",
            closed_at_utc=t0 - timedelta(days=20 - (i // 2), hours=1),
        )

    markets = {
        "BTC": _mk_market("BTC", "90000", vol="900000000"),
        "WASHCOIN": _mk_market("WASHCOIN", "20", vol="20000000"),
        "THINCOIN": _mk_market("THINCOIN", "5", vol="12000000"),
        "GOODLONG": _mk_market("GOODLONG", "100", vol="150000000"),
        "BADSHORT": _mk_market("BADSHORT", "50", vol="80000000"),
    }
    setups = [
        {
            "setup_id": "OPP-WASH",
            "asset_symbol": "WASHCOIN",
            "display_name": "WashCoin",
            "direction": "LONG",
            "primary_engine": "fee_breakouts",
            "score": "80.0",
            "reference_price_usd": "20",
            "created_at_utc": t0.isoformat(),
            "resolve_at_utc": (t0 + timedelta(days=3)).isoformat(),
            "invalidation": {"condition": "below $18.80"},
            "metrics": {"invalidation_buffer_pct": "6.0", "hl_depth_2pct_usd": "600000", "trend_state": "UPTREND"},
        },
        {
            "setup_id": "OPP-THIN",
            "asset_symbol": "THINCOIN",
            "display_name": "ThinCoin",
            "direction": "LONG",
            "primary_engine": "fee_breakouts",
            "score": "79.0",
            "reference_price_usd": "5",
            "created_at_utc": t0.isoformat(),
            "resolve_at_utc": (t0 + timedelta(days=3)).isoformat(),
            "invalidation": {"condition": "below $4.70"},
            "metrics": {"invalidation_buffer_pct": "6.0", "hl_depth_2pct_usd": "80000", "trend_state": "UPTREND"},
        },
        {
            "setup_id": "OPP-GOOD",
            "asset_symbol": "GOODLONG",
            "display_name": "GoodLong",
            "direction": "LONG",
            "primary_engine": "fee_breakouts",
            "score": "79.0",
            "reference_price_usd": "100",
            "created_at_utc": t0.isoformat(),
            "resolve_at_utc": (t0 + timedelta(days=3)).isoformat(),
            "invalidation": {"condition": "below $94.00"},
            "metrics": {
                "invalidation_buffer_pct": "6.0",
                "hl_depth_2pct_usd": "1500000",
                "trend_state": "STRONG_UPTREND",
                "trend_slope_12h_pct": "5.0",
                "whale_flow_delta_pts": "10.0",
            },
        },
        {
            "setup_id": "OPP-BADSHORT",
            "asset_symbol": "BADSHORT",
            "display_name": "BadShort",
            "direction": "SHORT",
            "primary_engine": "hl_whales",
            "score": "78.0",
            "reference_price_usd": "50",
            "created_at_utc": t0.isoformat(),
            "resolve_at_utc": (t0 + timedelta(days=3)).isoformat(),
            "invalidation": {"condition": "above $53.00"},
            "metrics": {"invalidation_buffer_pct": "6.0", "hl_depth_2pct_usd": "800000"},
        },
    ]

    washburst_map = {
        "WASHCOIN": {
            "status": "evaluated",
            "sample_trades": 45,
            "zero_return_ratio": "0.8500",
            "burst_intensity_ratio": "5.50",
            "wash_burst_score": "84.0",
            "is_elevated": True,
            "is_wash_burst": True,
        },
        "GOODLONG": {
            "status": "evaluated",
            "sample_trades": 40,
            "zero_return_ratio": "0.1000",
            "burst_intensity_ratio": "1.20",
            "wash_burst_score": "8.0",
            "is_elevated": False,
            "is_wash_burst": False,
        },
    }

    tape = build_shared_market_tape(
        store,
        all_hl_markets=markets,
        setups=setups,
        btc_price_usd=Decimal("90000"),
        btc_regime="RISK_ON_BULL",
        now=t0,
        washburst_by_coin=washburst_map,
    )
    assert tape.arena_soak_days >= 32
    out = run_arena_scan_pass(store, tape, now=t0)
    assert out["cohorts_evaluated"] == 11
    assert out["errors"] == {}
    assert store.list_journal_trades(limit=0) == []  # Hard isolation preserved

    c0_syms = {t["asset_symbol"] for t in store.list_arena_trades(cohort_id="control-v3", status="OPEN")}
    c5_syms = {t["asset_symbol"] for t in store.list_arena_trades(cohort_id="c5-mmhp-washburst-veto", status="OPEN")}
    c6_trades = store.list_arena_trades(cohort_id="c6-drift-liquidity-overlay", status="OPEN")
    c6_syms = {t["asset_symbol"] for t in c6_trades}
    c7_syms = {t["asset_symbol"] for t in store.list_arena_trades(cohort_id="c7-amsa-gated-allocator", status="OPEN")}

    # C0 enters all 4 setups
    assert c0_syms == {"WASHCOIN", "THINCOIN", "GOODLONG", "BADSHORT"}
    # C5 vetoes WASHCOIN due to MMHP wash-burst score 84 >= 70, takes the others
    assert "WASHCOIN" not in c5_syms and "GOODLONG" in c5_syms
    # C6 vetoes THINCOIN ($80K depth < $150K GLFT floor) and widens TP2 on STRONG_UPTREND GOODLONG
    assert "THINCOIN" not in c6_syms and "GOODLONG" in c6_syms
    c6_good = next(t for t in c6_trades if t["asset_symbol"] == "GOODLONG")
    assert Decimal(str(c6_good["target_price_usd"])) > Decimal("114")
    assert Decimal(str(c6_good["decision_meta"]["fodra_drift_tilt"])) > Decimal("0.50")
    # C7 benches hl_whales SHORT (BADSHORT) after 32d soak + 14 losses, keeps fee_breakouts LONG (GOODLONG)
    assert "BADSHORT" not in c7_syms and "GOODLONG" in c7_syms

    # Overview payload includes `wave2_telemetry` cleanly
    ov = build_arena_overview_payload(store, mark_prices={k: m.mark_price_usd for k, m in markets.items()}, now=t0)
    assert ov["summary"]["total_cohorts"] == 11
    assert ov["n_trials_cumulative"] == 8
    assert ov["wave2_telemetry"]["amsa_gate_status"] == "ACTIVE_ALLOCATING"
    assert ov["wave2_telemetry"]["arena_soak_days"] >= 32

    # CodeRabbit Finding #3 regression: 29 completed prior days + today's row (30 NAV rows total) MUST stay WARMUP_NEUTRAL
    store_29 = BiTemporalStore(tmp_path / "arena_29d.db")
    t_reg = datetime(2026, 11, 22, 0, 0, tzinfo=timezone.utc)
    t_day29 = t_reg + timedelta(days=29)
    ensure_wave1_cohorts_registered(store_29, now=t_reg)
    for d_i in range(30):  # 29 prior days + today (t_day29)
        day_str = (t_reg + timedelta(days=d_i)).strftime("%Y-%m-%d")
        store_29.upsert_arena_daily_nav(
            cohort_id="control-v3",
            day_utc=day_str,
            equity_usd=Decimal("10000.00"),
            daily_return_pct=Decimal("0.00"),
            realized_pnl_usd=Decimal("0.00"),
            unrealized_pnl_usd=Decimal("0.00"),
            btc_regime="CHOP_NEUTRAL",
        )
    tape_29 = build_shared_market_tape(store_29, all_hl_markets=markets, setups=[], now=t_day29)
    ov_29 = build_arena_overview_payload(store_29, mark_prices={"BTC": Decimal("90000")}, now=t_day29)
    assert tape_29.arena_soak_days == 29
    assert ov_29["wave2_telemetry"]["arena_soak_days"] == 29
    assert ov_29["wave2_telemetry"]["amsa_gate_status"] == "WARMUP_NEUTRAL"

    # CodeRabbit Finding #1 regression: partial failure reading B0 NAV MUST fail closed (0 soak, empty ref trades, 0 benchmark)
    orig_list_nav = store.list_arena_daily_nav

    def _flaky_nav(*args, **kwargs):
        if kwargs.get("cohort_id") == "b0-btc-hodl":
            raise RuntimeError("simulated DB timeout on B0 NAV")
        return orig_list_nav(*args, **kwargs)

    store.list_arena_daily_nav = _flaky_nav  # type: ignore[method-assign]
    try:
        tape_fail = build_shared_market_tape(store, all_hl_markets=markets, setups=setups, btc_regime="RISK_ON_BULL", now=t0)
        assert tape_fail.arena_soak_days == 0
        assert tape_fail.amsa_reference_trades == ()
        assert tape_fail.btc_regime_benchmark_avg_pct == Decimal("0.00")
    finally:
        store.list_arena_daily_nav = orig_list_nav  # type: ignore[method-assign]
