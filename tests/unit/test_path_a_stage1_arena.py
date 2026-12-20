"""Unit, Quant-Model & API Security Tests for Path A Stage 1 — Paper Strategy Arena (CRUX-42..CRUX-45)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crux.arena.metrics import build_arena_cohort_detail_payload, build_arena_overview_payload
from crux.arena.models import compute_feys_varclock_size, fit_le_ou_funding_model
from crux.arena.protocol import validate_arena_paradigm
from crux.arena.runner import (
    ensure_wave1_cohorts_registered,
    evaluate_open_arena_triggers,
    reconcile_pending_arena_funding,
    run_arena_scan_pass,
    snapshot_arena_daily_nav,
    sync_arena_quarantine_recovery,
)
from crux.arena.tape import build_shared_market_tape
from crux.dashboard.app import create_dashboard_app
from crux.opportunities.universe import HyperliquidPerpMarket
from crux.storage.bitemporal import BiTemporalStore


def _mk_market(coin: str, px: str, *, funding_8h_bps: str = "1.0", vol: str = "50000000", chg: str = "2.5") -> HyperliquidPerpMarket:
    return HyperliquidPerpMarket(
        coin=coin,
        mark_price_usd=Decimal(px),
        prev_day_price_usd=Decimal(px),
        change_24h_pct=Decimal(chg),
        day_volume_usd=Decimal(vol),
        open_interest_usd=Decimal("25000000"),
        funding_8h_bps=Decimal(funding_8h_bps),
        max_leverage=25,
    )


def test_hft_maker_hard_rejected_and_immutable_config_monotonic_trials(tmp_path: Path) -> None:
    store = BiTemporalStore(tmp_path / "arena_reg.db")
    with pytest.raises(ValueError, match="HFT_MAKER"):
        validate_arena_paradigm("HFT_MAKER")
    with pytest.raises(ValueError, match="HFT_MAKER"):
        store.register_strategy_cohort(
            cohort_id="bad-mm",
            display_name="Passive MM",
            paradigm="HFT_MAKER",
            strategy_key="mm_loop",
            config={"gamma": "0.1"},
        )

    cohorts = ensure_wave1_cohorts_registered(store)
    assert len(cohorts) == 8
    # 5 TAKER_SWING cohorts (C0, C1, C2, C3, C4) -> N_trials == 5; benchmarks (B0..B2) do not inflate N_trials
    assert store.get_arena_cumulative_trials() == 5

    # Idempotent re-registration with identical config succeeds
    c0_again = ensure_wave1_cohorts_registered(store)
    assert len(c0_again) == 8
    assert store.get_arena_cumulative_trials() == 5

    # Mutating config on an existing cohort_id is rejected
    with pytest.raises(ValueError, match="immutable config_sha256"):
        store.register_strategy_cohort(
            cohort_id="control-v3",
            display_name="Mutated Control",
            paradigm="TAKER_SWING",
            strategy_key="control_v3",
            config={"min_score": "60"},
        )

    # Retiring a cohort is terminal and NEVER decrements N_trials
    retired = store.update_strategy_cohort_status("c2-feys-varclock", "RETIRED")
    assert retired["status"] == "RETIRED"
    assert store.get_arena_cumulative_trials() == 5
    with pytest.raises(ValueError, match="cannot be reactivated"):
        store.update_strategy_cohort_status("c2-feys-varclock", "SHADOW_ACTIVE")


def test_le_ou_funding_model_and_feys_varclock_sizing_decimal_math() -> None:
    # 1. Le OU+Jump funding fit (arXiv:2605.06405v1)
    assert fit_le_ou_funding_model([Decimal("0.0001")] * 8) is None  # <12h fail-closed

    # Mean-reverting positive series around 0.0002 followed by a sharp +0.0030 crowding spike
    series = [
        Decimal("0.00018") if i % 2 == 0 else Decimal("0.00022")
        for i in range(48)
    ]
    fit = fit_le_ou_funding_model(series, horizon_hours=72, current_rate_override=Decimal("0.0030"))
    assert fit is not None
    assert fit.kappa_per_hour > Decimal("0")
    assert fit.half_life_hours > Decimal("0")
    assert fit.expected_cum_rate > Decimal("0.01")  # > 1% cumulative 72h funding
    assert fit.jump_posterior >= Decimal("0.90")
    assert fit.latest_shock_sign == 1

    # 2. Feys variance-clock sizing (arXiv:2606.01477v1)
    low_vol_rets = [Decimal("0.003") if i % 2 == 0 else Decimal("-0.002") for i in range(30)]
    high_vol_rets = [Decimal("0.025") if i % 2 == 0 else Decimal("-0.022") for i in range(30)]
    res_low = compute_feys_varclock_size(
        candidate_symbol="BTC",
        candidate_direction="LONG",
        equity_usd=Decimal("10000"),
        open_trades=[],
        hourly_returns_by_coin={"BTC": low_vol_rets},
    )
    res_high = compute_feys_varclock_size(
        candidate_symbol="MEME",
        candidate_direction="LONG",
        equity_usd=Decimal("10000"),
        open_trades=[],
        hourly_returns_by_coin={"MEME": high_vol_rets},
    )
    assert Decimal("300.00") <= res_high.size_usd < res_low.size_usd <= Decimal("1500.00")

    # Adversarial PSD covariance test (CodeRabbit #1): opposite ±0.0001 returns on A/B + missing C/D MUST stay strictly > 0!
    alt_a = {f"2026-12-10T0{i}:00:00Z": Decimal("0.0001") if i % 2 == 0 else Decimal("-0.0001") for i in range(6)}
    alt_b = {k: -v for k, v in alt_a.items()}
    adv_open = [
        {"asset_symbol": "A", "direction": "LONG", "size_usd": "1000", "remaining_size_usd": "1000"},
        {"asset_symbol": "B", "direction": "LONG", "size_usd": "1000", "remaining_size_usd": "1000"},
        {"asset_symbol": "C", "direction": "SHORT", "size_usd": "1000", "remaining_size_usd": "1000"},
    ]
    adv_res = compute_feys_varclock_size(
        candidate_symbol="D",
        candidate_direction="SHORT",
        equity_usd=Decimal("10000"),
        open_trades=adv_open,
        hourly_returns_by_coin={"A": alt_a, "B": alt_b},
    )
    assert adv_res.portfolio_qv_before > Decimal("0")
    assert adv_res.portfolio_qv_after > Decimal("0")

    # Correlated open stack shrinks candidate size and eventually hits QV cap
    heavy_open = [
        {"asset_symbol": f"ALT{i}", "direction": "LONG", "size_usd": "3500", "remaining_size_usd": "3500"}
        for i in range(4)
    ]
    res_crowded = compute_feys_varclock_size(
        candidate_symbol="ALT_NEW",
        candidate_direction="LONG",
        equity_usd=Decimal("10000"),
        open_trades=heavy_open,
        hourly_returns_by_coin={f"ALT{i}": high_vol_rets for i in range(4)} | {"ALT_NEW": high_vol_rets},
    )
    assert res_crowded.capped_by_qv is True
    assert res_crowded.size_usd == Decimal("0.00")


def test_shared_tape_arena_scan_isolation_triggers_nav_and_quarantine_recovery(tmp_path: Path) -> None:
    store = BiTemporalStore(tmp_path / "arena_flow.db")
    t0 = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)

    # Seed 48h of extreme positive funding on DRAGCOIN so C1 vetoes LONG (expected 72h carry drag > 0.35R)
    # and boosts SHORT fade on JUMPSHORT!
    drag_rows = [
        {"ts_utc": t0 - timedelta(hours=48 - i), "coin": "DRAGCOIN", "funding_1h_rate": "0.00055", "source": "settled"}
        for i in range(48)
    ]
    jump_rows = [
        {
            "ts_utc": t0 - timedelta(hours=48 - i),
            "coin": "JUMPSHORT",
            "funding_1h_rate": "0.00008" if i % 2 == 0 else "0.00010",
            "source": "settled",
        }
        for i in range(48)
    ]
    store.upsert_hl_funding_history(drag_rows + jump_rows)

    markets = {
        "BTC": _mk_market("BTC", "90000", funding_8h_bps="1.0", vol="900000000"),
        "ETH": _mk_market("ETH", "3000", funding_8h_bps="1.0", vol="500000000"),
        "DRAGCOIN": _mk_market("DRAGCOIN", "100", funding_8h_bps="44.0", vol="80000000"),
        "JUMPSHORT": _mk_market("JUMPSHORT", "50", funding_8h_bps="160.0", vol="60000000"),  # huge +0.0020 1h jump
    }
    setups = [
        {
            "setup_id": "OPP-DRAG-1",
            "asset_symbol": "DRAGCOIN",
            "display_name": "DragCoin",
            "direction": "LONG",
            "primary_engine": "hl_whales",
            "score": "78.0",
            "horizon": "3d",
            "reference_price_usd": "100",
            "created_at_utc": t0.isoformat(),
            "resolve_at_utc": (t0 + timedelta(days=3)).isoformat(),
            "invalidation": {"condition": "below $94"},
            "metrics": {"invalidation_buffer_pct": "6.0"},
        },
        {
            "setup_id": "OPP-JUMP-1",
            "asset_symbol": "JUMPSHORT",
            "display_name": "JumpShort",
            "direction": "SHORT",
            "primary_engine": "hl_whales",
            "score": "72.0",  # Below 75 for C0, but C1 adds +5.0 crowding jump boost -> 77.0!
            "horizon": "3d",
            "reference_price_usd": "50",
            "created_at_utc": t0.isoformat(),
            "resolve_at_utc": (t0 + timedelta(days=3)).isoformat(),
            "invalidation": {"condition": "above $53"},
            "metrics": {"invalidation_buffer_pct": "6.0"},
        },
    ]

    tape = build_shared_market_tape(
        store,
        all_hl_markets=markets,
        setups=setups,
        btc_price_usd=Decimal("90000"),
        btc_regime="RISK_ON_BULL",
        now=t0,
    )
    scan_out = run_arena_scan_pass(store, tape, now=t0)
    assert scan_out["cohorts_evaluated"] == 8
    assert scan_out["errors"] == {}

    # Hard Isolation Invariant: live trade_journal MUST remain 100% untouched (0 rows)
    assert store.list_journal_trades(limit=0) == []

    c0_syms = {(t["asset_symbol"], t["direction"]) for t in store.list_arena_trades(cohort_id="control-v3", status="OPEN")}
    c1_syms = {(t["asset_symbol"], t["direction"]) for t in store.list_arena_trades(cohort_id="c1-le-ou-funding", status="OPEN")}
    b0_syms = {(t["asset_symbol"], t["direction"]) for t in store.list_arena_trades(cohort_id="b0-btc-hodl", status="OPEN")}

    assert ("DRAGCOIN", "LONG") in c0_syms
    assert ("JUMPSHORT", "SHORT") not in c0_syms  # score 72 < 75
    assert ("DRAGCOIN", "LONG") not in c1_syms  # vetoed by C1 OU funding drag > 0.35R!
    assert ("JUMPSHORT", "SHORT") in c1_syms  # boosted to 77 by C1 crowding jump posterior!
    assert ("BTC", "LONG") in b0_syms

    # Trigger TP1 + stop close on C0 DRAGCOIN while B0 BTC stays open
    c0_tr = store.list_arena_trades(cohort_id="control-v3", status="OPEN")[0]
    tp1_res = asyncio.run(
        evaluate_open_arena_triggers(
            store=store,
            mark_prices={"BTC": Decimal("91000"), "DRAGCOIN": Decimal("107"), "JUMPSHORT": Decimal("49")},
            now=t0 + timedelta(hours=2),
        )
    )
    assert tp1_res["tp1_partials"] >= 1
    c0_after_tp1 = store.get_arena_trade(c0_tr["trade_id"])
    assert c0_after_tp1 is not None
    assert c0_after_tp1["tp1_hit_at_utc"] is not None
    assert c0_after_tp1["stop_ratchet_stage"] == "TRAILING"

    # Daily NAV snapshot & Hard Noise Guardrail
    nav_res = snapshot_arena_daily_nav(
        store,
        mark_prices={"BTC": Decimal("91000"), "ETH": Decimal("3050"), "DRAGCOIN": Decimal("107"), "JUMPSHORT": Decimal("49")},
        btc_regime="RISK_ON_BULL",
        now=t0 + timedelta(hours=3),
    )
    assert nav_res["cohorts_snapshotted"] == 8
    ov = build_arena_overview_payload(
        store,
        mark_prices={"BTC": Decimal("91000"), "ETH": Decimal("3050"), "DRAGCOIN": Decimal("107"), "JUMPSHORT": Decimal("49")},
        now=t0 + timedelta(hours=3),
    )
    c1_row = next(r for r in ov["leaderboard"] if r["cohort_id"] == "c1-le-ou-funding")
    assert c1_row["is_noise_locked"] is True
    assert c1_row["verdict"] == "CALIBRATING / NOISE"

    # Arena quarantine recovery: profitable PRE-quarantine closes + 7 post-quarantine closes MUST stay SHADOW_ONLY;
    # 8th post-quarantine close unlocks!
    q_ts = t0 + timedelta(hours=5)
    for pre_i in range(4):
        pre_ot = store.open_arena_trade(
            cohort_id="control-v3",
            asset_symbol=f"PRE{pre_i}",
            direction="SHORT",
            entry_price_usd=Decimal("100"),
            size_usd=Decimal("1000"),
            primary_engine="hl_whales",
            opened_at_utc=q_ts - timedelta(hours=10 + pre_i),
        )
        store.close_arena_trade_with_status(
            pre_ot["trade_id"],
            exit_price_usd=Decimal("90"),
            fee_usd=Decimal("1.20"),
            exit_reason="TARGET_HIT",
            closed_at_utc=q_ts - timedelta(hours=8 + pre_i),
        )
    store.upsert_engine_leg_policy(
        engine="hl_whales",
        direction="SHORT",
        source="paper",
        mode="SHADOW_ONLY",
        resolved_n=10,
        avg_exec_return_pct=Decimal("-1.5"),
        win_rate_pct=Decimal("30.0"),
        reason="paper bleeding",
        updated_at_utc=q_ts,
    )
    assert store.is_engine_leg_shadow_only("hl_whales", "SHORT") is True
    for idx in range(7):
        ot = store.open_arena_trade(
            cohort_id="control-v3",
            asset_symbol=f"REC{idx}",
            direction="SHORT",
            entry_price_usd=Decimal("100"),
            size_usd=Decimal("1000"),
            primary_engine="hl_whales",
            opened_at_utc=q_ts + timedelta(hours=1 + idx),
        )
        store.close_arena_trade_with_status(
            ot["trade_id"],
            exit_price_usd=Decimal("94"),
            fee_usd=Decimal("1.20"),
            exit_reason="TARGET_HIT",
            closed_at_utc=q_ts + timedelta(hours=2 + idx),
        )
    # 7 post-quarantine + 4 pre-quarantine MUST still remain SHADOW_ONLY!
    assert sync_arena_quarantine_recovery(store, now=q_ts + timedelta(hours=15)) == []
    assert store.is_engine_leg_shadow_only("hl_whales", "SHORT") is True

    # 8th post-quarantine profitable close unlocks recovery cleanly
    ot8 = store.open_arena_trade(
        cohort_id="control-v3",
        asset_symbol="REC7",
        direction="SHORT",
        entry_price_usd=Decimal("100"),
        size_usd=Decimal("1000"),
        primary_engine="hl_whales",
        opened_at_utc=q_ts + timedelta(hours=9),
    )
    store.close_arena_trade_with_status(
        ot8["trade_id"],
        exit_price_usd=Decimal("94"),
        fee_usd=Decimal("1.20"),
        exit_reason="TARGET_HIT",
        closed_at_utc=q_ts + timedelta(hours=10),
    )
    rec = sync_arena_quarantine_recovery(store, now=q_ts + timedelta(hours=20))
    assert len(rec) == 1
    assert store.is_engine_leg_shadow_only("hl_whales", "SHORT") is False

    # Detail payload check
    det = build_arena_cohort_detail_payload(store, "control-v3", mark_prices={"BTC": Decimal("91000")}, now=q_ts + timedelta(hours=20))
    assert det is not None
    assert det["cohort"]["cohort_id"] == "control-v3"
    assert len(det["trades"]) >= 9


def test_arena_api_public_read_and_admin_write_guards_and_pg_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CRUX_PUBLIC_READONLY", "1")
    monkeypatch.setenv("CRUX_ADMIN_TOKEN", "arena-secret-token")
    monkeypatch.delenv("CRUX_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("CRUX_AUTH_PASSWORD", raising=False)

    async def _fake_marks(*, use_cache: bool = True) -> dict[str, Decimal]:
        _ = use_cache
        return {"BTC": Decimal("90000"), "ETH": Decimal("3000")}

    monkeypatch.setattr("crux.dashboard.app.fetch_live_hl_mark_prices", _fake_marks)

    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)

    # Public GET routes succeed without Bearer token under CRUX_PUBLIC_READONLY=1
    r_ov = client.get("/api/arena/overview")
    assert r_ov.status_code == 200
    body = r_ov.json()
    assert body["n_trials_cumulative"] == 5
    assert len(body["leaderboard"]) == 8

    r_det = client.get("/api/arena/cohorts/c1-le-ou-funding")
    assert r_det.status_code == 200
    assert r_det.json()["cohort"]["paper_ref"] == "arXiv:2605.06405v1"

    # Mutating routes blocked without Bearer token, allowed with valid Bearer token
    assert client.post("/api/arena/sync").status_code == 403
    assert client.patch("/api/arena/cohorts/c1-le-ou-funding/status", json={"status": "PAUSED"}).status_code == 403

    hdrs = {"Authorization": "Bearer arena-secret-token"}
    assert client.post("/api/arena/sync", headers=hdrs).status_code == 200
    r_patch = client.patch("/api/arena/cohorts/c1-le-ou-funding/status", json={"status": "PAUSED"}, headers=hdrs)
    assert r_patch.status_code == 200
    assert r_patch.json()["cohort"]["status"] == "PAUSED"

    # Verify Postgres DDL & method parity
    pg_src = Path("src/crux/storage/postgres.py").read_text(encoding="utf-8")
    for token in (
        "CREATE TABLE IF NOT EXISTS strategy_cohorts",
        "CREATE TABLE IF NOT EXISTS arena_trades",
        "idx_arena_trades_open_unique",
        "CREATE TABLE IF NOT EXISTS arena_daily_nav",
        "def register_strategy_cohort",
        "def open_arena_trade",
        "def record_arena_tp1_partial",
        "def update_arena_trailing_state",
        "def close_arena_trade_with_status",
        "def upsert_arena_daily_nav",
    ):
        assert token in pg_src


def test_arena_coderabbit_hardening_invariants(tmp_path: Path) -> None:
    """Regressions for PR #26 CodeRabbit findings: pre-entry marks, TP1 stop preserve, newest-N NAV, incomplete marks & reconcile."""
    store = BiTemporalStore(tmp_path / "arena_cr.db")
    t0 = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    ensure_wave1_cohorts_registered(store, now=t0)

    # 1. Pre-entry WS mark (observed before opened_at_utc) MUST NOT stop out newly opened trade
    tr = store.open_arena_trade(
        cohort_id="control-v3",
        asset_symbol="SOL",
        direction="LONG",
        entry_price_usd=Decimal("110"),
        invalidation_price_usd=Decimal("103"),
        tp1_price_usd=Decimal("117"),
        target_price_usd=Decimal("124"),
        size_usd=Decimal("1000"),
        opened_at_utc=t0,
    )
    stale_res = asyncio.run(
        evaluate_open_arena_triggers(
            store=store,
            mark_prices={"SOL": Decimal("100")},  # Below stop 103, but observed 2s BEFORE entry!
            mark_timestamps={"SOL": t0 - timedelta(seconds=2)},
            now=t0,
        )
    )
    assert stale_res["auto_closed"] == 0
    still_open = store.get_arena_trade(tr["trade_id"])
    assert still_open is not None and still_open["status"] == "OPEN"

    # 2. Incomplete marks fail-closed: snapshot_arena_daily_nav refuses to persist partial NAV when SOL mark is missing
    inc_snap = snapshot_arena_daily_nav(store, mark_prices={"BTC": Decimal("90000")}, now=t0 + timedelta(hours=1))
    assert inc_snap["valuation_complete"] is False
    assert "control-v3" in inc_snap["incomplete_cohorts"]
    assert "SOL" in inc_snap["incomplete_cohorts"]["control-v3"]
    assert store.list_arena_daily_nav(cohort_id="control-v3") == []

    # 3. Booking TP1 preserves an already tighter stop (LONG entry 110, tightened stop 115 stays 115, NOT 110.28!)
    store.update_arena_trailing_state(tr["trade_id"], new_stop_price_usd=Decimal("115"), stop_ratchet_stage="TRAILING")
    tp1_row, applied = store.record_arena_tp1_partial(tr["trade_id"], tp1_fill_price_usd=Decimal("118"), hit_at_utc=t0 + timedelta(hours=2))
    assert applied is True
    assert Decimal(str(tp1_row["invalidation_price_usd"])) == Decimal("115")

    # 4. Closed-trade funding reconciliation updates funding_usd & realized_pnl_usd atomically after backfill
    closed_tr, ok = store.close_arena_trade_with_status(
        tr["trade_id"],
        exit_price_usd=Decimal("120"),
        fee_usd=Decimal("0.60"),
        funding_usd=Decimal("0.00"),
        exit_reason="TARGET_HIT",
        funding_reconcile_pending=True,
        closed_at_utc=t0 + timedelta(hours=3),
    )
    assert ok is True
    assert closed_tr["decision_meta"].get("funding_reconcile_pending") is True
    old_pnl = Decimal(str(closed_tr["realized_pnl_usd"]))
    # Seed settled funding for the 3 elapsed hours -> -$2.50 total (2h at $1000 * 0.001 + 1h post-TP1 at $500 * 0.001)
    store.upsert_hl_funding_history(
        [
            {"ts_utc": t0 + timedelta(hours=1), "coin": "SOL", "funding_1h_rate": "0.0010", "source": "settled"},
            {"ts_utc": t0 + timedelta(hours=2), "coin": "SOL", "funding_1h_rate": "0.0010", "source": "settled"},
            {"ts_utc": t0 + timedelta(hours=3), "coin": "SOL", "funding_1h_rate": "0.0010", "source": "settled"},
        ]
    )
    reconciled_n = asyncio.run(reconcile_pending_arena_funding(store, sync_settled_funding=False))
    assert reconciled_n == 1
    after_rec = store.get_arena_trade(tr["trade_id"])
    assert after_rec is not None
    assert after_rec["funding_usd"] == "-2.50"
    assert Decimal(str(after_rec["realized_pnl_usd"])) == old_pnl - Decimal("2.50")
    assert after_rec["decision_meta"].get("funding_reconciled") is True

    # 5. list_arena_daily_nav(limit=2) returns the NEWEST 2 days in chronological ascending order
    for d_off, eq in ((1, "10000.00"), (2, "10500.00"), (3, "11000.00"), (4, "12100.00")):
        store.upsert_arena_daily_nav(
            cohort_id="control-v3",
            day_utc=f"2026-12-0{d_off}",
            equity_usd=Decimal(eq),
            daily_return_pct=Decimal("1.0"),
            realized_pnl_usd=Decimal("0.00"),
            unrealized_pnl_usd=Decimal("0.00"),
        )
    newest2 = store.list_arena_daily_nav(cohort_id="control-v3", limit=2)
    assert [r["day_utc"] for r in newest2] == ["2026-12-03", "2026-12-04"]

    # 6. Unmarked higher-scoring setup MUST NOT steal capacity from lower-scoring marked setup (#14)
    store.register_strategy_cohort(
        cohort_id="cap-test",
        display_name="Cap Test",
        paradigm="TAKER_SWING",
        strategy_key="control_v3",
        config={"min_score": "75", "flat_size_usd": "1000", "max_open": 1, "alert_reserve": 0, "max_same_direction": 1},
        registered_at_utc=t0,
    )
    tape_cap = build_shared_market_tape(
        store,
        all_hl_markets={"ETH": _mk_market("ETH", "3000")},
        setups=[
            {
                "setup_id": "UNMARKED-HI",
                "asset_symbol": "GHOST",  # Not in mark_prices!
                "display_name": "Ghost",
                "direction": "LONG",
                "primary_engine": "hl_whales",
                "score": "92.0",
                "reference_price_usd": "10",
                "created_at_utc": t0.isoformat(),
                "resolve_at_utc": (t0 + timedelta(days=3)).isoformat(),
            },
            {
                "setup_id": "MARKED-LO",
                "asset_symbol": "ETH",
                "display_name": "Ethereum",
                "direction": "LONG",
                "primary_engine": "hl_whales",
                "score": "78.0",
                "reference_price_usd": "3000",
                "created_at_utc": t0.isoformat(),
                "resolve_at_utc": (t0 + timedelta(days=3)).isoformat(),
            },
        ],
        now=t0,
    )
    run_arena_scan_pass(store, tape_cap, now=t0)
    cap_open = store.list_arena_trades(cohort_id="cap-test", status="OPEN")
    assert len(cap_open) == 1
    assert cap_open[0]["asset_symbol"] == "ETH"


def test_wide_net_c4_cohort_score_band_attribution_and_paper_cap_ceilings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Option 2 paper-cap ceilings, C4 wide-net (Score >= 50, no dir cap), and exact score-band attribution."""
    from crux.opportunities.paper_trader import (
        DEFAULT_PAPER_MIN_SCORE,
        get_paper_max_open,
        get_paper_max_same_direction,
        get_paper_min_score,
    )

    # 1. Verify raised main-book env ceilings while rejecting out-of-range values
    monkeypatch.setenv("CRUX_PAPER_MAX_OPEN", "25")
    assert get_paper_max_open() == 25
    monkeypatch.setenv("CRUX_PAPER_MAX_OPEN", "99")
    assert get_paper_max_open() == 50

    monkeypatch.setenv("CRUX_PAPER_MAX_SAME_DIR", "10")
    assert get_paper_max_same_direction() == 10
    monkeypatch.setenv("CRUX_PAPER_MAX_SAME_DIR", "99")
    assert get_paper_max_same_direction() == 30

    monkeypatch.setenv("CRUX_PAPER_MIN_SCORE", "45")
    assert get_paper_min_score() == Decimal("45")
    monkeypatch.setenv("CRUX_PAPER_MIN_SCORE", "35")
    assert get_paper_min_score() == DEFAULT_PAPER_MIN_SCORE

    # 2. Verify C4 opens all directional setups >= 50 (including >4 same-direction) while ignoring WATCH & <50
    store = BiTemporalStore(tmp_path / "arena_c4.db")
    t0 = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    markets = {
        "BTC": _mk_market("BTC", "90000"),
        "C84": _mk_market("C84", "100"),
        "C76": _mk_market("C76", "100"),
        "C72": _mk_market("C72", "100"),
        "C64": _mk_market("C64", "100"),
        "C53": _mk_market("C53", "100"),
        "C51": _mk_market("C51", "100"),
        "C48": _mk_market("C48", "100"),
        "CWATCH": _mk_market("CWATCH", "100"),
    }
    setups = [
        {
            "setup_id": f"OPP-{sym}",
            "asset_symbol": sym,
            "display_name": sym,
            "direction": direction,
            "primary_engine": "hl_whales",
            "score": score,
            "horizon": "3d",
            "reference_price_usd": "100",
            "created_at_utc": t0.isoformat(),
            "resolve_at_utc": (t0 + timedelta(days=3)).isoformat(),
            "invalidation": {"condition": "below $94" if direction == "LONG" else "above $106"},
            "metrics": {"invalidation_buffer_pct": "6.0"},
        }
        for sym, direction, score in (
            ("C84", "LONG", "84.0"),
            ("C76", "LONG", "76.0"),
            ("C72", "LONG", "72.0"),
            ("C64", "LONG", "64.0"),
            ("C53", "LONG", "53.0"),
            ("C51", "SHORT", "51.0"),
            ("C48", "LONG", "48.0"),  # < 50 -> skipped even by C4
            ("CWATCH", "WATCH", "82.0"),  # WATCH -> skipped by all
        )
    ]

    tape = build_shared_market_tape(
        store,
        all_hl_markets=markets,
        setups=setups,
        btc_price_usd=Decimal("90000"),
        btc_regime="CHOP_NEUTRAL",
        now=t0,
    )
    out = run_arena_scan_pass(store, tape, now=t0)
    assert out["errors"] == {}

    c0_syms = {t["asset_symbol"] for t in store.list_arena_trades(cohort_id="control-v3", status="OPEN")}
    c4_open = store.list_arena_trades(cohort_id="c4-all-signals-50", status="OPEN")
    c4_syms = {t["asset_symbol"] for t in c4_open}

    # C0 only opens >= 75
    assert c0_syms == {"C84", "C76"}
    # C4 opens all 6 directional >= 50 setups (5 LONGs proving enforce_dir_cap=False + 1 SHORT), skips C48 & CWATCH
    assert c4_syms == {"C84", "C76", "C72", "C64", "C53", "C51"}
    by_sym = {t["asset_symbol"]: t for t in c4_open}
    assert by_sym["C84"]["decision_meta"]["score_band"] == "80+"
    assert by_sym["C72"]["decision_meta"]["score_band"] == "70-74"
    assert by_sym["C53"]["decision_meta"]["score_band"] == "50-59"

    # Close C72 as a win (+$100 - $1.20 fee = +$98.80) and C53 as a loss (-$60 - $1.20 fee = -$61.20)
    store.close_arena_trade_with_status(
        by_sym["C72"]["trade_id"],
        exit_price_usd=Decimal("110"),
        fee_usd=Decimal("1.20"),
        exit_reason="TARGET_HIT",
        closed_at_utc=t0 + timedelta(hours=2),
    )
    store.close_arena_trade_with_status(
        by_sym["C53"]["trade_id"],
        exit_price_usd=Decimal("94"),
        fee_usd=Decimal("1.20"),
        exit_reason="STOP_HIT",
        closed_at_utc=t0 + timedelta(hours=2),
    )

    # Also test backward-compatible legacy trade with only raw_score (no score_band key) in 75-79
    legacy_tr = store.open_arena_trade(
        cohort_id="c4-all-signals-50",
        asset_symbol="LEGACY",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        size_usd=Decimal("1000"),
        decision_meta={"raw_score": "77.5"},
        opened_at_utc=t0 + timedelta(hours=1),
    )
    store.close_arena_trade_with_status(
        legacy_tr["trade_id"],
        exit_price_usd=Decimal("105"),
        fee_usd=Decimal("1.20"),
        exit_reason="TARGET_HIT",
        closed_at_utc=t0 + timedelta(hours=3),
    )

    marks = {
        "BTC": Decimal("90000"),
        "C84": Decimal("108"),  # +$80 unrealized
        "C76": Decimal("100"),
        "C64": Decimal("100"),
        "C51": Decimal("100"),
    }
    det = build_arena_cohort_detail_payload(
        store,
        "c4-all-signals-50",
        mark_prices=marks,
        now=t0 + timedelta(hours=4),
    )
    assert det is not None
    bands = {row["score_band"]: row for row in det["score_band_attribution"]}
    assert list(bands.keys()) == ["80+", "75-79", "70-74", "60-69", "50-59"]

    assert bands["80+"]["open_trades"] == 1
    assert bands["80+"]["closed_trades"] == 0
    assert bands["80+"]["win_rate_pct"] is None
    assert bands["80+"]["unrealized_pnl_usd"] == "80.00"
    assert bands["80+"]["net_pnl_usd"] == "80.00"

    assert bands["75-79"]["open_trades"] == 1
    assert bands["75-79"]["closed_trades"] == 1
    assert bands["75-79"]["wins"] == 1
    assert bands["75-79"]["win_rate_pct"] == "100.0"
    assert bands["75-79"]["realized_pnl_usd"] == "48.80"

    assert bands["70-74"]["closed_trades"] == 1
    assert bands["70-74"]["wins"] == 1
    assert bands["70-74"]["win_rate_pct"] == "100.0"
    assert bands["70-74"]["net_pnl_usd"] == "98.80"

    assert bands["50-59"]["open_trades"] == 1
    assert bands["50-59"]["closed_trades"] == 1
    assert bands["50-59"]["wins"] == 0
    assert bands["50-59"]["win_rate_pct"] == "0.0"
    assert bands["50-59"]["realized_pnl_usd"] == "-61.20"

    # Benchmarks (B0) with no setup scores return empty score_band_attribution cleanly
    b0_det = build_arena_cohort_detail_payload(store, "b0-btc-hodl", mark_prices=marks, now=t0 + timedelta(hours=4))
    assert b0_det is not None
    assert b0_det["score_band_attribution"] == []

    # 3. CodeRabbit PR #28 regression checks:
    # (a) Legacy C1/C3 overlay reconstruction uses identical effective-score basis as new trades
    leg_c1 = store.open_arena_trade(
        cohort_id="c1-le-ou-funding",
        asset_symbol="C1LEG",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        size_usd=Decimal("1000"),
        decision_meta={"raw_score": "75.0", "ou_boost_pts": "5.0"},
        opened_at_utc=t0,
    )
    store.close_arena_trade_with_status(
        leg_c1["trade_id"],
        exit_price_usd=Decimal("104"),
        fee_usd=Decimal("1.20"),
        exit_reason="TARGET_HIT",
        closed_at_utc=t0 + timedelta(hours=1),
    )
    det_c1 = build_arena_cohort_detail_payload(store, "c1-le-ou-funding", mark_prices=marks, now=t0 + timedelta(hours=4))
    assert det_c1 is not None
    c1_bands = {r["score_band"]: r for r in det_c1["score_band_attribution"]}
    assert "80+" in c1_bands and c1_bands["80+"]["closed_trades"] == 1

    leg_c3 = store.open_arena_trade(
        cohort_id="c3-lvr-defi-trap",
        asset_symbol="C3LEG",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        size_usd=Decimal("1000"),
        decision_meta={"raw_score": "82.0", "lvr_trap_applied": True, "lvr_penalty_pts": "10.0"},
        opened_at_utc=t0,
    )
    store.close_arena_trade_with_status(
        leg_c3["trade_id"],
        exit_price_usd=Decimal("103"),
        fee_usd=Decimal("1.20"),
        exit_reason="TARGET_HIT",
        closed_at_utc=t0 + timedelta(hours=1),
    )
    det_c3 = build_arena_cohort_detail_payload(store, "c3-lvr-defi-trap", mark_prices=marks, now=t0 + timedelta(hours=4))
    assert det_c3 is not None
    c3_bands = {r["score_band"]: r for r in det_c3["score_band_attribution"]}
    assert "70-74" in c3_bands and c3_bands["70-74"]["closed_trades"] == 1

    # (b) Open trade with TP1 partial + settled funding + missing mark reports valuation_complete=False (not fake $0 net)
    tp1_open = store.open_arena_trade(
        cohort_id="c4-all-signals-50",
        asset_symbol="NOMARK",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        tp1_price_usd=Decimal("106"),
        size_usd=Decimal("1000"),
        decision_meta={"raw_score": "42.0", "score_band": "<50"},
        opened_at_utc=t0,
    )
    store.record_arena_tp1_partial(tp1_open["trade_id"], tp1_fill_price_usd=Decimal("106"), hit_at_utc=t0 + timedelta(hours=1))
    store.upsert_hl_funding_history(
        [{"ts_utc": t0 + timedelta(hours=2), "coin": "NOMARK", "funding_1h_rate": "-0.0020", "source": "settled"}]
    )
    det_inc = build_arena_cohort_detail_payload(
        store, "c4-all-signals-50", mark_prices=marks, now=t0 + timedelta(hours=4)
    )
    assert det_inc is not None
    lt50 = next(r for r in det_inc["score_band_attribution"] if r["score_band"] == "<50")
    assert lt50["valuation_complete"] is False
    assert lt50["missing_mark_trades"] == 1
    assert lt50["unrealized_pnl_usd"] is None
    assert lt50["net_pnl_usd"] is None
    assert Decimal(lt50["realized_pnl_usd"]) > Decimal("0")  # TP1 partial preserved
    assert Decimal(lt50["accrued_funding_usd"]) > Decimal("0")  # Settled funding preserved

    # When mark IS provided, valuation_complete becomes True and net = realized + unrealized
    det_comp = build_arena_cohort_detail_payload(
        store, "c4-all-signals-50", mark_prices=marks | {"NOMARK": Decimal("110")}, now=t0 + timedelta(hours=4)
    )
    assert det_comp is not None
    lt50_ok = next(r for r in det_comp["score_band_attribution"] if r["score_band"] == "<50")
    assert lt50_ok["valuation_complete"] is True
    assert lt50_ok["missing_mark_trades"] == 0
    assert lt50_ok["unrealized_pnl_usd"] is not None
    assert Decimal(lt50_ok["net_pnl_usd"]) == Decimal(lt50_ok["realized_pnl_usd"]) + Decimal(lt50_ok["unrealized_pnl_usd"])

    # (c) >250 trades: attribution aggregates full history (260 closed) while returned trades list stays capped at 250
    store_big = BiTemporalStore(tmp_path / "arena_big.db")
    ensure_wave1_cohorts_registered(store_big, now=t0)
    for i in range(260):
        tr_i = store_big.open_arena_trade(
            cohort_id="c4-all-signals-50",
            asset_symbol=f"SYM{i}",
            direction="LONG",
            entry_price_usd=Decimal("100"),
            size_usd=Decimal("1000"),
            decision_meta={"raw_score": "65.0", "score_band": "60-69"},
            opened_at_utc=t0 + timedelta(minutes=i),
        )
        store_big.close_arena_trade_with_status(
            tr_i["trade_id"],
            exit_price_usd=Decimal("101"),
            fee_usd=Decimal("1.00"),
            exit_reason="TARGET_HIT",
            closed_at_utc=t0 + timedelta(minutes=i + 1),
        )
    det_big = build_arena_cohort_detail_payload(store_big, "c4-all-signals-50", mark_prices={}, now=t0 + timedelta(hours=10))
    assert det_big is not None
    assert len(det_big["trades"]) == 250
    b60 = next(r for r in det_big["score_band_attribution"] if r["score_band"] == "60-69")
    assert b60["closed_trades"] == 260
    assert b60["wins"] == 260



