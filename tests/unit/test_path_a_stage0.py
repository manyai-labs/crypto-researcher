"""Unit & contract tests for Path A Stage 0 (CRUX-37 / CRUX-38..CRUX-41).

Covers:
- Pure-Decimal Benjamini-Hochberg FDR q-values, 2D Kish N_eff (asset x 72h epoch), and Newey-West HAC paired daily alpha
- Tiny nonzero variance handling in HAC (no false deterministic t=6) and nonsaturated DSR multiple-testing haircut
- Backtester regime-label alignment (`RISK_ON_BULL` / `RISK_OFF_BEAR`), compounded calendar Sharpe, and grid DSR warning
- Settled vs estimate HL funding separation, settlement notional (`qty * mark_price`), TP1 50% step-down, and signed close PnL
- 0.25% peak-write deadband on 5s ticks (while keeping stop-tightening & stage upgrades immediate)
- `SHADOW_ONLY` quarantine recovery via post-quarantine `qualifying_window_start_utc` Arena LIVE policy
- 6h DB cache on DefiLlama token unlock cliffs (positive hit, confirmed 404 miss, non-caching 503/errors, cache-read fallback)
- Retention pruning preserving OPEN trade funding rows, UTC normalization, microsecond lower-bound parity, and VPS hardening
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
    compute_trade_accrued_funding_detail,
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


def test_bh_fdr_qvalues_exact_decimal_monotonicity() -> None:
    pvals = {
        "c1": Decimal("0.005"),
        "c2": Decimal("0.020"),
        "c3": Decimal("0.040"),
        "c4": Decimal("0.500"),
    }
    q = compute_bh_fdr_qvalues(pvals)
    # m=4: raw p*m/rank = [0.02, 0.04, 0.053333, 0.50]
    assert q["c1"] == Decimal("0.020000")
    assert q["c2"] == Decimal("0.040000")
    assert q["c3"] == Decimal("0.053333")
    assert q["c4"] == Decimal("0.500000")
    assert q["c1"] <= q["c2"] <= q["c3"] <= q["c4"]
    assert compute_bh_fdr_qvalues({}) == {}


def test_2d_kish_n_eff_defeats_correlated_epoch_cluster() -> None:
    t0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    same_epoch_obs = [(f"COIN{i}", t0 + timedelta(hours=1)) for i in range(30)]
    res = compute_2d_kish_n_eff(same_epoch_obs, epoch_hours=72)
    assert res["n_obs"] == Decimal("30")
    assert res["n_eff_asset"] == Decimal("30.00")
    assert res["n_eff_epoch"] == Decimal("1.00")
    assert res["n_eff_2d"] == Decimal("1.00")

    same_asset_obs = [("BTC", t0 + timedelta(hours=72 * i)) for i in range(30)]
    res2 = compute_2d_kish_n_eff(same_asset_obs, epoch_hours=72)
    assert res2["n_eff_asset"] == Decimal("1.00")
    assert res2["n_eff_epoch"] == Decimal("30.00")
    assert res2["n_eff_2d"] == Decimal("1.00")

    balanced = [
        (f"A{a}", t0 + timedelta(hours=72 * e))
        for e in range(4)
        for a in range(10)
    ]
    res3 = compute_2d_kish_n_eff(balanced, epoch_hours=72)
    assert res3["n_eff_asset"] == Decimal("10.00")
    assert res3["n_eff_epoch"] == Decimal("4.00")
    assert res3["n_eff_2d"] == Decimal("4.00")


def test_evaluate_paired_daily_alpha_hac_tiny_variance_and_nonsaturated_dsr() -> None:
    # 1. Nonsaturated noisy fixture so DSR(n_trials=1) is strictly > DSR(n_trials=50)
    noisy_cand = [
        Decimal("0.45") if i % 2 == 0 else Decimal("-0.20")
        for i in range(20)
    ]
    noisy_ctrl = [Decimal("0.00") for _ in range(20)]
    res_1 = evaluate_paired_daily_alpha(challenger_daily_returns=noisy_cand, control_daily_returns=noisy_ctrl, n_trials=1)
    res_50 = evaluate_paired_daily_alpha(challenger_daily_returns=noisy_cand, control_daily_returns=noisy_ctrl, n_trials=50)
    assert res_1.n_days == 20
    assert Decimal("0.50") < res_1.dsr_probability < Decimal("1.00")
    assert res_1.dsr_probability > res_50.dsr_probability

    # 2. Tiny nonzero variance (9.6e-13) MUST use exact Decimal SE (~t=0.4564), NOT deterministic t=6!
    tiny_cand = [Decimal("0.000002"), Decimal("-0.000001"), Decimal("0"), Decimal("0"), Decimal("0")]
    tiny_ctrl = [Decimal("0")] * 5
    tiny_res = evaluate_paired_daily_alpha(
        challenger_daily_returns=tiny_cand,
        control_daily_returns=tiny_ctrl,
        max_lag=0,
    )
    assert Decimal("0.30") < tiny_res.hac_t_stat < Decimal("0.60")
    assert Decimal("0.25") < tiny_res.one_sided_p_value < Decimal("0.40")

    # 3. Insufficient days fails closed in exact Decimal
    short = evaluate_paired_daily_alpha(
        challenger_daily_returns=[Decimal("0.5"), Decimal("0.2")],
        control_daily_returns=[Decimal("0"), Decimal("0")],
    )
    assert short.one_sided_p_value == Decimal("1.000000")
    assert short.dsr_probability == Decimal("0.0000")


def test_backtester_regime_labels_compounded_calendar_sharpe_and_grid_dsr() -> None:
    w = ScorerWeights(regime_align_bonus=Decimal("6.00"))
    base_snap = {"score": "75.0", "features": {"sub_scores": {}}}
    assert score_feature_snapshot({**base_snap, "direction": "LONG", "btc_regime": "RISK_ON_BULL"}, w) == Decimal("81.0")
    assert score_feature_snapshot({**base_snap, "direction": "LONG", "btc_regime": "UPTREND_RISK_ON"}, w) == Decimal("81.0")
    assert score_feature_snapshot({**base_snap, "direction": "SHORT", "btc_regime": "RISK_OFF_BEAR"}, w) == Decimal("81.0")
    assert score_feature_snapshot({**base_snap, "direction": "SHORT", "btc_regime": "DOWNTREND_RISK_OFF"}, w) == Decimal("81.0")
    assert score_feature_snapshot({**base_snap, "direction": "SHORT", "btc_regime": "RISK_ON_BULL"}, w) == Decimal("69.0")

    # Compounded daily bucket consistency: +10% then -10% on Day 1 = -1% (NOT 0%), +1% on Day 2 -> mean=0.0 -> Sharpe=0.00!
    def _mk_rec(sid: str, ts: str, ret: Decimal) -> BacktestTradeRecord:
        return BacktestTradeRecord(
            snapshot_id=sid,
            captured_at_utc=ts,
            outcome_available_at_utc=ts,
            asset_symbol="ETH",
            direction="LONG",
            primary_engine="hl_whales",
            btc_regime="RISK_ON_BULL",
            original_score=Decimal("78.0"),
            recomputed_score=Decimal("78.0"),
            entry_price_usd=Decimal("100"),
            exit_price_usd=Decimal("100") + ret,
            exit_reason="HORIZON",
            net_exec_return_pct=ret,
            exec_outcome=1 if ret > 0 else 0,
            split="test",
        )

    compounded_check = compute_split_metrics(
        [
            _mk_rec("D1A", "2026-12-01T06:00:00+00:00", Decimal("10.0")),
            _mk_rec("D1B", "2026-12-01T12:00:00+00:00", Decimal("-10.0")),
            _mk_rec("D2A", "2026-12-02T06:00:00+00:00", Decimal("1.0")),
        ]
    )
    assert compounded_check.sharpe_proxy == Decimal("0.00")

    # Same-day uninflated fallback
    same_day = [_mk_rec(f"S{i}", "2026-12-01T08:00:00+00:00", Decimal("1.0") if i % 2 == 0 else Decimal("0.5")) for i in range(10)]
    assert compute_split_metrics(same_day).sharpe_proxy < Decimal("4.0")

    # Walk-forward calibration reports grid_trials_evaluated + calibration_dsr_prob
    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    snaps: list[dict[str, Any]] = []
    candles: dict[str, list[dict[str, Any]]] = {"WINCOIN": [], "LOSECOIN": []}
    for h in range(24 * 35):
        bar_t = int((t0 + timedelta(hours=h)).timestamp() * 1000)
        up_px = Decimal("100") + Decimal(h % 24) * Decimal("0.7")
        dn_px = Decimal("100") - Decimal(h % 24) * Decimal("0.5")
        candles["WINCOIN"].append(
            {"t": bar_t, "o": str(up_px), "h": str(up_px + Decimal("2.0")), "l": str(up_px - Decimal("0.5")), "c": str(up_px + Decimal("0.6"))}
        )
        candles["LOSECOIN"].append(
            {"t": bar_t, "o": str(dn_px), "h": str(dn_px + Decimal("0.4")), "l": str(dn_px - Decimal("2.0")), "c": str(dn_px - Decimal("0.5"))}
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


def test_hl_funding_settled_vs_estimate_settlement_notional_and_paper_close(tmp_path: Path) -> None:
    store = BiTemporalStore(tmp_path / "fund.db")
    t0 = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)

    # 1. metaAndAssetCtxs records source='estimate' and NEVER overwrites a settled rate
    store.upsert_hl_funding_history(
        [{"ts_utc": t0, "coin": "ETH", "funding_1h_rate": "0.0005", "source": "settled"}]
    )
    mkt = HyperliquidPerpMarket(
        coin="ETH",
        mark_price_usd=Decimal("3200"),
        prev_day_price_usd=Decimal("3000"),
        change_24h_pct=Decimal("6.67"),
        day_volume_usd=Decimal("100000000"),
        open_interest_usd=Decimal("50000000"),
        funding_8h_bps=Decimal("8.0"),  # estimate = 0.0001
        max_leverage=50,
    )
    assert record_hl_funding_snapshot_from_markets(store, {"ETH": mkt}, now=t0 + timedelta(minutes=23)) == 1
    rows = store.list_hl_funding_history("ETH")
    assert len(rows) == 1
    assert rows[0]["source"] == "settled"
    assert Decimal(rows[0]["funding_1h_rate"]) == Decimal("0.0005")
    assert rows[0]["mark_price_usd"] == "3200"  # Mark price enriched while settled rate preserved!

    # Microsecond lower bound: 10:00:00.000001 must NOT return the 10:00:00 row (matches Postgres TIMESTAMPTZ)
    assert store.list_hl_funding_history("ETH", since_utc=t0 + timedelta(microseconds=1)) == []

    # 2. Settlement notional (qty * settlement_mark_price) + TP1 step-down + estimate exclusion
    bars = [
        # Entry $100, size $1000 -> qty = 10. Mark doubles to $200 -> settlement notional = $2000 * 0.001 = -$2.00 LONG
        {"ts_utc": (t0 + timedelta(hours=1)).isoformat(), "funding_1h_rate": "0.0010", "mark_price_usd": "200", "source": "settled"},
        # Unsettled estimate row MUST be ignored when settled_only=True
        {"ts_utc": (t0 + timedelta(hours=2)).isoformat(), "funding_1h_rate": "0.0500", "mark_price_usd": "200", "source": "estimate"},
        # Post-TP1 (remaining $500 -> qty = 5) at mark $200 -> notional $1000 * 0.001 = -$1.00 LONG
        {"ts_utc": (t0 + timedelta(hours=3)).isoformat(), "funding_1h_rate": "0.0010", "mark_price_usd": "200", "source": "settled"},
    ]
    long_fund = compute_accrued_funding_usd(
        direction="LONG",
        size_usd=Decimal("1000"),
        entry_price_usd=Decimal("100"),
        opened_at_utc=t0,
        until_utc=t0 + timedelta(hours=3),
        funding_rows=bars,
        tp1_hit_at_utc=t0 + timedelta(hours=2, minutes=30),
        remaining_size_usd=Decimal("500"),
    )
    assert long_fund == Decimal("-3.00")

    short_fund = compute_accrued_funding_usd(
        direction="SHORT",
        size_usd=Decimal("1000"),
        entry_price_usd=Decimal("100"),
        opened_at_utc=t0,
        until_utc=t0 + timedelta(hours=3),
        funding_rows=bars,
        tp1_hit_at_utc=t0 + timedelta(hours=2, minutes=30),
        remaining_size_usd=Decimal("500"),
    )
    assert short_fund == Decimal("3.00")

    # 3. Unchanged-price signed funding_usd close check + post-TP1 consistent denominator in dashboard
    store.upsert_hl_funding_history(
        [
            {"ts_utc": (t0 + timedelta(hours=1)).isoformat(), "coin": "SOL", "funding_1h_rate": "0.0010", "source": "settled"},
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
    detail = compute_trade_accrued_funding_detail(store=store, trade=trade, until_utc=t0 + timedelta(hours=1))
    assert detail["funding_usd"] == Decimal("-1.00")
    assert detail["is_complete"] is True
    assert compute_trade_accrued_funding_usd(store=store, trade=trade, until_utc=t0 + timedelta(hours=1)) == Decimal("-1.00")

    # Book TP1 50% (remaining $500) and confirm unrealized_pnl_pct keeps remaining-size basis
    store.record_journal_tp1_partial(trade["trade_id"], tp1_fill_price_usd=Decimal("106"), hit_at_utc=t0 + timedelta(minutes=30))
    payload = asyncio.run(
        build_journal_payload(
            store=store,
            status="OPEN",
            live_prices=True,
            mark_overrides={"SOL": Decimal("110")},  # +10% on $500 = +$50.00; -$0.50 funding = +$49.50 -> 9.90% of $500!
        )
    )
    open_item = payload["trades"][0]
    assert open_item["unrealized_pnl_usd"] == "49.50"
    assert open_item["unrealized_pnl_pct"] == "9.90"

    # Unchanged price close with funding_usd=-1.00 must book realized PnL = -1.00 (not +1.00)
    flat_tr = store.open_journal_trade(
        asset_symbol="AVAX",
        direction="LONG",
        entry_price_usd=Decimal("50"),
        invalidation_price_usd=Decimal("47"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        opened_at_utc=t0,
    )
    closed_flat, applied = store.close_journal_trade_with_status(
        flat_tr["trade_id"],
        exit_price_usd=Decimal("50"),
        funding_usd=Decimal("-1.00"),
        closed_at_utc=t0 + timedelta(hours=1),
    )
    assert applied is True
    assert closed_flat["realized_pnl_usd"] == "-1.00"
    assert closed_flat["realized_pnl_pct"] == "-0.10"


def test_peak_write_deadband_skips_micro_ticks_but_writes_stops_immediately(tmp_path: Path) -> None:
    assert PEAK_WRITE_DEADBAND_PCT == Decimal("0.25")
    store = BiTemporalStore(tmp_path / "deadband.db")
    t0 = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)
    trade = store.open_journal_trade(
        asset_symbol="BTC",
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

    asyncio.run(
        evaluate_open_journal_triggers(
            store=store,
            mark_prices={"BTC": Decimal("104.10")},
            notify=False,
            now=t0 + timedelta(minutes=3),
        )
    )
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


def test_shadow_only_quarantine_requires_post_quarantine_arena_window(tmp_path: Path) -> None:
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

    # Refreshed Arena timestamp using PRE-quarantine observations (qualifying_window_start_utc <= t0) MUST NOT unblock!
    store.upsert_engine_leg_policy(
        engine="hl_whales",
        direction="SHORT",
        source="arena",
        mode="LIVE",
        resolved_n=12,
        avg_exec_return_pct=Decimal("2.50"),
        win_rate_pct=Decimal("66.7"),
        reason="reused old trades",
        qualifying_window_start_utc=t0 - timedelta(days=5),
        updated_at_utc=t0 + timedelta(days=2),
    )
    assert store.is_engine_leg_shadow_only("hl_whales", "SHORT") is True

    # Genuine post-quarantine Arena recovery window (qualifying_window_start_utc > t0, resolved_n >= 8) DOES unblock!
    store.upsert_engine_leg_policy(
        engine="hl_whales",
        direction="SHORT",
        source="arena",
        mode="LIVE",
        resolved_n=12,
        avg_exec_return_pct=Decimal("2.50"),
        win_rate_pct=Decimal("66.7"),
        reason="post-quarantine recovery",
        qualifying_window_start_utc=t0 + timedelta(hours=1),
        updated_at_utc=t0 + timedelta(days=3),
    )
    assert store.is_engine_leg_shadow_only("hl_whales", "SHORT") is False


def test_unlocks_6h_db_cache_hit_404_503_and_store_read_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
        if url.endswith("/aptos"):
            return SimpleNamespace(status_code=503, data={})
        raise RuntimeError("transient timeout")

    monkeypatch.setattr("crux.opportunities.unlocks.proxy_aware_get", fake_get)

    # 1. Positive hit cached for 6h and recomputes USD with updated mark price
    s1, r1 = asyncio.run(fetch_unlock_cliff_for_asset(asset_symbol="ARB", reference_price_usd=Decimal("1.00"), now=t0, store=store))
    assert s1 is not None and r1 is not None and s1.unlock_usd_30d == Decimal("10000000")
    assert len(calls) == 1

    s2, r2 = asyncio.run(
        fetch_unlock_cliff_for_asset(asset_symbol="ARB", reference_price_usd=Decimal("2.00"), now=t0 + timedelta(hours=2), store=store)
    )
    assert s2 is not None and r2 is not None and s2.unlock_usd_30d == Decimal("20000000")
    assert len(calls) == 1

    # 2. Confirmed 404 negative-caches cleanly
    assert asyncio.run(fetch_unlock_cliff_for_asset(asset_symbol="OP", now=t0, store=store)) == (None, None)
    calls_after_404 = len(calls)
    assert asyncio.run(fetch_unlock_cliff_for_asset(asset_symbol="OP", now=t0 + timedelta(hours=1), store=store)) == (None, None)
    assert len(calls) == calls_after_404

    # 3. Retryable HTTP 503 MUST NOT negative-cache
    assert asyncio.run(fetch_unlock_cliff_for_asset(asset_symbol="APT", now=t0, store=store)) == (None, None)
    calls_after_503 = len(calls)
    assert asyncio.run(fetch_unlock_cliff_for_asset(asset_symbol="APT", now=t0 + timedelta(minutes=5), store=store)) == (None, None)
    assert len(calls) > calls_after_503

    # 4. Cache read exception falls back cleanly to HTTP instead of aborting
    class _BrokenStateStore:
        def get_state(self, _k: str) -> str | None:
            raise RuntimeError("db temporarily busy")

        def set_state(self, _k: str, _v: str) -> None:
            raise RuntimeError("db temporarily busy")

    s_fb, _ = asyncio.run(
        fetch_unlock_cliff_for_asset(asset_symbol="ARB", reference_price_usd=Decimal("1.50"), now=t0, store=_BrokenStateStore())  # type: ignore[arg-type]
    )
    assert s_fb is not None and s_fb.unlock_usd_30d == Decimal("15000000")


def test_retention_pruning_protects_open_trades_and_vps_hardening_contracts(tmp_path: Path) -> None:
    store = BiTemporalStore(tmp_path / "prune.db")
    now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
    # 1. With NO open trades, funding rows >90d are pruned (including non-UTC tz normalized to UTC)
    store.upsert_hl_funding_history(
        [
            {"ts_utc": (now - timedelta(days=120)).isoformat(), "coin": "BTC", "funding_1h_rate": "0.0001"},
            {"ts_utc": (now - timedelta(days=5)).isoformat(), "coin": "BTC", "funding_1h_rate": "0.0002"},
        ]
    )
    plus5 = timezone(timedelta(hours=5))
    pruned = store.prune_old_runtime_rows(funding_retention_days=90, now=now.astimezone(plus5))
    assert pruned["funding_history_pruned"] == 1
    assert len(store.list_hl_funding_history("BTC", limit=0)) == 1

    # 2. With an OPEN trade opened 110 days ago, pruning MUST preserve its funding rows!
    old_open_dt = now - timedelta(days=110)
    store.open_journal_trade(
        asset_symbol="ETH",
        direction="LONG",
        entry_price_usd=Decimal("2500"),
        size_usd=Decimal("1000"),
        opened_at_utc=old_open_dt,
    )
    store.upsert_hl_funding_history(
        [
            {"ts_utc": (now - timedelta(days=105)).isoformat(), "coin": "ETH", "funding_1h_rate": "0.0003"},
            {"ts_utc": (now - timedelta(days=130)).isoformat(), "coin": "ETH", "funding_1h_rate": "0.0003"},
        ]
    )
    pruned2 = store.prune_old_runtime_rows(funding_retention_days=90, now=now)
    assert pruned2["funding_history_pruned"] == 1  # Only the 130d row before open trade was pruned
    kept_eth = store.list_hl_funding_history("ETH", limit=0)
    assert len(kept_eth) == 1

    # Verify Postgres store DDL parity & VPS script/compose hardening
    pg_src = Path("src/crux/storage/postgres.py").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS hl_funding_history" in pg_src
    assert "create_hypertable('hl_funding_history', 'ts_utc'" in pg_src
    assert "qualifying_window_start_utc" in pg_src
    assert "def upsert_hl_funding_history" in pg_src
    assert "def list_hl_funding_history" in pg_src

    backup_bytes = Path("scripts/vps/backup_crux_ledger.sh").read_bytes()
    assert b"\r\n" not in backup_bytes
    backup_txt = backup_bytes.decode("utf-8")
    assert "pg_dump" in backup_txt
    assert "crux_postgres.dump" in backup_txt
    assert "REQUIRE_POSTGRES" in backup_txt

    compose_txt = Path("docker/docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "mem_limit: 1536m" in compose_txt
    assert "mem_limit: 768m" in compose_txt
    assert "mem_limit: 1024m" in compose_txt
    assert "mem_limit: 512m" in compose_txt
